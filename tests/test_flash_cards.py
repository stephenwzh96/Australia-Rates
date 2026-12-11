"""Flash cards: a recs run's trade, kept on the rail as a snapshot."""

from __future__ import annotations

from datetime import date

import pytest

from core import trade_recs as tr
from ui.theme import LIGHT

from test_trade_recs import V3, _answer, _rec

AS_OF = date(2026, 9, 28)
RUN = {"stamp": "2026-09-28T09:15:00", "as_of": "2026-09-28", "meeting": "2026-11-03",
       "model": "claude-opus-5-5", "limits": {"daily_limit": 1500.0},
       "spans": [{"key": "event", "label": "Next tier-1 print", "ends": "2026-09-30",
                  "anchor": "Monthly CPI"}]}


def _trade():
    return tr.parse(_answer(_rec(**V3)), AS_OF).recs[0]


def test_a_card_keeps_the_trade_whole_and_says_where_it_came_from():
    from ui import flash_cards as fc

    rec = _trade()
    card = fc.make_card(RUN, rec)
    assert card["id"] == "2026-09-28T09:15:00#event"
    assert tr.rec_from_dict(card["rec"]) == rec          # nothing lost on the way
    assert card["span"]["anchor"] == "Monthly CPI" and card["daily_limit"] == 1500.0


def _keys(rows):
    import re

    return [re.search(r'class="k">(.*?)</span>', r).group(1) for r in rows]


def _vals(rows):
    import html
    import re

    return [html.unescape(re.search(r'class="v[^"]*"[^>]*>(.*?)</span>', r).group(1)) for r in rows]


def test_a_card_has_the_desk_cards_rows_in_the_desk_cards_order():
    """Laid out as the desk's own card: the same sections and labels, the
    rec's numbers where it has them, the value left blank where it does not."""
    from ui import flash_cards as fc

    view = fc.card_view(fc.make_card(RUN, _trade()), AS_OF, 1500.0, LIGHT)
    assert view.title == "Sep 2026"
    assert view.qualifier == "Fade the November hike · 16.5bp entry"
    assert [label for label, _ in view.sections] == ["The trade", "The view and the edge",
                                                     "The size"]
    trade, edge, size = (rows for _, rows in view.sections)
    assert _keys(trade) == ["Leg", "To the decision", "Take profit", "Partial TP", "Stop loss",
                            "Review level", "Hard floor"]
    assert _vals(trade) == ["Receive — Receive IBX6", "2d · Monthly CPI", "9bp · +7.5bp", "",
                            "20bp · -3.5bp", "", ""]
    assert _keys(edge) == ["Market-implied P(win)", "Your P(win)", "Margin of safety",
                           "Expected value", "Max gain / max loss", "EV if the bloc votes yes"]
    assert _vals(edge) == ["", "70.0%", "", "+1.65bp", "+7.5 / -3.5  (1 : 0.5)", ""]
    # Sized as the desk sizes its own (default bankroll, quarter Kelly), in
    # A$: the same labels, and against an A$1,500 limit a breach.
    assert _keys(size) == ["Instrument", "Quarter Kelly size", "Max gain / max loss (A$)",
                           "Expected P&amp;L (A$)", "Growth captured", "Daily limit"]
    vals = _vals(size)
    assert vals[0] == "ASX 30-day interbank cash rate futures, Nov 2026 (A$24.66/bp)"
    assert vals[1].endswith("/bp)") and "lots (A$" in vals[1]
    assert vals[4].endswith("a.r.)") and vals[5].startswith("breach · ")
    assert vals[5].endswith("of A$1,500")
    assert view.ends == date(2026, 9, 30) and view.anchor == "Monthly CPI"
    assert not any("day" in w and "ago" in w for w in view.warnings)


def test_the_desk_card_has_a_row_for_every_level_even_when_it_is_not_set():
    """The rail's own card keeps a blank row for a level the desk has not
    set, so it and a trade rec's card line up row for row."""
    import inspect

    from ui import verdict

    src = inspect.getsource(verdict._trade)
    assert 'rows.append(C.verdict_row(name, ""))' in src


def test_a_two_outcome_rec_sizes_exactly_as_the_desk_ladder():
    """With two outcomes the scenario Kelly is the desk's binary Kelly: the
    same fraction, lots, dollars, growth and limit check as build_ladder."""
    from core import sizing

    for pts, q, side, dv01 in [(4.21, 0.10, "fade", sizing.IB_DV01),
                               (11.2, 0.75, "back", sizing.IR_DV01)]:
        lad = sizing.build_ladder(pts, 25.0, q, side, 250000, dv01, 50000, 8, selected=1 / 3)
        r = lad.selected
        p_win = (1 - q) if side == "fade" else q
        gain, loss = (pts, 25.0 - pts) if side == "fade" else (25.0 - pts, pts)
        got = sizing.size_outcomes([(p_win, gain), (1 - p_win, -loss)],
                                   p_win * gain - (1 - p_win) * loss, dv01, 250000, 50000, 8, 1 / 3)
        assert got.f_star == pytest.approx(lad.f_star) and got.contracts == r.contracts
        assert got.max_loss == pytest.approx(r.max_loss) and got.max_gain == pytest.approx(r.max_gain)
        assert got.expected_pnl == pytest.approx(r.expected_pnl)
        assert got.growth_share == pytest.approx(r.growth_share)
        assert got.annualised == pytest.approx(r.annualised)
        assert got.within_daily_limit == r.within_daily_limit


def test_a_rec_with_no_edge_is_not_sized():
    from core import sizing

    got = sizing.size_outcomes([(0.5, 2.0), (0.5, -3.0)], -0.5, sizing.IB_DV01)
    assert got.error == "no edge — do not size" and got.contracts == 0


def test_a_card_from_an_older_run_warns_that_its_levels_are_old():
    from ui import flash_cards as fc

    view = fc.card_view(fc.make_card(RUN, _trade()), date(2026, 10, 1), 1500.0, LIGHT)
    assert any("from 3 days ago" in w for w in view.warnings)
    assert _vals(view.sections[0][1])[1] == "passed 30 Sep · Monthly CPI"


def test_a_broken_card_asks_to_be_added_again_rather_than_failing():
    from ui import flash_cards as fc

    view = fc.card_view({"id": "x", "rec": {"horizon": "?"}}, AS_OF, 1500.0, LIGHT)
    assert view.sections is None and view.title == "Flash card"


def test_cards_are_saved_newest_first_once_each_and_removed_by_id(tmp_path, monkeypatch):
    from state import store

    monkeypatch.setattr(store, "FLASH_CARDS_FILE", tmp_path / "_flash_cards.json")
    assert store.load_flash_cards() == []
    store.save_flash_card({"id": "a", "n": 1})
    store.save_flash_card({"id": "b"})
    store.save_flash_card({"id": "a", "n": 2})             # pinned again: moves up
    assert [(c["id"], c.get("n")) for c in store.load_flash_cards()] == [("a", 2), ("b", None)]
    store.remove_flash_card("a")
    assert [c["id"] for c in store.load_flash_cards()] == ["b"]


def test_an_unreadable_card_file_is_no_cards(tmp_path, monkeypatch):
    from state import store

    bad = tmp_path / "_flash_cards.json"
    bad.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(store, "FLASH_CARDS_FILE", bad)
    assert store.load_flash_cards() == []


def _rail_app(tmp_path):
    """The rail's stepper and card, alone, on a card file in tmp_path."""
    from pathlib import Path

    from streamlit.testing.v1 import AppTest

    root = str(Path(__file__).resolve().parents[1])
    return AppTest.from_string(f'''
import sys
sys.path.insert(0, {root!r})
from datetime import date
from pathlib import Path
from state import store
from ui import flash_cards
from ui.theme import LIGHT
store.FLASH_CARDS_FILE = Path({str(tmp_path / "_flash_cards.json")!r})
card = flash_cards.switcher()
if card is None:
    import streamlit as st
    st.markdown("DESK TRADE")
else:
    import streamlit as st
    st.markdown(flash_cards.card_view(card, date(2026, 9, 28), 1500.0, LIGHT).qualifier)
    flash_cards.delete_button(card)
''')


def test_a_fresh_session_opens_on_the_desk_and_steps_through_every_card(tmp_path, monkeypatch):
    # A new session has no pick yet: the rail must set it before reading it.
    from state import store
    from ui import flash_cards as fc

    monkeypatch.setattr(store, "FLASH_CARDS_FILE", tmp_path / "_flash_cards.json")
    rec = _trade()
    store.save_flash_card(fc.make_card(RUN, rec))
    store.save_flash_card(fc.make_card({**RUN, "stamp": "2026-09-27T09:00:00"}, rec))

    at = _rail_app(tmp_path).run()
    assert not at.exception
    text = lambda: " ".join(m.value for m in at.markdown)       # noqa: E731
    assert "DESK TRADE" in text() and "Desk trade" in text()
    at.button(key="rail_next").click().run()
    assert "Flash card 1 of 2" in text() and "Fade the November hike" in text()
    at.button(key="rail_next").click().run()
    assert "Flash card 2 of 2" in text()
    at.button(key="rail_next").click().run()                   # wraps to the desk
    assert "DESK TRADE" in text()
    at.button(key="rail_prev").click().run()                   # and back round
    assert "Flash card 2 of 2" in text()


def test_deleting_a_card_takes_it_off_the_rail_and_out_of_the_file(tmp_path, monkeypatch):
    from state import store
    from ui import flash_cards as fc

    monkeypatch.setattr(store, "FLASH_CARDS_FILE", tmp_path / "_flash_cards.json")
    card = fc.make_card(RUN, _trade())
    store.save_flash_card(card)

    at = _rail_app(tmp_path).run()
    at.button(key="rail_next").click().run()
    at.button(key=f"fc_rm_{card['id']}").click().run()
    assert not at.exception
    assert store.load_flash_cards() == []
    assert "DESK TRADE" in " ".join(m.value for m in at.markdown)
    assert not [b for b in at.button if b.key == "rail_next"]     # no cards: no stepper


def test_max_gain_and_loss_are_the_outcomes_held_to_exit_as_on_the_desk_card():
    """The desk card's definition (core.pricing.max_gain / max_loss): the best
    and worst outcome held to the end, whatever the take profit and stop say.
    An IR calendar spread whose cut tail makes +46.5bp and whose grind loses
    10bp; the target (+8.5bp) and stop (-12bp) stay in their own rows, and the
    size is the desk's Kelly rung on those outcomes, in A$."""
    import re

    from core import sizing
    from ui import flash_cards as fc

    scen = [{"outcome": "Cut tail", "prob": 0.15, "pnl_bp": 46.5},
            {"outcome": "Hawkish grind", "prob": 0.45, "pnl_bp": -10.0},
            {"outcome": "In line", "prob": 0.40, "pnl_bp": 4.0}]
    rec = tr.parse(_answer(_rec(
        "medium", direction="flattener", expression="Sell 40 lots of IRZ6/IRH7",
        instrument="ASX 90-day bank bill futures, IRZ6/IRH7", entry_bp=26.5, target_bp=18.0,
        stop_bp=38.5, scenarios=scen, lots=40, bp_value_aud=24.12)), AS_OF).recs[0]
    card = {"id": "x", "rec": tr.rec_to_dict(rec), "run_stamp": "2026-10-20T20:47:13",
            "span": {"ends": "2027-01-15", "anchor": ""}, "daily_limit": 50000.0}
    bank = fc.Bankroll(250000.0, 1 / 3, 8)
    view = fc.card_view(card, date(2026, 10, 20), 50000.0, LIGHT, bank=bank)
    rows = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", r)) for _, rr in view.sections for r in rr]
    assert any("Max gain / max loss +46.5 / -10 (1 : 0.2)" in r for r in rows)
    assert any("Leg Flattener — Sell IRZ6/IRH7" in r for r in rows)     # no lot count
    assert any("Take profit 18bp · +8.5bp" in r for r in rows)
    assert any("Stop loss 38.5bp · -12.0bp" in r for r in rows)
    want = sizing.size_outcomes([(s["prob"], s["pnl_bp"]) for s in scen], rec.ev_bp, 24.12,
                                250000.0, 50000.0, 8, 1 / 3)
    assert want.position_dv01 * 10.0 == pytest.approx(want.max_loss)   # the worst case is the risk
    assert any(f"Third Kelly size {want.contracts:,} lots (A${want.position_dv01:,.0f}/bp)" in r
               for r in rows)
    assert any(f"Max gain / max loss (A$) +{want.max_gain:,.0f} / -{want.max_loss:,.0f}" in r
               for r in rows)
    assert any(f"Daily limit pass · {want.max_loss / 50000:.0%} of A$50,000" in r for r in rows)


def test_a_card_without_a_daily_cap_is_not_a_breach_and_all_losses_print_no_ratio():
    """No cap on the card or the rail is no limit, not a limit of zero; and a
    set of outcomes that all lose has no gain to put a ratio on."""
    import re

    from ui import flash_cards as fc

    scen = [{"outcome": "Cut tail", "prob": 0.5, "pnl_bp": 20.0},
            {"outcome": "Grind", "prob": 0.5, "pnl_bp": -10.0}]
    rec = tr.parse(_answer(_rec(
        "medium", direction="flattener", expression="Sell 40 lots of IRZ6/IRH7",
        instrument="IRZ6/IRH7", entry_bp=26.5, target_bp=18.0, stop_bp=38.5,
        scenarios=scen, lots=40, bp_value_aud=24.12)), AS_OF).recs[0]
    card = {"id": "x", "rec": tr.rec_to_dict(rec), "run_stamp": "2026-10-20T20:47:13",
            "span": {"ends": "2027-01-15", "anchor": ""}}
    view = fc.card_view(card, date(2026, 10, 20), None, LIGHT,
                        bank=fc.Bankroll(250000.0, 1 / 3, 8))
    rows = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", r)) for _, rr in view.sections for r in rr]
    assert any("Daily limit pass · no cap" in r for r in rows)

    losing = [{"outcome": "A", "prob": 0.5, "pnl_bp": -2.0},
              {"outcome": "B", "prob": 0.5, "pnl_bp": -5.0}]
    rec = tr.parse(_answer(_rec(
        "medium", direction="flattener", expression="Sell 40 lots of IRZ6/IRH7",
        instrument="IRZ6/IRH7", entry_bp=26.5, target_bp=18.0, stop_bp=38.5,
        scenarios=losing, lots=40, bp_value_aud=24.12)), AS_OF).recs[0]
    card["rec"] = tr.rec_to_dict(rec)
    view = fc.card_view(card, date(2026, 10, 20), None, LIGHT,
                        bank=fc.Bankroll(250000.0, 1 / 3, 8))
    rows = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", r)) for _, rr in view.sections for r in rr]
    gl = next(r for r in rows if "Max gain / max loss" in r and "A$" not in r)
    assert "1 :" not in gl
