"""The US Labour tab's panels in Australian series: the overall slack indicator
and its heatmap, diffusion and its channels, the labour-market grid, the
unemployment-rate decomposition, employment by component and the wage heatmap.

Layout and controls follow `ui/tabs/labour.py` in the FOMC app line for line;
the data is `core.labor` (AU indicators), `core.labor_flows` (ABS gross flows
rebuilt on the stocks) and `core.jobs_wages` (ABS Labour Account and WPI).
"""

from __future__ import annotations

import math
import textwrap
from datetime import date, timedelta

import streamlit as st

from core import econ_calendar, jobs_wages, labor, labor_flows, labor_nowcast
from core import publication as pub
from ui import charts
from ui import components as C
from ui import sources as src
from ui.context import Ctx


def _live(ctx: Ctx) -> dict:
    """Every series cut to what had printed by the as-of: exact Labour Force
    days from the ABS release pages, each other family's late rule
    (`core.publication`)."""
    return labor.as_published(src.fetch_labor_series(), src.cut_as_of(ctx.as_of), {},
                              src.fetch_lf_release_dates())


def _vintage(ctx: Ctx, release: str = econ_calendar.LABOUR) -> charts.Vintage:
    data = src.fetch_labor_series()
    last = max((s[-1][0] for s in data.values() if s), default=None)
    return charts.Vintage(next_release=src.next_release(release, ctx.today), last_modified=last)


# ------------------------------------------------------------ overall + heatmap

def slack_and_diffusion(ctx: Ctx):
    """Draws the dashboard through the definitions table; returns the history
    window's start, which scopes every chart below it."""
    P, as_of = ctx.P, ctx.as_of
    live = _live(ctx)
    composite = _vintage(ctx)
    head, ctl = st.columns([3, 1], vertical_alignment="bottom")
    with head:
        C.heading("Australian labour: overall indicator", composite.line, help=(
            r"\text{slack pct} = \begin{cases} P(x) & \text{high} = \text{tighter} \\"
            r"100 - P(x) & \text{high} = \text{more slack}\end{cases}",
            "Every indicator is percentile-ranked against its own 2000-present history, then "
            "flipped where high means more slack, so incompatible units share one axis. "
            "Position is where slack sits; colour is which way it moved. The engine is the "
            "US dashboard's; the indicators are what Australia publishes — the Labour Force "
            "and its gross flows, vacancies, the NAB survey, wages and sentiment.",
            "see core.labor", "labor"))
    with ctl:
        window = st.selectbox("Change window", labor.CHANGE_WINDOWS,
                              index=labor.CHANGE_WINDOWS.index(labor.CHANGE_MONTHS),
                              format_func=lambda m: f"{m}-month change",
                              help="Applies to the 'Change' rows. 12 months is the steadier "
                                   "read; shorter turns faster but is noisier.")
    latest_readings = labor.dashboard(live, change_months=window)
    if not any(r.ok for r in latest_readings):
        st.warning("No labour series could be loaded — check the network; the Data tab has "
                   "each source's status.")
        return None
    # Two cuts of the same data. `live` is every series to its latest print,
    # for the heatmap. `full` stops at the month the views that read the
    # indicators together show: the last month every live indicator has
    # printed, unless the next one is past the nowcast gate -- then that
    # month, with each indicator it still waits on estimated and drawn dotted.
    # A month never mixes fresh and stale rows; it may mix fresh and pencilled
    # ones, marked as such.
    month = labor.complete_month(live, window)
    nowcast = labor_nowcast.nowcast(live, window)
    shown = nowcast.month if nowcast else month
    full = labor.through_month(live, shown)
    readings = labor.dashboard(full, change_months=window, nowcast=nowcast)
    summary = labor.summarise(readings)
    stalled = labor.stalled(live, window)
    ended = labor.discontinued(live, window)
    awaiting = _awaiting(nowcast, ctx.as_of)

    def pencilled(travel: str) -> str:
        n = sum(1 for r in readings if r.ok and r.estimated and r.travel == travel)
        return f"incl. {n} nowcast" if n else ""

    C.board([
        C.Fig("Median percentile", f"{summary['median_pct']:.0f}%",
              help="Under 50 is more slack than its own history."),
        C.Fig("Tightening", f"{summary['tightening']} of {summary['n']}",
              sub=pencilled("tightening"), colour=P.positive),
        C.Fig("Cooling", f"{summary['cooling']} of {summary['n']}",
              sub=pencilled("cooling"), colour=P.negative),
        C.Fig("Little changed", f"{summary['flat']} of {summary['n']}", sub=pencilled("flat")),
        C.Fig("Data through", f"{shown:%b %Y}" if shown else "—",
              sub=(f"provisional · {len(nowcast.keys())} of {nowcast.total} nowcast"
                   if nowcast else ""),
              colour=P.select if nowcast else None,
              help=(f"The latest month every live indicator has printed is {month:%b %Y}. "
                    f"{shown:%B} is shown provisionally: {nowcast.printed} of "
                    f"{nowcast.total} live indicators have printed it, past the "
                    f"{labor_nowcast.GATE:.0%} gate, and the {len(nowcast.keys())} still "
                    "to print are nowcast — dotted, here and below — until they do. "
                    "The heatmap runs each series to its latest print."
                    if nowcast else
                    "The latest month every live indicator has printed. The dots, the counts "
                    "and the diffusion charts stop here, so a month never mixes fresh and "
                    "stale rows; the heatmap runs each series to its latest print.")),
    ])
    legend = [("Cooling — toward more slack", P.negative),
              ("Tightening — toward less slack", P.positive), ("Little changed", P.muted)]
    if nowcast:
        legend.append(("Nowcast — dotted ring, likely range shaded", P.muted, "◌"))
    C.legend(legend)
    st.altair_chart(charts.labor_slack(readings, P, height=26 * len(readings) + 60,
                                       awaiting=awaiting),
                    width="stretch", theme=None)
    C.stat_row(_waiting_on(live, month, window, as_of, P, _scheduled(as_of)))
    filled = f"{shown:%B %Y}" if shown else "the latest print"
    note = (f"Hollow dot a year ago, filled dot {filled}"
            + (". A dotted ring is a nowcast, the shaded capsule the central two-thirds of "
               "where its print may land" if nowcast else "")
            + f". Moves under {labor.FLAT_BAND_PCT:.0f} percentile points read as unchanged.")
    if stalled:
        note += (" Stalled — shown at their last print, kept out of the month gate and "
                 "not nowcast: " + ", ".join(i.label for i in stalled) + ".")
    if ended:
        note += (" Discontinued — shown at their last reading, kept out of the month gate "
                 "and not nowcast: " + ", ".join(
                     f"{i.label} (last {i.ended:%b %Y})" for i in ended)
                 + ". The ABS ceased Labour Force, Detailed after March 2026; its job-tenure "
                   "table has no successor.")
    C.note(note)
    if nowcast:
        _nowcast_card(ctx, nowcast, readings, full, window, awaiting)

    st.divider()
    head, ctl = st.columns([3, 1], vertical_alignment="bottom")
    with head:
        C.heading("Labour market slack heatmap", "historical percentiles · red = more slack, "
                                                 "blue = less", help=(
            r"\text{cell}_{i,m} = P_i(x_m)\ \text{(flipped where high = more slack)}",
            "The dashboard above, month by month, ranked against the same 2000-present pool. "
            "A blank cell is a month not yet printed — never a carry-forward, except that a "
            "quarterly survey stands for the months of its quarter. In a provisional month "
            "a dashed cell is a nowcast, ranked as its print would be, until the print "
            "replaces it.",
            f"pool = {labor.BASE_START:%Y}-present · change rows use the {window}-month window",
            "slackheat"))
    with ctl:
        months = st.selectbox("Months", labor.HEATMAP_WINDOWS,
                              index=labor.HEATMAP_WINDOWS.index(labor.HEATMAP_MONTHS),
                              format_func=lambda m: f"{m} months", key="labour_heat_months")
    heat = labor.heatmap(live, change_months=window, months=months, nowcast=nowcast)
    if heat.ok:
        st.markdown(charts.labor_slack_heatmap(heat, P, awaiting), unsafe_allow_html=True)
        C.note("Sources: ABS, RBA, NAB, Westpac-Melbourne Institute. Rows marked ~ are "
               "approximations of the US row they stand in for — see “Series, direction and "
               "definitions” below.")
    else:
        st.info("Not enough history loaded to rank the indicators.")

    st.divider()
    head, ctl = st.columns([2, 1.2], vertical_alignment="bottom")
    with head:
        C.section("Recent history", "diffusion, labour-market charts and employment")
    with ctl:
        hist = C.history_window("hist_window_labour",
                                help="Scopes the diffusion, labour-market and employment "
                                     "charts. The percentile dashboard above always ranks "
                                     "against its full history.")
    start = C.window_start(hist, as_of)
    recessions = src.au_recessions()

    points = labor.diffusion(full, change_months=window, nowcast=nowcast)
    if points:
        C.heading("Share of indicators tightening", composite.line, level="sub", help=(
            r"\text{share}_t = 100 \cdot \frac{n_{\text{improved}} + \tfrac12 n_{\text{unchanged}}}"
            r"{n_{\text{reporting}}}",
            f"A diffusion index over the same indicators, then a {labor.DIFFUSION_SMOOTH}-month "
            "average. 'Improved' means toward less slack in that series' own direction; ties "
            "count a half. Above 50, more indicators are improving than deteriorating. It "
            "measures how BROAD a move is, not how big.",
            "see core.labor.diffusion", "diffusion"))
        latest = points[-1]
        est = "≈" if latest.provisional else ""
        C.board([
            C.Fig("Month-over-month",
                  f"{est}{latest.mom:.0f}%" if latest.mom is not None else "—"),
            C.Fig("Year-over-year",
                  f"{est}{latest.yoy:.0f}%" if latest.yoy is not None else "—",
                  help="The smoother read, and the one to trust at a turn."),
            C.Fig("Latest month", latest.when.strftime("%b %Y"),
                  sub="provisional · counts nowcast votes" if latest.provisional else "",
                  colour=P.select if latest.provisional else None,
                  help=("A month shows once every live indicator has printed it — or, past "
                        "the nowcast gate, provisionally, with each indicator still to print "
                        "voting its odds of having tightened. The line runs dotted into it."
                        if latest.provisional else
                        "A month shows only once every live indicator has printed it, so the "
                        "slowest release — a quarterly survey (vacancies, the WPI) or the "
                        "gross flows — sets the pace.")),
        ])
        st.altair_chart(charts.labor_diffusion(points, P, window_start=start,
                                               recessions=recessions),
                        width="stretch", theme=None)
        _channels(ctx, full, window, start, recessions, composite, nowcast)

    with st.expander("Series, direction and definitions"):
        rows, colours = [], {}
        channel = {c.key: c for c in labor.CHANNELS}
        channel_ink = charts.channel_ink(P)
        for i, r in enumerate(latest_readings):
            ind = r.indicator
            ch = channel[labor.CHANNEL_OF[ind.key]]
            transform = {"level": "level", "diff3": f"{window}m change (pp)",
                         "pct3": f"{window}m change (%)",
                         "share": f"% of {ind.denominator}"}[ind.transform]
            rows.append([ind.label, ch.label, f"{r.current_pct:.0f}%" if r.ok else "—",
                         f"{r.as_of:%b %Y}" if r.as_of else "—",
                         ind.release_for(r.as_of) if r.as_of else ind.release,
                         "high = tighter" if ind.direction > 0 else "high = more slack",
                         transform, "approximated" if ind.approximate else "exact", ind.source])
            colours[(i, 1)] = channel_ink[ch.key]
            colours[(i, 3)] = P.muted
            if r.ok:
                colours[(i, 5)] = P.positive if ind.direction > 0 else P.negative
            colours[(i, 7)] = P.warning if ind.approximate else P.muted
        C.table(["Indicator", "Channel", "Percentile", "Period", "Release", "Direction",
                 "Transform", "Match", "Source"], rows, numeric=(2,), colours=colours,
                nowrap=True)
        C.note("Direction maps each series onto the shared slack axis. Approximated rows stand "
               "in for a US row Australia has no counterpart to (claims, JOLTS, the regional "
               "Fed surveys, the Atlanta Fed wage tracker); each one's note is in core/labor.py.")
        for ind in labor.INDICATORS:
            if ind.note:
                C.note(f"**{ind.label}** — {ind.note}")
    return start


def _due(ind: labor.Indicator, month: date, as_of: date | None = None) -> date:
    """Roughly when `ind` prints `month`: its release lag on from the month
    -- from the survey month, for a quarterly survey's carried month. In a
    replay the cut waits for the release rule's later, certain date, so a
    typical date already behind `as_of` gives way to that rule date."""
    ref = labor.survey_month(month, ind.quarterly) if ind.quarterly else month
    due = ref + timedelta(days=ind.lag_for(ref))
    if as_of is not None and due <= as_of:
        due = max(due, pub.public_on(labor.LAG_FAMILY[ind.lag_for(ref)], ref))
    return due


#: The board's release names -> the economic calendar's, for those the
#: calendar dates exactly (the ABS publishes its release days ahead).
_CALENDAR_NAME = {labor.RELEASE_NAMES[labor.LAG_LABOUR_FORCE]: econ_calendar.LABOUR,
                  labor.RELEASE_NAMES[labor.LAG_WPI]: econ_calendar.WPI}

#: A scheduled print stands in for the typical lag only when it is this close:
#: further off, it is another month's print.
_SCHEDULE_WINDOW_DAYS = 21


def _scheduled(as_of: date) -> dict[str, date]:
    """The next scheduled print of each release the calendar dates, by the
    board's name for it."""
    out = {}
    for name, cal in _CALENDAR_NAME.items():
        when = src.next_release(cal, as_of)
        if when is not None:
            out[name] = when
    return out


def _waiting_on(live, month, window: int, as_of: date, P,
                scheduled: dict[str, date] | None = None
                ) -> list[tuple[str, str, str | None]]:
    """The month in waiting, and each release it waits on, soonest first.
    Stalled and discontinued rows wait on nothing (`labor.gating_months`).
    A release's `scheduled` day, when near its typical one, replaces it: the
    typical lag can land on a weekend (Nov's Labour Force, "Sat 19 Dec")."""
    if month is None:
        return []
    nxt = labor.month_after(month)
    gating = labor.gating_months(live, window)
    pending: dict[str, list[date]] = {}
    for key, have in gating.items():
        if have < nxt:
            ind = labor.BY_KEY[key]
            if ind.quarterly and have >= labor.survey_month(nxt, ind.quarterly):
                # The survey it carries is out: the carry reaches the month
                # with the Labour Force's print of it, not with another survey.
                release = labor.RELEASE_NAMES[labor.LAG_LABOUR_FORCE]
                due = nxt + timedelta(days=labor.LAG_LABOUR_FORCE)
            else:
                release, due = ind.release_for(nxt), _due(ind, nxt, as_of)
            pending.setdefault(release, []).append(due)
    if not pending:
        return [(f"{nxt:%b %Y}", "complete", P.good)]
    # The last row's date completes a release's share of the month.
    last = {release: max(dues) for release, dues in pending.items()}
    for release, due in last.items():
        when = (scheduled or {}).get(release)
        if when is not None and when >= as_of and                 abs((when - due).days) <= _SCHEDULE_WINDOW_DAYS:
            last[release] = when
    items = [(f"{nxt:%b %Y} waits on", f"{sum(map(len, pending.values()))} of {len(gating)}",
              None)]
    ordered = sorted(pending.items(), key=lambda kv: last[kv[0]])
    for i, (release, dues) in enumerate(ordered):
        # The last release completes the month: that date is the one to watch.
        items.append((f"{release} ×{len(dues)}", f"≈ {last[release]:%a %d %b}",
                      P.select if i == len(ordered) - 1 else None))
    return items


def _awaiting(nowcast: labor_nowcast.Nowcast | None,
              as_of: date | None = None) -> dict[str, str]:
    """Each nowcast indicator's release and roughly when it prints the month
    it is estimated in, for hovers."""
    if nowcast is None:
        return {}
    out = {}
    for key in nowcast.keys():
        ind = labor.BY_KEY[key]
        first = min(nowcast.estimates[key])
        out[key] = f"{ind.release_for(first)}, ≈ {_due(ind, first, as_of):%a %d %b}"
    return out


def _decimals(quantum: float) -> int:
    return max(1, round(-math.log10(quantum))) if quantum > 0 else 2


def _nowcast_card(ctx: Ctx, nowcast: labor_nowcast.Nowcast, readings, full, window: int,
                  awaiting: dict[str, str]) -> None:
    """The provisional month's method card: what each estimate is, the model
    behind it, and how that model has done replayed over history."""
    P = ctx.P
    keys = nowcast.keys()
    when = nowcast.month
    by_key = {r.indicator.key: r for r in readings}
    breadth = nowcast.breadth[when]
    modelled = tuple(k for k in keys if k in nowcast.fits)
    record = src.labour_nowcast_backtest(ctx.as_of, window, modelled) if modelled else None
    scores = {s.key: s for s in record.scores} if record else {}
    releases: dict[str, int] = {}
    for k in keys:
        name = labor.BY_KEY[k].release_for(min(nowcast.estimates[k]))
        releases[name] = releases.get(name, 0) + 1
    quarterly = [k for k in keys if labor.BY_KEY[k].quarterly]

    with st.expander(f"{when:%B %Y} nowcast — {len(keys)} estimates, the model and its record"):
        C.board([
            C.Fig("Breadth this month", f"{breadth:+.2f} sd" if math.isfinite(breadth) else "—",
                  sub=f"{nowcast.printed} printed, up = tighter",
                  colour=(P.positive if breadth > 0 else P.negative)
                  if math.isfinite(breadth) else None,
                  help="The mean move of the indicators that have printed this month, each "
                       "in its own standard units and signed so up is tighter. The one "
                       "cross-section input every estimate shares."),
            C.Fig("Estimated", f"{len(keys)} of {nowcast.total}",
                  sub=" · ".join(f"{r} ×{n}" for r, n in releases.items())),
            C.Fig("Track record", f"{record.months} months" if record else "—",
                  sub=(f"{record.start:%b %Y} – {record.end:%b %Y}, refit monthly"
                       if record else ""),
                  help="Each month replayed with these indicators held back and estimated "
                       "from the months before it only — a quarterly survey in its survey "
                       "months, the only ones it is ever estimated in. On today's vintage, "
                       "so revisions since first print are in both sides: pseudo-real-time."),
        ])
        st.latex(r"\Delta x_{i,T} = a_i + b_i\,\Delta x_{i,T-1} + c_i\,\bar B_{i,T}"
                 r" + \varepsilon_{i,T},\qquad B_t = \frac{1}{|P_t|}\sum_{j \in P_t} s_j\,"
                 r"\frac{\text{news}_{j,t}}{\sigma_j}")
        C.reads([
            ("Its own last change",
             "T is the indicator's own clock: a month for a monthly series, a survey for a "
             "quarterly one. b, in the table, is how much of its last change carries into "
             "the next — negative where sampling noise reverses, positive for a smooth "
             "series like wage growth."),
            ("Breadth since its last reading",
             f"B is the mean move of the {nowcast.printed} indicators that have printed, each "
             "in standard units, signed so up is tighter. B̄ averages it over the months "
             "since the indicator's last reading: one month, or a quarterly survey's three. "
             "One number with nothing to weight."),
            ("Quarterly surveys on their own clock",
             "The job vacancy survey (Feb, May, Aug, Nov) and the Wage Price Index (quarter "
             "ends) print once a quarter, and the dashboard carries each reading across the "
             "two months after it. A month-by-month fit would be a fit on that carry — two "
             "zero changes in every three — so the FOMC app's monthly model is not valid "
             "for them: each is fit survey to survey. A carried month still waiting is not "
             "estimated at all: it is the survey before it, exactly as it will be carried."
             + (f" This month: {', '.join(labor.BY_KEY[k].label for k in quarterly)}."
                if quarterly else "")),
            ("Votes, not points",
             "The estimate's error spread (residual RMS, last five years) turns into the "
             "chance it tightened; that chance is its diffusion vote, a tie inside the "
             "published precision counting half. The index is linear in votes, so this "
             "keeps it unbiased. The dot is the expected percentile over the prints it may "
             "land on."),
            ("When a month is shown",
             f"Once more than {labor_nowcast.GATE:.0%} of the live indicators have printed "
             "it — not the US app's 60%: the Labour Force is nine of the live rows and the "
             "month's other early prints at most five, so half splits before and after the "
             "Labour Force whichever rows are live. Stalled and discontinued rows (job "
             "switching ended with LF Detailed in March 2026) are neither waited on nor "
             "estimated."),
        ])
        rows, colours = [], {}
        for i, key in enumerate(keys):
            ind, est = labor.BY_KEY[key], nowcast.estimate(key, when)
            fit, r, score = nowcast.fits.get(key), by_key.get(key), scores.get(key)
            printed = labor.transform(ind, full, window)
            dp = _decimals(est.quantum)
            lo, hi = est.value_band()
            band = r.pct_band if r and r.pct_band else ((r.current_pct, r.current_pct)
                                                        if r and r.ok else (0.0, 0.0))
            vote = est.vote_change()
            source = min(nowcast.estimates[key])
            waits = awaiting.get(key, ind.release)
            rows.append([
                ind.label + (" (q)" if ind.quarterly else ""),
                waits.split(", ", 1)[-1],
                ((f"carried from {source:%b} est. {est.value:.{dp + 1}f}" if source < when
                  else f"carried {est.value:.{dp}f}") if est.carried else
                 f"{printed[-1][1]:.{dp}f} → {est.value:.{dp + 1}f}" if printed
                 else f"{est.value:.{dp + 1}f}"),
                f"{lo:.{dp}f}–{hi:.{dp}f}" if hi > lo else f"{lo:.{dp}f}",
                f"≈{r.current_pct:.0f} ({band[0]:.0f}–{band[1]:.0f})" if r and r.ok else "—",
                f"{vote:.0%}",
                f"{fit.own:+.2f} · {fit.breadth:+.3f}" if fit else "—",
                f"{-score.gain:+.0%}" if score else "—"])
            colours[(i, 1)] = P.muted
            colours[(i, 5)] = P.positive if vote > 0.55 else P.negative if vote < 0.45 else P.muted
            colours[(i, 6)] = P.ink_secondary
            if score:
                colours[(i, 7)] = P.good if score.gain > 0.02 else P.muted
        C.table(["Indicator", "Prints", "Last → est.", "Likely print",
                 "Percentile", "m/m vote", "Fit b · c", "Backtest"],
                rows, numeric=(2, 3, 4, 5, 6, 7), colours=colours, nowrap=True)
        C.note("(q) is a quarterly survey, fit survey to survey. Likely print and the "
               "percentile's range are the central two-thirds of where the print may land. "
               "The m/m vote is the expected one: the chance the indicator moved toward less "
               "slack, a tie counting half — a carried month is a tie by construction. Fit b "
               "is on its own last change, c on the breadth. Prints is roughly when the "
               "print replaces the estimate (its release lag; ≈).")
        head = record.headline if record else {}
        if "yoy" in head and "mom" in head:
            C.note(f"Backtest is the estimate's error against carrying the last reading "
                   f"forward, replayed {record.start:%b %Y} – {record.end:%b %Y} with 2020 left "
                   f"out. In that replay the provisional month's diffusion share missed by "
                   f"{head['yoy'][0]:.1f}pp RMS year-over-year, against {head['yoy'][1]:.1f}pp "
                   f"counting only the printed indicators and {head['yoy'][2]:.1f}pp carrying "
                   f"the last readings forward; month-over-month {head['mom'][0]:.1f}pp, against "
                   f"{head['mom'][1]:.1f} and {head['mom'][2]:.1f}.")


_BASIS_LABELS = {"yoy": "Year-over-year", "mom": "Month-over-month"}


def _wrap(text: str) -> str:
    return textwrap.fill(text, 64, initial_indent="  ", subsequent_indent="  ")


def _channel_key() -> str:
    labels = {i.key: i.label for i in labor.INDICATORS}
    return "\n\n".join(f"{c.label} ({len(c.members)})\n"
                       f"{_wrap(' · '.join(labels[k] for k in c.members))}\n{_wrap(c.reads)}"
                       for c in labor.CHANNELS)


def _channel_sizes() -> str:
    n = len(labor.INDICATORS)
    width = max(len(c.label) for c in labor.CHANNELS)
    return "\n".join(f"{c.label:<{width}}  {len(c.members)} of {n}  "
                     f"weight {len(c.members) / n:4.0%}" for c in labor.CHANNELS)


def _channels(ctx: Ctx, data, window: int, start, recessions, vintage,
              nowcast: labor_nowcast.Nowcast | None = None) -> None:
    P = ctx.P
    head, ctl = st.columns([2, 1.2], vertical_alignment="bottom")
    with head:
        C.heading("Diffusion by channel", "which margin is moving the index", level="sub",
                  help=(r"\text{share}_t - 50 = \sum_{c} \frac{n_c}{n}"
                        r"\big(\text{breadth}_{c,t} - 50\big)",
                        "An accounting identity, not a model: every indicator votes 1 if it "
                        "tightened, a half if unchanged and 0 if it cooled, and the votes are "
                        "summed by channel. The bars add up exactly to the headline line. Read "
                        "Hiring against Stated demand: vacancies and surveys that rise while "
                        "job finding does not are demand that is not turning into jobs.",
                        _channel_key(), "diffusion-channels"))
    with ctl:
        basis = C.choice("Basis", list(labor.DIFFUSION_BASES), default="yoy",
                         key="labour_channel_basis", format_func=_BASIS_LABELS.get,
                         label_visibility="collapsed",
                         help="Year-over-year is the smoother read; month-over-month turns "
                              "first but is mostly noise.")
    points = labor.channel_contributions(data, basis=basis, change_months=window,
                                         nowcast=nowcast)
    if not points:
        st.info("Not enough indicators report to split the diffusion index.")
        return
    st.plotly_chart(charts.labor_channels(points, P, basis=basis, window_start=start,
                                          recessions=recessions, vintage=vintage),
                    width="stretch")
    C.heading("Breadth inside each channel", "its own share tightening, weight taken out",
              level="sub", help=(r"\text{bar}_c = \frac{n_c}{n}\big(\text{breadth}_c - 50\big)",
                                 "Each panel is the breadth alone, 0-100. A small channel moves "
                                 "in coarse steps — Firing and Participation hold one series "
                                 "each here, so read them as that series' direction.",
                                 _channel_sizes(), "channel-breadth"))
    st.plotly_chart(charts.labor_channel_breadth(points, P, window_start=start,
                                                 recessions=recessions), width="stretch")
    C.note("Channel weights follow the indicator count. The gross-flow rows begin in late 2007, "
           "so Firing and Hiring report from then.")


# ------------------------------------------------------------ labour market grid

#: The grid's series by release: the vacancies gap prints with the quarterly
#: vacancies survey, job loss with the gross flows, recessions with the GDP.
GRID_FAMILY = {"UR": pub.LABOUR_FORCE, "PR": pub.LABOUR_FORCE, "EPOP": pub.LABOUR_FORCE,
               "EMP_CHANGE": pub.LABOUR_FORCE, "EMP_CHANGE_3MA": pub.LABOUR_FORCE,
               "JWGAP": pub.VACANCIES, "JOB_LOSS": pub.LF_DETAILED,
               "SWITCHING": pub.LF_DETAILED, "RECESSION": pub.NATIONAL_ACCOUNTS}

def labour_market(ctx: Ctx, start) -> None:
    P = ctx.P
    C.section("Labour market")
    data = src.fetch_labour_grid()
    keep = {"RECESSION"}
    data = src.published_map(data, GRID_FAMILY, ctx.as_of)
    data = {k: [(d, v) for d, v in s if k in keep or start is None or d >= start]
            for k, s in data.items()}
    if start is not None:
        data["RECESSION"] = [(d, v) for d, v in data["RECESSION"] if d >= start]
    lf_v = _vintage(ctx)
    grid = [(charts.au_unemployment_chart, "u"), (charts.au_participation_chart, "pr"),
            (charts.au_emratio_chart, "epop"), (None, "jwgap"),
            (charts.au_job_loss_switching_chart, "flows"),
            (charts.au_employment_change_chart, "change")]
    for i in range(0, len(grid), 2):
        cols = st.columns(2, gap="medium")
        for col, (fn, key) in zip(cols, grid[i:i + 2]):
            with col:
                if fn is not None:
                    st.altair_chart(fn(data, P, vintage=lf_v), width="stretch", theme=None)
                    continue
                C.heading("Jobs-workers gap", _vintage(ctx, econ_calendar.LABOUR).line,
                          level="sub", help=(
                              r"\text{gap} = \frac{E + V - L}{L} \times 100",
                              "Employed workers plus job vacancies minus the labour force, as "
                              "a percent of the labour force. Below zero, there are more "
                              "workers than jobs. Quarterly, at the vacancy survey month.",
                              "E = employed · V = job vacancies · L = labour force (RBA H5)",
                              "au-jwgap"))
                st.altair_chart(charts.au_jwgap_chart(data, P), width="stretch", theme=None)
    C.note("Shading: technical recessions — two or more consecutive quarters of falling real "
           "GDP (RBA H1). Job loss is the employed-to-unemployed flow rate; job switching the "
           "share employed under a year with their current employer. Australia publishes no "
           "layoffs or quits rate.")


def decomposition(ctx: Ctx) -> None:
    head, ctl = st.columns([2, 1.2], vertical_alignment="bottom")
    with head:
        C.heading("Unemployment rate decomposition", "which flow moved the rate", help=(
            r"\Delta u_t = \frac{EU + NU - UE - UN}{L_t} + U_{t-1}\Big(\frac{1}{L_t}"
            r" - \frac{1}{L_{t-1}}\Big) + \varepsilon_t",
            "Each gross flow between employment, unemployment and non-participation, over the "
            "labour force, is its contribution to the month's change in the rate. The ABS "
            "publishes the flows unadjusted and for the matched sample only, so each is rebuilt "
            "as a transition rate (stable seasonals removed) times last month's seasonally "
            "adjusted stock. The residual carries the rotation groups and the stocks' own "
            "seasonal adjustment.",
            "bp = 10,000 × rate × stock(t−1) ÷ L(t) · rates ABS LMS1 · stocks RBA H5",
            "u-decomp"))
    with ctl:
        window = C.history_window("u_decomp_window", help="Scopes the decomposition only.")
    start = C.window_start(window, ctx.as_of)
    rates = src.published_map(src.flow_transition_rates(src.gross_flows()),
                              pub.LF_DETAILED, ctx.as_of)
    stocks = src.published_map(src.decomposition_stocks(), pub.LABOUR_FORCE, ctx.as_of)
    decomp = labor_flows.decompose(rates, stocks)
    if not decomp.ok:
        st.info("The ABS gross-flow cube could not be loaded.")
        return
    st.plotly_chart(charts.unemployment_decomposition(decomp, ctx.P, window_start=start,
                                                      vintage=_vintage(ctx)), width="stretch")


def employment_and_wages(ctx: Ctx, start) -> None:
    P = ctx.P
    jobs = src.fetch_jobs_panel()
    jobs = src.published_map(jobs, pub.LABOUR_ACCOUNT, ctx.as_of)
    comp = jobs_wages.components(jobs)
    last = max((s[-1][0] for s in jobs.values() if s), default=None)
    st.divider()
    C.heading("Employment by component", _quarter_note(last, "ABS Labour Account"), help=(
        r"\Delta\text{Jobs} = \Delta(\text{Market}) + \Delta(\text{Health \& Ed}) "
        r"+ \Delta(\text{Public admin})",
        "Quarterly change in filled jobs split into three components that sum to the total: "
        "the market sector, health care and education, and public administration — the US "
        "payrolls split (private ex health & education, education & health, government) on "
        "the ABS Labour Account, and the non-market question the RBA itself asks.",
        "Market = Total − (O + P + Q) · Health & Ed = P + Q · Public admin = O", "jobs-comp"))
    if not comp:
        st.info("The ABS Labour Account could not be loaded.")
    else:
        st.altair_chart(charts.employment_components_chart(comp, P, window_start=start,
                                                           recessions=src.au_recessions()),
                        width="stretch", theme=None)
        C.legend([("Market sector", P.positive), ("Health care & education", P.accent),
                  ("Public administration", P.muted), ("Total filled jobs", P.ink),
                  ("Market sector (line)", P.negative)])

    wpi = src.published_map(src.fetch_wpi_panel(), pub.WPI, ctx.as_of)
    w_last = max((s[-1][0] for s in wpi.values() if s), default=None)
    nxt = src.next_release(econ_calendar.WPI, ctx.today)
    C.heading("Industry wage-growth heatmap",
              _quarter_note(w_last, "ABS Wage Price Index")
              + (f"  ·  Next release: {nxt:%d %b %Y}" if nxt else ""),
              help=(r"\text{WPI}\ \%\ y/y = 100\left(\frac{\text{WPI}_t}{\text{WPI}_{t-4}} - 1\right)",
                    "Wage Price Index by industry, % change from a year ago, the latest eight "
                    "quarters, newest first. Each row is coloured on its own scale: its minimum "
                    "deep red, its maximum dark green. WPI holds the mix of jobs fixed, so a "
                    "shift toward higher-paid work cannot pass for wage growth — the US table "
                    "has to use average hourly earnings, which it can.",
                    "Shares: industry filled jobs ÷ total (ABS Labour Account)", "wpi-heat"))
    table = charts.wpi_heatmap_table(wpi, jobs_wages.shares(jobs), P)
    if table:
        st.markdown(table, unsafe_allow_html=True)
        C.note("Wage Price Index, total hourly rates of pay excluding bonuses, original. "
               "Source: ABS.")
    else:
        st.info("The ABS Wage Price Index panel could not be loaded.")


def _quarter_note(first_month: date | None, source: str) -> str:
    """"Data to the Jun quarter 2026 · <source>": the ABS data API dates a
    quarter on its first month, which is not a publication date."""
    if first_month is None:
        return source
    end_month = first_month.month + 2
    return (f"Data to the {date(first_month.year, end_month, 1):%b} quarter "
            f"{first_month.year}  ·  {source}")
