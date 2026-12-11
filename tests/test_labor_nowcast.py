"""The provisional-month nowcast of the Australian labour dashboard.

What these pin, in order of how quietly each could go wrong:

* a nowcast never touches a printed value -- not a dot, not a heatmap cell,
  not a vote -- it only fills what has not printed;
* it never reads a print published after the as-of, and a quarterly survey's
  carried months print with the survey, not months later;
* the gate: no month is pencilled in before the Labour Force has printed it,
  and a discontinued row (job switching) is neither waited on nor estimated;
* a quarterly survey is fit survey to survey, and a carried month is the
  survey before it, exactly;
* the provisional month's diffusion share is exactly the printed votes plus
  each estimate's EXPECTED vote, and the channel split still adds up to it;
* the model finds what is planted in synthetic data (a reversal in the own
  change, a loading on the breadth) and the replay scores it out of sample;
* every chart marks an estimate as one, and the method card renders.
"""

from __future__ import annotations

import random
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import labor
from core import labor_nowcast as ln
from ui import charts
from ui.sources import _quarter_fill
from ui.theme import DARK, LIGHT

NOV, OCT, SEP, AUG, JUN = (date(2026, m, 1) for m in (11, 10, 9, 8, 6))
#: Waiting on in November: NAB conditions (monthly) and the November vacancy
#: survey (two quarterly rows).
LATE_MONTHLY = ("nab_cond",)
LATE_QUARTERLY = ("vac", "vu")
LATE = LATE_MONTHLY + LATE_QUARTERLY
LATE_CODES = {c for k in LATE for c in labor.BY_KEY[k].series}
SERIES_CODES = {c for ind in labor.INDICATORS for c in ind.series}
#: Denominators that are no indicator's own series move flat, so a share moves
#: with its numerator alone (EMP is both, and moves).
FLAT = {ind.denominator for ind in labor.INDICATORS if ind.denominator} - SERIES_CODES
#: Each numerator code's direction: +1 rises when the market tightens.
DIRECTION = {c: ind.direction for ind in labor.INDICATORS for c in ind.series}
SWITCH_END = date(2026, 2, 1)


def _months(start: date, end: date) -> list[date]:
    out, m = [], start
    while m <= end:
        out.append(m)
        m = labor.month_after(m)
    return out


def panel(end: date = NOV, late_end: date = OCT, survey_end: date = AUG,
          wpi_end: date = SEP, seed: int = 7, own: float = -0.5,
          load: float = 0.3) -> dict[str, list[tuple[date, float]]]:
    """Every dashboard code from 2000, driven by one common tightening factor,
    shaped as `ui.sources.fetch_labor_series` hands it over: monthly series
    monthly, each quarterly survey on its survey months and carried across
    the two after, no further than `end`.

    A printed code moves by its direction times the factor (a quarterly one by
    the factor summed over its quarter), plus noise, so the breadth of the
    printed indicators reads the factor. A late code's change is `own` times
    its last change plus `load` times the factor -- the structure the nowcast
    should recover. NAB conditions stops at `late_end`, the vacancy survey at
    `survey_end`, the WPI at `wpi_end`, and job switching for good in Feb 2026."""
    rng = random.Random(seed)
    months = _months(date(2000, 1, 1), end)
    factor = {m: rng.gauss(0.0, 1.0) for m in months}
    phase = labor.CODE_QUARTER
    data: dict[str, list[tuple[date, float]]] = {}
    for code in labor.required_codes():
        if code in FLAT:
            data[code] = [(m, 1000.0) for m in months]
            continue
        sign = DIRECTION[code]
        late = code in LATE_CODES
        level, last, rows = 400.0, 0.0, []
        if code in phase:
            stop = {"WPI": wpi_end, "SWITCH": SWITCH_END}.get(code, survey_end)
            surveys = [m for m in months if (m.month - 1) % 3 + 1 == phase[code] and m <= stop]
            for m in surveys:
                qf = sum(factor.get(labor._months_before(m, k), 0.0) for k in range(3))
                if late:
                    last = own * last + load * sign * qf + rng.gauss(0.0, 0.5)
                else:
                    last = sign * qf + rng.gauss(0.0, 0.5)
                level += last
                rows.append((m, level))
            data[code] = [(d, v) for d, v in _quarter_fill(rows) if d <= end]
            continue
        for m in months:
            if late and m > late_end:
                break
            if late:
                last = own * last + load * sign * factor[m] + rng.gauss(0.0, 0.5)
            else:
                last = sign * factor[m] + rng.gauss(0.0, 0.5)
            level += last
            rows.append((m, level))
        data[code] = rows
    return data


@pytest.fixture(scope="module")
def data():
    return panel()


@pytest.fixture(scope="module")
def nowcast(data):
    return ln.nowcast(data)


# ------------------------------------------------------------------ the vote

def test_an_estimate_with_no_expected_move_votes_a_half():
    assert ln.expected_vote(0.0, 0.2) == pytest.approx(0.5)
    assert ln.expected_vote(0.0, 0.2, quantum=0.1) == pytest.approx(0.5)


def test_the_vote_rises_with_the_expected_move_and_stays_a_probability():
    votes = [ln.expected_vote(m, 0.1, 0.1) for m in (-0.3, -0.1, 0.0, 0.1, 0.3)]
    assert votes == sorted(votes)
    assert all(0.0 <= v <= 1.0 for v in votes)


def test_a_tie_inside_the_published_precision_counts_half():
    """Expected half-way between two grid points, a 0.1-quoted rate is as likely
    to print unchanged as to move: a wide quantum pulls the vote toward a half."""
    sharp = ln.expected_vote(0.04, 0.05, quantum=0.0)
    tied = ln.expected_vote(0.04, 0.05, quantum=0.1)
    assert abs(tied - 0.5) < abs(sharp - 0.5)


def test_a_certain_move_votes_like_a_print():
    assert ln.expected_vote(0.3, 0.0, 0.1) == 1.0
    assert ln.expected_vote(-0.3, 0.0, 0.1) == 0.0
    assert ln.expected_vote(0.02, 0.0, 0.1) == 0.5


# ------------------------------------------------------------------ the gate

def test_the_month_past_the_gate_is_nowcast(nowcast):
    assert nowcast.months == (NOV,)
    assert set(nowcast.keys()) == set(LATE)
    # 22 indicators, job switching discontinued: 21 live, 18 printed.
    assert nowcast.printed == 18 and nowcast.total == 21


def test_no_month_is_pencilled_in_before_the_labour_force(data):
    """Before the Labour Force only the surveys printed in the month (NAB
    capacity, Westpac-MI) and the carried WPI have it: three of 21."""
    early = {"NAB_CAP", "SENT", "WPI"}
    cut = {c: [(d, v) for d, v in rows if c in early or d <= OCT] for c, rows in data.items()}
    assert ln.nowcast(cut) is None


def test_a_complete_month_needs_no_nowcast():
    assert ln.nowcast(panel(late_end=NOV, survey_end=NOV)) is None


def test_the_gate_is_a_share_of_the_live_indicators(data):
    assert ln.nowcast(data, gate=0.9) is None
    assert ln.nowcast(data, gate=0.8) is not None


def test_a_discontinued_row_is_neither_waited_on_nor_estimated(data, nowcast):
    assert [i.key for i in labor.discontinued(data)] == ["switch"]
    assert "switch" not in labor.gating_months(data)
    assert "switch" not in nowcast.keys() and "switch" not in nowcast.fits
    assert labor.complete_month(data) == OCT


# --------------------------------------------------------------- freshness
# (Carried months printing with their survey: tests/test_labor.py.)

def test_an_estimate_never_reads_a_print_after_the_as_of():
    """As of 5 Jan 2027 the November vacancy survey has not printed (late rule
    31 Jan), so it is estimated -- and rewriting that unprinted survey moves
    nothing, while the printed months still drive the estimate."""
    as_of = date(2027, 1, 5)
    full = panel(late_end=NOV, survey_end=NOV)
    survey = {c for k in LATE_QUARTERLY for c in labor.BY_KEY[k].series}
    moved = {c: [(d, v + (5.0 if c in survey and d >= NOV else 0.0)) for d, v in rows]
             for c, rows in full.items()}
    a = ln.nowcast(labor.as_published(full, as_of, {}))
    b = ln.nowcast(labor.as_published(moved, as_of, {}))
    assert a.month == NOV and {"vac", "vu"} <= set(a.keys())
    for key in a.keys():
        assert a.estimate(key, NOV) == b.estimate(key, NOV), key
    cut = labor.as_published(full, as_of, {})
    assert max(d for d, _ in cut["VAC_LF"]) == OCT


# --------------------------------------------------------------- the model

def test_the_fit_recovers_a_planted_reversal_and_breadth_loading(nowcast):
    for key in LATE:
        fit = nowcast.fits[key]
        assert fit.step == labor.BY_KEY[key].step
        tol = 0.12 if fit.step == 1 else 0.2       # ~100 surveys, not ~320 months
        assert fit.own == pytest.approx(-0.5, abs=tol), key
        # Signed: a tightening breadth lifts a +1 series and lowers a -1 one.
        assert fit.breadth * labor.BY_KEY[key].direction > 0, key


def test_the_estimate_is_the_last_print_plus_the_fitted_change(data, nowcast):
    for key in LATE:
        est = nowcast.estimate(key, NOV)
        last = labor.transform(labor.BY_KEY[key], data)[-1]
        assert last[0] == OCT
        assert est.value == pytest.approx(last[1] + est.change)
        assert est.change_sd == pytest.approx(nowcast.fits[key].sd)
        assert not est.carried


def test_a_quarterly_survey_is_estimated_from_the_survey_before(data, nowcast):
    """November's vacancy estimate starts from August's survey -- what the
    dashboard carried into September and October -- plus a quarter's change."""
    fit = nowcast.fits["vac"]
    rows = dict(labor.transform(labor.BY_KEY["vac"], data))
    assert rows[OCT] == rows[SEP] == rows[AUG]
    est = nowcast.estimate("vac", NOV)
    assert fit.step == 3 and fit.n >= ln.MIN_FIT_ROWS[3]
    assert est.value == pytest.approx(rows[AUG] + est.change)


def test_the_fit_never_reads_the_month_it_estimates(data):
    """Rewriting the provisional month's printed values moves the breadth, and
    so the estimate, but not a single fitted coefficient."""
    shifted = {c: [(d, v + (50.0 if d == NOV else 0.0)) for d, v in rows]
               for c, rows in data.items()}
    a, b = ln.nowcast(data), ln.nowcast(shifted)
    for key in LATE:
        assert a.fits[key] == b.fits[key]
    assert a.breadth[NOV] != b.breadth[NOV]


def test_a_two_month_edge_estimates_both_and_compounds_the_error():
    nc = ln.nowcast(panel(late_end=SEP))
    assert nc.months == (OCT, NOV)
    oct_, nov = nc.estimate("nab_cond", OCT), nc.estimate("nab_cond", NOV)
    assert nov.value == pytest.approx(oct_.value + nov.change)
    assert nov.level_sd > oct_.level_sd
    assert nov.change_sd > oct_.change_sd     # last month's change is itself estimated


def test_a_carried_month_is_the_survey_before_it():
    """The WPI's September quarter holds September and October back: September
    is estimated, October is September carried -- the same value, no move, a
    tie on the month and the same error -- exactly as the dashboard will carry
    the print."""
    nc = ln.nowcast(panel(end=OCT, late_end=OCT, survey_end=AUG, wpi_end=JUN))
    assert nc.months == (SEP, OCT)
    sep, oct_ = nc.estimate("wpi", SEP), nc.estimate("wpi", OCT)
    assert not sep.carried and oct_.carried
    assert oct_.value == sep.value and oct_.change == 0.0
    assert oct_.vote_change() == 0.5 and oct_.level_sd == sep.level_sd
    assert nc.keys(OCT) == ["wpi"] and nc.modelled(OCT) == [] and nc.modelled(SEP) == ["wpi"]


def test_the_expected_percentile_is_smooth_across_a_tie_cluster():
    """On a 0.1 grid the percentile of a point estimate jumps as it crosses a
    rounding edge; the expectation over the prints does not."""
    pool = [round(2.0 + 0.1 * (i % 6), 1) for i in range(300)]

    def pct(value: float) -> float:
        return ln.Estimate("vac", NOV, value, 0.0, 0.1, 0.1, 0.1, +1).percentile(pool)

    below, above = pct(2.249), pct(2.251)
    assert abs(above - below) < 1.0
    assert labor.percentile_rank(pool + [2.3], 2.3) - labor.percentile_rank(pool + [2.2], 2.2) > 10


# ----------------------------------------------- printed values stay printed

def test_printed_readings_are_untouched(data, nowcast):
    full = labor.through_month(data, NOV)
    plain = {r.indicator.key: r for r in labor.dashboard(full)}
    pencilled = {r.indicator.key: r for r in labor.dashboard(full, nowcast=nowcast)}
    for key, r in pencilled.items():
        if key in LATE:
            assert r.estimated and r.as_of == NOV and r.pct_band is not None
            lo, hi = r.pct_band
            assert lo <= r.current_pct <= hi
        else:
            assert not r.estimated
            assert (r.current_pct, r.year_ago_pct, r.as_of) == \
                (plain[key].current_pct, plain[key].year_ago_pct, plain[key].as_of)


def test_printed_heatmap_cells_are_untouched(data, nowcast):
    plain, pencilled = labor.heatmap(data), labor.heatmap(data, nowcast=nowcast)
    for a, b in zip(plain.rows, pencilled.rows):
        for ca, cb in zip(a.cells, b.cells):
            if ca.pct is not None:
                assert (cb.pct, cb.estimated) == (ca.pct, False)
            elif cb.estimated:
                assert a.indicator.key in LATE and cb.month == NOV and cb.band


# ------------------------------------------------------- the diffusion index

def test_the_provisional_share_counts_each_estimates_expected_vote(data, nowcast):
    full = labor.through_month(data, NOV)
    when, mom, yoy = labor._monthly_votes(full, 12, None, nowcast)[-1]
    assert when == NOV and len(mom) == 21
    for key in LATE:
        est = nowcast.estimate(key, NOV)
        prior = labor._monthly(labor.transform(labor.BY_KEY[key], full, 12))
        assert mom[key] == pytest.approx(est.vote_change())
        assert yoy[key] == pytest.approx(est.vote_against(prior[date(2025, 11, 1)]))
    for key in set(mom) - set(LATE):
        assert mom[key] in (0.0, 0.5, 1.0)


def test_only_the_provisional_month_is_flagged(data, nowcast):
    points = labor.diffusion(labor.through_month(data, NOV), nowcast=nowcast)
    assert points[-1].when == NOV and points[-1].provisional
    assert not any(p.provisional for p in points[:-1])


def test_the_channel_split_still_adds_up_to_the_headline(data, nowcast):
    full = labor.through_month(data, NOV)
    for basis in labor.DIFFUSION_BASES:
        pt = labor.channel_contributions(full, basis=basis, nowcast=nowcast)[-1]
        assert pt.provisional
        assert sum(pt.contribution.values()) == pytest.approx(pt.share - 50.0)
        assert pt.components["vac"].estimated == (False, False, True)
        assert pt.components["ur"].estimated == (False, False, False)


# --------------------------------------------------------------- the replay

def test_the_replay_beats_no_change_on_a_planted_structure(data):
    record = ln.backtest(data, LATE, start=date(2012, 1, 1))
    assert record is not None and record.months > 100
    for score in record.scores:
        assert score.gain > 0.05, score.key
        assert score.brier < score.brier_no_change, score.key
    by_key = {s.key: s for s in record.scores}
    # A quarterly survey is only ever estimated in its survey months.
    assert by_key["vac"].n < by_key["nab_cond"].n / 2
    model, printed_only, _ = record.headline["yoy"]
    assert model < printed_only


def test_a_quarterly_replay_tests_only_its_survey_months(data):
    record = ln.backtest(data, ("wpi",), start=date(2012, 1, 1))
    assert record is not None
    assert record.start.month % 3 == 0 and record.end.month % 3 == 0


# ------------------------------------------------------------------ charts

@pytest.mark.parametrize("p", [LIGHT, DARK])
def test_the_dot_chart_draws_estimates_in_pencil(data, nowcast, p):
    readings = labor.dashboard(labor.through_month(data, NOV), nowcast=nowcast)
    spec = charts.labor_slack(readings, p, awaiting={"vac": "Job Vacancies, ≈ Wed 06 Jan"}
                              ).to_dict()
    marks = [layer.get("mark", {}) for layer in spec["layer"]]
    rings = [m for m in marks if isinstance(m, dict) and m.get("strokeDash") == charts.NOWCAST_DASH]
    assert len(rings) == 1 and rings[0]["filled"] is False


def test_the_heatmap_pencils_only_the_estimated_cells(data, nowcast):
    html = charts.labor_slack_heatmap(labor.heatmap(data, nowcast=nowcast), LIGHT)
    assert html.count("class='c est'") == len(LATE)
    assert "dashed = nowcast" in html
    assert "class='c est'" not in charts.labor_slack_heatmap(labor.heatmap(data), LIGHT)


def test_the_heatmaps_scroll_inside_their_column(data):
    """Both wide grids sit in the `.fomc-scroll` wrapper, so on a narrow
    column they scroll rather than spill under the rail."""
    html = charts.labor_slack_heatmap(labor.heatmap(data), LIGHT)
    assert html.startswith("<div class='fomc-scroll'><table class='fomc-slackmap'>")
    quarters = [date(2024 + i // 4, 3 * (i % 4) + 1, 1) for i in range(8)]
    table = charts.wpi_heatmap_table({"7|TOT": [(q, 3.0 + 0.1 * i) for i, q in enumerate(quarters)]},
                                     {}, LIGHT)
    assert table.startswith("<div class='fomc-scroll'><table class='fomc-heatmap'>")
    assert "</table></div>" in table


def test_the_channel_bars_hatch_the_provisional_month(data, nowcast):
    pts = labor.channel_contributions(labor.through_month(data, NOV), nowcast=nowcast)
    fig = charts.labor_channels(pts, LIGHT)
    bars = [t for t in fig.data if t.type == "bar"]
    assert all(t.marker.pattern.shape[-1] == "/" for t in bars)
    assert all(set(t.marker.pattern.shape[:-1]) == {""} for t in bars)
    dashes = [t.line.dash for t in fig.data if t.type == "scatter"]
    assert dashes == ["solid", "dot"]


def test_the_diffusion_line_runs_dotted_into_the_provisional_month(data, nowcast):
    points = labor.diffusion(labor.through_month(data, NOV), nowcast=nowcast)
    spec = charts.labor_diffusion(points, LIGHT).to_dict()
    dotted = [layer for layer in spec["layer"]
              if isinstance(layer.get("mark"), dict)
              and layer["mark"].get("strokeDash") == charts.NOWCAST_DASH]
    assert len(dotted) == 1


def test_no_nowcast_leaves_every_chart_as_it_was(data):
    full = labor.through_month(data, OCT)
    spec = charts.labor_slack(labor.dashboard(full), LIGHT).to_dict()
    assert not any(isinstance(layer.get("mark"), dict)
                   and layer["mark"].get("strokeDash") == charts.NOWCAST_DASH
                   for layer in spec["layer"])
    fig = charts.labor_channels(labor.channel_contributions(full), LIGHT)
    assert [t.line.dash for t in fig.data if t.type == "scatter"] == ["solid"]


# ------------------------------------------------------------------ the tab

def test_the_method_card_renders(data, nowcast, monkeypatch):
    """Run bare (no Streamlit server): every call is a no-op, so this catches
    a broken name or a bad format string, not the layout."""
    from ui import labour_panels as tab
    from ui import sources

    monkeypatch.setattr(sources, "labour_nowcast_backtest",
                        lambda as_of, window, keys: ln.backtest(data, keys,
                                                                start=date(2020, 1, 1)))
    full = labor.through_month(data, NOV)
    readings = labor.dashboard(full, nowcast=nowcast)
    awaiting = tab._awaiting(nowcast)
    ctx = SimpleNamespace(P=LIGHT, as_of=date(2026, 12, 20))
    tab._nowcast_card(ctx, nowcast, readings, full, 12, awaiting)
    assert awaiting["vac"].startswith("Job Vacancies, ≈ ")
    assert awaiting["nab_cond"].startswith("NAB survey, ≈ ")
    assert tab._awaiting(None) == {}


def test_the_method_card_renders_a_carried_month(monkeypatch):
    from ui import labour_panels as tab
    from ui import sources

    data = panel(end=OCT, late_end=OCT, survey_end=AUG, wpi_end=JUN)
    nc = ln.nowcast(data)
    monkeypatch.setattr(sources, "labour_nowcast_backtest",
                        lambda as_of, window, keys: ln.backtest(data, keys,
                                                                start=date(2020, 1, 1)))
    full = labor.through_month(data, OCT)
    tab._nowcast_card(SimpleNamespace(P=DARK, as_of=date(2026, 11, 15)), nc,
                      labor.dashboard(full, nowcast=nc), full, 12, tab._awaiting(nc))
    # A carried month waits on the release of the survey it carries.
    assert tab._due(labor.BY_KEY["wpi"], OCT) == tab._due(labor.BY_KEY["wpi"], SEP)


def test_a_carried_month_waits_on_the_labour_force_not_its_survey(data):
    """November's WPI is September's survey carried, and the carry reaches
    November when the Labour Force prints it: the board must not send the
    reader to a WPI release that came out weeks ago."""
    from ui import labour_panels as tab

    cut = labor.through_month(data, OCT)
    labels = [label for label, _, _ in tab._waiting_on(cut, OCT, 12, NOV, LIGHT)]
    assert not any(label.startswith(labor.BY_KEY["wpi"].release) for label in labels)
    # Gross flows and duration print with the Labour Force from April 2026 data.
    nxt = labor.month_after(OCT)
    lf = sum(labor.BY_KEY[k].lag_for(nxt) == labor.LAG_LABOUR_FORCE
             for k in labor.gating_months(cut))
    assert f"{labor.RELEASE_NAMES[labor.LAG_LABOUR_FORCE]} ×{lf + 1}" in labels
    # November's vacancy survey is a survey month: it still waits on its own release.
    assert any(label.startswith(labor.BY_KEY["vac"].release) for label in labels)


def test_published_precision_sets_the_decimals():
    from ui import labour_panels as tab
    assert tab._decimals(0.1) == 1 and tab._decimals(0.01) == 2 and tab._decimals(0.0) == 2
    assert tab._decimals(1.0) == 1      # a whole-number series still shows one decimal


def test_a_replay_never_shows_a_due_date_behind_its_as_of():
    """The replay cut waits for the release rule's certain date, so a typical
    date already past (WPI ≈ 17 Nov, replaying 25 Nov) gives way to it."""
    from ui import labour_panels as tab
    wpi = labor.BY_KEY["wpi"]
    assert tab._due(wpi, date(2026, 9, 1)) == date(2026, 11, 17)          # live: typical
    assert tab._due(wpi, date(2026, 9, 1), date(2026, 11, 25)) > date(2026, 11, 25)


def test_the_board_takes_the_abs_scheduled_day_over_the_typical_lag(data):
    """November's Labour Force typically lands 48 days on, a Saturday; the ABS
    has scheduled it for Thursday 17 Dec, and the board says so. A scheduled
    print far from the typical day belongs to another month and is ignored."""
    from ui import labour_panels as tab
    cut = labor.through_month(data, OCT)
    lf = labor.RELEASE_NAMES[labor.LAG_LABOUR_FORCE]

    def shown(scheduled):
        rows = tab._waiting_on(cut, OCT, 12, NOV, LIGHT, scheduled)
        return next(v for label, v, _ in rows if label.startswith(lf))

    assert shown(None) == "≈ Sat 19 Dec"
    assert shown({lf: date(2026, 12, 17)}) == "≈ Thu 17 Dec"
    assert shown({lf: date(2027, 1, 21)}) == "≈ Sat 19 Dec"
