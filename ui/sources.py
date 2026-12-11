"""Every external data source the tabs read, behind one Streamlit cache each.

The US version keeps its fetches here so a tab never talks to a network module
directly and the Data tab has one place to report on (and clear) everything.
Same rule here: tabs call these, nothing in `ui/tabs/` imports `data.*` for a
fetch. Every function degrades to empty on failure -- a dead source must never
block the Verdict.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

import streamlit as st

from core import clock, contracts, econ_calendar, pricing, release_prep, release_research
from core import employment as empmod
from core import publication as pub
from core import inflation as infl
from core import macro as macromod
from data import abs as absmod
from data import abs_sdmx
from data import agent as claude_agent
from data import wb_agent
from data import asx, rba
from data import cache as datacache
from data.common import Observation

ROOT = Path(__file__).resolve().parent.parent

# The composition buckets and the cyclical split are analytical judgements, not
# published series, so they live beside the roster and the calendar as data a
# user can edit rather than as constants in the code.
CLASSIFICATION_PATH = ROOT / "meetings" / "_cpi_classification.json"

# Series with no public feed, held as a manual series (the NAB capacity
# utilisation print, digitised off the bench; others join the same file).
# Reference data, not a per-meeting judgement: one paste serves every meeting.
MANUAL_SERIES_PATH = ROOT / "meetings" / "_manual_series.json"
NAB_CAPACITY = "NAB capacity utilisation"

# The navy line on the capacity-vs-unemployment chart is the trailing 3-month
# mean of the raw prints (NAB's own convention; it pins the Jun 2020 trough at
# 74.1-74.2 exactly), derived in-app so it extends as each print lands.
CAPACITY_MA_WINDOW = 3


# ------------------------------------------------------------------ research agent

#: The research panels (release consensus, speech roundup, street calls, trade
#: recs) run on either agent CLI, exactly as the US version offers them.
RESEARCH_AGENTS = {"claude": claude_agent, "workbuddy": wb_agent}
RESEARCH_AGENT_LABELS = {"claude": "Claude SDK", "workbuddy": "WorkBuddy SDK"}
RESEARCH_AGENT_MODELS = {"claude": "opus", "workbuddy": "hy4-preview"}
RESEARCH_AGENT_MODEL_CHOICES = {
    "claude": ["opus", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5"],
    "workbuddy": ["hy4-preview", "balanced-model", "custom-local:deepseek-v4-flash",
                  "custom-local:deepseek-v4-pro", "hy3", "kimi-k3"],
}
DEFAULT_RESEARCH_BACKEND = "workbuddy"
RELEASE_RESEARCH_TIMEOUT = 480


# ------------------------------------------------------------------ market

#: How long a rerun may reuse a data fetcher's answer without asking the disk
#: layer, which decides freshness on the release clock (`data.freshness`: from
#: 11:30 on a release day) and is cheap when nothing is due. Hours here held a
#: morning read past the release.
DATA_TTL = 600


@st.cache_resource(show_spinner=False)
def fetch_clock() -> dict[str, datetime]:
    """Wall-clock time of the last real fetch, process-wide like the cache."""
    return {}


@st.cache_data(ttl=300, show_spinner=False)
def fetch_ib():
    fetch_clock()["ib"] = clock.now()
    return asx.fetch_strip_cached("ib")


@st.cache_data(ttl=300, show_spinner=False)
def fetch_ir():
    fetch_clock()["ir"] = clock.now()
    return asx.fetch_strip_cached("ir")


def refresh_curve_quotes() -> None:
    fetch_ib.clear()
    fetch_ir.clear()
    for k in [k for k in st.session_state if str(k).startswith("curve_spot_")]:
        st.session_state.pop(k, None)


@st.cache_data(ttl=DATA_TTL, show_spinner=False)
def fetch_rba_table():
    return rba.table_cached("f1")


@st.cache_data(ttl=DATA_TTL, show_spinner=False)
def rba_spot() -> dict[str, float | None]:
    """The handful of live RBA readings the rest of the app anchors on."""
    t = fetch_rba_table()

    def last(code):
        obs = t.get(code, [])
        return obs[-1].value if obs else None

    cash, bbsw = last(rba.CASH_TARGET_CODE), last(rba.BBSW_CODE)
    return {
        "cash": cash,
        "bbsw": bbsw,
        "aonia": last(rba.CASH_TRADED_CODE),
        "spot_basis_bp": None if (cash is None or bbsw is None) else (bbsw - cash) * 100.0,
        "gap_bp": rba.cash_rate_gap_bp(),
    }


@st.cache_data(ttl=DATA_TTL, show_spinner=False)
def policy_changes() -> set:
    """Real dated cash rate moves, kept out of the volatility quiet bucket."""
    return rba.policy_change_dates()


@st.cache_data(ttl=DATA_TTL, show_spinner=False)
def bbsw_history() -> list[tuple[date, float]]:
    """Daily 3-month BBSW, the volatility anchor.

    The ASX price feed has no history, so contract-price volatility -- what the
    US version calibrates on -- does not exist here. BBSW is a rate and a bill
    future is `100 - yield`, so a bp of this series is a bp of contract price.
    It spans about 1.5 meetings, so it reads as the short end's daily noise
    rather than one meeting's; type an override when that matters."""
    return [(o.date, o.value) for o in fetch_rba_table().get(rba.BBSW_CODE, [])]


@st.cache_data(ttl=DATA_TTL, show_spinner=False)
def cash_rate_history() -> list[tuple[date, float]]:
    """Daily AONIA -- what an IB contract settles on, averaged over its month."""
    return [(o.date, o.value) for o in fetch_rba_table().get(rba.CASH_TRADED_CODE, [])]


@st.cache_data(ttl=DATA_TTL, show_spinner=False)
def cash_target_history() -> list[tuple[date, float]]:
    """Daily cash rate target -- the policy rate a decision sets."""
    return [(o.date, o.value) for o in fetch_rba_table().get(rba.CASH_TARGET_CODE, [])]


def kill_series_values() -> tuple[dict, dict]:
    """Live values for the auto-wired strip-health checks, plus their units."""
    t = fetch_rba_table()
    spot = rba_spot()
    values: dict[str, float | None] = {}
    units = {"BBSW_CASH_SPREAD": "bp", "CASH_GAP_ABS": "bp", "BBSW_14D_MOVE": "bp"}
    values["BBSW_CASH_SPREAD"] = spot["spot_basis_bp"]
    values["CASH_GAP_ABS"] = None if spot["gap_bp"] is None else abs(spot["gap_bp"])
    obs = t.get(rba.BBSW_CODE, [])
    if len(obs) > 1:
        cutoff = obs[-1].date - timedelta(days=14)
        window = [o for o in obs if o.date >= cutoff]
        values["BBSW_14D_MOVE"] = (abs(window[-1].value - window[0].value) * 100.0
                                   if len(window) > 1 else None)
    else:
        values["BBSW_14D_MOVE"] = None
    return values, units


@st.cache_data(ttl=DATA_TTL, show_spinner=False)
def kill_series_history() -> dict[str, list]:
    """Recent history for the strip-health checks, for the Data-tab sparklines."""
    t = fetch_rba_table()
    bb = {o.date: o.value for o in t.get(rba.BBSW_CODE, [])}
    tgt = {o.date: o.value for o in t.get(rba.CASH_TARGET_CODE, [])}
    trd = {o.date: o.value for o in t.get(rba.CASH_TRADED_CODE, [])}
    days = sorted(set(bb) & set(tgt))[-180:]
    out: dict[str, list] = {
        "BBSW_CASH_SPREAD": [Observation(d, (bb[d] - tgt[d]) * 100.0) for d in days],
        "CASH_GAP_ABS": [Observation(d, abs(trd[d] - tgt[d]) * 100.0)
                         for d in days if d in trd],
    }
    moves = []
    for i, d in enumerate(days):
        prior = [x for x in days[:i + 1] if (d - x).days <= 14]
        if prior:
            moves.append(Observation(d, abs(bb[d] - bb[prior[0]]) * 100.0))
    out["BBSW_14D_MOVE"] = moves
    return out


# ------------------------------------------------------------------ labour

@st.cache_data(ttl=DATA_TTL, show_spinner="Pulling ABS labour workbooks…")
def abs_series() -> dict[str, list]:
    """Every labour series the full-employment panel scores, in one call."""
    wb = absmod.labour_force_rates()
    dur = absmod.duration_counts()
    h5 = rba.table_cached("h5")

    def col(w, header, stype="Seasonally Adjusted"):
        return [(o.date, o.value) for o in w.find(header, stype)]

    def h(code):
        return [(o.date, o.value) for o in h5.get(code, [])]

    une = col(wb, absmod.UNEMPLOYMENT)
    und = col(wb, absmod.UNDEREMPLOYMENT)
    buckets = [col(dur, b, "Original") for b in absmod.MEDIUM_TERM_BUCKETS]
    return {
        "unemployment": une,
        "underemployment": und,
        "underutilisation": empmod.derive_underutilisation(une, und),
        "medium_term": empmod.derive_medium_term(buckets, h("GLFSLFSA")),
        "youth": col(wb, absmod.YOUTH_UNEMPLOYMENT),
        # Vacancies are quarterly and unemployment monthly, so the current
        # reading pairs the latest of each rather than the latest shared month.
        "vacancies_to_unemployment": empmod.derive_ratio(
            h("GLFOSVT"), h("GLFSUPSA"), pair_latest=True),
        "_periods": [absmod.latest_release(absmod.LF_LANDING) or "",
                     # Labour Force Detailed ceased in Mar 2026: the duration
                     # buckets' own latest month stands in for its release.
                     f"{dur.latest:%b-%Y}".lower() if dur.latest else ""],
    }


@st.cache_data(ttl=DATA_TTL, show_spinner=False)
def rba_table(name: str) -> dict[str, list[tuple[date, float]]]:
    """A whole RBA statistical table as {series id: [(date, value)]}."""
    try:
        t = rba.table_cached(name)
    except Exception:
        return {}
    return {k: [(o.date, o.value) for o in v] for k, v in t.items()}


def _lead_forward(series: list[tuple[date, float]], quarters: int = 1
                  ) -> list[tuple[date, float]]:
    """Move every observation's date forward by `quarters` quarters, values
    untouched, so a flow reading lines up with the wage print it precedes."""
    out = []
    for d, v in series:
        y = d.year + (d.month - 1 + quarters * 3) // 12
        m = (d.month - 1 + quarters * 3) % 12 + 1
        out.append((date(y, m, 1), v))
    return out


@st.cache_data(ttl=DATA_TTL, show_spinner="Pulling ABS gross flows (100MB, once a month)…")
def gross_flows() -> dict[str, list[tuple[date, float]]]:
    """National gross flows between labour-force states, monthly, '000s."""
    try:
        return {k: [(o.date, o.value) for o in v] for k, v in absmod.gross_flows().items()}
    except Exception:
        return {}


@st.cache_data(ttl=DATA_TTL, show_spinner="Pulling ABS gross flows (100MB, once a month)…")
def flow_series() -> dict:
    """The three flow measures the job-flows chart plots, as z-scores, quarterly."""
    pairs = lambda obs: [(o.date, o.value) for o in obs]
    flows = gross_flows()
    tenure = absmod.job_tenure()
    # Both come from original-terms data (the gross flows, Table 17 tenure),
    # so their seasonals come out before the quarter-on-quarter read; and only
    # whole quarters of the monthly rate are kept.
    finding = empmod.to_quarterly(empmod.deseasonalise(empmod.job_finding_rate(flows)), need=3)
    switching = empmod.to_quarterly(empmod.deseasonalise(empmod.job_switching_rate(
        pairs(tenure.find(absmod.TENURE_UNDER_12M, "Original")),
        pairs(tenure.find(absmod.TENURE_OVER_12M, "Original"))), period=4))
    wages = empmod.to_quarterly(pairs(rba.table_cached("h4").get("GWPIQP", [])))
    return {
        "finding": finding, "switching": switching, "wages": wages,
        "z_finding": _lead_forward(empmod.zscores(finding), empmod.FLOW_LEAD_QUARTERS),
        "z_switching": _lead_forward(empmod.zscores(switching), empmod.FLOW_LEAD_QUARTERS),
        "z_wages": empmod.zscores(wages),
        "period": absmod.latest_release(absmod.LF_LANDING) or "",
    }


def _month(d: date) -> date:
    """First of the reference month: RBA tables date a month or a quarter on its
    last day, the ABS workbooks on its first."""
    return date(d.year, d.month, 1)


def _by_month(series) -> list[tuple[date, float]]:
    return sorted((_month(d), v) for d, v in series or [])


_E = ("Employed full-time", "Employed part-time")
_U, _N = "Unemployed", "Not in the labour force (NILF)"
_MATCHED = _E + (_U, _N)


def _flow_sum(flows: dict, origins, destinations) -> dict[date, float]:
    out: dict[date, float] = {}
    for o in origins:
        for d in destinations:
            for when, v in flows.get(f"{o}>{d}", []):
                out[when] = out.get(when, 0.0) + v
    return out


def _deseasonalise(series: list[tuple[date, float]]) -> list[tuple[date, float]]:
    """Stable seasonals out of a monthly series (`core.employment.deseasonalise`).
    The ABS publishes the gross flows unadjusted, and a percentile rank of a
    seasonal series would mostly rank the season."""
    return empmod.deseasonalise(series)


def _smooth3(series: list[tuple[date, float]]) -> list[tuple[date, float]]:
    """Trailing 3-month mean, which the Labour Force's small matched sample needs
    before a flow rate is ranked month by month."""
    return [(series[i][0], sum(v for _, v in series[i - 2:i + 1]) / 3.0)
            for i in range(2, len(series))]


def flow_rates(flows: dict) -> dict[str, list[tuple[date, float]]]:
    """Matched-sample transition rates, % -- seasonally adjusted, 3-month mean.

    Each rate is a flow over the row total of its origin state among the
    MATCHED destinations (employed, unemployed, NILF): the outgoing rotation
    and the unmatched are not destinations a person moved to. The two entry
    flows are scaled by the matched labour force instead -- the pool joined --
    because the NILF pool carries an ageing trend of its own."""
    if not flows:
        return {}
    to_any = {s: _flow_sum(flows, (s,), _MATCHED) for s in _MATCHED}
    e_total = {d: to_any[_E[0]].get(d, 0.0) + to_any[_E[1]].get(d, 0.0)
               for d in to_any[_E[0]]}
    lf_now = _flow_sum(flows, _MATCHED, _E + (_U,))

    def rate(num: dict, den: dict) -> list[tuple[date, float]]:
        raw = [(d, 100.0 * num[d] / den[d]) for d in sorted(num) if den.get(d)]
        return _smooth3(_deseasonalise(raw))

    return {
        "F_UE": rate(_flow_sum(flows, (_U,), _E), to_any[_U]),
        "F_EU": rate(_flow_sum(flows, _E, (_U,)), e_total),
        "F_UN": rate(_flow_sum(flows, (_U,), (_N,)), to_any[_U]),
        "F_NU": rate(_flow_sum(flows, (_N,), (_U,)), lf_now),
        "F_NE": rate(_flow_sum(flows, (_N,), _E), lf_now),
    }


def _quarter_fill(series: list[tuple[date, float]], months: int = 2) -> list[tuple[date, float]]:
    """A quarterly reading carried across the two months after it, until the
    next one: a monthly tally reads a quarterly survey as standing for its
    quarter, not as three months of which two did not report."""
    out: list[tuple[date, float]] = []
    for i, (d, v) in enumerate(series):
        nxt = series[i + 1][0] if i + 1 < len(series) else None
        out.append((d, v))
        for k in range(1, months + 1):
            y, m = divmod(d.year * 12 + d.month - 1 + k, 12)
            fill = date(y, m + 1, 1)
            if nxt is not None and fill >= nxt:
                break
            out.append((fill, v))
    return out


#: The quarterly rows of the labour dashboard.
QUARTERLY_LABOUR = ("VAC", "VAC_LF", "WPI", "SWITCH")


@st.cache_data(ttl=DATA_TTL, show_spinner="Pulling the labour dashboard series…")
def fetch_labor_series() -> dict[str, list[tuple[date, float]]]:
    """Every series `core.labor` ranks, keyed as its indicators name them, each
    dated on the first of its reference month. Missing sources leave their keys
    out; the dashboard ranks whatever loaded."""
    h5, h3, h4 = rba_table("h5"), rba_table("h3"), rba_table("h4")
    out: dict[str, list[tuple[date, float]]] = {
        "UR": _by_month(h5.get("GLFSURSA")),
        "PR": _by_month(h5.get("GLFSPRSA")),
        "EPOP": _by_month(h5.get("GLFSEPTPOP")),
        "EMP": _by_month(h5.get("GLFSEPTSA")),
        "FT": _by_month(h5.get("GLFSEPFSA")),
        "HOURS": _by_month(h5.get("GLFMHW")),
        "UNEMP": _by_month(h5.get("GLFSUPSA")),
        "LF": _by_month(h5.get("GLFSLFSA")),
        "VAC": _by_month(h5.get("GLFOSVT")),
        "VAC_LF": _by_month(h5.get("GLFOSVTLF")),
        "NAB_COND": _by_month(h3.get("GICNBC")),
        "SENT": _by_month(h3.get("GICWMICS")),
        "WPI": _by_month(h4.get("GWPIYP")),
        "NAB_CAP": _by_month(manual_series(NAB_CAPACITY)),
    }
    try:
        lab = abs_series()
        out["UND"] = _by_month(lab.get("underemployment"))
        out["UTIL"] = _by_month(lab.get("underutilisation"))
        out["YOUTH"] = _by_month(lab.get("youth"))
        # Original-terms duration buckets: ranked as a level, the raw rate
        # would rank the season (Feb runs ~0.5pp above Dec). The Labour tab's
        # full-employment panel keeps the published, unadjusted reading.
        out["MTU"] = _by_month(_deseasonalise(lab.get("medium_term") or []))
    except Exception:
        pass
    try:
        fl = flow_series()
        # `flow_series` dates each quarter on its first month for the flows
        # chart; the tenure surveys are February, May, August and November, and
        # the dashboard dates a reading on the month it was surveyed, so the
        # release rule (`core.publication.LF_DETAILED`) keys on that month.
        out["SWITCH"] = [(date(d.year, d.month + 1, 1), v)
                         for d, v in _by_month(fl.get("switching"))]
    except Exception:
        pass
    out.update(flow_rates(gross_flows()))
    # Filled no further than the newest Labour Force month: a quarterly reading
    # stands for its quarter, never for months no survey has reached.
    cap = out["UR"][-1][0] if out.get("UR") else None
    for k in QUARTERLY_LABOUR:
        if out.get(k):
            out[k] = [(d, v) for d, v in _quarter_fill(out[k]) if cap is None or d <= cap
                      or d in {x for x, _ in out[k]}]
    return {k: v for k, v in out.items() if v}


@st.cache_data(ttl=DATA_TTL, show_spinner=False)
def labour_nowcast_backtest(as_of: date | None, change_months: int,
                            held_out: tuple[str, ...]):
    """The provisional-month nowcast replayed over history, for the method
    card: each month, `held_out` withheld and estimated from the months
    before. Cut on the as-of like the tab (`cut_as_of`), so it never scores a
    print the page could not yet see."""
    from core import labor, labor_nowcast
    live = labor.as_published(fetch_labor_series(), cut_as_of(as_of), {},
                              fetch_lf_release_dates())
    return labor_nowcast.backtest(live, held_out, change_months=change_months)


@st.cache_data(ttl=DATA_TTL, show_spinner=False)
def fetch_jobs_panel() -> dict[str, list[tuple[date, float]]]:
    """Filled jobs by ANZSIC division and in total, quarterly, seasonally
    adjusted (ABS Labour Account, item M12)."""
    raw = abs_sdmx.panel("LABOUR_ACCT_Q,1.1", "M12.AUS..20.Q", ("LABOURACCT_IND",),
                         start="2000")
    return {k: [(o.date, o.value) for o in v] for k, v in raw.items()
            if len(k) == 1 or k == "TOTAL"}


@st.cache_data(ttl=DATA_TTL, show_spinner=False)
def fetch_wpi_panel() -> dict[str, list[tuple[date, float]]]:
    """Wage Price Index (total hourly rates excluding bonuses), year-ended %, by
    sector and industry, keyed "SECTOR|INDUSTRY" (7 all, 1 private, 2 public)."""
    raw = abs_sdmx.panel("WPI,1.2.0", "3.THRPEB...10.AUS.Q", ("SECTOR", "INDUSTRY"),
                         start="2012")
    return {k: [(o.date, o.value) for o in v] for k, v in raw.items()}


@st.cache_data(ttl=DATA_TTL, show_spinner=False)
def au_recessions() -> list[tuple[date, float]]:
    """1.0 for each month inside a technical recession -- two or more
    consecutive quarters of falling real GDP (RBA H1) -- else 0.0, monthly.

    Australia has no NBER. The two-quarter rule is the convention the ABS
    commentary and the press use, and computing it from the published GDP
    keeps the shading reproducible rather than a list typed by hand: it marks
    1982-83, 1990-91 and 2020."""
    gdp = sorted((_month(d), v) for d, v in rba_table("h1").get("GGDPCVGDP", []))
    if len(gdp) < 3:
        return []
    falling = [(d, v < p) for (_, p), (d, v) in zip(gdp, gdp[1:])]
    marked: set[int] = set()
    run: list[int] = []
    for i, (_, down) in enumerate(falling + [(None, False)]):
        if down:
            run.append(i)
            continue
        if len(run) >= 2:
            marked.update(run)
        run = []
    out: list[tuple[date, float]] = []
    for i, (d, _) in enumerate(falling):
        for k in range(3):                     # the quarter's three months
            y, m = divmod(d.year * 12 + d.month - 1 - 2 + k, 12)
            out.append((date(y, m + 1, 1), 1.0 if i in marked else 0.0))
    return out


def flow_transition_rates(flows: dict) -> dict[str, list[tuple[date, float]]]:
    """Monthly transition rates by origin (fractions), matched sample, stable
    seasonals removed -- the inputs `core.labor_flows` multiplies by stocks."""
    if not flows:
        return {}
    to_any = {s: _flow_sum(flows, (s,), _MATCHED) for s in _MATCHED}
    e_total = {d: to_any[_E[0]].get(d, 0.0) + to_any[_E[1]].get(d, 0.0)
               for d in to_any[_E[0]]}

    def rate(num: dict, den: dict) -> list[tuple[date, float]]:
        return _deseasonalise([(d, num[d] / den[d]) for d in sorted(num) if den.get(d)])

    return {"UE": rate(_flow_sum(flows, (_U,), _E), to_any[_U]),
            "EU": rate(_flow_sum(flows, _E, (_U,)), e_total),
            "UN": rate(_flow_sum(flows, (_U,), (_N,)), to_any[_U]),
            "NU": rate(_flow_sum(flows, (_N,), (_U,)), to_any[_N])}


def decomposition_stocks() -> dict[str, list[tuple[date, float]]]:
    """Seasonally adjusted labour force, unemployed, employed and not in the
    labour force ('000, RBA H5), the last derived from the participation rate."""
    h5 = rba_table("h5")
    lf, pr = dict(_by_month(h5.get("GLFSLFSA"))), dict(_by_month(h5.get("GLFSPRSA")))
    return {"L": sorted(lf.items()), "U": _by_month(h5.get("GLFSUPSA")),
            "E": _by_month(h5.get("GLFSEPTSA")),
            "N": [(d, lf[d] * (100.0 / pr[d] - 1.0)) for d in sorted(lf) if pr.get(d)]}


@st.cache_data(ttl=DATA_TTL, show_spinner=False)
def fetch_labour_grid() -> dict[str, list[tuple[date, float]]]:
    """The six labour-market charts' series: unemployment, participation and
    emp-pop (RBA H5); the jobs-workers gap; job loss and job switching; the
    monthly employment change and its 3-month mean; and the recession bands."""
    h5 = rba_table("h5")
    emp, lf, vac = (dict(_by_month(h5.get(c))) for c in ("GLFSEPTSA", "GLFSLFSA", "GLFOSVT"))
    gap = [(d, 100.0 * (emp[d] + vac[d] - lf[d]) / lf[d]) for d in sorted(vac)
           if d in emp and lf.get(d)]
    emp_s = sorted(emp.items())
    change = [(d, v - p) for (_, p), (d, v) in zip(emp_s, emp_s[1:])]
    ma3 = [(change[i][0], sum(v for _, v in change[i - 2:i + 1]) / 3.0)
           for i in range(2, len(change))]
    rates = flow_rates(gross_flows())
    out = {"UR": _by_month(h5.get("GLFSURSA")), "PR": _by_month(h5.get("GLFSPRSA")),
           "EPOP": _by_month(h5.get("GLFSEPTPOP")), "JWGAP": gap,
           "JOB_LOSS": rates.get("F_EU", []), "EMP_CHANGE": change, "EMP_CHANGE_3MA": ma3,
           "RECESSION": au_recessions()}
    try:
        out["SWITCHING"] = _by_month(flow_series().get("switching"))
    except Exception:
        out["SWITCHING"] = []
    return out


@st.cache_data(ttl=DATA_TTL, show_spinner="Pulling the Household Spending Indicator…")
def fetch_hsi() -> dict[str, list]:
    """ABS Household Spending Indicator, A$m, current price, seasonally
    adjusted, national, monthly -- the total and every category, as
    `data.common.Observation`s keyed by HSI category code."""
    raw = abs_sdmx.panel("HSI_M,1.6.0", "7..CUR.20.AUS.M", ("CATEGORY",), start="2018")
    return raw


def _observations(rows) -> list[Observation]:
    return [Observation(d, v) for d, v in rows or []]


def fetch_growth_inputs() -> tuple[list[Observation], dict[str, list[Observation]]]:
    """Monthly hours worked (RBA H5, first of the month) and RBA table H1."""
    hours = _observations(_by_month(rba_table("h5").get("GLFMHW")))
    h1 = {k: _observations(v) for k, v in rba_table("h1").items()}
    return hours, h1


def fetch_household_income() -> dict[str, list[Observation]]:
    """RBA table H2 -- real consumption and disposable income, saving ratio --
    with each quarter dated on its first month, as the growth chart steps."""
    from core.growth import quarter_start
    return {k: [Observation(quarter_start(d), v) for d, v in rows]
            for k, rows in rba_table("h2").items()}


def manual_series(name: str) -> list[tuple[date, float]]:
    """A manual series off disk, for the sources with no public feed."""
    try:
        with open(MANUAL_SERIES_PATH, encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError):
        return []
    out = []
    for pair in raw.get(name) or []:
        try:
            out.append((date.fromisoformat(pair[0]), float(pair[1])))
        except (ValueError, TypeError, IndexError):
            continue
    return sorted(out)


def trailing_mean(series: list[tuple[date, float]], window: int) -> list[tuple[date, float]]:
    """Trailing (causal) moving average over `window` consecutive observations;
    the first `window - 1` points take a partial window."""
    if not series or window < 1:
        return []
    vals = [v for _, v in series]
    out = []
    for i in range(len(vals)):
        lo = max(0, i - window + 1)
        out.append((series[i][0], sum(vals[lo:i + 1]) / (i - lo + 1)))
    return out


def data_asof(data: dict) -> date:
    """Newest observation anywhere in a series panel."""
    dates = [s[-1][0] for k, s in data.items() if not k.startswith("_") and s]
    return max(dates) if dates else clock.today()


def capped(series: list[tuple[date, float]], as_of: date) -> list[tuple[date, float]]:
    """A MARKET series cut at the as-of: daily rates and settlements, public on
    the day they are for. Statistics never use this -- they print weeks after
    their reference period; use `published` with their release family."""
    return [(d, v) for d, v in series if d <= as_of]


@st.cache_data(ttl=DATA_TTL, show_spinner=False)
def fetch_lf_release_dates() -> dict[date, date]:
    """Reference month -> the day its Labour Force release came out (ABS
    release pages, Dec 2019 on). The exact half of the publication rules."""
    from nextprint import fetch
    try:
        return fetch.lf_release_dates()
    except Exception:                                           # noqa: BLE001
        return {}



def replaying(as_of: date | None) -> bool:
    """Whether the page is set to a day before today.

    Only then do the release rules decide what shows. At today's as-of the
    copy itself is the proof of publication -- it was read from the source --
    and the rules, which err late by design, would hide a print that is out:
    on 3 Oct 2026 they held back August building approvals (to 10 Oct), the
    August-quarter vacancies and the September-quarter G3 expectations (to
    31 Oct), and every release-day print until its rule's date."""
    return as_of is not None and as_of < clock.today()


def cut_as_of(as_of: date | None) -> date | None:
    """The as-of to hand a cut that applies release rules itself
    (`core.labor.as_published`): None -- no cut -- at today's as-of."""
    return as_of if replaying(as_of) else None


def published(rows, family: str, as_of: date | None) -> list:
    """`rows` cut to what had PRINTED by the as-of, by its release family
    (`core.publication`): a statistic shows from its release day, not from its
    reference date. At today's as-of, everything in the copy whose month has
    begun (`core.publication.begun`)."""
    if not replaying(as_of):
        return pub.begun(rows, as_of)
    return pub.published(rows, family, as_of, fetch_lf_release_dates())


def published_map(data: dict, families, as_of: date | None, default: str | None = None) -> dict:
    if not replaying(as_of):
        pub.published_map(data, families, None, None, default)   # still refuses an unclassified key
        return {k: pub.begun(rows, as_of) for k, rows in data.items()}
    return pub.published_map(data, families, as_of, fetch_lf_release_dates(), default)


# ------------------------------------------------------------------ inflation

@st.cache_data(ttl=DATA_TTL, show_spinner="Pulling ABS CPI workbooks…")
def cpi_series() -> dict:
    """Every CPI series the Inflation tab draws, resolved in one call.

    The hierarchy is resolved here too: the list of expenditure classes that the
    breadth count, the composition stack and the cycle split all count over, so
    all three measure the same basket."""
    idx, order = absmod.cpi_class_indexes()
    contrib, _ = absmod.cpi_contributions()
    sa = absmod.cpi_class_indexes_sa()

    pairs = lambda obs: [(o.date, o.value) for o in obs]
    panel = {k: pairs(v) for k, v in contrib.items()}
    tree = infl.build_tree(order, panel)

    at = infl.latest_common({k: v for k, v in panel.items()}) if panel else None
    flat = {k: dict(v)[at] for k, v in panel.items() if at and at in dict(v)}
    leaves = [n for n in tree.leaves if n in sa]
    classes = {n: pairs(sa[n]) for n in leaves}
    weights = infl.index_point_contributions(classes, flat, at) if at else {}

    qtr = absmod.cpi_quarterly_analytical()
    qtr_yr = absmod.cpi_quarterly_analytical(
        "Percentage Change from Corresponding Quarter of Previous Year")
    mth = absmod.cpi_monthly_analytical()

    return {
        "order": order,
        "children": tree.children,
        "leaves": leaves,
        "contribution": flat,
        "as_at": at,
        "residual": infl.reconciles(tree, flat) if flat else None,
        "classes": classes,
        "weights": weights,
        "n_classes_total": len(sa),
        "trimmed_q": pairs(qtr.get(absmod.TRIMMED_MEAN, [])),
        "trimmed_yr": pairs(qtr_yr.get(absmod.TRIMMED_MEAN, [])),
        "headline_q": pairs(qtr.get(absmod.ALL_GROUPS_SA, [])),
        "monthly_trimmed_yr": pairs(mth.get(absmod.TRIMMED_MEAN, [])),
        "monthly_ex_volatiles_yr": pairs(mth.get(absmod.EX_VOLATILES, [])),
        "period": absmod.latest_release(absmod.CPI_LANDING) or "",
    }


def cpi_published(as_of: date | None) -> dict:
    """`cpi_series` as it stood at the as-of: every quarterly series cut to the
    quarters PRINTED by then (end of the month after the quarter), the monthly
    ones likewise, and `as_at` moved back to the last printed quarter. The
    basket weights are the latest reweight either way -- weights are a
    property of the basket, not a print."""
    cpi = dict(cpi_series())
    q = lambda rows: published(rows or [], pub.CPI_QUARTERLY, as_of)            # noqa: E731
    cpi["classes"] = {k: q(v) for k, v in cpi.get("classes", {}).items()}
    for k in ("trimmed_q", "trimmed_yr", "headline_q"):
        cpi[k] = q(cpi.get(k))
    for k in ("monthly_trimmed_yr", "monthly_ex_volatiles_yr"):
        cpi[k] = published(cpi.get(k) or [], pub.CPI_MONTHLY, as_of)
    at = cpi.get("as_at")
    if at is not None and replaying(as_of) and pub.public_on(pub.CPI_QUARTERLY, at) > as_of:
        cpi["as_at"] = max((d for rows in cpi["classes"].values() for d, _ in rows[-1:]),
                           default=None)
    return cpi


@st.cache_data(ttl=DATA_TTL, show_spinner="Pulling the monthly CPI…")
def fetch_cpi_monthly() -> dict[str, list[tuple[date, float]]]:
    """The complete monthly CPI (ABS data API `CPI` v2.0.0), keyed
    "measure|index|tsest": index levels, % changes and contributions for every
    item in the tree, original and (where the ABS adjusts) seasonally adjusted."""
    raw = abs_sdmx.panel("CPI,2.0.0", "1+2+3+6+7...50.M", ("MEASURE", "INDEX", "TSEST"),
                         start="2024-01")
    return {k: [(o.date, o.value) for o in v] for k, v in raw.items()}


@st.cache_data(ttl=DATA_TTL, show_spinner=False)
def cpi_tree():
    """The CPI expenditure tree, from the ABS's own codelist."""
    from core import cpi_monthly
    return cpi_monthly.tree(abs_sdmx.codelist("CPI", "2.0.0", "CL_CPI_INDEX"))


@st.cache_data(ttl=DATA_TTL, show_spinner=False)
def cpi_weights() -> dict[str, float]:
    """Each CPI item's basket weight (%), the latest annual reweight."""
    raw = abs_sdmx.panel("CPI_WEIGHTS,1.0.0", "1..50.Q", ("INDEX",), start="2020")
    return {k: v[-1].value for k, v in raw.items() if v}


def cpi_monthly_vintage() -> date | None:
    """The newest month the monthly CPI prints, as a vintage stamp."""
    panel = fetch_cpi_monthly()
    rows = panel.get("1|10001|10") or []
    return rows[-1][0] if rows else None


@st.cache_data(ttl=DATA_TTL, show_spinner=False)
def cpi_classification() -> tuple[list, list]:
    """The two editable analytical splits, off disk."""
    return infl.load_classification(str(CLASSIFICATION_PATH))


# ------------------------------------------------------------------ macro

@st.cache_data(ttl=DATA_TTL, show_spinner="Pulling macro indicators…")
def fetch_macro_bundle() -> dict[str, list[tuple[date, float]]]:
    """Raw history for every Macro-tab indicator that has a wired feed, keyed by
    the `core.macro` indicator key. Three keyless sources -- the ABS SDMX data
    API, RBA tables and the labour/CPI fetches above. Never raises."""
    out: dict[str, list[tuple[date, float]]] = {}

    def put(key, rows):
        rows = [(d, v) for d, v in (rows or []) if v is not None]
        if rows:
            out[key] = sorted(rows)

    try:
        lab = abs_series()
        put("unemployment", lab.get("unemployment"))
        put("underemployment", lab.get("underemployment"))
    except Exception:
        pass
    try:
        put("cpi_trimmed_mean", cpi_series().get("trimmed_q"))
    except Exception:
        pass
    put("job_vacancies", rba_table("h5").get("GLFOSVT"))
    put("wpi", rba_table("h4").get("GWPIQP"))
    # RBA republications of three private surveys, and D1's EFS-era credit
    # series (the old DGFACM total froze at the June 2019 changeover).
    put("westpac_mi_sentiment", rba_table("h3").get("GICWMICS"))
    put("nab_business_conditions", rba_table("h3").get("GICNBC"))
    put("mi_inflation_expectations", rba_table("g3").get("GCONEXP"))
    # Growth rates splice without a level break: the old total to June 2019,
    # its EFS-era successor after.
    d1 = rba_table("d1")
    new = d1.get("DGFACNWM") or []
    first_new = new[0][0] if new else None
    put("private_credit", [(d, v) for d, v in d1.get("DGFACM") or []
                           if first_new is None or d < first_new] + new)
    try:
        for k, obs in absmod.housing_series().items():
            put(k, [(o.date, o.value) for o in obs])
    except Exception:
        pass
    for k in abs_sdmx.wired_keys():
        try:
            put(k, abs_sdmx.series_pairs(k))
        except Exception:
            continue

    # A pasted history for any indicator wins outright, keyed "macro:<key>".
    try:
        with open(MANUAL_SERIES_PATH, encoding="utf-8") as fh:
            raw_manual = json.load(fh)
    except (OSError, ValueError):
        raw_manual = {}
    for ind in macromod.INDICATORS:
        pasted = []
        for pair in raw_manual.get(f"macro:{ind.key}") or []:
            try:
                pasted.append((date.fromisoformat(pair[0]), float(pair[1])))
            except (ValueError, TypeError, IndexError):
                continue
        if pasted:
            out[ind.key] = sorted(pasted)
    return out


# ------------------------------------------------------------------ calendar

@st.cache_data(ttl=6 * 3600, show_spinner=False)
def release_dates(today: date) -> tuple:
    """Published release days that replace the calendar's rules (see
    `core.econ_calendar.ExactDates`): the ABS future-release calendar for the
    next six months, and every past Labour Force day the ABS release pages
    still carry. Empty when neither can be read -- the rules then stand."""
    from data import abs_calendar
    out = []
    try:
        future = abs_calendar.future(today)
    except Exception:                                           # noqa: BLE001
        future = {}
    lo = date(today.year, today.month, 1)
    # The last day of the sixth month read, today's month included.
    hi = date(today.year + (today.month + 5) // 12, (today.month + 5) % 12 + 1, 1) - timedelta(days=1)
    names = {"Labour Force": econ_calendar.LABOUR, "Wage Price Index": econ_calendar.WPI,
             "National Accounts (GDP)": econ_calendar.GDP}
    for title, release in names.items():
        if future.get(title):
            out.append(econ_calendar.ExactDates(release, tuple(future[title]), lo, hi))
    if future.get("CPI"):
        # One ABS title for both: the quarterly print comes late in the month
        # after a quarter, every other CPI day is a monthly print.
        quarterly = tuple(d for d in future["CPI"] if d.month in (1, 4, 7, 10) and d.day >= 20)
        monthly = tuple(d for d in future["CPI"] if d not in quarterly)
        out += [econ_calendar.ExactDates(econ_calendar.CPI_Q, quarterly, lo, hi),
                econ_calendar.ExactDates(econ_calendar.CPI_M, monthly, lo, hi)]
    past = sorted(fetch_lf_release_dates().values())
    if past:
        out.append(econ_calendar.ExactDates(econ_calendar.LABOUR, tuple(past),
                                            date(past[0].year, past[0].month, 1),
                                            min(lo - timedelta(days=1), past[-1])))
    return tuple(out)


def next_release(release: str, today: date, horizon_days: int = 200) -> date | None:
    """The next print of a release on or after today: the ABS's own date where
    it has published one, the rule otherwise."""
    return next((e.when for e in econ_calendar.recurring_events(
        today, today + timedelta(days=horizon_days), None, release_dates(today))
        if e.release == release), None)


def next_monthly_cpi(today: date) -> date | None:
    """The next MONTHLY CPI print. A quarter's last month prints on the
    quarterly CPI day, which the calendar files under the quarterly release
    alone, so `next_release(CPI_M)` skipped it: on 11 Oct the monthly panels
    read 25 Nov with September due on 28 Oct."""
    days = [d for d in (next_release(econ_calendar.CPI_M, today),
                        next_release(econ_calendar.CPI_Q, today)) if d]
    return min(days) if days else None


@st.cache_data(ttl=3600, show_spinner=False, max_entries=64)
def fetch_release_research(release: str, when: date, series: tuple[str, ...],
                           backend: str, model: str,
                           timeout: int = RELEASE_RESEARCH_TIMEOUT, retry: int = 0):
    """One consensus search, cached on the exact question (billable, slow)."""
    specs = [release_prep.SPECS[k] for k in series if k in release_prep.SPECS]
    if not specs:
        return release_research.Research(
            release, when, error="Nothing in this report has a spec to price.")
    raw, err = RESEARCH_AGENTS[backend].research(
        release_research.prompt(release, when, specs),
        release_research.SYSTEM, model=model or None, timeout=timeout)
    if err:
        return release_research.Research(release, when, error=err)
    return release_research.parse(raw, release, when, specs)


def playbook_market_level(ctx) -> float | None:
    """The strip's priced level for this meeting, in bp TOWARD the trade's move
    -- the units of points priced -- or None when it is not a clean read or the
    strip prices the other move. The step the Curve tab shows, measured from
    the same spot (a typed override included), or the cumulative move through
    the meeting when the sized contract carries several. The step itself is
    signed (+ hike, - cut); handing it over raw anchored a cut's card at a
    negative level."""
    try:
        sp, M = ctx.path, ctx.M
        if sp is None or not sp.ok:
            return None
        step = sp.step_for(M.meeting.key)
        if step is None or not step.reliable:
            return None
        signed = float(step.cum_bp if M.multi_move else step.step_bp)
        toward = signed * pricing.MOVE_SIGN[M.move_direction]
        return toward if toward >= 0 else None
    except Exception:                                           # noqa: BLE001
        return None


def playbook_anchor_price(ctx, market_level_bp: float | None = None) -> float | None:
    """The following-month IB price consistent with the priced level in play:
    the contract wholly at the new rate, shifted by the gap between the strip's
    own level and the one the card is repriced from."""
    try:
        end = ctx.M.meeting.end
        far = contracts.add_month(date(end.year, end.month, 1))
        price = next((float(q.price) for q in ctx.market.ib_quotes
                      if q.ok and q.month == far), None)
        if price is None:
            return None
        strip = playbook_market_level(ctx)
        if market_level_bp is not None and strip is not None:
            # Both in bp toward the move: more hike priced is a lower price,
            # more cut priced a higher one.
            sign = pricing.MOVE_SIGN[ctx.M.move_direction]
            return price + sign * (strip - market_level_bp) / 100.0
        return price
    except Exception:                                           # noqa: BLE001
        return None


# ------------------------------------------------------------------ refresh

def refresh_all_sources() -> None:
    """Both layers, or nothing actually refetches: the Streamlit memo in front,
    the disk cache and the in-process table memo behind it."""
    for fn in (fetch_ib, fetch_ir, fetch_rba_table, rba_spot, bbsw_history,
               cash_rate_history, cash_target_history, kill_series_history,
               policy_changes, abs_series, rba_table, gross_flows, cpi_series,
               cpi_classification, flow_series, fetch_macro_bundle):
        fn.clear()
    for fn in (fetch_release_research,):
        fn.clear()
    for extra in _EXTRA_CLEARS:
        extra()
    rba._table_memo.cache_clear()
    absmod.clear_release_memo()
    datacache.clear()


#: Cached fetches registered by later modules (growth, SMP, labour panels...),
#: so one refresh clears them too without this module importing each of them.
_EXTRA_CLEARS: list = []


def register_refresh(fn) -> None:
    if fn not in _EXTRA_CLEARS:
        _EXTRA_CLEARS.append(fn)


# ------------------------------------------------------------------ the Board

@st.cache_data(ttl=60 * 60 * 6, show_spinner="Reading the Monetary Policy Board…")
def fetch_board() -> list:
    """The Board as rba.gov.au lists it today: name, seat, since, portrait."""
    from data import rba_board
    try:
        return rba_board.members()
    except Exception:                                           # noqa: BLE001
        return []


@st.cache_data(ttl=60 * 60 * 24 * 7, show_spinner="Fetching Board portraits…")
def fetch_board_avatars(names: tuple[str, ...]) -> dict[str, str]:
    import base64

    from data import rba_board
    try:
        pngs = rba_board.photos(names)
    except Exception:                                           # noqa: BLE001
        return {}
    return {name: "data:image/png;base64," + base64.b64encode(png).decode("ascii")
            for name, png in pngs.items()}


@st.cache_data(ttl=60 * 60 * 6, show_spinner="Reading the Board's decision statements…")
def fetch_board_votes(today: date) -> list:
    """Every Monetary Policy Board decision to `today` with its published,
    unattributed vote split."""
    from data import rba_decisions
    try:
        return rba_decisions.history(today)
    except Exception:                                           # noqa: BLE001
        return []


for _fn in (fetch_board, fetch_board_avatars, fetch_board_votes):
    register_refresh(_fn.clear)


@st.cache_data(ttl=6 * 3600, show_spinner="Reading the Statement on Monetary Policy…")
def fetch_smp_rounds(as_of: date, released: tuple) -> list:
    """The latest two Statement forecast rounds published before `as_of`."""
    from data import rba_smp
    return rba_smp.rounds_before(as_of, 2, dict(released))


register_refresh(fetch_smp_rounds.clear)


# ------------------------------------------------------- ASX settlements kept

def contract_settlements(kind: str, symbol: str) -> list[tuple[date, float]]:
    """One contract's daily settlements as the app has filed them (not cached:
    the file is local, small, and grows while the app runs)."""
    from data import asx_snapshots
    return asx_snapshots.history(kind, symbol)


def settlement_coverage(kind: str) -> tuple[date | None, int]:
    from data import asx_snapshots
    return asx_snapshots.coverage(kind)


def settlement_missed(kind: str, today: date) -> list[date]:
    """Trading days since the first kept one with no settlement kept, through
    the last day whose settlement should be out (today's may not be yet)."""
    from core.holidays import is_business_day
    from data import asx_snapshots
    last = today - timedelta(days=1)
    while not is_business_day(last):
        last -= timedelta(days=1)
    return [d for d in asx_snapshots.missing_days(kind, last)]


#: How often the server re-reads both strips while it runs, page open or not.
#: ASX posts one settlement a day, so a read only has to land once between
#: one posting and the next; half-hourly is a few tiny requests a day.
KEEP_EVERY_S = 30 * 60


def _keep_loop(every: float = KEEP_EVERY_S) -> None:
    import time
    while True:
        for kind in ("ib", "ir"):
            try:
                asx.fetch_strip_cached(kind)       # files any new settlement
            except Exception:                      # never let the keeper die
                pass
        time.sleep(every)


@st.cache_resource(show_spinner=False)
def settlement_keeper():
    """Start, once per server process, the thread that keeps each day's ASX
    settlements while the app is up -- so a day is kept whenever the server
    runs, not only when a page is open on it. Ingestion stays inside the app:
    no OS scheduler, no separate script. Off under tests (`PYTEST_CURRENT_TEST`)
    and with `RBA_NO_KEEPER` set."""
    import os
    import threading
    if os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("RBA_NO_KEEPER"):
        return None
    t = threading.Thread(target=_keep_loop, name="asx-settlement-keeper", daemon=True)
    t.start()
    return t


def settlement_quotes(kind: str, until: date | None = None) -> dict[date, list]:
    """Every kept settlement day as that day's strip of quotes, for the
    meeting-spread history (not cached, as `contract_settlements`)."""
    from data import asx_snapshots
    return asx_snapshots.quotes_by_day(kind, until)


@st.cache_data(ttl=600, show_spinner="Reading the Labour Force and the surveys…")
def fetch_nextprint_data() -> dict:
    """Everything the next-print model reads (`nextprint.fetch.load_all`),
    held ten minutes so a rerun of the Analysis tab does not re-parse it."""
    from nextprint import fetch
    return fetch.load_all()


register_refresh(fetch_nextprint_data.clear)


register_refresh(fetch_lf_release_dates.clear)


def macro_published(as_of: date | None) -> dict[str, list[tuple[date, float]]]:
    """The Macro bundle cut to what each row's release had printed by the
    as-of (`core.macro.RELEASE`)."""
    return published_map(fetch_macro_bundle(), macromod.RELEASE, as_of)
