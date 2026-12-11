"""Sizing: the daily limit vetoes the position actually put on."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import pricing, sizing

POINTS, SIZE, Q, SIDE = 8.0, 25.0, 0.10, "fade"


@pytest.mark.parametrize("dv01", [sizing.IB_DV01, sizing.dv01_for("ir:2026-12", yield_pct=4.6)])
def test_lots_rounded_up_past_the_limit_are_a_breach(dv01):
    """Kelly dollars inside the limit, but the nearest whole lot count carries
    more loss than the limit allows: the position put on is what breaches.
    Checked on both ASX contracts -- IB's fixed A$24.66 and IR's level-dependent
    bp value."""
    f_star = pricing.kelly_fraction(POINTS, SIZE, Q, SIDE)
    loss_per_lot = abs(pricing.max_loss(POINTS, SIZE, SIDE)) * dv01
    # Kelly dollars that land just past the midpoint between two lot counts,
    # so rounding goes UP, with a limit between the Kelly dollars and the lots.
    lots = 120
    risked = (lots - 0.45) * loss_per_lot
    ladder = sizing.build_ladder(POINTS, SIZE, Q, SIDE, max_drawdown=risked / f_star,
                                 dv01=dv01, daily_limit=risked + 0.2 * loss_per_lot,
                                 fractions=(1.0,))
    full = ladder.rung_for(1.0)
    assert full.max_loss == pytest.approx(risked)               # under the limit ...
    assert full.contracts == lots
    assert full.lot_loss > ladder.daily_limit                   # ... the lots are not
    assert full.at_risk == pytest.approx(full.lot_loss)
    assert not full.within_daily_limit


def test_lots_rounded_down_keep_the_kelly_dollars_as_the_risk():
    f_star = pricing.kelly_fraction(POINTS, SIZE, Q, SIDE)
    loss_per_lot = abs(pricing.max_loss(POINTS, SIZE, SIDE)) * sizing.IB_DV01
    risked = 80.3 * loss_per_lot
    ladder = sizing.build_ladder(POINTS, SIZE, Q, SIDE, max_drawdown=risked / f_star,
                                 dv01=sizing.IB_DV01, daily_limit=risked + 1.0,
                                 fractions=(1.0,))
    full = ladder.rung_for(1.0)
    assert full.contracts == 80
    assert full.at_risk == pytest.approx(risked)
    assert full.within_daily_limit


def test_ib_dv01_is_act_365():
    assert sizing.IB_DV01 == pytest.approx(3_000_000 * 0.0001 * 30 / 365)


def test_ir_dv01_falls_as_the_yield_rises():
    """A bank bill is a discount security: its bp value is level-dependent."""
    lo, hi = sizing.dv01_for("ir:2026-12", yield_pct=3.0), sizing.dv01_for("ir:2026-12", yield_pct=6.0)
    assert lo == pytest.approx(24.30, abs=0.01) and hi == pytest.approx(23.94, abs=0.01)
