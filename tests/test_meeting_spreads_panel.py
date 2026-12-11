"""The spread-matrix panel, driven through its own widgets with `AppTest`:
the grid's controls, the pick band with and without kept history, and the
decision band under it.

`AppTest` sets widget values directly and reruns the script, which is the
only way to prove every control actually reaches the grid -- Streamlit's
dropdown renders its options off-canvas, out of reach of a browser click.
"""

from __future__ import annotations

import html
import re
import sys
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from streamlit.testing.v1 import AppTest

from core import bbsw
from core import meeting_spreads as ms
from tests.test_meeting_spreads import (AS_OF, MEETINGS, SPOT, ib_quotes, ir_quotes, path)
from ui import meeting_spreads as ui

ROOT = str(Path(__file__).resolve().parents[1])

# Cash 3.88 then a cut, six hikes and a stale tail, on the 2027 RBA dates:
# enough to exercise the span limit, the sign colours, the diagonal and the
# stale marking together.
GRID = f'''
import sys
sys.path.insert(0, {ROOT!r})
from datetime import date
from core import meeting_spreads as ms
from core.rba_calendar import Meeting
from core.strip import MeetingStep, StripPath
from ui.meeting_spreads import meeting_spread_matrix
from ui.theme import LIGHT

def step(y, m, d, r, code, stale=False):
    return MeetingStep(meeting=Meeting(date(y, m, d - 1), date(y, m, d), True),
        month=date(y, m, 1), code=code, source="blend", days_in_month=30,
        days_before=10, days_after=20, implied_month_rate=r, r_before=3.88,
        r_after=r, step_bp=0.0, cum_bp=(r - 3.88) * 100, prob=0.0, stale=stale)

steps = [step(2027, 2, 9, 3.63, "IBG7"), step(2027, 3, 23, 4.007, "IBH7"),
         step(2027, 5, 4, 4.1918, "IBK7"), step(2027, 6, 22, 4.3091, "IBM7"),
         step(2027, 8, 10, 4.4687, "IBQ7"), step(2027, 9, 28, 4.5555, "IBU7"),
         step(2027, 11, 2, 4.6346, "IBX7"), step(2027, 12, 14, 9.99, "IBZ7", stale=True)]
meeting_spread_matrix(ms.from_strip(StripPath(3.88, 25.0, steps)), LIGHT, "t",
                      accrual="ACCRUAL NOTE")
'''


def _run(script: str = GRID, **widgets) -> AppTest:
    at = AppTest.from_string(script, default_timeout=30).run()
    assert not at.exception, at.exception
    for key, value in widgets.items():
        widget = next(w for w in (*at.toggle, *at.selectbox, *at.button_group)
                      if w.key == f"t_{key}")
        widget.set_value(value)
    if widgets:
        at.run()
        assert not at.exception, at.exception
    return at


def _grid(at: AppTest) -> str:
    return next(m.value for m in at.markdown if "fomc-table" in m.value)


def _rows(text: str) -> list[str]:
    return re.findall(r"<tr[^>]*>(.*?)</tr>", text.split("<tbody>", 1)[1], re.S)


def _cells(row: str) -> list[str]:
    return re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)


def _metric(at: AppTest, label: str) -> str:
    pat = re.compile(r'class="fomc-fig-l"[^>]*>' + re.escape(html.escape(label))
                     + r'</span><span class="fomc-fig-v"[^>]*>(.*?)</span>')
    return next(html.unescape(m.group(1)) for md in at.markdown
                if (m := pat.search(md.value)))


def _md(at: AppTest) -> list[str]:
    return [m.value for m in at.markdown]


# ------------------------------------------------------------------- the grid

def test_defaults_draw_the_full_shaded_grid_at_two_decimals():
    at = _run()
    rows = _rows(_grid(at))
    assert len(rows) == 9                         # cash + 8 meetings
    assert _cells(rows[0])[3] == "-25.00"         # cash -> 09 Feb: 3.63 - 3.88
    assert "background:rgba(" in _grid(at)


def test_the_span_control_actually_cuts_the_grid():
    at = _run(span="Nearest 6")
    assert len(_rows(_grid(at))) == 7
    assert "IBX7" not in _grid(at) and "IBZ7" not in _grid(at)


def test_the_headline_numbers_follow_the_span_they_describe():
    full, cut = _run(), _run(span="Nearest 6")
    assert _metric(full, "Cycle peak") != _metric(cut, "Cycle peak")
    assert _metric(cut, "Cycle peak") == "4.5555%"
    assert _metric(cut, "Cycle end move") == "+67.55bp"


def test_a_stale_back_contract_is_marked_and_does_not_end_the_cycle():
    at = _run()
    assert "IBZ7 !" in _grid(at)
    assert _metric(at, "Cycle end move") == "+75.46bp"
    assert _metric(at, "Cycle peak") == "4.6346%"


def test_upper_only_blanks_the_mirror_and_the_diagonal():
    first = _cells(_rows(_grid(_run(half="Upper only")))[1])
    assert first[2] == "" and first[3] == ""
    assert first[4] == "+37.70"


def test_one_decimal_place_rounds_every_cell():
    cash = _cells(_rows(_grid(_run(dp="1dp")))[0])
    assert cash[3] == "-25.0" and cash[4] == "+12.7"


def test_heatmap_off_moves_the_sign_into_the_text_colour():
    text = _grid(_run(heat=False))
    assert "background:rgba(" not in text
    cash = re.findall(r"<td[^>]*>", _rows(text)[0])
    assert "color:#e34948" in cash[3] and "color:#2a78d6" in cash[4]


def test_per_meeting_divides_each_spread_by_the_meetings_it_covers():
    at = _run(per=True)
    text = " ".join(_md(at))
    assert "over 1 meeting" in text and "bp a meeting" in text
    assert "Per meeting divides" in text


def test_an_empty_matrix_says_so_instead_of_drawing_nothing():
    script = GRID.split("meeting_spread_matrix(ms.from_strip")[0] + (
        "meeting_spread_matrix(ms.SpreadMatrix([], 'meeting', 3.88), LIGHT, 't')\n")
    at = AppTest.from_string(script, default_timeout=30).run()
    assert not at.exception
    assert any("No forward path" in m for m in _md(at))


# ------------------------------------------------- too little kept history

def test_too_little_history_hides_the_z_parts_and_says_so_once():
    at = _run()
    md = _md(at)
    assert sum("ACCRUAL NOTE" in m for m in md) == 1
    assert not any(w.key == "t_values" for w in at.button_group)    # no Z-score view
    assert any("Picked spread" in m for m in md)
    assert not any("Spread history" in m for m in md)
    # The pick and its carry ladder still show: they need no history.
    assert any("dx-carry" in m for m in md) and any("dx-next" in m for m in md)
    assert not any("dx-react" in m for m in md)
    assert any("msc-row" in m for m in md)                           # split by meeting
    assert at.session_state["t_meeting_short"] == "Cash rate"        # opens on the front
    assert at.session_state["t_meeting_long"] == "09 Feb 27"


def test_the_ib_contracts_open_on_the_first_month_that_carries_a_meeting():
    """IBF7 holds no undecided meeting -- cash against it has nothing to
    split -- so the pick opens on cash against IBG7, February's month."""
    script = GRID.split("meeting_spread_matrix(ms.from_strip")[0] + (
        "from tests.test_meeting_spreads import SPOT, ib_quotes, path\n"
        "meeting_spread_matrix(ms.from_ib(ib_quotes(), SPOT, path()), LIGHT, 't',"
        " accrual='ACCRUAL NOTE')\n")
    at = _run(script)
    assert (at.session_state["t_ib_short"], at.session_state["t_ib_long"]) == (
        "Cash rate", "IBG7")
    ladder = next(m for m in _md(at) if 'class="dx dx-carry' in m)
    assert ">Feb 27<" in ladder and ">68%<" in ladder              # 19 of 28 days


def test_the_ladder_reads_in_a_dollars_a_lot():
    at = _run(dx_units="A$/lot")
    ladder = next(m for m in _md(at) if "dx-carry" in m)
    assert "Carry by meeting · A$/lot" in ladder
    # Cash against Feb carries February whole: a 25bp hike is 25 x A$24.66.
    assert ">+616<" in ladder
    nxt = next(m for m in _md(at) if "dx-next" in m)
    assert "A$" in nxt


def test_the_desk_line_names_the_trade_by_its_own_move_and_side():
    script = GRID.replace('accrual="ACCRUAL NOTE")', 'accrual="ACCRUAL NOTE", desk={'
                          '"move": "hike", "side": "fade", "words": "back hold vs 25bp hike",'
                          ' "meeting": "2027-02-09"})')
    nxt = next(m for m in _md(_run(script)) if "dx-next" in m)
    assert "Your trade (back hold vs 25bp hike) fades the hike at Feb" in nxt
    assert "a hold is <b>+25.0bp</b>" in nxt          # the 25bp cut priced comes out


# -------------------------------------------------- with kept history

HISTORY = f'''
import sys
sys.path.insert(0, {ROOT!r})
from datetime import date, timedelta
from core import meeting_spreads as ms
from tests.test_meeting_spreads import path
from ui.meeting_spreads import meeting_spread_matrix
from ui.theme import LIGHT

mx = ms.from_strip(path())
today = date(2027, 1, 11)
days, d = [], date(2026, 9, 1)
while d < today:
    if d.weekday() < 5:
        days.append(d)
    d += timedelta(days=1)
series = {{}}
for k, n in enumerate(mx.nodes):
    series[n.key] = [(day, n.rate + 0.001 * k * ((i % 3) - 1)
                      + (0.03 * k if day >= date(2026, 11, 3) else 0))
                     for i, day in enumerate(days)]
decisions = (date(2026, 9, 29), date(2026, 11, 3), date(2026, 12, 8))
cash = [(day, 3.35 if day <= date(2026, 11, 3) else 3.60) for day in days]
history = {{"series": series, "today": today, "note": "test", "decisions": decisions,
           "size": 25.0, "events": {{"series": series, "since": days[0],
                                     "decisions": decisions, "cash": cash}}}}
meeting_spread_matrix(mx, LIGHT, "t", history=history)
'''


@pytest.mark.parametrize("values, per", [("Spread", False), ("Spread", True),
                                         ("Z-score", False)])
def test_the_panel_renders_each_view_with_history(values, per):
    at = AppTest.from_string(HISTORY, default_timeout=30)
    at.session_state["t_values"] = values
    at.session_state["t_per"] = per
    at.run()
    assert not at.exception, at.exception
    text = " ".join(_md(at))
    toggle = next(t for t in at.toggle if t.key == "t_per")
    assert toggle.disabled == (values == "Z-score")
    if values == "Z-score":
        assert "sd " in text and "kept closes" in text and "Z-score: today" in text
    assert "Spread history" in text


def _ranked() -> list:
    """The history script's cells by |z|, rebuilt by hand."""
    mx = ms.from_strip(path())
    today = date(2027, 1, 11)
    days, d = [], date(2026, 9, 1)
    while d < today:
        if d.weekday() < 5:
            days.append(d)
        d += timedelta(days=1)
    series = [[(day, n.rate + 0.001 * k * ((i % 3) - 1)
                + (0.03 * k if day >= date(2026, 11, 3) else 0))
               for i, day in enumerate(days)] for k, n in enumerate(mx.nodes)]
    start = today - timedelta(days=ui.WINDOWS["3M"])
    zs = {}
    for i in range(len(mx.nodes)):
        for j in range(i + 1, len(mx.nodes)):
            z = ms.spread_z(series[i], series[j], mx.bp(i, j), start, today)
            if z is not None:
                zs[(mx.nodes[i].label, mx.nodes[j].label)] = z.z
    return ms.rank_by_abs_z(zs)


def test_the_spread_history_opens_on_the_largest_z_and_steps_down():
    at = AppTest.from_string(HISTORY, default_timeout=30).run()
    assert not at.exception
    ranked = _ranked()
    assert len(ranked) >= 2
    pick = lambda: (at.session_state["t_meeting_short"], at.session_state["t_meeting_long"])
    assert pick() == ranked[0]
    at.button(key="t_meeting_znext").click().run()
    assert pick() == ranked[1]
    at.button(key="t_meeting_zprev").click().run()
    at.button(key="t_meeting_zprev").click().run()
    assert pick() == ranked[-1]


def test_the_band_follows_the_pick_and_reads_the_outcome_off_the_cash_target():
    at = AppTest.from_string(HISTORY, default_timeout=30)
    at.session_state["t_meeting_short"] = "Cash rate"
    at.session_state["t_meeting_long"] = "09 Feb 27"
    at.run()
    assert not at.exception, at.exception
    md = _md(at)
    heads = [k for k, v in enumerate(md) if "Spread history" in v or "Decision exposure" in v]
    assert len(heads) == 2 and "Spread history" in md[heads[0]]
    react = next(v for v in md if "dx-react" in v)
    assert 'dx-glyph hike">▲' in react                # 3 Nov: target up 25bp
    assert 'dx-glyph hold">–' in react                # 8 Dec: held


# ------------------------------------------------- every pair, every axis

def _axes() -> list[ms.SpreadMatrix]:
    p = path()
    cv = bbsw.analyse(ir_quotes(), p, MEETINGS, 25.0, as_of=AS_OF)
    return [ms.from_strip(p), ms.from_ib(ib_quotes(), SPOT, p), ms.from_bills(cv, SPOT, path=p)]


def test_every_pair_on_every_axis_renders_in_both_units():
    for mx in _axes():
        n = len(mx.nodes)
        for i in range(n):
            for j in range(n):
                if i == j:
                    continue
                parts = ui.band_parts(mx, None, i, j, 25.0, "A$/lot")
                if parts is None:          # e.g. cash against IBF7: no meeting between
                    assert not any(abs(c.weight) > 1e-9 for c in ms.carries(mx, i, j))
                    continue
                assert parts[2] is None    # no history, no decision days
                for units in ui.UNITS:
                    for block in ui.band_parts(mx, None, i, j, 25.0, units)[:2]:
                        assert "nan" not in block.lower() and "None" not in block


def test_the_ir_ladder_says_a_bill_past_the_strip_holds_meetings_it_cannot_split():
    mx = _axes()[2]
    nxt, ladder, _ = ui.band_parts(mx, None, 1, 2)
    assert "IRM7 runs past 22 Jun 27, the last meeting the strip prices" in nxt


# --------------------------------------------- history off the kept days

def _ctx(as_of: date = AS_OF):
    return SimpleNamespace(as_of=as_of, meetings=MEETINGS)


def _kept(n: int, kind: str = "ib") -> dict:
    days, d = [], AS_OF - timedelta(days=1)
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    from dataclasses import replace
    make = ib_quotes if kind == "ib" else (lambda day: [replace(q, asof=day)
                                                         for q in ir_quotes()])
    return {day: make(day) for day in days}


def test_fewer_kept_days_than_the_minimum_give_one_note_and_no_history(monkeypatch):
    kept = _kept(ms.Z_MIN_POINTS - 1)
    kept[AS_OF] = ib_quotes(AS_OF)                    # today's own does not count
    monkeypatch.setattr(ui, "src_quotes", lambda kind, until: kept)
    hist, note = ui.spread_histories(_ctx(), ms.from_strip(path()), 25.0)
    assert hist is None
    assert f"need {ms.Z_MIN_POINTS} days" in note and f"; {ms.Z_MIN_POINTS - 1} are" in note


def test_enough_kept_days_build_every_axis_history_off_the_settlements(monkeypatch):
    from ui import sources
    ib, ir = _kept(ms.Z_MIN_POINTS), _kept(ms.Z_MIN_POINTS, "ir")
    monkeypatch.setattr(ui, "src_quotes", lambda kind, until: ib if kind == "ib" else ir)
    monkeypatch.setattr(sources, "cash_target_history", lambda: [(date(2026, 12, 9), 3.60)])
    for mx in _axes():
        hist, note = ui.spread_histories(_ctx(), mx, 25.0)
        assert note is None and hist["days"] == ms.Z_MIN_POINTS
        # Every node has a close on every kept day, keyed as the grid keys it.
        for node in mx.nodes:
            assert len(hist["series"].get(node.key) or []) == ms.Z_MIN_POINTS, (
                mx.axis, node.label)
        # Every kept day holds the same strip, so each line is flat at today's.
        for node in mx.nodes:
            assert hist["series"][node.key][-1][1] == pytest.approx(node.rate)
        assert hist["series"][ms.SPOT_KEY][0][0] < AS_OF          # today is the live dot


def test_an_unpriced_trade_leaves_the_read_on_the_strips_own_move():
    """An unpriced sidebar trade is only a default: the timing and count lines
    follow the way the strip leans (hikes, here) until the trade is priced."""
    desk = ('"move": "cut", "side": "fade", "words": "fade 25bp cut", '
            '"meeting": "2027-02-09"')
    unpriced = GRID.replace('accrual="ACCRUAL NOTE")',
                            'accrual="ACCRUAL NOTE", desk={' + desk + ', "priced": False})')
    priced = GRID.replace('accrual="ACCRUAL NOTE")',
                          'accrual="ACCRUAL NOTE", desk={' + desk + ', "priced": True})')
    lines = next(m for m in _md(_run(unpriced)) if "dx-next" in m)
    assert "one hike fewer" in lines and "one cut fewer" not in lines
    lines = next(m for m in _md(_run(priced)) if "dx-next" in m)
    assert "one cut fewer" in lines                   # a priced trade's own move
