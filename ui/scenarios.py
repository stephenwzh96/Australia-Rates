"""The IR scenario grid: each bank bill contract's settlement price under a
ladder of policy paths, against where it trades now. The US version builds the
same grid for SR3; the settlement maths is in `core.bill_scenarios`."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from core import bill_scenarios as sc
from core.contracts import effective_date
from ui import components as C
from state import store
from ui.context import Ctx
from ui.theme import pnl_colour, tint

#: Default ladder depth: a move at the first meeting, the first two, ... four.
LADDER_DEPTH = 4
#: Contracts the grid opens on: the front one still to fix and the next five.
DEFAULT_CONTRACTS = 6

_SHOW_HELP = (
    "**Price**: what each contract settles at if the row's path is delivered.\n\n"
    "**vs market**: that price less where the contract trades now, in bp.\n"
    "- Negative: the contract falls if the path happens. The market prices less "
    "than the path; in rate terms the path sits that many bp above the market "
    "(payers gain).\n"
    "- Positive: the contract rallies (receivers gain).\n\n"
    "The BBSW − cash basis moves every row one for one: set it at 0 and the bill "
    "sits on the cash path, which makes the market look further from every path "
    "than it is.")


#: Where the scenario grid's settings are remembered between sessions.
_SCN_PREF = "curve.ir_scenarios"


def _scenario_prefs() -> dict:
    saved = store.ui_pref(_SCN_PREF, {})
    return saved if isinstance(saved, dict) else {}


def _seed(key: str, value) -> None:
    """Open a widget on `value` without also passing it a default (Streamlit
    warns on both); a value already in the session wins."""
    if key not in st.session_state:
        st.session_state[key] = float(value)


def _saved_paths(saved: dict, names: dict, size: float, sign: int) -> list[dict] | None:
    """The remembered paths as rows over today's meetings: only when they were
    typed at this move size and direction; a meeting since decided drops out."""
    p = saved.get("paths")
    if not isinstance(p, dict) or p.get("size") != float(size) or p.get("sign") != sign:
        return None
    rows = [{k: float(r.get(k) or 0.0) for k in names}
            for r in p.get("rows") or [] if isinstance(r, dict)]
    return rows or None


def _basis_default(cv, spot_basis_bp: float | None) -> tuple[float, str]:
    """The basis the grid opens on and where it came from: the mean basis the
    strip prices across the windows both strips cover, else today's observed
    BBSW-cash spread -- rounded to the box's 0.5bp step."""
    mb = cv.mean_basis_bp
    if mb is not None:
        value = round(mb * 2) / 2 + 0.0
        return value, (f"Opens on the mean basis the strip prices, {mb:+.1f}bp across "
                       f"{len(cv.comparable_periods)} windows, rounded to {value:+.1f}bp. At "
                       "this value the IB path row sits close to the market.")
    if spot_basis_bp is not None:
        value = round(spot_basis_bp * 2) / 2 + 0.0
        return value, (f"No window is covered by both strips, so it opens on today's observed "
                       f"3-month BBSW less the cash target, {spot_basis_bp:+.1f}bp.")
    return 0.0, "No basis available; 0 assumed."


def bill_grid(ctx: Ctx) -> None:
    P, as_of, cv = ctx.P, ctx.as_of, ctx.bills
    C.heading("Scenario prices", "what each contract settles at if the path is delivered",
              help=(r"P = 100 - \Big(\frac{1}{90}\sum_{d=\text{fix}}^{\text{fix}+89} r_d"
                    r" + \text{basis}\Big)",
                    "Each row is a policy path: the move at each meeting, in bp. An IR "
                    "contract settles on one 3-month BBSW fix, and 3-month BBSW is the cash "
                    "rate expected over the bill's own 90 days plus a bank credit spread. "
                    "So each day of the bill's span takes today's cash rate plus every move "
                    "already in force that day, the 90 days are averaged, and the basis is "
                    "added. A meeting inside the span moves the fix only for the days after "
                    "it takes effect; one after the fix not at all.",
                    "base = spot cash · move counts from the day after the decision · "
                    "simple ACT/365 day-weighted mean over the bill's 90 days", "ir-scenarios"))

    spot = ctx.spot
    if spot is None:
        C.note("Type a spot cash rate in the control bar to price the scenarios.")
        return
    contracts_all = [sc.Contract(p.code, p.fix_date, p.covers_start, p.covers_end, p.price)
                     for p in cv.periods if p.fix_date > as_of]
    if not contracts_all:
        C.note("No IR contract is still to fix.")
        return

    direction = ctx.M.move_direction          # a hold's grid is its move's
    # Every setting here is remembered across sessions (state.store's UI
    # prefs): the next visit opens on what was last typed, not the defaults.
    saved = _scenario_prefs()
    basis_default, basis_why = _basis_default(cv, ctx.market.spot.get("spot_basis_bp"))
    _seed("ir_scn_size", saved.get("size") or float(ctx.trade.get("size") or 25.0))
    basis_key = f"ir_scn_basis_{basis_default:.1f}"
    typed_basis = saved.get("basis")
    _seed(basis_key, basis_default if typed_basis is None else typed_basis)
    with C.bar("ir_scenarios"):
        c1, c2, c3, c4, _ = st.columns([0.8, 0.85, 0.9, 1.15, 1.3], vertical_alignment="bottom")
    with c1:
        size = st.number_input("Move size (bp)", min_value=1.0, max_value=sc.MAX_MOVE_BP,
                               step=5.0, format="%.0f", key="ir_scn_size", width=100)
    with c2:
        way = C.choice("Direction", ["Hike", "Cut"],
                       default=saved.get("way") or ("Cut" if direction == "cut" else "Hike"),
                       key="ir_scn_way")
    with c3:
        # Keyed on the market's default, so a new strip re-seeds the box; a
        # basis you type is remembered and reopens until Reset.
        basis = st.number_input(
            "BBSW − cash (bp)", step=0.5, format="%.1f", key=basis_key, width=110,
            help=basis_why + f" The market's own is {basis_default:+.1f}bp; a value you type "
                             "is kept for next time until Reset. Held constant to every fix; "
                             "each scenario price moves 1bp lower for each 1bp more basis.")
    with c4:
        show = C.choice("Show", ["Price", "vs market (bp)"],
                        default=saved.get("show") or "vs market (bp)", key="ir_scn_show",
                        help=_SHOW_HELP)

    codes = [c.code for c in contracts_all]
    # The contracts last picked that still trade, else the next few still to
    # fix; keyed on the strip itself, so when the front contract fixes the
    # selection re-seeds instead of holding a code no longer offered.
    kept = [c for c in saved.get("contracts") or [] if c in codes]
    picked = st.multiselect("Contracts", codes, default=kept or codes[:DEFAULT_CONTRACTS],
                            key=f"ir_scn_contracts_{'-'.join(codes)}",
                            help=f"Columns of the grid. Opens on the contracts you last picked, "
                                 f"or the next {DEFAULT_CONTRACTS} still to fix; every live "
                                 "quarterly IR is offered.")
    contracts = [c for c in contracts_all if c.code in picked]
    if not contracts:
        C.note("Pick at least one contract.")
        return

    horizon = max(c.end for c in contracts)
    future = [m for m in ctx.meetings if as_of < effective_date(m.end) < horizon]
    if not future:
        C.note("No RBA decision falls before the last picked contract's bill matures: every "
               "row would be the same.")
        return

    sign = -1 if way == "Cut" else 1
    names = {m.key: m.end.strftime("%d %b %y") for m in future}
    seed_key = f"ir_scn_rows_{ctx.key}_{'-'.join(names)}_{size:g}_{sign}"
    # The paths last typed, for this move size and direction, on the meetings
    # still ahead; a new size or direction starts from its ladder.
    ladder = (_saved_paths(saved, names, size, sign)
              or sc.default_paths(future, size, sign, LADDER_DEPTH))
    # Float columns with NaN for "no move", so a blank cell renders blank and
    # stays numeric to edit.
    # Built once per session and then held: the editor's identity includes its
    # data, so re-seeding from the prefs each run (they change with every edit)
    # would mount a new editor and drop the next edit sent against the old one.
    frozen_key = f"{seed_key}__seed"
    if frozen_key not in st.session_state:
        st.session_state[frozen_key] = pd.DataFrame(
            [{names[k]: (v or float("nan")) for k, v in row.items()} for row in ladder],
            columns=list(names.values()), dtype=float)
    seed = st.session_state[frozen_key]
    r1, r2 = st.columns([1, 0.16], vertical_alignment="bottom")
    with r1:
        C.note(f"Paths: the bp moved at each meeting, one path per row (an empty cell is no "
               f"move; type any size, either sign, to mix hikes and cuts). Rows can be added "
               f"or deleted. Saved as you type and reopened next time; Reset goes back to the "
               f"{way.lower()} ladder over the next {min(LADDER_DEPTH, len(future))} meetings "
               f"and the market's basis.")
    with r2:
        def reset() -> None:
            # A callback: it runs before the widgets redraw, so it may set them.
            st.session_state.pop(seed_key, None)
            st.session_state.pop(frozen_key, None)
            st.session_state[basis_key] = basis_default
            store.set_ui_pref(_SCN_PREF, {**_scenario_prefs(), "paths": None, "basis": None})

        st.button("Reset", key="ir_scn_reset", on_click=reset,
                  help="Back to the default ladder and the market's basis.")
    edited = st.data_editor(
        seed, key=seed_key, num_rows="dynamic", hide_index=True, width="stretch",
        column_config={n: st.column_config.NumberColumn(
            n, step=float(size), format="%+.0f", min_value=-sc.MAX_MOVE_BP,
            max_value=sc.MAX_MOVE_BP, help=f"bp moved at the {n} decision")
            for n in names.values()})

    by_name = {v: k for k, v in names.items()}
    paths: list[sc.Path] = []
    for _, row in edited.iterrows():
        moves = {by_name[col]: sc.clean_move(row.get(col)) for col in by_name}
        moves = {k: v for k, v in moves.items() if v}
        paths.append(sc.Path(moves, sc.path_label(moves, future, size)))
    store.set_ui_pref(_SCN_PREF, {
        "size": float(size), "way": way, "show": show, "contracts": list(picked),
        "basis": None if abs(basis - basis_default) < 1e-9 else float(basis),
        "paths": {"size": float(size), "sign": sign,
                  "rows": [dict(p.moves) for p in paths]}})
    if not paths:
        C.note("Add a path to price.")
        return

    grid = sc.build(contracts, [sc.Path({}, "No change")] + paths, future, float(spot), basis,
                    as_of)
    if not grid.ok:
        C.note(grid.note or "Nothing to price.")
        return

    by_code = {p.code: p for p in cv.periods}
    head = ["Path"] + [f'<span title="fix {c.fix:%d %b} · bill {c.start:%d %b} – '
                       f'{c.end:%d %b %y}">{c.code}</span>' for c in grid.contracts]
    rows, colours, marks = [], {}, []
    rows.append(["Market"] + [f"{c.market:.3f}" if c.market is not None else "–"
                              for c in grid.contracts])
    marks.append(0)
    ib_cells = []
    for c in grid.contracts:
        per = by_code.get(c.code)
        ib_cells.append(None if per is None or not per.comparable or per.expected is None
                        else 100.0 - (per.expected + basis / 100.0))
    if any(v is not None for v in ib_cells):
        rows.append(["IB path"] + [
            "–" if v is None else (f"{v:.3f}" if show == "Price"
                                   else f"{(v - c.market) * 100:+.1f}" if c.market else "–")
            for v, c in zip(ib_cells, grid.contracts)])
    # In each contract's column, the path whose price sits nearest the market:
    # what the strip is pricing, read straight off the grid.
    nearest: dict[int, int] = {}
    for j, c in enumerate(grid.contracts):
        gaps = [(abs(r.cells[j].price - c.market), i) for i, r in enumerate(grid.rows)
                if c.market is not None and r.cells[j].price is not None]
        if gaps:
            nearest[j] = min(gaps)[1]
    first_path = len(rows)
    cell_bg = {(first_path + i, j + 1): tint(P.select, 0.16) for j, i in nearest.items()}
    for row in grid.rows:
        cells = []
        for j, (cell, c) in enumerate(zip(row.cells, grid.contracts)):
            if show == "Price":
                cells.append("–" if cell.price is None else f"{cell.price:.3f}")
            else:
                d = cell.vs(c.market)
                cells.append("–" if d is None else f"{d:+.1f}")
                if d is not None:
                    colours[(len(rows), j + 1)] = pnl_colour(d, P)
        rows.append([row.label] + cells)
    C.table(head, rows, numeric=tuple(range(1, len(head))), colours=colours, mark_rows=marks,
            cell_bg=cell_bg, nowrap=True)

    if show != "Price":
        # The sign is the one thing the grid cannot say for itself: lead with it.
        st.markdown(
            f'<div class="scn-key"><b style="color:{P.positive}">+bp</b> the market prices '
            f'more tightening than the path: if it happens the contract rallies, longs '
            f'(receivers) gain. <b style="color:{P.negative}">−bp</b> the market prices less: '
            f'shorts (payers) gain.</div>', unsafe_allow_html=True)
    C.note(f"Base {float(spot):.3f}% = spot cash {basis:+.1f}bp BBSW − cash, held flat to every "
           "fix. IB row: the interbank strip's path over each bill's 90 days at the same basis. "
           "Shaded: the path nearest the market. Hover a contract for its fix and span.")
