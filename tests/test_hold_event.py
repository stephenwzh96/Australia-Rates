"""Hold as a tradeable event: the mirror of the move it is priced against.

Backing a hold IS fading the move; fading a hold IS backing it. Every number
the app shows for a hold trade is either the mirrored move trade's own (EV,
P&L, Kelly, lots, levels, the simulation, the release card) or its complement
(any probability). These tests pin both halves across every move, side, price
and view, so a surface that reads the wrong space cannot pass.
"""

from __future__ import annotations

import json
import sys
from datetime import date
from itertools import product
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import model, pricing
from core import release_prep as rp
from export import report
from state import store

# An RBA meeting state (Aug 2026, sized in the September IB contract, which
# carries that one decision) as of three weeks before the decision.
FIXTURE = Path(__file__).with_name("fixtures") / "hold-base.json"
AS_OF = date(2026, 7, 26)
SIZE = 25.0
FLIP = {"fade": "back", "back": "fade"}

GRID = list(product(("hike", "cut"), ("fade", "back"), (2.0, 8.0, 20.0), (0.05, 0.3, 0.9)))


def _state(direction, side, points, q_move, against=None, contract=None, path=None,
           mode="manual"):
    s = json.loads(FIXTURE.read_text(encoding="utf-8"))
    s["trade"].update(direction=direction, side=side, points=points)
    if against is not None:
        s["trade"]["against"] = against
    s["probability"] = {"mode": mode, "p_bloc": 0.7, "p_centre": 0.2,
                        "override_q": q_move}
    if contract:
        s["sizing"] = {"contract": contract}
    if path:
        s["path"].update(path)
    return s


def _levels(level_side, points, size=SIZE):
    """Target and stop on the right side of entry for the side on the quote."""
    lo, hi = points / 2.0, (points + size) / 2.0
    target, stop = (lo, hi) if level_side == "fade" else (hi, lo)
    return {"target_level": target, "stop_level": stop, "vol_override_bp": 1.2,
            "ladder_levels": [], "partial_target_level": None, "hard_stop_level": None,
            "current_price": 96.0}


def _pair(move, side, points, q_move, contract=None, simulate=False):
    """(hold trade, the mirrored move trade), built on identical inputs."""
    path = _levels(FLIP[side], points) if simulate else None
    hold = model.build(_state("hold", side, points, q_move, against=move,
                              contract=contract, path=path), as_of=AS_OF)
    mirror = model.build(_state(move, FLIP[side], points, q_move,
                                contract=contract, path=path), as_of=AS_OF)
    return hold, mirror


# ------------------------------------------------------------- the event

@pytest.mark.parametrize("direction,against,side,want", [
    ("hike", None, "fade", "receive"), ("hike", None, "back", "pay"),
    ("cut", None, "fade", "pay"), ("cut", None, "back", "receive"),
    ("hold", "hike", "back", "receive"), ("hold", "hike", "fade", "pay"),
    ("hold", "cut", "back", "pay"), ("hold", "cut", "fade", "receive"),
])
def test_every_event_and_side_names_its_leg(direction, against, side, want):
    """Receive = long lower rates. Backing a hold against a hike receives."""
    assert pricing.Event.of(direction, against).leg(side) == want


def test_reading_saved_state():
    assert pricing.Event.of("hold") == pricing.Event("hold", "hike")
    assert pricing.Event.of("HOLD", "cut") == pricing.Event("hold", "cut")
    assert pricing.Event.of(None) == pricing.Event("hike", "hike")
    assert pricing.Event.of("cut", "hike") == pricing.Event("cut", "cut")   # against ignored
    assert pricing.Event.of("hold", "sideways") == pricing.Event("hold", "hike")


def test_complement_is_its_own_inverse():
    e = pricing.Event.of("hold", "cut")
    for p in (0.0, 0.14, 0.5, 1.0):
        assert e.prob(e.prob(p)) == pytest.approx(p)
    assert e.points(4.98, SIZE) == pytest.approx(20.02)
    assert pricing.Event.of("hike").points(4.98, SIZE) == 4.98


def test_describe_and_label():
    assert pricing.Event.of("hold", "hike").describe(25) == "hold vs 25bp hike"
    assert pricing.Event.of("cut").describe(25) == "25bp cut"
    assert pricing.Event.of("hold", "cut").prob_label == "P(hold)"


@pytest.mark.parametrize("direction,against,signed,want", [
    ("hike", None, 4.98, (4.98, "hike")),
    ("hike", None, -20.0, (None, "hike")),        # the strip prices a cut
    ("cut", None, -20.0, (20.0, "cut")),          # was written as -20 before
    ("cut", None, 3.0, (None, "cut")),
    ("hold", "hike", -20.0, (20.0, "cut")),       # a hold follows the strip
    ("hold", "cut", 4.98, (4.98, "hike")),
])
def test_a_signed_strip_read_toward_the_move(direction, against, signed, want):
    got = pricing.toward_move(signed, pricing.Event.of(direction, against))
    assert (None if got[0] is None else pytest.approx(got[0]), got[1]) == \
        (None if want[0] is None else pytest.approx(want[0]), want[1])


# --------------------------------------------------- the October example

def test_october_backing_the_hold():
    """4.98bp of hike priced; your P(hike) 14%, so P(hold) 86%."""
    M = model.build(_state("hold", "back", 4.98, 0.14, against="hike"), as_of=AS_OF)
    s = M.summary
    assert s.implied == pytest.approx(0.8008)
    assert s.q == pytest.approx(0.86)
    assert s.ev == pytest.approx(1.48)
    assert (s.gain, s.loss) == (pytest.approx(4.98), pytest.approx(-20.02))
    assert M.leg == "receive"
    assert M.trade_words == "back hold vs 25bp hike"
    assert M.prob_label == "P(hold)"
    assert [(o.label, o.settles_at, round(o.pnl, 2)) for o in M.outcomes] == \
        [("Hold", 0.0, 4.98), ("25bp hike", 25.0, -20.02)]
    assert M.level_points == 4.98 and M.level_q == pytest.approx(0.14)
    assert M.level_side == "fade" and M.trade_side == "back"


def test_decomposition_is_read_as_the_move():
    """P(bloc) x P(centre) is the chance of the hike; the hold is its complement."""
    M = model.build(_state("hold", "back", 4.98, None, against="hike", mode="decomposition"),
                    as_of=AS_OF)
    assert M.decomposition.q == pytest.approx(0.14)
    assert M.q_move == pytest.approx(0.14)
    assert M.summary.q == pytest.approx(0.86)


# ------------------------------------------------- one meeting, every case

@pytest.mark.parametrize("move,side,points,q", GRID)
def test_the_payoff_is_the_mirrored_trade(move, side, points, q):
    h, m = _pair(move, side, points, q)
    for f in ("ev", "ev_via_edge", "gain", "loss", "rr", "kelly_full",
              "kelly_fractional", "margin"):
        assert getattr(h.summary, f) == pytest.approx(getattr(m.summary, f)), f
    assert h.leg == m.leg
    assert h.conditional_ev_at == pytest.approx(m.conditional_ev_at)
    assert [(o.label, o.settles_at, o.pnl) for o in h.outcomes] == \
        [(o.label, o.settles_at, o.pnl) for o in m.outcomes]


@pytest.mark.parametrize("move,side,points,q", GRID)
def test_every_probability_is_the_complement(move, side, points, q):
    h, m = _pair(move, side, points, q)
    assert h.summary.implied == pytest.approx(1 - m.summary.implied)
    assert h.summary.q == pytest.approx(1 - m.summary.q)
    assert h.summary.breakeven == pytest.approx(1 - m.summary.breakeven)
    assert h.q_move == pytest.approx(m.q_move) == pytest.approx(q)
    for a, b in zip(h.ladder, m.ladder):
        assert (a.level, a.mtm, a.is_entry) == (b.level, b.mtm, b.is_entry)
        assert a.implied == pytest.approx(1 - b.implied)
    for a, b in zip(h.exit_levels, m.exit_levels):
        assert a.implied == pytest.approx(1 - b.implied)


@pytest.mark.parametrize("move,side,points,q", GRID)
def test_the_grids_are_the_same_rows_read_as_a_hold(move, side, points, q):
    h, m = _pair(move, side, points, q)
    hs = sorted((round(1 - r.q, 9), round(r.ev, 9), r.is_breakeven) for r in h.sensitivity)
    ms = sorted((round(r.q, 9), round(r.ev, 9), r.is_breakeven) for r in m.sensitivity)
    assert hs == ms
    hk = sorted((round(1 - r.q, 9), round(r.full, 9), round(r.fractional, 9)) for r in h.kelly_rows)
    mk = sorted((round(r.q, 9), round(r.full, 9), round(r.fractional, 9)) for r in m.kelly_rows)
    assert hk == mk
    assert [(r.p_centre, r.ev, r.is_breakeven) for r in h.conditional] == \
        [(r.p_centre, r.ev, r.is_breakeven) for r in m.conditional]


@pytest.mark.parametrize("move,side,points,q", GRID)
def test_the_size_is_the_mirrored_trade(move, side, points, q):
    h, m = _pair(move, side, points, q)
    a, b = h.sizing_ladder, m.sizing_ladder
    assert a.ok == b.ok
    assert (a.f_star, a.p_win, a.loss_bp, a.gain_bp, a.ev_bp) == pytest.approx(
        (b.f_star, b.p_win, b.loss_bp, b.gain_bp, b.ev_bp))
    if a.ok:
        assert [r.contracts for r in a.rungs] == [r.contracts for r in b.rungs]
        for x, y in zip(a.rungs, b.rungs):
            assert (x.max_loss, x.expected_pnl) == pytest.approx((y.max_loss, y.expected_pnl))


@pytest.mark.parametrize("move,side,points,q", [
    ("hike", "back", 4.98, 0.14), ("hike", "fade", 8.0, 0.6),
    ("cut", "back", 20.0, 0.7), ("cut", "fade", 12.0, 0.2)])
def test_the_path_and_the_simulation_are_the_mirrored_trade(move, side, points, q):
    h, m = _pair(move, side, points, q, simulate=True)
    assert h.monte_carlo is not None and m.monte_carlo is not None
    assert h.monte_carlo.counts == m.monte_carlo.counts
    assert [(x.label, x.level, x.mtm, x.price, x.pnl, x.misplaced) for x in h.exit_levels] == \
        [(x.label, x.level, x.mtm, x.price, x.pnl, x.misplaced) for x in m.exit_levels]
    assert not any(x.misplaced for x in h.exit_levels)
    for f in ("ev_with_stop", "ev_without_stop", "cost_of_stop", "stop_effect"):
        assert getattr(h.stop, f) == pytest.approx(getattr(m.stop, f)), f
    assert h.stop.counts_consistent


@pytest.mark.parametrize("move,side,points,q", GRID)
def test_the_release_card_reads_the_mirrored_trade(move, side, points, q):
    """Release prep works on the quote: the move, P(move), the side on it."""
    h, m = _pair(move, side, points, q)
    assert rp.context_from_model(h) == rp.context_from_model(m)
    c = rp.context_from_model(h)
    assert (c.points, c.q, c.direction, c.side) == (points, pytest.approx(q), move, FLIP[side])


# -------------------------------------------------- multi-meeting contracts

@pytest.mark.parametrize("move,side", list(product(("hike", "cut"), ("fade", "back"))))
def test_a_multi_meeting_hold_is_the_mirrored_count(move, side):
    """Across several meetings, backing a hold fades the move count."""
    h, m = _pair(move, side, 30.0, 0.3, contract="ib:2026-11")
    assert h.multi_move and m.multi_move
    for f in ("edge_bp", "p_win", "best_bp", "worst_bp", "gain_bp", "loss_bp"):
        assert getattr(h.moves, f) == pytest.approx(getattr(m.moves, f)), f
    assert h.summary.ev == pytest.approx(m.summary.ev)
    assert h.trade_side == side and h.level_side == FLIP[side] == m.level_side
    assert h.leg == m.leg
    assert rp.context_from_model(h) == rp.context_from_model(m)


# --------------------------------------------------------------- guards

def test_negative_points_are_flagged_not_priced_silently():
    M = model.build(_state("hike", "fade", -6.0, 0.1), as_of=AS_OF)
    assert any("prices a cut" in w for w in M.warnings)


# --------------------------------------------------------- release card

@pytest.mark.parametrize("direction", ["hike", "cut"])
def test_flat_card_pays_and_receives_on_the_right_side(direction):
    """Paying is long higher rates: backing a hike, fading a cut."""
    c = rp.TradeContext(points=10.0, size=SIZE, q=0.5, direction=direction,
                        dv01=41.67, max_drawdown=250_000.0, daily_limit=50_000.0,
                        market_level_bp=10.0)
    for scen, mv in (("dovish", 5.0), ("hawkish", 5.0)):
        o = rp.resolve(scen, mv, c, pay_level_bp=10.0, receive_level_bp=12.0)
        if o.action == rp.ACTION_REC:
            assert o.leg == "receive"
            assert o.side == ("fade" if direction == "hike" else "back")
        elif o.action == rp.ACTION_PAY:
            assert o.leg == "pay"
            assert o.side == ("back" if direction == "hike" else "fade")


# --------------------------------------------------------------- sidebar

def test_the_event_dropdown_round_trips_saved_state():
    from ui import sidebar
    for option in sidebar.EVENTS:
        t = {"against": "cut"}
        sidebar.set_event(t, option)
        assert sidebar.event_key(t) == option
    t = {"direction": "hold", "against": "cut"}
    sidebar.set_event(t, "hike")
    assert t == {"direction": "hike"}                 # no stale `against` left behind
    assert sidebar.event_key({}) == "hike"            # files that predate the field


def test_the_leg_line_names_receive_or_pay_for_every_event():
    from ui import sidebar
    hold = {"direction": "hold", "against": "hike", "side": "back", "points": 4.98, "size": 25.0}
    assert sidebar.leg_line(hold, []) == \
        "**Receive** — hold +4.98bp · 25bp hike -20.02bp · market 80% hold"
    fade_cut = {"direction": "cut", "side": "fade", "points": 20.0, "size": 25.0}
    assert sidebar.leg_line(fade_cut, []).startswith("**Pay** — hold +20bp")
    assert sidebar.leg_line({**hold, "points": None}, []) == \
        "**Receive** — back hold vs 25bp hike"
    assert "fewer hikes" in sidebar.leg_line({**hold, "points": 30.0}, [1, 2, 3])


# ------------------------------------------------------------ recall row

@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "MEETINGS_DIR", tmp_path)


def test_recall_row_names_the_hold(isolated):
    s = _state("hold", "back", 4.98, 0.14, against="hike", mode="decomposition")
    s["meeting"] = {"start": "2026-10-27", "end": "2026-10-28", "verified": True}
    store.save("2026-10-28", s)
    row = store.describe_trade("2026-10-28")
    assert row["text"] == "back hold vs 25bp hike · 4.98bp priced"
    assert row["q"] == "P(hold) 86.0% (1 − 70% × 20%)"
    s["probability"]["mode"] = "manual"
    store.save("2026-10-28", s)
    assert store.describe_trade("2026-10-28")["q"] == "P(hold) 86.0%"


# ---------------------------------------------------------------- export

def test_export_names_the_leg_for_every_event():
    hold = model.build(_state("hold", "back", 4.98, 0.14, against="hike"), as_of=AS_OF)
    md = report.render(hold)
    assert "Event-Priced Receive Trade" in md
    assert "back a hold against a 25bp hike" in md
    assert "Hold priced" in md and "P(hold)" in md
    fade_cut = model.build(_state("cut", "fade", 20.0, 0.6), as_of=AS_OF)
    assert "Event-Priced Pay Trade" in report.render(fade_cut)


@pytest.mark.parametrize("side", ["fade", "back"])
def test_export_ev_formula_matches_its_result(side):
    """The substitution line must evaluate to the EV printed under it."""
    M = model.build(_state("hike", side, 8.0, 0.1), as_of=AS_OF)
    md = report.render(M)
    want = ("8 - 25(0.1)" if side == "fade" else "25(0.1) - 8")
    assert want in md
