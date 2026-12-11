"""Decision exposure: what each RBA meeting does to one cell of the spread
matrix, in bp and A$ a lot, the next decision's direct effect, and how the
cell moved on decision days.

Pure, on the hand-made 2027 strip of `tests.test_meeting_spreads`. The IB
case is the IBG7/IBH7 calendar (February's capture 19 of 28 days, March's 8
of 31); the IR case is IRH7/IRM7, whose bills run 12 Mar - 10 Jun and
11 Jun - 9 Sep.
"""

from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import bbsw
from core import meeting_spreads as ms
from core.contracts import ib_dv01
from tests.test_meeting_spreads import (AS_OF, MEETINGS, SPOT, ib_quotes, ir_quotes, path)


def _ib() -> tuple[ms.SpreadMatrix, int, int]:
    mx = ms.from_ib(ib_quotes(), SPOT, path())
    labels = [n.label for n in mx.nodes]
    return mx, labels.index("IBG7"), labels.index("IBH7")


def _ir() -> ms.SpreadMatrix:
    p = path()
    return ms.from_bills(bbsw.analyse(ir_quotes(), p, MEETINGS, 25.0, as_of=AS_OF), SPOT,
                         path=p)


# ------------------------------------------------------------------ carry

def test_an_ib_calendar_carries_each_meeting_by_the_difference_of_its_captures():
    mx, g, h = _ib()
    cs = ms.carries(mx, g, h)
    assert [c.label for c in cs] == ["Feb 27", "Mar 27"]      # nothing past IBH7's month
    w = {c.label: c.weight for c in cs}
    assert w["Feb 27"] == pytest.approx(9 / 28)
    assert w["Mar 27"] == pytest.approx(8 / 31)


def test_an_ir_calendar_carries_each_meeting_by_its_days_in_each_bill():
    cs = ms.carries(_ir(), 1, 2)                                 # short IRH7, long IRM7
    w = {c.label: c.weight for c in cs}
    assert w["Feb 27"] == 0                                      # in force for both bills
    assert w["Mar 27"] == pytest.approx(12 / 90)                 # 1 - 78/90
    assert w["May 27"] == pytest.approx(54 / 90)                 # 1 - 36/90
    assert w["Jun 27"] == pytest.approx(78 / 90)                 # IRM7 only


def test_delay_is_the_next_meetings_carry_less_this_ones():
    cs = {c.label: c for c in ms.carries(_ir(), 1, 2)}
    assert cs["Mar 27"].delay(25) == pytest.approx((54 - 12) / 90 * 25, abs=1e-6)
    assert cs["May 27"].delay(25) == pytest.approx((78 - 54) / 90 * 25, abs=1e-6)
    assert cs["Jun 27"].delay_weight is None                    # the strip's last meeting


def test_carry_times_the_priced_move_is_the_by_meeting_split():
    for mx, i, j in ((*_ib()[:1], *_ib()[1:]), (_ir(), 1, 2)):
        parts = {c.label: c.bp for c in mx.contributions(i, j) if not c.residual}
        for c in ms.carries(mx, i, j):
            if c.weight:
                assert c.per_move(c.move_bp) == pytest.approx(parts[c.label], abs=1e-6)


def test_meeting_nodes_carry_whole_meetings_or_none():
    mx = ms.from_strip(path())
    w = {c.label: c.weight for c in ms.carries(mx, 1, 3)}     # 09 Feb -> 04 May
    assert w == {"Feb 27": 0, "Mar 27": 1, "May 27": 1}
    assert all(c.weight == 1 for c in ms.carries(mx, 0, 3))


def test_swapping_the_legs_flips_every_carry():
    for a, b in zip(ms.carries(_ir(), 1, 2), ms.carries(_ir(), 2, 1)):
        assert a.weight == pytest.approx(-b.weight)


def test_no_moves_no_carries():
    p = path()
    mx = ms.from_bills(bbsw.analyse(ir_quotes(), p, MEETINGS, 25.0, as_of=AS_OF), SPOT)
    assert ms.carries(mx, 1, 2) == []
    assert ms.from_ib(ib_quotes(), SPOT).contributions(1, 3) == []


# ----------------------------------------------------------------- A$ a lot

def test_an_ib_spread_is_worth_its_carry_times_a_full_ib_dv01():
    mx, g, h = _ib()
    short, long = mx.nodes[g], mx.nodes[h]
    for c in ms.carries(mx, g, h):
        assert ms.lot_value(c, 25.0, short, long) == pytest.approx(c.weight * 25 * ib_dv01())
        if c.delay_weight is not None:
            assert ms.lot_value(c, 25.0, short, long, delay=True) == pytest.approx(
                c.delay_weight * 25 * ib_dv01())


def test_an_ir_spread_costs_each_leg_at_its_own_yield():
    mx = _ir()
    short, long = mx.nodes[1], mx.nodes[2]
    may = next(c for c in ms.carries(mx, 1, 2) if c.label == "May 27")
    want = (1.0 * long.dv01 - 36 / 90 * short.dv01) * 25
    assert ms.lot_value(may, 25.0, short, long) == pytest.approx(want)
    # Not the carry times one DV01: the two bills' DV01s differ.
    assert ms.lot_value(may, 25.0, short, long) != pytest.approx(may.weight * 25 * long.dv01)
    jun = next(c for c in ms.carries(mx, 1, 2) if c.label == "Jun 27")
    assert ms.lot_value(jun, 25.0, short, long, delay=True) is None


def test_a_cash_leg_is_an_outright_in_the_other_leg():
    mx, _, h = _ib()
    c = ms.carries(mx, 0, h)[0]
    assert ms.lot_value(c, 25.0, mx.nodes[0], mx.nodes[h]) == pytest.approx(25 * ib_dv01())


# ----------------------------------------------------- priced per meeting

def test_an_ib_spread_is_priced_over_the_meetings_it_captures_not_counts():
    mx, g, h = _ib()
    cover = 9 / 28 + 8 / 31
    assert mx.meetings_covered(g, h) == pytest.approx(cover)
    assert mx.per_meeting(g, h) == pytest.approx(mx.bp(g, h) / cover, abs=1e-4)


def test_a_bill_past_the_strip_has_no_per_meeting():
    """IRM7's bill runs to 9 Sep; the strip's last meeting is 22 Jun, and the
    RBA meets again on 10 Aug -- a meeting no carry sees."""
    mx = _ir()
    assert [n.label for n in ms.past_the_strip(mx, 1, 2)] == ["IRM7"]
    assert mx.per_meeting(1, 2) is None
    assert ms.past_the_strip(ms.from_strip(path()), 0, 4) == []     # meeting axis: never


# -------------------------------------------------------- next decision

def test_a_carried_meeting_takes_out_or_fills_in_the_priced_step():
    c = ms.carries(ms.from_strip(path()), 0, 1)[0]              # cash against 09 Feb
    case = ms.decision_case(c, 25.0)
    assert case.hold_bp == pytest.approx(-5.0)
    assert case.move_bp == pytest.approx(20.0)


def test_a_meeting_before_both_legs_moves_the_spread_by_nothing():
    c = ms.carries(_ir(), 1, 2)[0]                              # February, in both bills
    case = ms.decision_case(c, 25.0)
    assert (case.hold_bp, case.move_bp) == (0, 0)


def test_a_priced_cut_is_scored_as_a_cut():
    c = ms.Carry("k", "Feb 27", date(2027, 2, 9), 1.0, -10.0)
    case = ms.decision_case(c, 25.0)
    assert case.direction == -1
    assert case.hold_bp == pytest.approx(10.0) and case.move_bp == pytest.approx(-15.0)


def test_lean_follows_the_whole_strip():
    assert ms.lean(ms.from_strip(path())) == 1
    from core.strip import decompose
    from tests.test_meeting_spreads import _ib_rates
    cuts = decompose(MEETINGS, ib_quotes(rates=_ib_rates(r=[3.50, 3.35, 3.35, 3.35])), SPOT,
                     25.0, as_of=AS_OF)
    assert ms.lean(ms.from_strip(cuts)) == -1


# ----------------------------------------------------- decision days

def _weekdays(start: date, n: int) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def test_a_hike_is_read_off_the_cash_target_the_day_it_takes_effect():
    days = _weekdays(date(2026, 11, 2), 4)                      # Mon 2 - Thu 5 Nov
    target = [(date(2026, 11, 3), 3.60), (date(2026, 11, 4), 3.85)]
    [r] = ms.decision_reactions(list(zip(days, [1.0, 2.0, 5.8, 3.5])), [date(2026, 11, 3)],
                                target)
    assert r.day_bp == pytest.approx(1.0) and r.next_bp == pytest.approx(3.8)
    assert r.decided_bp == pytest.approx(25.0) and r.outcome == "hike"


def test_a_decision_without_a_kept_close_either_side_is_skipped():
    days = _weekdays(date(2026, 9, 29), 3)
    series = list(zip(days, [1.0, 2.0, 3.0]))
    assert ms.decision_reactions(series, [date(2026, 9, 29)]) == []    # nothing before it
    assert ms.decision_reactions(series, [date(2026, 10, 4)]) == []    # no close that day
    # The app was not opened for a week before the decision: no one-day change.
    gap = [(date(2026, 10, 26), 1.0), (date(2026, 11, 3), 2.0)]
    assert ms.decision_reactions(gap, [date(2026, 11, 3)]) == []


def test_a_normal_day_leaves_out_decision_days_and_the_day_after():
    days = _weekdays(date(2026, 6, 1), 30)
    vals, v = [], 0.0
    for k in range(30):
        v += 1.0 if k % 2 else -1.0
        vals.append(v)
    vals[15] += 50.0
    assert ms.quiet_sd(list(zip(days, vals)), [days[15]]) == pytest.approx(1.0, rel=0.05)


def test_summary_counts_ups_and_leaves_a_flat_day_out():
    rs = [ms.Reaction(date(2026, 3, 17), 0.04), ms.Reaction(date(2026, 5, 5), 4.6, -0.9),
          ms.Reaction(date(2026, 6, 16), 0.9, -1.4)]
    s = ms.summarise_reactions(rs, 1.4)
    assert s.n == 3 and s.up == 2
    assert s.loudness == pytest.approx((0.04 + 4.6 + 0.9) / 3 / 1.4)
    assert ms.summarise_reactions([], 1.0) is None
