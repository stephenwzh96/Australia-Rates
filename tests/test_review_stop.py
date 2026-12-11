"""A review-only stop: a level to re-read the thesis at, not an order.

The simulation and the stop-cost decomposition must then score the trade
target-only -- the stop at the market bound -- while the exit table and the
verdict still show the level, named for what it is.
"""

from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import model, path

FIXTURE = Path(__file__).with_name("fixtures") / "hold-base.json"
AS_OF = date(2026, 7, 26)


def _state(stop: float, review_only: bool | None) -> dict:
    """Pay 8.08bp of hike against a hold, in the September IB contract --
    with a flat vol so the simulation runs without price history."""
    s = json.loads(FIXTURE.read_text(encoding="utf-8"))
    s["trade"].update(direction="hold", against="hike", side="fade", points=8.08)
    s["probability"] = {"mode": "decomposition", "p_bloc": 0.61, "p_centre": 0.66,
                        "override_q": 0.4026}
    s["path"].update(target_level=14.0, stop_level=stop, vol_override_bp=2.2,
                     partial_target_level=None, hard_stop_level=None, current_price=96.035)
    if review_only is not None:
        s["path"]["stop_review_only"] = review_only
    return s


def _build(stop: float, review_only: bool | None = None) -> model.Model:
    return model.build(_state(stop, review_only), as_of=AS_OF)


def test_the_exit_map_names_a_review_level_and_keeps_it():
    rows = {x.label: x for x in path.exit_map(8.08, 25.0, "back", "hike", reassess_target=14.0,
                                              reassess_stop=4.0, stop_review_only=True)}
    assert "Stop -- reassess" not in rows
    review = rows["Stop -- review only"]
    assert review.level == 4.0 and review.mtm == pytest.approx(-4.08)
    assert not review.misplaced


def test_review_only_scores_the_trade_as_a_stop_at_the_market_bound():
    """The whole point: the same EV, touch shares and counts as placing the
    stop at the bound, so no fill at 4bp is charged to the trade."""
    review = _build(4.0, review_only=True)
    bound = _build(path.bound_levels(25.0, "back")[1])
    assert review.simulated_stop == 0.0
    assert review.stop.stop_level == 0.0
    assert review.stop.ev_with_stop == pytest.approx(bound.stop.ev_with_stop)
    assert review.monte_carlo.p_stop_first == pytest.approx(bound.monte_carlo.p_stop_first)
    assert review.monte_carlo.counts == bound.monte_carlo.counts


def test_review_only_beats_an_executed_stop_at_the_same_level():
    executed, review = _build(4.0), _build(4.0, review_only=True)
    assert review.stop.ev_with_stop > executed.stop.ev_with_stop
    assert review.monte_carlo.p_stop_first < executed.monte_carlo.p_stop_first


def test_the_level_still_shows_in_the_exit_table():
    M = _build(4.0, review_only=True)
    labels = {x.label: x for x in M.exit_levels}
    assert labels["Stop -- review only"].level == 4.0
    assert labels["Stop -- review only"].price == pytest.approx(96.0758, abs=1e-4)


@pytest.mark.parametrize("flag", [None, False])
def test_without_the_flag_the_stop_is_simulated_as_before(flag):
    M = _build(4.0, review_only=flag)
    assert not M.stop_review_only
    assert M.simulated_stop == 4.0
    assert M.stop.stop_level == 4.0
    assert M.monte_carlo.stop_level == 4.0
    assert "Stop -- reassess" in {x.label for x in M.exit_levels}


def test_a_misplaced_review_level_is_still_flagged():
    """Review only changes what the simulation scores, not where a level may
    sit: a stop above entry on a pay-the-hike trade is still wrong."""
    M = _build(12.0, review_only=True)
    assert any("Stop -- review only sits at 12bp" in w for w in M.warnings)
    assert M.monte_carlo is None
