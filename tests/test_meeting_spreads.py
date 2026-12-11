"""The meeting-spread matrix: arithmetic, all three node sets, history off the
kept settlements, and what it refuses to do.

Ported from the US app's tests onto the Australian instruments. The strip is
a hand-made 2027 ladder (cash 3.60, then Feb +5, Mar +20, May +7, Jun +8bp),
and the IB and IR quotes are built to be consistent with it, so the IB split
telescopes to the bp and the IR one leaves exactly its basis.
"""

from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import bbsw
from core import meeting_spreads as ms
from core import rba_calendar
from core.contracts import month_code
from core.rba_calendar import Meeting
from core.strip import MeetingStep, StripPath, decompose
from data.asx import Quote
from ui.theme import LIGHT

AS_OF = date(2027, 1, 11)
SPOT = 3.60
RATES = [3.65, 3.85, 3.92, 4.00]
MEETINGS = [Meeting(date(2027, 2, 8), date(2027, 2, 9), True),
            Meeting(date(2027, 3, 22), date(2027, 3, 23), True),
            Meeting(date(2027, 5, 3), date(2027, 5, 4), True),
            Meeting(date(2027, 6, 21), date(2027, 6, 22), True)]


def _ib_rates(spot=SPOT, r=RATES) -> dict[date, float]:
    """Each IB month's simple average under the ladder, decisions effective
    the day after: Feb 10 (19 of 28 days), Mar 24 (8 of 31), May 5 (27 of 31),
    Jun 23 (8 of 30)."""
    return {date(2027, 1, 1): spot,
            date(2027, 2, 1): (spot * 9 + r[0] * 19) / 28,
            date(2027, 3, 1): (r[0] * 23 + r[1] * 8) / 31,
            date(2027, 4, 1): r[1],
            date(2027, 5, 1): (r[1] * 4 + r[2] * 27) / 31,
            date(2027, 6, 1): (r[2] * 22 + r[3] * 8) / 30,
            date(2027, 7, 1): r[3]}


def ib_quotes(day=AS_OF, rates=None) -> list[Quote]:
    return [Quote(month=m, symbol=f"IB{month_code(m)}{m.year}", price=100 - v, asof=day,
                  kind="ib") for m, v in (rates or _ib_rates()).items()]


def path() -> StripPath:
    return decompose(MEETINGS, ib_quotes(), SPOT, 25.0, as_of=AS_OF)


def ir_quotes(h7=3.95, m7=4.12) -> list[Quote]:
    return [Quote(month=date(2027, 3, 1), symbol="IRH2027", price=100 - h7, asof=AS_OF,
                  kind="ir"),
            Quote(month=date(2027, 6, 1), symbol="IRM2027", price=100 - m7, asof=AS_OF,
                  kind="ir")]


def _mx() -> ms.SpreadMatrix:
    return ms.from_strip(path())


def _step(y, m, d, r_after, code, spot=SPOT, reliable=True) -> MeetingStep:
    return MeetingStep(
        meeting=Meeting(date(y, m, d - 1), date(y, m, d), True), month=date(y, m, 1),
        code=code, source="blend", days_in_month=30, days_before=10, days_after=20,
        implied_month_rate=r_after, r_before=spot, r_after=r_after, step_bp=0.0,
        cum_bp=(r_after - spot) * 100, prob=0.0, stale=not reliable)


# ---------------------------------------------------------------- the strip

def test_the_hand_made_strip_solves_to_the_ladder():
    p = path()
    assert [round(s.r_after, 6) for s in p.steps] == RATES
    assert [s.code for s in p.steps] == ["IBG7", "IBH7", "IBK7", "IBM7"]


# ---------------------------------------------------------------- arithmetic

def test_a_cell_is_the_column_rate_less_the_row_rate_in_basis_points():
    mx = _mx()
    assert mx.bp(0, 1) == pytest.approx(5.0)
    assert mx.bp(1, 2) == pytest.approx(20.0)
    assert mx.bp(0, 4) == pytest.approx(40.0)


def test_the_grid_is_antisymmetric_with_a_zero_diagonal():
    mx = _mx()
    for i in range(len(mx.nodes)):
        assert mx.bp(i, i) == 0.0
        for j in range(len(mx.nodes)):
            assert mx.bp(i, j) == pytest.approx(-mx.bp(j, i))


def test_spot_is_the_first_node_on_every_axis():
    p = path()
    cv = bbsw.analyse(ir_quotes(), p, MEETINGS, 25.0, as_of=AS_OF)
    for mx in (ms.from_strip(p), ms.from_ib(ib_quotes(), SPOT, p), ms.from_bills(cv, SPOT, path=p)):
        assert mx.nodes[0].is_spot and mx.nodes[0].rate == SPOT
        assert not any(n.is_spot for n in mx.priced)


def test_the_end_move_always_equals_the_ladders_total_priced_move():
    p = path()
    assert ms.from_strip(p).end_move == pytest.approx(p.total_bp)


def test_a_stale_contract_stays_on_the_grid_but_sets_no_extreme():
    steps = [_step(2027, 2, 9, 3.65, "IBG7"), _step(2027, 3, 23, 3.85, "IBH7"),
             _step(2027, 5, 4, 9.99, "IBK7", reliable=False)]
    mx = ms.from_strip(StripPath(SPOT, 25.0, steps))
    assert not mx.priced[-1].reliable
    assert mx.peak.rate == pytest.approx(3.85)
    assert mx.end_move == pytest.approx(25.0)
    assert mx.bp(0, 3) == pytest.approx((9.99 - SPOT) * 100)


@pytest.mark.parametrize("count, want", [(2, 3), (4, 5), (99, 5), (None, 5)])
def test_head_keeps_spot_plus_the_nearest_forwards(count, want):
    assert len(_mx().head(count).nodes) == want


def test_head_keeps_the_moves_so_a_cut_grid_still_attributes():
    assert [c.label for c in _mx().head(2).contributions(0, 2)] == ["Feb 27", "Mar 27"]


def test_an_unsolved_strip_yields_a_matrix_that_knows_it_is_empty():
    mx = ms.from_strip(StripPath(spot=SPOT, size=25.0, steps=[], error="no quotes"))
    assert not mx.ok and mx.priced == []
    assert mx.first_spread is None and mx.end_move is None and mx.extreme_bp == 0.0


# ------------------------------------------------------------ meeting axis

def test_a_meeting_spread_is_exactly_the_moves_between_its_legs():
    """Each meeting leg is the RBA-dated OIS forward after a decision, so a
    spread telescopes into the steps between them: nothing left over."""
    mx = _mx()
    parts = mx.contributions(1, 4)
    assert [c.label for c in parts] == ["Mar 27", "May 27", "Jun 27"]
    assert [c.bp for c in parts] == pytest.approx([20.0, 7.0, 8.0])
    assert sum(c.share for c in parts) == pytest.approx(1.0)
    assert not any(c.residual for c in parts)


def test_per_meeting_on_the_meeting_axis_is_the_spread_over_the_meetings_between():
    mx = _mx()
    assert [n.meetings_in for n in mx.nodes] == [0, 1, 2, 3, 4]
    assert mx.meetings_covered(1, 4) == 3
    assert mx.per_meeting(1, 4) == pytest.approx(35.0 / 3, abs=1e-4)
    assert mx.per_meeting(4, 1) == pytest.approx(-mx.per_meeting(1, 4))
    assert mx.per_meeting(2, 2) is None


# --------------------------------------------------------------- IB contracts

def test_an_ib_month_holds_a_meeting_by_its_capture():
    """IBG7 averages February: the 9 Feb decision takes effect the 10th, so 19
    of its 28 days sit at the new rate. IBH7 holds February whole and 8 of
    March's 31 days after the 23 Mar decision."""
    mx = ms.from_ib(ib_quotes(), SPOT, path())
    g7, h7 = (next(n for n in mx.nodes if n.label == c) for c in ("IBG7", "IBH7"))
    assert dict(g7.exposure) == pytest.approx({"2027-02-09": 19 / 28})
    assert dict(h7.exposure) == pytest.approx({"2027-02-09": 1.0, "2027-03-23": 8 / 31})
    assert mx.axis == "ib" and h7.tag == "Mar 27" and h7.end == date(2027, 4, 1)


def test_an_ib_calendar_spread_carries_the_difference_of_the_captures_exactly():
    mx = ms.from_ib(ib_quotes(), SPOT, path())
    labels = [n.label for n in mx.nodes]
    g, h = labels.index("IBG7"), labels.index("IBH7")
    parts = mx.contributions(g, h)
    w = {c.label: c.weight for c in parts}
    assert w == pytest.approx({"Feb 27": 9 / 28, "Mar 27": 8 / 31})
    assert not any(c.residual for c in parts)                  # exact: no residual
    assert sum(c.bp for c in parts) == pytest.approx(mx.bp(g, h), abs=1e-3)   # bp() is 4dp
    assert mx.meetings_covered(g, h) == pytest.approx(9 / 28 + 8 / 31)


def test_fixings_already_in_the_front_month_are_the_ib_residual():
    """A decision earlier this month is in spot but only partly in the front
    month's average: the split cannot assign it to a meeting still ahead."""
    rates = _ib_rates()
    rates[date(2027, 1, 1)] = SPOT - 0.05            # January averages a lower start
    mx = ms.from_ib(ib_quotes(rates=rates), SPOT, path())
    parts = mx.contributions(0, 1)                   # cash against IBF7
    assert [c.label for c in parts] == ["Residual"]
    assert parts[0].bp == pytest.approx(-5.0)


def test_a_stale_ib_contract_is_marked():
    mx = ms.from_ib(ib_quotes(), SPOT, path(), stale_codes={"IBN7"})
    assert not mx.nodes[-1].reliable and mx.nodes[-1].label == "IBN7"


def test_ib_contracts_past_the_strip_have_no_per_meeting():
    """The calendar ends at the last published meeting; a month far past it
    may hold a meeting no carry sees."""
    rates = _ib_rates()
    rates[date(2027, 9, 1)] = RATES[-1]
    mx = ms.from_ib(ib_quotes(rates=rates), SPOT, path())
    labels = [n.label for n in mx.nodes]
    u7 = labels.index("IBU7")
    assert [n.label for n in ms.past_the_strip(mx, 1, u7)] == ["IBU7"]
    assert mx.per_meeting(1, u7) is None


# --------------------------------------------------------------- IR contracts

def _ir() -> ms.SpreadMatrix:
    p = path()
    return ms.from_bills(bbsw.analyse(ir_quotes(), p, MEETINGS, 25.0, as_of=AS_OF), SPOT,
                         path=p)


def test_an_ir_node_is_the_bill_contract_keyed_as_its_settlements_are_kept():
    mx = _ir()
    assert mx.axis == "ir"
    assert [n.label for n in mx.nodes] == ["Cash rate", "IRH7", "IRM7"]
    assert [n.key for n in mx.priced] == ["IRH2027", "IRM2027"]
    h7 = mx.nodes[1]
    assert (h7.when, h7.end) == (date(2027, 3, 12), date(2027, 6, 10))
    assert h7.tag == "Mar–Jun 27"


def test_an_ir_bill_holds_a_meeting_by_its_days_after_the_move():
    """IRH7's bill runs 12 Mar - 10 Jun: the 23 Mar decision (effective the
    24th) is in force for 78 of its 90 days, May's for 36, June's not at all."""
    h7 = dict(_ir().nodes[1].exposure)
    assert h7 == pytest.approx({"2027-02-09": 1.0, "2027-03-23": 78 / 90,
                                "2027-05-04": 36 / 90})


def test_an_ir_spread_leaves_its_basis_as_the_residual():
    """IRH7 at 3.95 and IRM7 at 4.12 sit over the cash path's averages: the
    difference of the two bills' basis is not a policy move, and stays out of
    every meeting's share."""
    mx = _ir()
    parts = mx.contributions(1, 2)
    res = [c for c in parts if c.residual]
    assert len(res) == 1
    p = path()
    cv = bbsw.analyse(ir_quotes(), p, MEETINGS, 25.0, as_of=AS_OF)
    basis_gap = cv.periods[1].basis_bp - cv.periods[0].basis_bp
    assert res[0].bp == pytest.approx(basis_gap, abs=1e-6)
    assert sum(c.bp for c in parts) == pytest.approx(mx.bp(1, 2))


def test_an_ir_leg_carries_its_own_level_dv01():
    mx = _ir()
    from core import sizing
    assert mx.nodes[1].dv01 == pytest.approx(sizing.dv01_for("ir", yield_pct=3.95))
    assert mx.nodes[1].dv01 != mx.nodes[2].dv01                 # the level moves it
    assert ms.from_strip(path()).nodes[1].dv01 == pytest.approx(24.6575, abs=1e-3)


def test_an_unsolved_bill_curve_yields_an_empty_matrix():
    mx = ms.from_bills(bbsw.BillCurve(error="no quotes"), SPOT)
    assert not mx.ok and mx.axis == "ir"


# ------------------------------------------------------------ RBA calendar

def test_the_meeting_gap_floor_is_the_rba_calendars_own_shortest_gap():
    ends = sorted(m.end for m in rba_calendar.DEFAULT_MEETINGS)
    gaps = [(b - a).days for a, b in zip(ends, ends[1:])]
    assert min(gaps) == ms.MIN_MEETING_GAP_DAYS == 35


# ------------------------------------------------------------ spread history

def test_spread_series_is_column_less_row_on_shared_days():
    row = [(date(2026, 10, 1), 3.90), (date(2026, 10, 2), 3.91), (date(2026, 10, 5), 3.92)]
    col = [(date(2026, 10, 1), 4.10), (date(2026, 10, 5), 4.00)]
    assert ms.spread_series(row, col) == [(date(2026, 10, 1), 20.0), (date(2026, 10, 5), 8.0)]


def test_spread_stats_place_today_in_the_window():
    s = [(date(2026, 10, d), v) for d, v in ((1, 10.0), (2, 20.0), (5, 30.0), (6, 40.0))]
    st = ms.spread_stats(s, now=25.0)
    assert (st.low, st.high, st.change) == (10.0, 40.0, 15.0)
    assert st.percentile == 50.0 and st.start == date(2026, 10, 1) and st.days == 4
    assert ms.spread_stats([]) is None


def test_path_history_resolves_each_kept_day_as_the_grid_does():
    """The same solver as today's grid, run on each kept day's settlements: a
    day's history point must equal what `from_strip` shows on that day."""
    from core.strip import implied_spot
    d1, d2 = date(2027, 1, 11), date(2027, 1, 12)
    days = {d1: ib_quotes(d1),
            d2: ib_quotes(d2, _ib_rates(r=[3.66, 3.88, 3.95, 4.02]))}
    hist = ms.path_history(MEETINGS, days, 25.0)
    spot = implied_spot(days[d2], MEETINGS, d2)
    grid = ms.from_strip(decompose(MEETINGS, days[d2], spot, 25.0, as_of=d2))
    for node in grid.nodes:
        assert dict(hist[node.key])[d2] == pytest.approx(node.rate)


def test_path_history_falls_back_to_the_cash_target_and_skips_an_unsolved_day():
    d1, d2 = date(2027, 1, 11), date(2027, 1, 12)
    # Day two has only the front month: no clean month to back spot out of
    # beyond it, and nothing to solve a meeting from.
    days = {d1: ib_quotes(d1), d2: ib_quotes(d2)[:1]}
    hist = ms.path_history(MEETINGS, days, 25.0, {d1: 3.60, d2: 3.60})
    assert [d for d, _ in hist[ms.SPOT_KEY]] == [d1]


def test_the_spread_chart_marks_today_and_rba_decisions():
    import json
    from ui import charts
    s = [(date(2026, 9, 10) + timedelta(days=k), 5.0 + (k % 3)) for k in range(30)]
    spec = json.dumps(charts.spread_history_chart(
        s, LIGHT, now=(date(2026, 10, 15), 9.0), decisions=(date(2026, 9, 29),)).to_dict(),
        default=str)
    assert LIGHT.select in spec, "today's live cell in the selection amber"
    assert "RBA" in spec and "2026-09-29" in spec


# ---------------------------------------------------------------- z-score

def _days(n, start=date(2026, 7, 1)):
    return [start + timedelta(days=i) for i in range(n)]


def test_z_is_today_less_the_window_mean_over_its_deviation():
    days = _days(20)
    row = [(d, 4.00) for d in days]
    col = [(d, 4.00 + (0.10 if i % 2 else 0.20)) for i, d in enumerate(days)]
    z = ms.spread_z(row, col, now=25.0, start=days[0], end=days[-1] + timedelta(days=1))
    sd = (20 * 25 / 19) ** 0.5
    assert z.mean == pytest.approx(15.0) and z.sd == pytest.approx(sd)
    assert z.z == pytest.approx((25 - 15) / sd, abs=1e-4) and z.points == 20


def test_z_needs_the_minimum_kept_closes_and_some_movement():
    days = _days(30)
    row = [(d, 4.0) for d in days]
    assert ms.spread_z(row, [(d, 4.1 + 0.01 * (i % 2)) for i, d in enumerate(days[:9])],
                       10.0, days[0], days[-1]) is None          # nine: one short
    assert ms.spread_z(row, [(d, 4.1) for d in days], 10.0, days[0], days[-1]) is None


def test_series_z_and_ranking():
    days = _days(20)
    vals = [10.0 if i % 2 else 20.0 for i in range(19)] + [40.0]
    mean = sum(vals) / 20
    sd = (sum((v - mean) ** 2 for v in vals) / 19) ** 0.5
    assert ms.series_z(list(zip(days, vals))) == pytest.approx((40.0 - mean) / sd, abs=1e-4)
    assert ms.rank_by_abs_z({"a": 0.5, "b": -2.5, "c": 1.0, "d": 2.5}) == ["b", "d", "c", "a"]


# ---------------------------------------------------------------- the strip UI

def test_the_strip_reads_each_meetings_share_in_date_order():
    from ui.meeting_spreads import contribution_strip
    mx = _mx()
    out = contribution_strip(mx.contributions(1, 4), mx.bp(1, 4), mx.axis)
    assert out.index("Mar 27") < out.index("May 27") < out.index("Jun 27")
    assert ">57%<" in out and ">20%<" in out and ">23%<" in out    # 20 / 7 / 8 of 35
    assert "<b style" not in out          # meeting legs carry every move whole: no ghost
    assert ">+35.00<" in out
    assert contribution_strip([], 0.0, "meeting") == ""


def test_the_ir_strip_names_the_basis_in_its_residual():
    from ui.meeting_spreads import contribution_strip
    mx = _ir()
    out = contribution_strip(mx.contributions(1, 2), mx.bp(1, 2), mx.axis)
    assert "BBSW-OIS basis" in out and "<b style" in out        # partial: ghost bars


def test_the_ticker_names_the_spread_as_a_desk_does():
    from ui.meeting_spreads import spread_ticker
    mx = _mx()
    assert spread_ticker(mx, mx.nodes[2], mx.nodes[1]) == "Feb27/Mar27 RBA OIS"
    assert spread_ticker(mx, mx.nodes[0], mx.nodes[1]) is None          # cash is no leg
    ib = ms.from_ib(ib_quotes(), SPOT, path())
    assert spread_ticker(ib, ib.nodes[3], ib.nodes[2]) == "IBG7/IBH7"
    assert spread_ticker(_ir(), _ir().nodes[1], _ir().nodes[2]) == "IRH7/IRM7"


def test_the_values_switch_offers_spread_and_z_only():
    from ui.meeting_spreads import VALUES
    assert VALUES == ("Spread", "Z-score")


# ------------------------------------------------------- the kept settlements

def test_kept_days_read_back_as_that_days_strip(tmp_path, monkeypatch):
    from data import asx_snapshots as S
    monkeypatch.setattr(S, "DIR", tmp_path)
    d1, d2 = date(2027, 1, 11), date(2027, 1, 12)
    S.record("ib", ib_quotes(d1)[:2])
    S.record("ib", ib_quotes(d2)[:3])
    days = S.quotes_by_day("ib")
    assert sorted(days) == [d1, d2]
    assert [q.code for q in days[d2]] == ["IBF7", "IBG7", "IBH7"]
    assert days[d1][1].implied_rate == pytest.approx(_ib_rates()[date(2027, 2, 1)])
    assert sorted(S.quotes_by_day("ib", until=d1)) == [d1]
