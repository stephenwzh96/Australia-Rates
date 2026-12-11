"""The meeting-spread matrix as a Streamlit panel.

The US panel (`FOMC/ui/meeting_spreads.py`) on the Australian node sets
(`core.meeting_spreads`): RBA meetings or IB contracts on the interbank view,
IR contracts on the bank-bill view. Pick a cell and the panel shows it split
by meeting, then the decision exposure -- the next decision, the carry ladder
in bp or A$ a lot, and, once the app has kept enough settlements, how the
spread moved on past decision days.

History is the app's own: ASX publishes no contract price history, so every
z-score, spread-history line and decision-day reaction reads the settlements
`data.asx_snapshots` has kept. Below `core.meeting_spreads.Z_MIN_POINTS` days
those parts are hidden and one note says how many days there are.
"""

from __future__ import annotations

import html
from datetime import date, timedelta
from typing import Any, Callable

import streamlit as st

from core import meeting_spreads as ms

from . import charts
from . import components as C
from .theme import pnl_colour, tint

#: The history windows, in days of calendar.
WINDOWS = {"1M": 31, "3M": 92, "6M": 183}

#: What each grid cell can show. "Per meeting" is a toggle on the spread:
#: each cell over the meetings it covers.
VALUES = ("Spread", "Z-score")

#: The interbank view's two node sets.
NODES = ("Meetings", "IB contracts")

#: The decision band's units: the spread in bp, or what it is worth a lot.
UNITS = ("bp", "A$/lot")

#: A z-score shades fully at this many standard deviations.
Z_SHADE_CAP = 3.0

#: The grid rings this many of the most stretched cells dotted.
Z_TOP = 3


def render(ctx, interbank: bool) -> None:
    """The matrix for the Curve tab's current view: RBA meetings or IB
    contracts off the IB strip, or IR contracts off the bill strip."""
    spot, path = ctx.spot, ctx.path
    if interbank:
        # Read before the switch draws, since the heading above it names the
        # axis; the `__last` copy outlives the switch while the IR view is up.
        nodes = (st.session_state.get("msx_nodes")
                 or st.session_state.get("_msx_nodes__last") or NODES[0])
        if nodes not in NODES:
            nodes = NODES[0]
        if nodes == NODES[0]:
            mx = ms.from_strip(path) if path is not None else ms.SpreadMatrix([], "meeting")
            axis_note = "interbank cash · one row per RBA meeting · RBA-dated OIS"
        else:
            mx = (ms.from_ib(ctx.market.ib_quotes, float(spot), path, ctx.market.ib_stale)
                  if spot is not None else ms.SpreadMatrix([], "ib", spot))
            axis_note = "interbank cash · one row per IB contract · calendar spreads"
    else:
        mx = (ms.from_bills(ctx.bills, float(spot), path=path)
              if ctx.bills is not None and spot is not None
              else ms.SpreadMatrix([], "ir", spot))
        axis_note = "90 day bank bills · one row per contract · BBSW, basis included"
    C.section("Meeting spread matrix", axis_note)
    if interbank:
        with C.bar("msx_nodes_bar"):
            b1, _ = st.columns([1.4, 3], vertical_alignment="bottom")
        with b1:
            C.choice("Nodes", NODES, default=nodes, key="msx_nodes",
                     label_visibility="collapsed",
                     help="Meetings: the cash rate after each RBA meeting as the IB strip "
                          "solves it, so a cell is what an RBA-dated OIS forward spread pays. "
                          "IB contracts: each month's own contract, so a cell is an IB "
                          "calendar spread, carrying each meeting by its capture -- days at "
                          "the new rate over days in the month.")
    M = getattr(ctx, "M", None)
    size = float(M.move_size if M is not None else (ctx.trade.get("size") or 25.0))
    history, accrual = spread_histories(ctx, mx, size)
    meeting_spread_matrix(mx, ctx.P, "msx", history=history, size=size,
                          accrual=accrual, desk=desk_of(M))


def desk_of(M) -> dict | None:
    """The sidebar trade as the decision band names it: the move its quote
    measures (`Model.move_direction`, a hold's `against`) and the side on that
    quote (`Model.level_side`, which a backed hold flips to fade)."""
    if M is None:
        return None
    try:
        return {"move": M.move_direction, "side": M.level_side, "words": M.trade_words,
                "meeting": M.meeting.key, "priced": M.points is not None}
    except AttributeError:
        return None


def spread_histories(ctx, mx, size: float) -> tuple[dict | None, str | None]:
    """Each matrix node's rate through time off the kept settlements, or,
    with too few days kept, None and the one note that says so.

    Meetings: the IB strip re-solved on each kept day, exactly as today's
    grid. IB and IR contracts: each contract's own settlement. Spot on every
    axis: the strip's backed-out cash rate that day, else the day's cash rate
    target. Only days before the as-of: today's cell is the live dot."""
    if not mx.ok:
        return None, None
    today = ctx.as_of
    ib_days = src_quotes("ib", today)
    kept = sorted(d for d in ib_days if d < today)
    other = None
    if mx.axis == "ir":
        other = src_quotes("ir", today)
        kept = [d for d in kept if d in other]
    need = ms.Z_MIN_POINTS
    if len(kept) < need:
        first = kept[0] if kept else None
        return None, (
            f"Spread history, z-scores and decision-day reactions need {need} days of kept "
            f"settlements before today; {len(kept)} {'is' if len(kept) == 1 else 'are'} "
            f"accrued" + (f" (from {first:%d %b %Y})" if first else "") + ". ASX publishes "
            "no contract price history, so the app files each day's settlements when it is "
            "opened, and these parts appear once there are enough to measure a spread "
            "against.")
    from . import sources as src
    target = sorted(src.cash_target_history())
    on: dict[date, float] = {}
    for d in kept:
        before = [v for t, v in target if t <= d]
        if before:
            on[d] = before[-1]
    solved = ms.path_history(ctx.meetings, {d: ib_days[d] for d in kept}, size, on)
    if mx.axis == "meeting":
        series = solved
        how = "re-solves the IB strip on each kept day's settlements, exactly as today's grid"
    else:
        series = {ms.SPOT_KEY: solved.get(ms.SPOT_KEY, [])}
        days = ib_days if mx.axis == "ib" else other
        for d in kept:
            for q in days.get(d, []):
                if q.implied_rate is not None:
                    series.setdefault(q.symbol, []).append((d, q.implied_rate))
        how = ("reads each IB contract's own settlement on each kept day" if mx.axis == "ib"
               else "reads each IR contract's own settlement, the BBSW it priced, on each "
                    "kept day -- so the line carries the basis as the cell does")
    decisions = tuple(sorted(m.end for m in ctx.meetings if m.end < today))
    note = (f"History {how}. The cash leg is the strip's backed-out cash rate that day, else "
            f"the RBA's target. {len(kept)} days kept from {kept[0]:%d %b %Y}: ASX publishes "
            "no contract history, so there is a gap wherever the app was not opened. The "
            "amber dot is today's live cell.")
    return {"series": series, "today": today, "note": note, "decisions": decisions,
            "size": size, "days": len(kept),
            "events": {"series": series, "since": kept[0],
                       "decisions": tuple(d for d in decisions if d >= kept[0]),
                       "cash": [(t, v) for t, v in target if t >= kept[0] - timedelta(days=7)]}
            }, None


def src_quotes(kind: str, until: date) -> dict:
    from . import sources as src
    try:
        return src.settlement_quotes(kind, until)
    except Exception:           # a damaged local file costs the history, not the tab
        return {}


def seed_top(sig_key: str, sig, ranked: list, put: Callable[[Any], None]) -> None:
    """Open a history on the top of its |z| ranking: on first sight, and
    again whenever what ranks it changes (`sig`: the window, the view, the
    grid). In between, the pickers are the user's."""
    if st.session_state.get(sig_key) != sig:
        st.session_state[sig_key] = sig
        if ranked:
            put(ranked[0])


def z_stepper(key: str, ranked: list, at: int | None, z: float | None,
              put: Callable[[Any], None]) -> None:
    """Prev / Next through `ranked`, most stretched first, and where the pick
    sits in it. With nothing ranked there is nothing to step through, so it
    draws nothing."""
    n = len(ranked)
    if n == 0:
        return

    def step(d: int) -> None:
        # An unranked pick steps onto the top (Next) or the bottom (Prev).
        put(ranked[(at + d) % n if at is not None else (0 if d > 0 else -1)])

    with C.bar(f"{key}_zstep"):
        b1, b2, txt = st.columns([0.42, 0.42, 1.3], vertical_alignment="center")
    with b1:
        st.button("‹ Prev", key=f"{key}_zprev", on_click=step, args=(-1,), width="content",
                  help="The next less stretched: one place down the |z| ranking.")
    with b2:
        st.button("Next ›", key=f"{key}_znext", on_click=step, args=(1,), width="content",
                  help="Step down the ranking by |z| over the chosen window -- the most "
                       "stretched first, wrapping at the end.")
    with txt:
        C.note((f"#{at + 1}/{n} |z|" if at is not None else f"–/{n} |z|")
               + (f" · {z:+.2f}σ" if z is not None else ""))


def _window(key: str) -> str:
    """The spread history's window: the z-scores use the same one."""
    w = st.session_state.get(f"{key}_window") or st.session_state.get(f"_{key}_window__last")
    return w if w in WINDOWS else "3M"


def _z_grid(mx, history: dict | None, key: str) -> dict[tuple[int, int], ms.SpreadZ]:
    """Every off-diagonal cell's z-score over the spread history's window."""
    if not history:
        return {}
    today = history["today"]
    start = today - timedelta(days=WINDOWS[_window(key)])
    series = history["series"]
    out = {}
    for i, a in enumerate(mx.nodes):
        for j, b in enumerate(mx.nodes):
            if i != j:
                z = ms.spread_z(series.get(a.key) or [], series.get(b.key) or [],
                                mx.bp(i, j), start, today)
                if z is not None:
                    out[(i, j)] = z
    return out


def _covered_txt(n: float, whole: bool) -> str:
    """A count of meetings covered: whole on the meeting axis, to two places
    on a contract axis."""
    if whole:
        k = round(n)
        return f"{k} meeting{'' if k == 1 else 's'}"
    return f"{n:.2f} meetings"


def _per_meeting_cell(mx, i: int, j: int, size: float) -> tuple[float | None, str]:
    """A cell over the meetings it covers, and the hover that shows which."""
    bp, n = mx.bp(i, j), mx.meetings_covered(i, j)
    v = mx.per_meeting(i, j)
    if v is None:
        past = ms.past_the_strip(mx, i, j)
        if past:
            legs = " and ".join(k.label for k in past)
            return None, (f"{legs} {'run' if len(past) > 1 else 'runs'} past the last meeting "
                          "the IB strip prices: the meetings covered cannot all be counted")
        if n < 1e-9:
            return None, "no meeting the strip prices falls between these legs"
        return None, f"covers {n:.2f} of a meeting: too little to price a meeting by"
    whole = mx.axis == "meeting"
    parts = [f"{c.label} {abs(c.weight):.0%}" for c in ms.carries(mx, i, j)
             if abs(c.weight) > 1e-9]
    return v, (f"{bp:+.2f}bp over {_covered_txt(n, whole)} = {v:+.2f}bp a meeting, "
               f"{v / size:+.0%} of a {size:g}bp move"
               + ("" if whole else f" (covered: {', '.join(parts)})"))


def _cell(mx, i: int, j: int, values: str,
          zs: dict[tuple[int, int], ms.SpreadZ],
          size: float = 25.0) -> tuple[float | None, str]:
    """One off-diagonal cell in the chosen view -- "Spread", "Per meeting" or
    "Z-score": its number (None for a dash) and the hover text that explains it."""
    bp = mx.bp(i, j)
    if values == "Per meeting":
        return _per_meeting_cell(mx, i, j, size)
    if values == "Z-score":
        z = zs.get((i, j))
        return (None, "too little kept history in the window") if z is None else (
            z.z, f"now {bp:+.2f}bp, mean {z.mean:+.2f}bp, sd {z.sd:.2f}bp, "
                 f"{z.points} kept closes")
    return bp, ""


_AXIS_NOTE = {
    "meeting": ("one row per RBA meeting, at the cash rate the IB strip solves for after it "
                "-- the RBA-dated OIS forward from that decision to the next -- so a cell "
                "between two meetings is what an RBA-dated OIS forward spread pays"),
    "ib": ("one row per IB contract, at the month's average cash rate it prices -- a cell "
           "between two contracts is an IB calendar spread, carrying each meeting by the "
           "difference of the two months' captures"),
    "ir": ("one row per IR contract, at the 3-month BBSW it prices for its fix -- a bill "
           "spans 90 days, about one and a half meetings, so this axis is the contract, not "
           "the meeting; and every cell carries the BBSW-OIS basis of its legs, so it is "
           "not a pure policy spread"),
}

_COVERS = {
    "meeting": "the meetings between the two dates, each whole",
    "ib": ("each meeting by the share of its month the long contract captures less the "
           "short one's -- days at the new rate over days in the month -- so a calendar "
           "spread over a late-month meeting counts a fraction of it"),
    "ir": ("each meeting by the share of the long bill's 90 days after it takes effect, "
           "less the short bill's"),
}


def meeting_spread_matrix(mx, p, key: str, history: dict | None = None,
                          size: float = 25.0, accrual: str | None = None,
                          desk: dict | None = None) -> None:
    """Every forward against every other, as a grid. `size` is one move, in
    bp: the per-meeting view reads each cell as a share of it.

    Above the grid, one pair picked as short (row) and long (column), split by
    meeting, and its decision exposure. `history`, when the app has kept
    enough settlements, adds that cell through time, the z-scores and the
    decision-day reactions: it holds "series" (each node's rate history by
    node key), "today", "note", "decisions" and "events". Without it,
    `accrual` is the one note that says why. `desk` names the sidebar trade
    (`desk_of`)."""
    if not mx.ok:
        C.note("No forward path to spread yet -- the strip has to solve first.")
        return

    with C.bar(f"{key}_controls"):
        h1, h6, h5, h2, h3, h4 = st.columns([0.75, 0.95, 0.95, 1.15, 0.75, 0.8],
                                            vertical_alignment="center")
    with h1:
        heat = st.toggle("Heatmap", value=True, key=f"{key}_heat",
                         help="Shade each cell by the size of the spread. Off, "
                              "the sign moves to the number's own colour.")
    with h2:
        half = C.choice(
            "Half", ["Full matrix", "Upper only"], default="Full matrix",
            key=f"{key}_half", label_visibility="collapsed",
            help="The grid is antisymmetric -- the lower triangle is the upper "
                 "one negated. 'Upper only' drops the mirror.")
    with h3:
        dp = C.choice(
            "Precision", ["1dp", "2dp"], default="2dp", key=f"{key}_dp",
            label_visibility="collapsed")
    with h5:
        # Z-score needs each cell's history, so it is offered only with one;
        # without it the spread is the only view and needs no switch.
        values = (C.choice(
            "Values", list(VALUES), default="Spread", key=f"{key}_values",
            label_visibility="collapsed",
            help="Spread: column rate less row rate, in bp. Z-score: today's spread "
                 "against its own kept history over the spread history's window (1M / 3M "
                 "/ 6M), in standard deviations.")
            if history is not None else "Spread")
    with h6:
        per = st.toggle("Per meeting", value=False, key=f"{key}_per",
                        disabled=values == "Z-score",
                        help="Each spread over the meetings it covers: bp priced a "
                             "meeting, so legs far apart read on the same footing as "
                             "neighbours. Meeting legs cover whole meetings; an IB month "
                             "covers a meeting by its capture (days at the new rate over "
                             "days in the month), an IR bill by its days after the move. "
                             "Off, the spread itself. A z-score is the same either way.")
    if per and values == "Spread":
        values = "Per meeting"
    with h4:
        span = st.selectbox(
            "Span", ["All", "Nearest 10", "Nearest 8", "Nearest 6"],
            key=f"{key}_span", label_visibility="collapsed", width=130,
            help="How far down the strip to carry the grid.")

    mx = mx.head(None if span == "All" else int(span.split()[-1]))
    nodes = mx.nodes
    digits = 1 if dp == "1dp" else 2

    _fs, _em = mx.first_spread, mx.end_move
    _pk, _tr = mx.peak, mx.trough
    C.board([
        C.Fig("1st spread", f"{_fs:+.2f}bp" if _fs is not None else "--", "cash to the front",
              help="Spot against the nearest forward -- what is priced for the next "
                   "decision, before anything compounds."),
        C.Fig("Cycle end move", f"{_em:+.2f}bp" if _em is not None else "--",
              "cash to the back",
              help="Spot against the last forward still printing. On the meeting axis the "
                   "same number the ladder calls the total priced move -- a stale back "
                   "contract stays on the grid, marked, but does not end the cycle."),
        C.Fig("Cycle peak", f"{_pk.rate:.4f}%" if _pk else "--", _pk.label if _pk else ""),
        C.Fig("Cycle trough", f"{_tr.rate:.4f}%" if _tr else "--", _tr.label if _tr else ""),
    ])

    # Every cell's z over the spread history's window: the Z-score view shows
    # them, and the spread history opens on the largest.
    zs = _z_grid(mx, history, key)
    picked = _pick_band(mx, p, key, history, zs, accrual, size)
    if picked is not None and picked[0] != picked[1]:
        decision_band(mx, key, history, *picked, size=size, desk=desk)

    def _head(n) -> str:
        flag = "" if n.reliable else " !"
        return (f'<div style="line-height:1.3;white-space:nowrap">{html.escape(n.label)}'
                f'{flag}<br><span style="opacity:.62;font-weight:400">'
                f'{n.rate:.4f}%</span></div>')

    headers = ["Row \\ Col", "Contract" if mx.axis == "meeting" else "Window"] + [
        _head(n) for n in nodes]
    rows, colours, fills = [], {}, {}
    n = len(nodes)
    shown = {(i, j): _cell(mx, i, j, values, zs, size)
             for i in range(n) for j in range(n) if i != j}
    extreme = (mx.extreme_bp if values == "Spread" else Z_SHADE_CAP if values == "Z-score"
               else max((abs(v) for v, _ in shown.values() if v is not None), default=0.0))
    for i, row_node in enumerate(nodes):
        cells = [_head(row_node), row_node.tag + ("" if row_node.reliable else " !")]
        for j in range(len(nodes)):
            if half == "Upper only" and j <= i:
                cells.append("")
                continue
            if i == j:
                cells.append(f"{0:.{digits}f}")
                colours[(i, j + 2)] = p.muted
                continue
            v, tip = shown[(i, j)]
            tip = html.escape(tip)
            if v is None:
                cells.append(f'<span title="{tip}">–</span>')
                colours[(i, j + 2)] = p.muted
                continue
            text = f"{v:+.{digits}f}"
            cells.append(f'<span title="{tip}">{text}</span>' if tip else text)
            if heat and extreme:
                a = 0.05 + 0.33 * min(1.0, abs(v) / extreme)
                fills[(i, j + 2)] = tint(pnl_colour(v, p), a)
            elif not heat:
                colours[(i, j + 2)] = pnl_colour(v, p)
        rows.append(cells)

    ring = {}
    if picked is not None:
        i, j = picked
        if not (half == "Upper only" and j <= i):
            ring[(i, j + 2)] = p.select
    # The top of the |z| ranking -- the cells Prev / Next open on -- rings
    # dotted on every view; the pick keeps its solid ring, mirror or not.
    mine = tuple(sorted(picked)) if picked is not None else None
    top = ms.rank_by_abs_z({c: z.z for c, z in zs.items() if c[0] < c[1]})[:Z_TOP]
    dotted = {(i, j + 2): p.select for i, j in top if (i, j) != mine}
    C.table(headers, rows, numeric=tuple(range(2, len(nodes) + 2)),
            colours=colours, cell_bg=fills, nowrap=True, outline=ring, dotted=dotted)

    C.legend([("above its mean (+σ)", p.positive), ("below its mean (−σ)", p.negative),
              ("diagonal / no history", p.muted)] if values == "Z-score" else
             [("hike (+bp a meeting)" if values == "Per meeting" else "hike (+bp)",
               p.positive),
              ("cut (-bp a meeting)" if values == "Per meeting" else "cut (-bp)", p.negative),
              ("diagonal / self", p.muted)])
    C.note(f"Spread = (column rate - row rate) x 100bp. Read a row as "
           f"“short this, long that”, in rate terms: {_AXIS_NOTE[mx.axis]}. "
           + (f"Per meeting divides each spread by the meetings it covers: "
              f"{_COVERS[mx.axis]}. Hover a cell for the spread, the count and what it is as "
              f"a share of a {size:g}bp move. A dash covers less than {ms.MIN_COVERED:g} of a "
              f"meeting, or has a leg past the last meeting the IB strip prices. "
              if values == "Per meeting" else "")
           + (f"Z-score: today's spread less its {_window(key)} mean, over its "
              f"{_window(key)} standard deviation, from the settlements the app has kept; "
              f"shading tops out at {Z_SHADE_CAP:g}σ. A dash has fewer than "
              f"{ms.Z_MIN_POINTS} kept closes in the window. Hover a cell for the mean and "
              f"deviation. " if values == "Z-score" else "")
           + ("A ! marks a rate solved off a contract that is not printing; it "
              "still shows, but it sets neither the peak nor the trough."
              if any(not n.reliable for n in nodes) else ""))


#: The pick band: legs and figures, the chart, the spread by meeting -- the
#: US band's split, so the decision band below shares its edges.
BAND_SPLIT = [1, 1.3, 0.9]

#: The pick band's "?" while there is too little kept history for a line.
PICK_HELP = ("Pick two legs, short the row and long the column, in rate terms. Beside them "
             "the spread splits by the meetings it carries; below, what each meeting does "
             "to it. The line through time, its z-score and the decision-day reactions read "
             "the settlements the app keeps, and appear once enough days are kept.")

#: The spread history chart's height. The by-meeting table beside it is
#: drawn to the same height under a header the window switch's height, so
#: its first row starts level with the chart and its total sits on its foot.
CHART_PX = 200


def _share_pct(share: float | None) -> str:
    if share is None:
        return "–"
    v = share * 100
    return f"{v:.0f}%" if abs(v) >= 9.5 else f"{v:.1f}%"


def _span(v: float, scale: float, zero: float) -> str:
    """A bar for `v` bp on a track whose zero sits at `zero` percent."""
    w = abs(v) / scale * 100
    w = max(w, 1.2) if v else 0.0
    return f"left:{zero if v > 0 else zero - w:.2f}%;width:{w:.2f}%"


_RESIDUAL = {
    "meeting": "the meetings do not explain",
    "ib": ("the meetings do not explain: fixings already in the front month, and any "
           "drift a meeting-free month shows off the carried rate"),
    "ir": ("the meetings do not explain: the BBSW-OIS basis between the two legs (bank "
           "credit and term), and any meeting past the IB strip -- not a policy move"),
}


def contribution_strip(parts: list[ms.Contribution], total: float, axis: str) -> str:
    """Today's spread split by meeting, as a small table beside the chart:
    one row a meeting in date order -- a bar for its bp on one shared zero,
    its share of the spread, its bp -- the residual hatched last, and the
    total on the foot. On a contract axis a faint bar behind is the meeting's
    whole priced move, so how much of it the spread carries reads as a length."""
    if not parts:
        return ""
    esc = html.escape
    partial = axis != "meeting"

    def ghost(c: ms.Contribution) -> float:
        """The whole move, laid the way the spread carries it."""
        if not partial or c.residual or c.move_bp is None or abs(abs(c.weight) - 1) < 1e-6:
            return 0.0
        return abs(c.move_bp) * (1 if c.bp >= 0 else -1)

    reach = [v for c in parts for v in (c.bp, ghost(c))]
    rise = max((v for v in reach if v > 0), default=0.0)
    drop = max((-v for v in reach if v < 0), default=0.0)
    scale = (rise + drop) or 1.0
    zero = drop / scale * 100

    rows = []
    for c in parts:
        if c.residual:
            tip = f"{c.bp:+.2f}bp {_RESIDUAL.get(axis, _RESIDUAL['meeting'])}"
            tone = "res"
        else:
            carry = (f"; the spread carries {c.weight:.0%} of it" if partial else "")
            tip = (f"{c.when:%d %b %Y}: {c.move_bp:+.2f}bp priced{carry} = {c.bp:+.2f}bp"
                   + ("" if c.reliable else " (solved off a contract that is not printing)"))
            tone = "pos" if c.bp > 0 else "neg"
        g = ghost(c)
        rows.append(
            f'<div class="msc-row {tone}" title="{esc(tip)}">'
            f'<span class="msc-name">{esc(c.label)}{"" if c.reliable else " !"}</span>'
            f'<span class="msc-track">'
            + (f'<b style="{_span(g, scale, zero)}"></b>' if g else "")
            + f'<i style="{_span(c.bp, scale, zero)}"></i></span>'
            f'<span class="msc-pct">{_share_pct(c.share)}</span>'
            f'<span class="msc-bp">{c.bp:+.2f}</span></div>')
    shares = [c.share for c in parts]
    method = ("Each meeting's priced move, less what the short leg already carries. "
              + {"meeting": "Meeting legs carry each move whole. ",
                 "ib": "An IB month carries a meeting by its capture -- days at the new "
                       "rate over days in the month; the faint bar is the whole move. ",
                 "ir": "An IR bill carries a meeting by the share of its 90 days after the "
                       "move takes effect; the faint bar is the whole move. "}.get(axis, "")
              + "Bars share one zero.")
    return (f'<div class="msc" role="table" aria-label="Spread by meeting" '
            f'style="--msc-zero:{zero:.2f}%;--msc-body:{CHART_PX}px">'
            f'<div class="msc-head msc-grid"><span class="msc-title" title="{esc(method)}">'
            f'By meeting</span><span class="msc-th">share</span><span class="msc-th">bp</span>'
            f'</div><div class="msc-body"><div class="msc-rows">{"".join(rows)}</div>'
            f'<div class="msc-foot msc-grid"><span class="msc-name">Total</span><span></span>'
            f'<span class="msc-pct">{"–" if None in shares else "100%"}</span>'
            f'<span class="msc-bp">{total:+.2f}</span></div></div></div>')


def spread_ticker(mx, a, b) -> str | None:
    """The spread as a desk names it, the nearer leg first, whichever is
    short: "Feb27/Mar27 RBA OIS" on the meeting axis, "IBG7/IBH7" and
    "IRH7/IRM7" on the contracts. None with cash as a leg, or a leg against
    itself."""
    if a.is_spot or b.is_spot or a.key == b.key:
        return None
    near, far = sorted((a, b), key=lambda n: n.when)
    if mx.axis == "meeting":
        return f"{near.when:%b%y}/{far.when:%b%y} RBA OIS"
    return f"{near.label}/{far.label}"


def _pick_band(mx, p, key: str, history: dict | None,
               zs: dict[tuple[int, int], ms.SpreadZ], accrual: str | None,
               size: float) -> tuple[int, int] | None:
    """Pick one cell -- short the row, long the column. With kept history it
    shows the cell through time, opens on the cell most stretched against its
    own window (largest |z|), and Prev / Next walk the ranking; without, it
    opens on cash against the front and says why there is no line. Either way
    the spread split by meeting sits beside it. Returns the picked (row,
    column) so the grid can ring that cell."""
    nodes = mx.nodes
    labels = [n.label for n in nodes]
    # Each axis keeps its own pick: a meeting date means nothing on IR.
    k_short, k_long = f"{key}_{mx.axis}_short", f"{key}_{mx.axis}_long"

    def put(cell: tuple[int, int]) -> None:
        st.session_state[k_short], st.session_state[k_long] = labels[cell[0]], labels[cell[1]]

    def swap() -> None:
        st.session_state[k_short], st.session_state[k_long] = (
            st.session_state[k_long], st.session_state[k_short])

    C.heading("Spread history" if history is not None else "Picked spread",
              "short the row, long the column", level="sub",
              help=("", history["note"] if history is not None else PICK_HELP, "",
                    f"{key}_hist_help"))
    left, right, side = st.columns(BAND_SPLIT, gap="large")
    window, ranked, upper = None, [], {}
    if history is not None:
        # The window first: it ranks the cells the legs open on.
        with right:
            window = C.choice("Window", tuple(WINDOWS), default="3M", key=f"{key}_window",
                              label_visibility="collapsed",
                              help="How far back the history runs, where the kept "
                                   "settlements allow. The legs reopen on the largest |z| "
                                   "over it.")
        # A cell and its mirror are one spread with the sign flipped, so each
        # pair ranks once, short the nearer leg and long the farther.
        upper = {c: z.z for c, z in zs.items() if c[0] < c[1]}
        ranked = ms.rank_by_abs_z(upper)
        seed_top(f"{key}_{mx.axis}_zsig", (window, tuple(labels), history["today"]),
                 ranked, put)
    if (st.session_state.get(k_short) not in labels
            or st.session_state.get(k_long) not in labels):
        # First sight, nothing ranks, or a span change dropped a leg: both legs
        # reopen together, on the top cell or else cash against the first node
        # that carries an undecided meeting (IBZ6 holds only a decision already
        # in spot, so it has nothing to split) and has a history to show.
        carried = [k for k, n in enumerate(nodes) if k and n.exposure]
        has = ([k for k, n in enumerate(nodes) if k
                and len(history["series"].get(n.key) or []) >= 2] if history else carried)
        first = [k for k in carried if k in has] or has or carried or [1]
        put(ranked[0] if ranked else (0, first[0]))
    with left:
        with C.bar(f"{key}_hist_short"):
            c1, tk, _ = st.columns([1, 0.9, 0.05], vertical_alignment="bottom")
        with c1:
            short = st.selectbox("Short", labels, key=k_short, width=150,
                                 help="The row: the leg whose rate you are short. The spread "
                                      "is long less short, the grid's own sign.")
        with C.bar(f"{key}_hist"):
            c3, c2, _ = st.columns([1, 0.3, 0.1], vertical_alignment="bottom")
        with c3:
            long = st.selectbox("Long", labels, key=k_long, width=150,
                                help="The column: the leg whose rate you are long.")
        with c2:
            st.button("⇄", key=f"{key}_swap", on_click=swap, width="content",
                      help="Swap the legs: the same spread with its sign flipped.")
    i, j = labels.index(short), labels.index(long)
    pair = (min(i, j), max(i, j))
    ticker = spread_ticker(mx, nodes[i], nodes[j]) if i != j else None
    if ticker:
        with tk:
            st.markdown(f'<div class="fomc-beside"><span class="fomc-chip fomc-num" '
                        f'title="The spread as a desk names it, the nearer leg first">'
                        f'{html.escape(ticker)}</span></div>', unsafe_allow_html=True)
    if history is not None:
        with left:
            cell_z = zs.get((i, j))
            z_stepper(f"{key}_{mx.axis}", ranked,
                      ranked.index(pair) if pair in upper else None,
                      cell_z.z if cell_z is not None else None, put)
    if i == j:
        with left:
            C.note("Pick two different legs: a leg against itself is zero every day.")
        return i, j

    now = mx.bp(i, j)
    # Today's spread by meeting: it needs no history, so it shows either way.
    by_meeting = contribution_strip(mx.contributions(i, j), now, mx.axis)
    if by_meeting:
        with side:
            st.markdown(by_meeting, unsafe_allow_html=True)
    if history is None:
        with left:
            n = mx.meetings_covered(i, j)
            C.stat_row([("Now", f"{now:+.2f}bp", pnl_colour(now, p)),
                        ("Covers", _covered_txt(n, mx.axis == "meeting"), None)])
            C.note(f"{long} less {short}.")
        with right:
            C.note(accrual or "")
        return i, j

    today = history["today"]
    cutoff = today - timedelta(days=WINDOWS[window])
    series = history["series"]
    spread = [(d, v) for d, v in ms.spread_series(series.get(nodes[i].key, []),
                                                  series.get(nodes[j].key, []))
              if cutoff <= d < today]
    stats = ms.spread_stats(spread, now) if spread else None
    if stats is None:
        with left:
            C.note(f"No kept settlements for {long} less {short} in this window.")
        return i, j
    with left:
        C.stat_row([("Now", f"{now:+.2f}bp", pnl_colour(now, p)),
                    ("Change", f"{stats.change:+.1f}bp", pnl_colour(stats.change, p))])
        C.stat_row([("Range", f"{stats.low:+.1f} to {stats.high:+.1f}", None),
                    ("Pctile", f"{stats.percentile:.0f}%", None)])
        short_of = WINDOWS[window] - (today - stats.start).days > 10
        C.note(f"{long} less {short}, {stats.days} kept closes since {stats.start:%d %b}"
               + (" (history starts here)" if short_of else ""))
    with right:
        st.altair_chart(charts.spread_history_chart(
            spread, p, now=(today, now), decisions=history.get("decisions", ()),
            height=CHART_PX), width="stretch", theme=None)
    return i, j


# --------------------------------------------------------------------------
# Decision exposure -- under the pick band, for the same pick
# --------------------------------------------------------------------------

#: The decision band's body: the carry ladder's seven rows, which the
#: decision-day list (six and its average) shares, so the feet line up.
DX_BODY_PX = 156

DX_METHOD = (
    "Carry: the share of a meeting's move the long leg holds less the short leg's. A meeting "
    "node holds a meeting whole once it is in force; an IB month holds it by its capture "
    "(days at the new rate over days in the month, the decision effective the next day); "
    "an IR bill by the share of its 90 days after the move takes effect. A meeting in force "
    "across both legs carries 0: its decision shifts both alike. Priced: the IB strip's step "
    "at the meeting, as a share of one move. Per hike (or cut): carry x one move -- the "
    "spread's change if that meeting reprices by a full move. Delay: the next meeting's "
    "carry less this one's, x one move -- the change if the market pushes that move one "
    "meeting later. A$/lot: each leg's change times its own DV01, one lot a leg -- IB "
    "A$24.66 a bp (meeting legs count in IB lots of DV01), IR the bill's DV01 at its own "
    "yield -- signed as the spread, so a rise is a gain to a position paying the column "
    "rate and receiving the row's (on futures: short the column contract, long the row's). "
    "Next decision: hold takes the priced step out, a move fills in the rest, both times "
    "the carry; the direct effect only, before any repricing of later meetings. Decision "
    "days: the spread's change on each RBA decision day the app has kept a settlement for, "
    "and on the next kept day; the outcome is the change in the cash rate target when the "
    "decision took effect; the shaded band is one standard deviation of every other kept "
    "day's change, the decision days and the day after each left out.")

_MINUS = "−"


def _bar(v: float, scale: float, zero: float) -> str:
    """A bar for `v` on a track whose zero sits at `zero` percent."""
    w = abs(v) / scale * 100 if scale else 0.0
    w = max(w, 1.2) if abs(v) > 1e-9 else 0.0
    return f"left:{zero if v > 0 else zero - w:.2f}%;width:{w:.2f}%"


def _signed(v: float | None, fmt: str = "+.1f") -> str:
    """A signed figure with a true minus; a rounded zero reads 0.0, unsigned."""
    if v is None:
        return "–"
    s = format(v, fmt)
    return s[1:] if s.lstrip("+-").strip("0.,") == "" else s.replace("-", _MINUS)


def _aud(v: float | None) -> str:
    """A$ a lot, whole dollars, signed with a true minus."""
    return _signed(v, "+,.0f")


def _pct(v: float) -> str:
    return f"{v:.0%}".replace("-", _MINUS)


def _tone(v: float | None, eps: float = 0.05) -> str:
    return "" if v is None or abs(v) < eps else ("pos" if v > 0 else "neg")


def _both(bp: float | None, aud: float | None) -> str:
    """bp, then A$ a lot beside it: the read lines carry both units."""
    if bp is None:
        return "–"
    return f"<b>{_signed(bp)}bp</b>" + (f" (A${_aud(aud)} a lot)" if aud is not None else "")


def _next_block(c: ms.Carry, case: ms.DecisionCase, cs: list[ms.Carry], size: float,
                d: int, summary: ms.ReactionSummary | None,
                beyond: tuple[list[str], date] | None = None,
                legs: tuple | None = None, units: str = "bp",
                desk: dict | None = None) -> str:
    """The next decision: its carry, what is priced, and what a hold or a move
    does directly -- then the read, in two to four short lines. `beyond`
    names the legs that run past the last meeting the strip prices, and that
    meeting's date; `legs` is (short node, long node), for A$ a lot; `desk`
    names the sidebar trade."""
    esc = html.escape
    word = "hike" if case.direction > 0 else "cut"
    short, long = legs if legs is not None else (None, None)

    def lot(k: ms.Carry, mv: float, delay: bool = False) -> float | None:
        return None if short is None else ms.lot_value(k, mv, short, long, delay)

    aud = units != "bp" and short is not None
    hold_v = lot(c, -c.move_bp) if aud else case.hold_bp
    move_v = lot(c, case.direction * size - c.move_bp) if aud else case.move_bp
    fmt = _aud if aud else (lambda v: f"{_signed(v)}bp")
    figs = [("Carried", _pct(c.weight), "",
             "The share of this meeting's move the long leg holds less the short leg's."),
            ("Priced", f"{_signed(c.move_bp)}bp", "",
             f"{abs(c.move_bp) / size:.0%} of a {size:g}bp {word} at {c.when:%d %b}."),
            ("Hold", fmt(hold_v), _tone(hold_v),
             "The spread's direct change if the meeting holds"
             + (", A$ a lot, one lot a leg." if aud else ".")),
            (f"{word.capitalize()} {size:g}", fmt(move_v), _tone(move_v),
             f"The spread's direct change on a {size:g}bp {word}"
             + (", A$ a lot, one lot a leg." if aud else "."))]
    cells = "".join(f'<div class="dx-fig" title="{esc(t)}"><span class="l">{esc(lb)}</span>'
                    f'<span class="v {tone}">{esc(v)}</span></div>'
                    for lb, v, tone, t in figs)

    move = "hike" if d > 0 else "cut"
    lines = []
    uncarried = all(abs(k.weight) < 1e-9 for k in cs)
    if uncarried and beyond:
        lines.append(f"Both legs start after {beyond[1]:%d %b %y}, the last meeting the "
                     "strip prices: what moves this spread is past it.")
    elif uncarried:
        lines.append("No meeting the strip prices falls between these legs.")
    elif abs(c.weight) < 1e-9:
        lines.append("In force across both legs: it moves this spread only by "
                     "repricing later meetings.")
    rel = [k for k in cs if k.reliable] or cs
    delays = [k for k in rel if k.delay_weight is not None and abs(k.delay_weight) > 1e-9]
    if delays:
        t = max(delays, key=lambda k: abs(k.delay_weight))
        lines.append(f"Timing: a {move} pushed {t.when:%b}→{t.next_when:%b} "
                     f"{_both(t.delay(d * size), lot(t, d * size, True))}.")
    n = max(rel, key=lambda k: abs(k.weight))
    if abs(n.weight) > 1e-9:
        lines.append(f"Count: one {move} fewer at {n.when:%b} "
                     f"{_both(-n.per_move(d * size), lot(n, -d * size))}.")
    mine = next((k for k in cs if desk and k.key == desk.get("meeting")), None)
    if mine is not None and abs(mine.weight) > 1e-9:
        # The trade's own words: the move its quote measures, the side on it.
        dm = desk["move"]
        sgn = 1 if dm == "hike" else -1
        verb = "fades" if desk["side"] == "fade" else "backs"
        lines.append(f"Your trade ({esc(desk['words'])}) {verb} the {dm} at {mine.when:%b}: "
                     f"here a hold is {_both(-mine.weight * mine.move_bp, lot(mine, -mine.move_bp))}"
                     f", a {size:g}bp {dm} "
                     f"{_both(mine.weight * (sgn * size - mine.move_bp), lot(mine, sgn * size - mine.move_bp))}.")
    if beyond and not uncarried:
        named = " and ".join(beyond[0])
        lines.append(f"{named} {'run' if len(beyond[0]) > 1 else 'runs'} past "
                     f"{beyond[1]:%d %b %y}, the last meeting the strip prices: later "
                     "meetings are not in this split.")
    if summary is not None:
        loud = (f", <b>{summary.loudness:.1f}×</b> a normal day"
                if summary.loudness is not None else "")
        lines.append(f"Decision days: <b>{summary.up}/{summary.n}</b> higher{loud}.")
    read = "".join(f"<li>{ln}</li>" for ln in lines)
    return (f'<div class="dx dx-next"><div class="dx-head dx-split">'
            f'<span class="dx-title">Next decision</span>'
            f'<span class="dx-when">{c.when:%d %b}</span></div>'
            f'<div class="dx-figs">{cells}</div><ul class="dx-read">{read}</ul></div>')


def _carry_ladder(cs: list[ms.Carry], size: float, d: int, short, long,
                  empty: str = "", units: str = "bp") -> str:
    """One row a meeting, next decision first: a bar for its carry on a fixed
    0-100% track, so a meeting the spread does not carry is an empty slot;
    what is priced there; the spread per move and per move delayed, in bp or
    A$ a lot. `short` and `long` are the legs (nodes, or labels for bp only).
    `empty` stands in for the rows when no meeting is carried."""
    esc = html.escape
    move = "hike" if d > 0 else "cut"
    aud = units != "bp" and isinstance(short, ms.Node)
    s_name = short.label if isinstance(short, ms.Node) else str(short)
    l_name = long.label if isinstance(long, ms.Node) else str(long)
    title = "Carry by meeting" + (" · A$/lot" if aud else "")
    head = (f'<div class="dx-head dx-grid"><span class="dx-title dx-span">{title}'
            f'</span><span class="dx-th dx-opt">priced</span>'
            f'<span class="dx-th">per {move}</span><span class="dx-th">delay</span></div>')
    if empty:
        return (f'<div class="dx dx-carry" style="--dx-body:{DX_BODY_PX}px">{head}'
                f'<div class="dx-empty">{esc(empty)}</div></div>')
    lo, hi = min(c.weight for c in cs), max(c.weight for c in cs)
    zero = 0.0 if lo >= -1e-9 else (100.0 if hi <= 1e-9 else 50.0)
    scale = 1.0 if zero in (0.0, 100.0) else 2.0
    rows, folded = [], []

    def fold() -> None:
        # A run of meetings in force across both legs, whose delay changes
        # nothing either: one muted line, not a column of empty slots.
        if folded:
            n = len(folded)
            tip = ", ".join(f"{k.when:%d %b %y}" for k in folded)
            rows.append(f'<div class="dx-row dx-fold" title="{esc(tip)}">'
                        f'{n} meeting{"s" if n > 1 else ""} in force across both legs</div>')
            folded.clear()

    for k, c in enumerate(cs):
        if (k and abs(c.weight) < 1e-9
                and (c.delay_weight is None or abs(c.delay_weight) < 1e-9)):
            folded.append(c)
            continue
        fold()
        per, late = c.per_move(d * size), c.delay(d * size)
        per_aud = ms.lot_value(c, d * size, short, long) if aud else None
        late_aud = ms.lot_value(c, d * size, short, long, delay=True) if aud else None
        tip = (f"{c.when:%d %b %Y}: {l_name} holds {c.long_share:.0%} of it, {s_name} "
               f"{c.short_share:.0%}, so the spread carries {c.weight:.0%}. Priced "
               f"{c.move_bp:+.2f}bp ({c.move_bp / size:.0%} of a move). A full {move} there "
               f"moves the spread {per:+.2f}bp"
               + (f" (A${per_aud:+,.0f} a lot)" if per_aud is not None else "")
               + (f"; pushed to the next meeting, {late:+.2f}bp" if late is not None else "")
               + (f" (A${late_aud:+,.0f} a lot)" if late_aud is not None else "")
               + "." + ("" if c.reliable else " Solved off a contract that is not printing."))
        state = "zero" if abs(c.weight) < 1e-9 else _tone(c.weight, 1e-9)
        cls = " ".join(x for x in ("dx-row dx-grid", "next" if k == 0 else "", state) if x)
        shown_per = _aud(per_aud) if aud else _signed(per)
        shown_late = _aud(late_aud) if aud else _signed(late)
        rows.append(
            f'<div class="{cls}" title="{esc(tip)}">'
            f'<span class="dx-name">{esc(c.label)}{"" if c.reliable else " !"}</span>'
            f'<span class="dx-track dx-rail"><i style="{_bar(c.weight, scale, zero)}"></i></span>'
            f'<span class="dx-num strong">{_pct(c.weight)}</span>'
            f'<span class="dx-num dx-opt">{_pct(c.move_bp / size)}</span>'
            f'<span class="dx-num {_tone(per)}">{shown_per}</span>'
            f'<span class="dx-num {_tone(late)}">{shown_late}</span></div>')
    fold()
    return (f'<div class="dx dx-carry" role="table" aria-label="Carry by meeting" '
            f'style="--dx-zero:{zero:.2f}%;--dx-body:{DX_BODY_PX}px">{head}'
            f'<div class="dx-body"><div class="dx-rows">{"".join(rows)}</div></div></div>')


_GLYPH = {"hike": "▲", "cut": "▼", "hold": "–", "unknown": "?"}
_DID = {"hike": "raised the cash rate", "cut": "cut the cash rate", "hold": "held",
        "unknown": "decided (the target is not in yet)"}


def _reaction_list(rs: list[ms.Reaction], summary: ms.ReactionSummary | None,
                   since, missing: str = "", cash: bool = False) -> str:
    """The spread on each kept decision day, newest first: what the Board
    did, a bar for the day's change against a band one normal day wide, the
    day's change and the next kept day's; the averages on the foot. `missing`
    says why a leg has no history; `cash` marks a pair with the cash rate as a
    leg, whose next day takes in a move as it takes effect."""
    esc = html.escape
    head = ('<div class="dx-head dx-grid"><span class="dx-title dx-span">Decision days'
            '</span><span class="dx-th">day</span><span class="dx-th dx-opt">next</span></div>')
    if not rs or summary is None:
        why = missing or (f"No RBA decision since {since:%d %b %Y} falls on a day the app "
                          "kept a settlement for, with one kept the day before.")
        return (f'<div class="dx dx-react" style="--dx-body:{DX_BODY_PX}px">{head}'
                f'<div class="dx-empty">{esc(why)}</div></div>')
    sd = summary.quiet_sd
    reach = max([abs(r.day_bp) for r in rs] + [sd or 0.0]) or 1.0
    ups, downs = any(r.day_bp > 0 for r in rs), any(r.day_bp < 0 for r in rs)
    zero = 50.0 if ups and downs else (100.0 if downs else 0.0)
    scale = reach * (2 if zero == 50.0 else 1)
    band = ""
    if sd:
        w = sd / scale * 100
        left = max(zero - w, 0.0)
        band = f'<u style="left:{left:.2f}%;width:{min(zero + w, 100.0) - left:.2f}%"></u>'
    rows = []
    for r in sorted(rs, key=lambda r: r.when, reverse=True):
        tip = (f"{r.when:%d %b %Y}: the Board {_DID[r.outcome]}"
               + (f" (target {r.decided_bp:+.0f}bp)" if r.decided_bp is not None else "")
               + f". The spread moved {r.day_bp:+.2f}bp into the settlement"
               + (f", then {r.next_bp:+.2f}bp the next day" if r.next_bp is not None else "")
               + (f", which takes in the {r.decided_bp:+.0f}bp reaching the cash rate"
                  if cash and r.next_bp is not None and r.outcome in ("hike", "cut") else "")
               + (f"; a normal day is ±{sd:.2f}bp." if sd else "."))
        rows.append(
            f'<div class="dx-row dx-grid {_tone(r.day_bp)}" title="{esc(tip)}">'
            f'<span class="dx-name">{r.when:%d %b}</span>'
            f'<span class="dx-glyph {r.outcome}">{_GLYPH[r.outcome]}</span>'
            f'<span class="dx-track">{band}<i style="{_bar(r.day_bp, scale, zero)}"></i></span>'
            f'<span class="dx-num strong {_tone(r.day_bp)}">{_signed(r.day_bp)}</span>'
            f'<span class="dx-num dx-opt">{_signed(r.next_bp)}</span></div>')
    foot_tip = (f"Average over {summary.n} decision day{'s' if summary.n != 1 else ''}"
                + (f"; a normal day's change has a standard deviation of {sd:.2f}bp." if sd
                   else "; too few ordinary kept days to size a normal one."))
    sigma = f' <em>σ {sd:.1f}</em>' if sd else ""
    foot = (f'<div class="dx-foot dx-grid" title="{esc(foot_tip)}">'
            f'<span class="dx-name dx-span3">Average{sigma}</span>'
            f'<span class="dx-num strong {_tone(summary.mean_day)}">'
            f'{_signed(summary.mean_day)}</span>'
            f'<span class="dx-num dx-opt">{_signed(summary.mean_next)}</span></div>')
    return (f'<div class="dx dx-react" role="table" aria-label="On decision days" '
            f'style="--dx-zero:{zero:.2f}%;--dx-body:{DX_BODY_PX}px">{head}'
            f'<div class="dx-body"><div class="dx-rows">{"".join(rows)}</div>{foot}</div></div>')


def band_parts(mx, history: dict | None, i: int, j: int, size: float = 25.0,
               units: str = "bp", desk: dict | None = None
               ) -> tuple[str, str, str | None] | None:
    """The decision band's blocks for short row `i`, long column `j`, as HTML:
    the next decision, the carry ladder, and -- with kept history -- the
    decision days (None without). None when the strip prices no meeting to
    split the spread by."""
    cs = ms.carries(mx, i, j)
    if not cs:
        return None
    # Carry is quoted per the move a PRICED trade's quote measures -- a hold's
    # `against` -- and otherwise the way the whole strip leans. The sidebar's
    # unpriced default (a hike) must not turn a cutting strip's timing and
    # count lines into hikes beside a "Cut 25" figure.
    d = ((1 if desk["move"] == "hike" else -1)
         if desk and desk.get("priced") and desk.get("move") in ("hike", "cut")
         else ms.lean(mx))
    short, long = mx.nodes[i], mx.nodes[j]
    rs, summary, react = [], None, None
    if history is not None:
        events = history.get("events") or {}
        ev = events.get("series") or {}
        spread = [(day, v) for day, v in ms.spread_series(ev.get(short.key) or [],
                                                           ev.get(long.key) or [])
                  if day < history["today"]]
        decided = events.get("decisions", ())
        rs = ms.decision_reactions(spread, decided, events.get("cash"))
        summary = ms.summarise_reactions(rs, ms.quiet_sd(spread, decided))
        missing = next((why for why in (_no_history(mx, n, ev) for n in (short, long))
                        if why), "")
        react = _reaction_list(rs, summary, events.get("since") or history["today"], missing,
                               short.is_spot or long.is_spot)

    # Legs whose windows run past the last meeting the strip prices hold
    # meetings no carry accounts for; a ladder of empty slots says so plainly.
    last = mx.moves[-1].when
    past = ms.past_the_strip(mx, i, j)
    beyond = ([n.label for n in past], last) if past else None
    empty = ""
    if all(abs(c.weight) < 1e-9 for c in cs):
        empty = (f"No meeting the strip prices falls inside either leg: both start after "
                 f"{last:%d %b %y}, the last one it prices." if past else
                 "No meeting the strip prices falls between these legs.")
    return (_next_block(cs[0], ms.decision_case(cs[0], size), cs, size, d, summary, beyond,
                        (short, long), units, desk),
            _carry_ladder(cs, size, d, short, long, empty, units),
            react)


def decision_band(mx, key: str, history: dict | None, i: int, j: int,
                  size: float = 25.0, desk: dict | None = None) -> None:
    """What the picked spread does at each meeting -- in bp or A$ a lot --
    and, with kept history, what it has done on decision days: under the
    pick band, on its columns, for its pick."""
    if not ms.carries(mx, i, j):
        return
    short, long = mx.nodes[i], mx.nodes[j]
    C.heading("Decision exposure", f"what each meeting does to {long.label} less {short.label}",
              level="sub", help=("", DX_METHOD, "", f"{key}_dx_help"))
    with C.bar(f"{key}_dx_units_bar"):
        u1, _ = st.columns([1, 3], vertical_alignment="bottom")
    with u1:
        units = C.choice("Units", UNITS, default=UNITS[0], key=f"{key}_dx_units",
                         label_visibility="collapsed",
                         help="bp: the spread's change. A$/lot: what that change is worth, "
                              "one lot a leg -- IB A$24.66 a bp (meeting legs in IB lots of "
                              "DV01), IR each bill's DV01 at its own yield.")
    parts = band_parts(mx, history, i, j, size, units, desk)
    if parts is None:
        return
    for col, block in zip(st.columns(BAND_SPLIT, gap="large"), parts):
        if block:
            with col:
                st.markdown(block, unsafe_allow_html=True)


def _no_history(mx, node, series: dict) -> str | None:
    """Why a leg has no decision-day history, or None when it has one."""
    if node.is_spot or len(series.get(node.key) or []) >= 2:
        return None
    if mx.axis == "meeting":
        return f"{node.label} did not solve off the strip on two kept days."
    return f"{node.label} has fewer than two kept settlements."
