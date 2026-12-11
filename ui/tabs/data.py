"""Data: health of every external source, in one place."""

from __future__ import annotations

import streamlit as st

from core import employment as empmod
from core import macro as macro_mod
from data import abs_sdmx, asx, rba
from ui import charts
from ui import components as C
from ui import sources as src
from ui.context import Ctx


def _status(ok: bool, P) -> str:
    return P.good if ok else P.critical


def _span(series: dict, fmt: str = "%b %Y") -> str:
    """"n series · to <latest>" for a panel of series, or "unavailable"."""
    last = max((v[-1][0] for v in series.values() if v), default=None)
    return f"{len(series)} series · latest {last:{fmt}}" if last else "unavailable"


def _sdmx(name: str, fetch, P, fmt: str = "%b %Y") -> None:
    """One ABS data API dataflow's health line. A fetch that raises reads as
    down, not as a broken tab: the Data tab is where a failure is reported."""
    try:
        panel = fetch() or {}
    except Exception as exc:                      # noqa: BLE001 -- shown, not swallowed
        C.data_source_header(name, False, f"failed: {type(exc).__name__}", P)
        return
    rows = {k: [(o.date, o.value) if hasattr(o, "date") else o for o in v]
            for k, v in panel.items() if v}
    C.data_source_header(name, bool(rows), _span(rows, fmt), P)


def render(ctx: Ctx) -> None:
    head, btn = st.columns([3, 1], vertical_alignment="bottom")
    with head:
        C.section("Data sources", "every fetch degrades to blank on failure; any value can be typed")
    with btn:
        if st.button("Refresh all sources", width="stretch"):
            src.refresh_curve_quotes()
            src.refresh_all_sources()
            st.rerun()

    left, right = st.columns(2, gap="large")
    with left:
        _market(ctx)
        _rba(ctx)
        _calendar(ctx)
        _board(ctx)
    with right:
        _labour(ctx)
        _cpi(ctx)
        _macro(ctx)
    _timing(ctx)
    for extra in _EXTRA_PANELS:
        extra(ctx)
    C.note("No API key is needed for any source, a real difference from the US version, which "
           "needs a FRED key. The trade-off is that the ASX endpoint is undocumented — the JSON "
           "behind the exchange's own price pages — so the last good strip is cached to disk "
           "and served if it ever disappears.")


#: Panels later ports add (growth, SMP, expectations ...), drawn full width.
_EXTRA_PANELS: list = []


def register(panel) -> None:
    if panel not in _EXTRA_PANELS:
        _EXTRA_PANELS.append(panel)


def _market(ctx: Ctx) -> None:
    P, mk = ctx.P, ctx.market
    C.sub("ASX interest rate futures")
    for label, quotes, ref in (("IB — 30 day interbank cash", mk.ib_quotes, mk.ib_ref),
                               ("IR — 90 day bank bills", mk.ir_quotes, mk.ir_ref)):
        live = [q for q in quotes if q.ok]
        C.data_source_header(label, bool(live), f"{len(live)} of {len(quotes)} contracts live"
                             + (f" · settled {ref:%d %b %Y}" if ref else ""), P)
    with st.expander("Both strips, contract by contract"):
        C.table(["Contract", "Settlement", "Implied", "Chg", "Bid/ask", "Volume", "Flag"],
                [[q.code, "—" if q.price is None else f"{q.price:.3f}",
                  "—" if q.implied_rate is None else f"{q.implied_rate:.3f}%",
                  "—" if q.change_bp is None else f"{q.change_bp:+.1f}bp",
                  "—" if q.spread_bp is None else f"{q.spread_bp:.1f}bp",
                  f"{q.volume:,.0f}" if q.volume else "0",
                  "stale" if asx.is_stale(q, mk.ib_ref if q.code.startswith("IB") else mk.ir_ref)
                  else ""] for q in mk.ib_quotes + mk.ir_quotes],
                numeric=(1, 2, 3, 4, 5), nowrap=True)
    C.note("Settlement is ASX's official daily mark, used in preference to the last trade, which "
           "on the back of the IB strip can be weeks old and up to 17bp away. The feed's "
           "dateExpiry is two days wrong on every contract, so delivery months come off the "
           "contract code instead.")


def _rba(ctx: Ctx) -> None:
    P = ctx.P
    spot = ctx.market.spot
    C.sub("RBA statistical tables")
    ok = spot["cash"] is not None
    bbsw = "unknown" if spot["bbsw"] is None else f"{spot['bbsw']}%"
    gap = "unknown" if spot["gap_bp"] is None else f"{spot['gap_bp']:+.1f}bp"
    C.data_source_header("F1 — money market rates", ok,
                         f"cash rate {spot['cash']}%, 3-month BBSW {bbsw}, AONIA gap {gap}"
                         if ok else "unavailable", P)
    hist = src.kill_series_history()
    labels = {"BBSW_CASH_SPREAD": "BBSW − cash target (bp)", "CASH_GAP_ABS": "|AONIA − target| (bp)",
              "BBSW_14D_MOVE": "BBSW 14-day move (bp)"}
    cols = st.columns(3, gap="small")
    for col, (k, label) in zip(cols, labels.items()):
        with col:
            obs = hist.get(k) or []
            C.note(f"{label} · {obs[-1].value:.1f}" if obs else f"{label} · —")
            if obs:
                st.altair_chart(charts.sparkline(obs, None, False, P), width="stretch", theme=None)
    for name, code in (("D1 — credit aggregates", "d1"), ("G3 — inflation expectations", "g3"),
                       ("H1 — GDP and income", "h1"), ("H2 — household finances", "h2"),
                       ("H3 — surveys and approvals", "h3"), ("H4 — wages and prices", "h4"),
                       ("H5 — labour force", "h5")):
        t = src.rba_table(code)
        last = max((s[-1][0] for s in t.values() if s), default=None)
        C.data_source_header(name, bool(t), f"{len(t)} series · latest {last:%b %Y}"
                             if last else "unavailable", P)
    released = tuple(((m.end.year, m.end.month), m.end) for m in ctx.meetings if m.has_smp)
    try:
        rounds = src.fetch_smp_rounds(ctx.as_of, released)
    except Exception:                             # noqa: BLE001 -- reported as down below
        rounds = []
    C.data_source_header("Statement on Monetary Policy forecasts", bool(rounds),
                         f"latest round {rounds[0].label} · {len(rounds[0].rows)} rows"
                         if rounds else "no round parsed before the as-of", P)
    with st.expander("Discontinued series"):
        C.table(["Series", "Label", "Last published"],
                [[s.code, s.label, s.discontinued.isoformat()] for s in rba.CATALOGUE if not s.live])
        C.note("The RBA retired its OIS series in December 2022 — why the bill basis on the Curve "
               "tab is measured against the IB strip, which is an OIS curve, and a tradeable one.")


#: How each source's copy is kept, so it is always ONE vintage of the source.
VINTAGE_RULES = (
    ("ASX IB / IR strips", "market", "each day's settlement; a day once kept is final"),
    ("RBA statistical tables (CSV)", "whole file", "re-read daily; the whole table replaces the copy"),
    ("ABS workbooks (Labour Force, CPI, approvals, lending)", "whole file",
     "keyed to the release they came from; a new release is a new copy"),
    ("ABS data API (national accounts, capex, PPI, HSI, monthly CPI, WPI, jobs)", "whole series",
     "re-read daily in full -- never a recent window merged into an old copy, which "
     "would splice two vintages when a revision reaches back"),
    ("RBA decision statements, Board page, SMP rounds", "immutable", "a published page never changes"),
)


def _timing(ctx: Ctx) -> None:
    """What the as-of date means for each source, and how each copy is kept."""
    from core import publication as pub
    st.divider()
    C.section("Release timing and vintages",
              "the as-of shows only what had been published by then")
    left, right = st.container(), st.container()
    with left:
        C.sub("When each print counts as public")
        rows = [[pub.LABEL.get(fam, fam), pub.RULE_TEXT[fam]] for fam in pub.RULE_TEXT]
        C.table(["Release", "Public from"], rows)
        exact = src.fetch_lf_release_dates()
        C.note(f"{len(exact)} Labour Force release days are exact, from the ABS release pages"
               + (f" ({min(exact):%b %Y} on)." if exact else ".")
               + " Every other rule errs late: a print may show a few days after it landed, "
                 "never before. The calendar's next-release dates come from the ABS release "
                 "calendar where it has published them.")
    with right:
        C.sub("How each copy is kept")
        C.table(["Source", "Refresh", "Why"], [list(r) for r in VINTAGE_RULES])
        C.note("Values are each source's CURRENT vintage: Australia has no ALFRED, so a "
               "replayed as-of shows data as revised since, released no earlier than it was. "
               "The app's own seasonal adjustment of the gross flows uses the full history.")


def _board(ctx: Ctx) -> None:
    """The Board's own pages, and the settlements this app keeps."""
    P = ctx.P
    C.sub("RBA Board and ASX history")
    board = src.fetch_board()
    C.data_source_header("Monetary Policy Board (rba.gov.au)", bool(board),
                         f"{len(board)} members seated on the roster" if board else
                         "unavailable — the roster keeps its last seating", P)
    votes = src.fetch_board_votes(ctx.as_of)
    shown = [d for d in votes if d.votes]
    C.data_source_header("Decision statements (rba.gov.au)", bool(votes),
                         f"{len(votes)} decisions since Mar 2025, {len(shown)} with a published "
                         f"vote · latest {votes[-1].when:%d %b %Y}" if votes else "unavailable", P)
    missed_all = {}
    for kind, label in (("ib", "IB"), ("ir", "IR")):
        first, days = src.settlement_coverage(kind)
        missed = missed_all[kind] = src.settlement_missed(kind, ctx.today)
        C.data_source_header(
            f"ASX {label} settlements kept", days > 0,
            (f"{days} day{'' if days == 1 else 's'} since {first:%d %b %Y}"
             + (f" · {len(missed)} trading day{'' if len(missed) == 1 else 's'} missed"
                if missed else " · none missed"))
            if first else "none yet — kept while the app runs", P)
    _settlement_store(ctx, missed_all)


def _settlement_store(ctx: Ctx, missed: dict[str, list]) -> None:
    """Carry the kept settlements between machines. They are the one history
    the app builds itself (ASX publishes none), so it must not live on one PC
    alone: export them, and merge an export back in anywhere the app runs."""
    import json

    from data import asx_snapshots

    gaps = sorted({d for days in missed.values() for d in days})
    with st.expander("Move or restore the kept ASX settlements"):
        C.note("The app keeps each day's IB and IR settlement while it runs; ASX publishes "
               "only the latest, so a day the app was not running is missed. Export the "
               "history to keep a copy off this machine, and merge an export into the app "
               "wherever it runs: a price already kept is never changed."
               + (f" Missed so far: {len(gaps)} trading days, the latest "
                  f"{', '.join(f'{d:%d %b}' for d in gaps[-3:])}; a broker's daily closes can "
                  "fill them later." if gaps else ""))
        c1, c2 = st.columns(2)
        with c1:
            st.download_button(
                "Export settlements (JSON)",
                json.dumps(asx_snapshots.export_all(), sort_keys=True),
                file_name=f"asx-settlements-{ctx.today:%Y-%m-%d}.json",
                mime="application/json", key="asx_export")
        with c2:
            up = st.file_uploader("Merge an export", type="json", key="asx_import")
        if up is not None and st.session_state.get("asx_import_done") != up.file_id:
            try:
                added = asx_snapshots.import_all(json.loads(up.getvalue().decode("utf-8")))
            except (UnicodeDecodeError, ValueError):
                added = None
            st.session_state["asx_import_done"] = up.file_id
            if added is None:
                st.error("That file is not an export of the kept settlements.")
            else:
                st.success("Merged: " + ", ".join(f"{n} {k.upper()} prices added"
                                                    for k, n in added.items())
                           if added else "Nothing to merge in that file.")


def _calendar(ctx: Ctx) -> None:
    M = ctx.M
    C.sub("Releases between now and the decision")
    events = [e for e in M.calendar_events if ctx.as_of <= e.when <= M.meeting.end]
    if events:
        C.table(["Date", "Event", "Tier", "Source"],
                [[f"{e.when:%a %d %b}", e.label, e.weight, e.source] for e in events],
                numeric=(2,))
    else:
        st.caption("Nothing scheduled between the as-of and the decision.")


def _labour(ctx: Ctx) -> None:
    P = ctx.P
    C.sub("ABS Labour Force")
    lab = src.abs_series()
    lf, lfd = (lab.get("_periods") or ["", ""])[:2]
    ok = bool(lab.get("unemployment"))
    C.data_source_header("Labour Force (Excel time series)", ok,
                         f"headline {lf or 'unknown'} · duration of job search to "
                         f"{lfd or 'unknown'} (UDJ1; LF Detailed ceased Mar 2026)"
                         if ok else "unavailable", P)
    flows = src.flow_series()
    C.data_source_header("Gross flows (LMS1)", bool(flows.get("finding")),
                         f"release {flows.get('period') or 'unknown'} · job-finding rate over "
                         f"{len(flows.get('finding') or [])} quarters"
                         if flows.get("finding") else "unavailable", P)
    _sdmx("Wage Price Index (ABS data API, WPI)", src.fetch_wpi_panel, P, "%b %Y quarter")
    _sdmx("Labour Account filled jobs (LABOUR_ACCT_Q)", src.fetch_jobs_panel, P,
          "%b %Y quarter")
    cap = src.manual_series(src.NAB_CAPACITY)
    C.data_source_header("NAB capacity utilisation (pasted)", bool(cap),
                         f"{len(cap)} months to {cap[-1][0]:%b %Y}" if cap else
                         "commercial, no feed — paste into meetings/_manual_series.json", P)
    C.table(["Series", "Obs", "From", "To"],
            [[empmod.BY_KEY[k].label, f"{len(v):,}", f"{v[0][0]:%b %Y}", f"{v[-1][0]:%b %Y}"]
             for k, v in lab.items() if not k.startswith("_") and v and k in empmod.BY_KEY],
            numeric=(1,), nowrap=True)
    C.note("The ABS folded Labour Force, Australia, Detailed into the consolidated Labour Force "
           "from April 2026 data. Duration of job search now comes from the UDJ1 pivot (summed "
           "over the states, spliced onto the ceased Table 14a); job tenure (Table 17), the "
           "job-switching proxy, has no successor and ends with the February 2026 quarter. "
           "`data.abs` reads each period off the ABS landing page, because a hardcoded path "
           "rots monthly.")


def _cpi(ctx: Ctx) -> None:
    P = ctx.P
    C.sub("ABS Consumer Price Index")
    cpi = src.cpi_series()
    ok = bool(cpi.get("leaves"))
    C.data_source_header("CPI (Excel time series)", ok,
                         f"release {cpi['period'] or 'unknown'} · {len(cpi['leaves'])} expenditure "
                         f"classes at {cpi['as_at']:%b %Y}" if ok else "unavailable", P)
    if ok:
        root = cpi["contribution"].get("All groups CPI") or 0.0
        C.note(f"{len(cpi['order'])} workbook series resolve to {len(cpi['leaves'])} classes; leaf "
               f"contributions reconcile to the published All groups contribution of {root:.2f} "
               f"with a residual of {cpi['residual']:+.2f} index points (ABS rounding).")
    try:
        monthly = src.cpi_monthly_vintage()
    except Exception:                             # noqa: BLE001 -- reported as down below
        monthly = None
    C.data_source_header("Monthly CPI (ABS data API, CPI 2.0.0)", monthly is not None,
                         f"latest {monthly:%b %Y}"
                         if monthly else "unavailable", P)


def _macro(ctx: Ctx) -> None:
    P = ctx.P
    C.sub("Macro indicators")
    mb = src.fetch_macro_bundle()
    wired = abs_sdmx.wired_keys()
    C.data_source_header("ABS SDMX data API", any(k in mb for k in wired),
                         f"{sum(1 for k in wired if k in mb)} of {len(wired)} dataflows returned", P)
    _sdmx("Household Spending Indicator (HSI_M)", src.fetch_hsi, P)
    reads = macro_mod.dashboard(mb)
    with st.expander(f"The {len(reads)} macro rows"):
        C.table(["Indicator", "Group", "Obs", "From", "To", "State"],
                [[r.indicator.label, r.indicator.group,
                  f"{len(mb.get(r.indicator.key, [])):,}" if r.live else "—",
                  f"{mb[r.indicator.key][0][0]:%b %Y}" if r.indicator.key in mb else "—",
                  f"{mb[r.indicator.key][-1][0]:%b %Y}" if r.indicator.key in mb else "—",
                  "live" if r.live else ("commercial" if r.indicator.commercial else "seed")]
                 for r in reads], numeric=(2,), nowrap=True,
                colours={(i, 5): _status(r.live, P) if not r.indicator.commercial else P.muted
                         for i, r in enumerate(reads)})
