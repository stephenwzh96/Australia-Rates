"""The fan chart's sample paths and the touch counts share one target rule: a
partial target counts only between entry and the full target."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import montecarlo as mc


def test_target_barrier_ignores_a_partial_outside_entry_to_target():
    assert mc._target_barrier(10.0, 20.0, 15.0) == 15.0      # back: between
    assert mc._target_barrier(10.0, 20.0, 25.0) == 20.0      # beyond the target
    assert mc._target_barrier(10.0, 20.0, 5.0) == 20.0       # on the stop side
    assert mc._target_barrier(10.0, 2.0, 6.0) == 6.0         # fade: between
    assert mc._target_barrier(10.0, 2.0, 12.0) == 2.0
    assert mc._target_barrier(10.0, 20.0, None) == 20.0


def test_fan_chart_exits_match_the_counts_with_a_partial_beyond_target():
    vol = mc.VolEstimate(daily_vol_bp=1.5, source="override")
    args = dict(points=10.0, size=25.0, q=0.4, target_level=14.0, stop_level=6.0,
                vol=vol, trading_days=30, mc_trials=4000, n_sample_paths=60, seed=7)
    plain = mc.simulate_exit_paths(**args)
    beyond = mc.simulate_exit_paths(**args, partial_target_level=18.0)
    def exits(r):
        return [(s.exit_reason, s.levels) for s in r.sample_paths]
    # Before the fix the samples exited at the partial (18bp, past the 14bp
    # target) while the counts ignored it.
    assert exits(beyond) == exits(plain)
