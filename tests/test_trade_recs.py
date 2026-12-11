"""Trade recs: the answer is read defensively, and the tickets draw what it says."""

from __future__ import annotations

import json
from datetime import date

import pytest

from core import trade_recs as tr

AS_OF = date(2026, 9, 28)
ABS = "https://www.abs.gov.au/statistics/economy/price-indexes-and-inflation/x"


def _rec(horizon="event", **over):
    base = {
        "horizon": horizon, "title": "Fade the November hike",
        "expression": "Receive IBX6", "instrument": "ASX 30-day interbank cash rate futures, Nov 2026",
        "direction": "receive", "entry": "16.5bp priced", "target": "9bp", "stop": "20bp",
        "entry_bp": 16.5, "target_bp": 9.0, "stop_bp": 20.0, "conviction": 3,
        "sizing": "half normal risk", "exit_by": "2026-09-30",
        "catalyst": "Monthly CPI", "thesis": "The strip overprices November.",
        "fundamental": [{"point": "Trimmed mean is cooling on a 3-month basis.",
                         "source": "app:Inflation"}],
        "quantitative": [{"figure": "+16.5bp", "reading": "priced for November", "source": "app:Pricing"}],
        "risks": [{"risk": "A hot print.", "source": ABS}],
        "wrong_if": "Monthly trimmed mean prints 0.4% or more.",
    }
    base.update(over)
    return base


def _answer(*recs, **top):
    return json.dumps({"regime": "Hawkish hold", "desk_view": "The price leads the data.",
                       "recommendations": list(recs),
                       "sources": [{"title": "ABS", "url": ABS},
                                   {"title": "no url", "url": "not a link"}], **top})


def test_three_horizons_come_back_in_desk_order():
    got = tr.parse(_answer(_rec("medium"), _rec("event"), _rec("meeting")), AS_OF)
    assert got.ok
    assert [r.horizon for r in got.recs] == ["event", "meeting", "medium"]
    assert got.regime == "Hawkish hold"
    assert [s.url for s in got.sources] == [ABS]                    # the non-URL is dropped


def test_a_trade_without_levels_or_sourced_reasons_is_dropped_and_said_so():
    no_levels = _rec("event", stop="")
    no_quant = _rec("meeting", quantitative=[{"figure": "", "reading": "x", "source": "app:Pricing"}])
    unsourced = _rec("medium", fundamental=[{"point": "Trust me.", "source": ""}])
    got = tr.parse(_answer(no_levels, no_quant, unsourced), AS_OF)
    assert not got.recs and not got.ok
    assert len(got.dropped) == 3
    assert any("without levels" in d for d in got.dropped)


def test_a_duplicate_horizon_keeps_the_first():
    got = tr.parse(_answer(_rec("event", title="first"), _rec("event", title="second")), AS_OF)
    assert [r.title for r in got.recs] == ["first"]
    assert got.dropped


def test_garbage_is_an_error_not_an_exception():
    assert tr.parse("no json here", AS_OF).error
    assert tr.parse("", AS_OF).error


def test_conviction_and_direction_are_clamped_to_their_scales():
    got = tr.parse(_answer(_rec(conviction=9, direction="YOLO")), AS_OF).recs[0]
    assert got.conviction == 5 and got.direction == "other"


def test_reward_risk_and_incoherent_levels():
    r = tr.parse(_answer(_rec()), AS_OF).recs[0]
    assert r.reward_bp == pytest.approx(7.5) and r.risk_bp == pytest.approx(3.5)
    assert r.reward_risk == pytest.approx(7.5 / 3.5)
    assert r.levels_coherent
    bad = tr.parse(_answer(_rec(stop_bp=5.0)), AS_OF).recs[0]    # stop on the target's side
    assert not bad.levels_coherent


def test_round_trip_through_the_saved_record():
    got = tr.parse(_answer(_rec("event"), _rec("meeting"), _rec("medium")), AS_OF)
    back = tr.from_dict(json.loads(json.dumps(tr.to_dict(got))))
    assert back == got


def test_source_tags():
    assert tr.source_tag("app:SMP & forecasts") == "SMP & forecasts"
    assert tr.source_tag("https://www.rba.gov.au/a/b") == "rba.gov.au"
    assert tr.source_tag("") == ""


def test_a_reason_citing_several_sources_gets_a_tag_and_a_link_for_each():
    p = tr.Point("x", "app:Street calls; https://www.devdiscourse.com/article/business/3990655-a-b"
                      "; https://www.rba.gov.au/speeches/x")
    assert [c.source_tag for c in p.cites] == ["Street calls", "devdiscourse.com", "rba.gov.au"]
    assert [c.grade for c in p.cites] == ["desk", "other", "primary"]
    assert p.cites[1].link == "https://www.devdiscourse.com/article/business/3990655-a-b"
    assert tr.Point("x", "app:Pricing").cites == (tr.Point("x", "app:Pricing"),)
    assert tr.Point("x", "").cites == ()
    assert len(tr.source_tag("app:" + "y" * 200)) == 40


def test_horizons_carry_real_dates():
    spans = tr.horizons(AS_OF, date(2026, 9, 30), "Monthly CPI", date(2026, 11, 3), "Nov 2-3, 2026")
    assert [s.key for s in spans] == ["event", "meeting", "medium"]
    # 90 days out is Sun 27 Dec; Sat 26 is Boxing Day, Fri 25 Christmas: the
    # last Sydney business day by then is Thu 24 Dec.
    assert spans[-1].ends == date(2026, 12, 24)
    assert spans[1].anchor == "Nov 2-3, 2026 RBA"


def test_the_prompt_names_every_horizon_and_carries_the_brief():
    spans = tr.horizons(AS_OF, date(2026, 9, 30), "Monthly CPI", date(2026, 11, 3), "Nov")
    text = tr.prompt("## Pricing\nSpot cash rate 3.60%", AS_OF, spans)
    assert all(f'"{k}"' in text for k in tr.HORIZON_ORDER)
    assert "Spot cash rate 3.60%" in text


def test_the_schema_requires_every_field_it_describes():
    item = tr.SCHEMA["properties"]["recommendations"]["items"]
    assert set(item["required"]) == set(item["properties"])


# ----------------------------------------------------------------- render

def test_the_case_escapes_model_text_and_takes_the_trades_tone():
    from ui.tabs import recs as tab

    r = tr.parse(_answer(_rec(thesis="<script>x</script>")), AS_OF).recs[0]
    out = tab._ticket(r, None)
    assert "<script>" not in out and "&lt;script&gt;" in out
    assert "rx-rec" in out and "rx-case" in out
    assert "\n" not in out                               # one line: never a code block


def test_the_ruler_pins_each_horizon_by_date():
    from ui.tabs import recs as tab

    spans = tr.horizons(AS_OF, date(2026, 9, 30), "Monthly CPI", date(2026, 11, 3), "Nov")
    out = tab._ruler(spans, None, AS_OF)
    assert 'left:2.30%' in out and 'left:100.00%' in out     # 2 and 87 days of 87


def test_horizons_close_together_keep_their_ticks_but_share_a_row_of_labels():
    # Oct 2026: quarterly CPI on Wed 28 and the RBA on Tue 3 Nov sit 6 days
    # apart on a 90-day ruler -- their labels would print one over the other.
    from ui.tabs import recs as tab

    start = date(2026, 10, 20)
    spans = tr.horizons(start, date(2026, 10, 28), "CPI (quarterly)", date(2026, 11, 3), "Nov")
    out = tab._ruler(spans, None, start)
    assert out.count('class="rx-pin-mark') == 3                # a tick on every date
    assert out.count('class="rx-pins') == 2                    # the near pair: one row
    near = out.split('class="rx-pins')[1]
    assert near.index("Wed 28 Oct") < near.index("Tue 03 Nov")  # in date order


def test_runs_are_saved_and_read_back_newest_first(tmp_path, monkeypatch):
    from state import store

    monkeypatch.setattr(store, "RECS_HISTORY_FILE", tmp_path / "_recs_history.json")
    monkeypatch.setattr(store, "_RESEARCH_BACKUP_DIR", tmp_path / "backups")
    store.save_recs_run({"stamp": "2026-09-27T10:00:00", "recs": {}})
    store.save_recs_run({"stamp": "2026-09-28T10:00:00", "recs": {}})
    assert [r["stamp"][:10] for r in store.load_recs_history()] == ["2026-09-28", "2026-09-27"]


def test_the_agent_runs_the_newest_desktop_cli_unless_one_is_named(tmp_path, monkeypatch):
    from data import agent

    for v in ("2.1.99", "2.1.281", "2.1.280", "notaversion"):
        d = tmp_path / "Claude" / "claude-code" / v
        d.mkdir(parents=True)
        (d / "claude.exe").write_bytes(b"")
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))   # not this machine's
    monkeypatch.delenv("CLAUDE_CODE_CLI", raising=False)
    assert agent.cli_path() == str(tmp_path / "Claude" / "claude-code" / "2.1.281" / "claude.exe")
    named = tmp_path / "mine.exe"
    named.write_bytes(b"")
    monkeypatch.setenv("CLAUDE_CODE_CLI", str(named))
    assert agent.cli_path() == str(named)


def _no_path_claude(monkeypatch):
    import shutil
    monkeypatch.setattr(shutil, "which", lambda name: None)


def test_the_desktop_cli_is_found_one_folder_down(tmp_path, monkeypatch):
    """Desktop 2.1.289+ keeps <version>/<hash>/claude.exe; the version is still
    the folder under claude-code, not the hash."""
    from data import agent

    for v, sub in (("2.1.281", None), ("2.1.293", "83cb0bd7fed4"), ("2.1.289", "e1f0154146bb")):
        d = tmp_path / "Claude" / "claude-code" / v
        d = d / sub if sub else d
        d.mkdir(parents=True)
        (d / "claude.exe").write_bytes(b"")
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    monkeypatch.delenv("CLAUDE_CODE_CLI", raising=False)
    assert agent.cli_path() == str(tmp_path / "Claude" / "claude-code" / "2.1.293"
                                   / "83cb0bd7fed4" / "claude.exe")


def test_the_store_apps_cli_is_found_from_outside_its_container(tmp_path, monkeypatch):
    """The MSIX desktop app's %APPDATA% writes land under its package's
    LocalCache; a server the launcher starts sees nothing at %APPDATA%."""
    from data import agent

    appdata, local = tmp_path / "Roaming", tmp_path / "Local"
    (appdata / "Claude").mkdir(parents=True)
    pkg = local / "Packages" / "Claude_pzs8sxrjxfjjc" / "LocalCache" / "Roaming" / "Claude"
    d = pkg / "claude-code" / "2.1.293" / "83cb0bd7fed4"
    d.mkdir(parents=True)
    (d / "claude.exe").write_bytes(b"")
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.delenv("CLAUDE_CODE_CLI", raising=False)
    _no_path_claude(monkeypatch)
    assert agent.cli_path() == str(d / "claude.exe")


def test_the_desktop_apps_claude_data_folder_is_searched(tmp_path, monkeypatch):
    """Since late Oct 2026 the desktop app keeps its copies under
    %LOCALAPPDATA%\\Claude-Data\\claude_<id>\\claude-code."""
    from data import agent

    appdata, local = tmp_path / "Roaming", tmp_path / "Local"
    appdata.mkdir()
    d = local / "Claude-Data" / "claude_pzs8sxrjxfjjc" / "claude-code" / "2.1.308" / "c17a819afb40"
    d.mkdir(parents=True)
    (d / "claude.exe").write_bytes(b"")
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.delenv("CLAUDE_CODE_CLI", raising=False)
    _no_path_claude(monkeypatch)
    assert agent.cli_choice() == (str(d / "claude.exe"), (2, 1, 308))


def test_a_claude_code_folder_in_a_place_never_seen_is_still_found(tmp_path, monkeypatch):
    from data import agent

    appdata, local = tmp_path / "Roaming", tmp_path / "Local"
    appdata.mkdir()
    d = local / "AnthropicSomethingNew" / "claude-code" / "2.1.400" / "abc123"
    d.mkdir(parents=True)
    (d / "claude.exe").write_bytes(b"")
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.delenv("CLAUDE_CODE_CLI", raising=False)
    _no_path_claude(monkeypatch)
    assert agent.cli_choice() == (str(d / "claude.exe"), (2, 1, 400))


def test_the_path_claude_competes_on_version(tmp_path, monkeypatch):
    import shutil
    from data import agent

    d = tmp_path / "Claude" / "claude-code" / "2.1.300"
    d.mkdir(parents=True)
    (d / "claude.exe").write_bytes(b"")
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    monkeypatch.delenv("CLAUDE_CODE_CLI", raising=False)
    monkeypatch.setattr(shutil, "which", lambda name: "C:/bin/claude.exe")
    monkeypatch.setattr(agent, "_reported_version", lambda exe: (2, 1, 63))
    assert agent.cli_path() == str(d / "claude.exe")
    monkeypatch.setattr(agent, "_reported_version", lambda exe: (2, 1, 350))
    assert agent.cli_path() == "C:/bin/claude.exe"


def test_a_too_old_cli_stops_the_run_before_it_starts(monkeypatch):
    from data import agent

    monkeypatch.setattr(agent, "cli_choice", lambda: ("C:/bin/claude.exe", (2, 1, 63)))
    ok, why = agent.available()
    assert not ok and "2.1.63" in why and "C:/bin/claude.exe" in why and "claude update" in why
    monkeypatch.setattr(agent, "cli_choice", lambda: ("C:/x/claude.exe", agent.MIN_VERSION))
    assert agent.available() == (True, "")
    monkeypatch.setattr(agent, "cli_choice", lambda: (None, ()))
    assert agent.available() == (True, "")


def test_a_too_old_cli_is_explained_not_reported_as_unknown():
    from data import agent

    said = 'API Error: 400 {"error":{"details":{"error_code":"claude_code_version_too_old"}}}'
    assert "newer Claude Code" in agent._explain(said)
    assert agent._explain("") == ""


# ------------------------------------------------------------- prompt v3

V3 = dict(fair_value="+10bp: one hike by February, not November", fair_bp=10.0,
          scenarios=[{"outcome": "Trimmed mean 0.4%+", "prob": 0.3, "pnl_bp": -3.5},
                     {"outcome": "0.3% in line", "prob": 0.5, "pnl_bp": 2.0},
                     {"outcome": "0.2% or less", "prob": 0.2, "pnl_bp": 7.5}],
          carry_bp=0.2, lots=20, bp_value_aud=24.66)


def test_the_app_does_the_arithmetic_the_answer_only_supplies_judgements():
    r = tr.parse(_answer(_rec(**V3)), AS_OF).recs[0]
    assert r.edge_bp == pytest.approx(6.5)               # receive: fair 10 below entry 16.5
    assert r.ev_bp == pytest.approx(-1.05 + 1.0 + 1.5 + 0.2)
    assert r.ev_risk == pytest.approx(r.ev_bp / 3.5)
    assert r.max_loss_aud == pytest.approx(20 * 24.66 * 3.5)
    pay = tr.parse(_answer(_rec(direction="pay", entry_bp=16.5, target_bp=20.0, stop_bp=14.0,
                                fair_bp=19.0)), AS_OF).recs[0]
    assert pay.edge_bp == pytest.approx(2.5)             # pay: fair above entry is the edge


def test_odds_that_do_not_make_one_distribution_draw_no_ev():
    half = tr.parse(_answer(_rec(scenarios=[{"outcome": "a", "prob": 0.5, "pnl_bp": 2},
                                            {"outcome": "b", "prob": 0.2, "pnl_bp": -1}])),
                    AS_OF).recs[0]
    assert half.ev_bp is None and not half.scenarios_coherent
    pct = tr.parse(_answer(_rec(scenarios=[{"outcome": "a", "prob": "45%", "pnl_bp": 2},
                                           {"outcome": "b", "prob": 55, "pnl_bp": -1}])),
                   AS_OF).recs[0]
    assert [s.prob for s in pct.scenarios] == pytest.approx([0.45, 0.55])
    assert pct.ev_bp == pytest.approx(0.45 * 2 - 0.55)
    one = tr.parse(_answer(_rec(scenarios=[{"outcome": "a", "prob": 1, "pnl_bp": 2}])), AS_OF).recs[0]
    assert one.ev_bp is None                              # one outcome is not a distribution


def test_a_long_thesis_loses_whole_sentences_never_half_a_word():
    long = " ".join(f"Sentence {i} says the strip overprices November by {i}bp." for i in range(80))
    r = tr.parse(_answer(_rec(thesis=long)), AS_OF).recs[0]
    assert len(r.thesis) <= 1200 and r.thesis.endswith("bp.")
    assert tr.clip("one two three four five six seven", 12) == "one two…"


def test_a_trade_without_an_exit_date_takes_its_horizons():
    spans = tr.horizons(AS_OF, date(2026, 9, 30), "Monthly CPI", date(2026, 11, 3), "Nov")
    got = tr.parse(_answer(_rec("event", exit_by=""), _rec("medium", exit_by="2026-11-20")),
                   AS_OF, spans)
    assert got.for_horizon("event").exit_by == date(2026, 9, 30)
    assert got.for_horizon("medium").exit_by == date(2026, 11, 20)     # an earlier exit stands


def test_sources_are_ranked_and_dated():
    assert tr.source_grade("https://www.rba.gov.au/x") == "primary"
    assert tr.source_grade("https://www.abs.gov.au/x") == "primary"
    assert tr.source_grade("https://www.aofm.gov.au/x") == "primary"
    assert tr.source_grade("https://www.asx.com.au/markets/x") == "primary"
    assert tr.source_grade("https://www.afr.com/markets/x") == "press"
    assert tr.source_grade("https://www.commbank.com.au/x") == "press"
    assert tr.source_grade("https://www.reuters.com/markets/x") == "press"
    assert tr.source_grade("https://www.tradingkey.com/analysis/x") == "other"
    assert tr.source_grade("app:Pricing") == "desk"
    got = tr.parse(json.dumps({
        "regime": "r", "desk_view": "d", "portfolio": "The two receivers share the Feb risk.",
        "recommendations": [_rec()],
        "sources": [{"title": "RBA", "url": "https://www.rba.gov.au/x", "published": "2026-09-24"},
                    {"title": "Blog", "url": "https://www.tradingkey.com/x", "published": ""}]}), AS_OF)
    assert [s.published for s in got.sources] == [date(2026, 9, 24), None]
    assert got.grades == {"primary": 1, "press": 0, "other": 1}
    assert got.portfolio.startswith("The two receivers")


def test_v3_round_trips_and_an_older_run_still_loads():
    got = tr.parse(_answer(_rec(**V3), portfolio="Net short the Feb step."), AS_OF)
    assert tr.from_dict(json.loads(json.dumps(tr.to_dict(got)))) == got
    old = tr.to_dict(tr.parse(_answer(_rec()), AS_OF))
    for x in old["recs"]:
        for k in ("fair_value", "fair_bp", "scenarios", "carry_bp", "lots", "bp_value_aud"):
            x.pop(k)
    old.pop("portfolio")
    back = tr.from_dict(old).recs[0]
    assert back.ev_bp is None and back.max_loss_aud is None and back.scenarios == ()


def test_the_v3_schema_requires_everything_it_describes():
    s = tr.SCHEMA
    assert set(s["required"]) == set(s["properties"])
    item = s["properties"]["recommendations"]["items"]
    scen = item["properties"]["scenarios"]["items"]
    src_item = s["properties"]["sources"]["items"]
    for obj in (item, scen, src_item):
        assert set(obj["required"]) == set(obj["properties"])


def test_the_prompt_states_both_clocks_and_keeps_to_stir_in_aud():
    from datetime import datetime

    from core import clock, sizing

    spans = tr.horizons(AS_OF, date(2026, 9, 30), "Monthly CPI", date(2026, 11, 3), "Nov")
    live = tr.prompt("## Pricing", AS_OF, spans, now=datetime(2026, 9, 28, 21, 30, tzinfo=clock.TZ))
    assert "21:30 in Sydney" in live and "07:30 in New York" in live
    assert "STIR only" in live and "exit by 2026-09-30" in live
    assert f"A${sizing.IB_DV01:.2f}" in live and f"A${sizing.IR_DV01:.2f}" in live
    assert "YM, XM" in live and "BBSW" in live and "RBA-dated OIS" in live
    assert "ASX sessions" in live
    replay = tr.prompt("## Pricing", AS_OF, spans, now=datetime(2026, 10, 9, 9, 0, tzinfo=clock.TZ))
    assert "as-of date is Monday 28 September 2026" in replay      # a replayed date: no clock


def test_sessions_count_the_as_of_day_and_skip_sydney_holidays():
    # Fri 2 Oct to Tue 6 Oct 2026: Fri, (Mon 5 is Labour Day in NSW), Tue.
    assert tr.sessions(date(2026, 10, 2), date(2026, 10, 6)) == 2
    assert tr.sessions(date(2026, 10, 9), date(2026, 10, 14)) == 4
    assert tr.sessions(date(2026, 10, 10), date(2026, 10, 10)) == 0  # a Saturday


def test_a_trade_reads_as_the_desk_card_with_its_case_beside_it():
    """The levels, odds, size and limit are the desk card's rows (the same
    renderer as a flash card); the case beside it keeps fair value, the
    scenarios and the reasoning."""
    from ui import flash_cards
    from ui.tabs import recs as tab
    from ui.theme import LIGHT

    r = tr.parse(_answer(_rec(**V3)), AS_OF).recs[0]
    out = tab._ticket(r, None, daily_limit=1500.0)
    assert "edge +6.5bp" in out and "Scenarios to exit" in out and "conviction 3/5" in out
    assert "rx-src" not in out             # sources sit under the tickets, not on each reason
    run = {"stamp": "s", "limits": {"daily_limit": 1500.0}, "spans": []}
    view = flash_cards.card_view(flash_cards.make_card(run, r), AS_OF, 1500.0, LIGHT,
                                 age_note=False)
    rows = " ".join(row for _, rr in view.sections for row in rr)
    assert "Kelly size" in rows and "breach · " in rows and "+1.65bp" in rows
    assert "A$24.66/bp" in rows and "(A$)" in rows
    # The strategist's own 20 lots against the run's limit warn beside the
    # reasoning; the card's daily limit is its Kelly size's, as on the desk.
    assert "larger than the daily limit" in out and "Strategist's size" in out
    assert not view.warnings
    bad = tr.parse(_answer(_rec(scenarios=[{"outcome": "<b>x</b>", "prob": 0.4, "pnl_bp": 1},
                                           {"outcome": "y", "prob": 0.4, "pnl_bp": 1}])), AS_OF).recs[0]
    out = tab._ticket(bad, None)
    assert "Odds sum to 80%" in out and "<b>x</b>" not in out


def test_the_ticket_arithmetic_is_one_list_the_screen_and_the_pdf_share():
    r = tr.parse(_answer(_rec(**V3)), AS_OF).recs[0]
    stats = dict((label, figure) for figure, label in tr.ticket_stats(r, daily_limit=1500.0))
    assert stats["bp to target"] == "7.5" and stats["bp to stop"] == "3.5"
    assert stats["bp EV"] == "+1.6" and stats[" EV per bp risked"] == "+0.47"
    assert stats[" at the stop (20 lots, 115% of the daily limit)"] == "A$1,726"
    assert tr.ticket_warnings(r, 1500.0) == [
        "The loss at the stop is larger than the daily limit — resize before trading it."]
    flipped = tr.parse(_answer(_rec(stop_bp=5.0)), AS_OF).recs[0]
    assert "same side of entry" in tr.ticket_warnings(flipped, None)[0]


# ------------------------------------------------------------- the brief

def test_the_brief_skips_a_failed_search_for_the_last_good_one():
    from ui.recs_brief import latest_run

    history = [{"stamp": "2026-10-09", "roundup": {"error": "timed out"}},
               {"stamp": "2026-10-08", "roundup": {"appearances": []}}]
    assert latest_run(history, "roundup")["stamp"] == "2026-10-08"
    assert latest_run([{"book": {"error": "x"}}], "book") is None


def test_a_past_strip_is_rebuilt_from_kept_settlements_never_from_todays_prices():
    from core import strip
    from data.asx import Quote

    a = Quote(date(2026, 11, 1), "IBX2026", price=96.40, asof=date(2026, 10, 9),
              change_one_day=0.01)
    b = Quote(date(2026, 12, 1), "IBZ2026", price=96.35, asof=date(2026, 10, 9))
    closes = {"IBX2026": [(date(2026, 10, 1), 96.45), (date(2026, 10, 2), 96.42)]}
    got = strip.quotes_on([a, b], closes, date(2026, 10, 2))
    assert [(q.symbol, q.price, q.asof, q.change_one_day) for q in got] == [
        ("IBX2026", 96.42, date(2026, 10, 2), None)]       # nothing kept for Dec: left out


def test_contract_volatility_scales_a_gap_the_app_did_not_run_to_one_session():
    import math

    from core.holidays import business_days
    from ui.recs_brief import _quiet_sigma

    days = business_days(date(2026, 10, 12), date(2026, 11, 24))      # 31 sessions
    rows = [(d, 96.0 + 0.01 * (i % 2)) for i, d in enumerate(days)]    # 1bp a session
    sigma, n = _quiet_sigma(rows, set())
    assert sigma == pytest.approx(1.0) and n == len(days) - 1
    # Kept every other session only: each 2bp change spans two sessions.
    gappy = [(d, 96.0 + 0.02 * (i % 2)) for i, d in enumerate(days[::2])]
    assert _quiet_sigma(gappy, set())[0] == pytest.approx(math.sqrt(2.0))
    assert _quiet_sigma(rows, {days[3]})[1] == len(days) - 2          # a release day left out
    assert _quiet_sigma(rows[:5], set()) is None                      # too few kept


# ------------------------------------------------------------- prompt v4

SPANS = tr.horizons(AS_OF, date(2026, 10, 28), "Monthly CPI", date(2026, 11, 3), "Nov 2-3, 2026")
RBA = "https://www.rba.gov.au/speeches/2026/sp-gov-2026-09-25.html"


def _finding(point="Bullock: the Board is not in a hurry to move.", url=RBA,
             published="2026-09-25", publisher="Reserve Bank of Australia"):
    return {"point": point, "url": url, "published": published, "publisher": publisher}


def test_every_research_beat_is_asked_with_the_brief_and_the_next_print():
    assert [b.key for b in tr.BEATS] == ["rba", "print", "street", "tape"]
    text = tr.research_prompt(tr.BEATS[1], "## Pricing\nSpot cash rate 3.60%", AS_OF, SPANS,
                              minutes=8)
    assert "Monthly CPI" in text and "2026-10-28" in text
    assert "Spot cash rate 3.60%" in text
    assert "YYYY-MM-DD" in text and "8 minutes" in text
    assert "Statement on Monetary Policy" in text            # no nowcast: anchor on the SMP
    for beat in tr.BEATS:
        assert beat.title in tr.research_prompt(beat, "", AS_OF, SPANS)


def test_the_research_schema_requires_everything_it_describes():
    s = tr.RESEARCH_SCHEMA
    item = s["properties"]["findings"]["items"]
    assert set(s["required"]) == set(s["properties"])
    assert set(item["required"]) == set(item["properties"])


def test_research_is_read_defensively():
    raw = json.dumps({"findings": [
        _finding(),
        _finding(point="No link.", url="not a url"),
        _finding(point="From the future.", published="2026-10-30"),
        _finding(point="An aggregator says CPI 0.3%.", url="https://www.tradingkey.com/x", published=""),
        _finding(point="AFR: trimmed mean seen 0.3% m/m.", url="https://www.afr.com/x",
                 published="2026-09-27", publisher="AFR"),
    ], "gaps": ["No bank preview of the September monthly CPI yet."]})
    got = tr.parse_research("print", raw, AS_OF)
    assert got.error is None
    assert [f.point[:7] for f in got.findings] == ["Bullock", "AFR: tr", "An aggr"]   # unranked last
    assert got.findings[0].published == date(2026, 9, 25) and got.findings[0].grade == "primary"
    assert got.gaps == ("No bank preview of the September monthly CPI yet.",)
    assert tr.parse_research("print", "nothing", AS_OF).error
    failed = tr.parse_research("rba", "", AS_OF, error="Timed out.")
    assert failed.error == "Timed out." and not failed.findings


def test_the_digest_dates_grades_and_names_what_failed():
    ok = tr.parse_research("rba", json.dumps({"findings": [_finding()], "gaps": ["Hauser: silent."]}),
                           AS_OF)
    bad = tr.parse_research("street", "", AS_OF, error="The research agent did not finish.")
    text = tr.digest([ok, bad])
    assert "## RBA communications" in text and "## Sell-side calls and positioning" in text
    assert "2026-09-25 · primary · Reserve Bank of Australia — Bullock" in text
    assert RBA in text
    assert "Not found: Hauser: silent." in text
    assert "researcher failed" in text and "did not finish" in text


def test_the_v4_prompt_works_from_the_research_and_cannot_search():
    text = tr.prompt("## Pricing", AS_OF, SPANS, research="## RBA communications\n- a finding",
                     minutes=21)
    assert "WEB RESEARCH" in text and "- a finding" in text
    assert "cannot search the web" in text and "WebFetch" in text
    assert "21 minutes" in text
    bare = tr.prompt("## Pricing", AS_OF, SPANS)
    assert "no web research" in bare.lower()


def test_a_one_call_run_searches_the_web_itself_and_carries_the_schema_in_words():
    text = tr.prompt("## Pricing", AS_OF, SPANS, search=True)
    assert "cannot search" not in text and "search the web" in text
    assert "researchers failed" not in text
    fmt = tr.answer_format()
    assert json.loads(fmt.split("\n", 1)[1]) == tr.SCHEMA


def test_the_workbuddy_prompt_drops_brief_sections_from_the_end_to_fit():
    from ui import recs_brief
    from ui.tabs import recs as tab

    brief = recs_brief.Brief(AS_OF, "## Desk\nkeep me\n\n## Pricing\n" + "x" * 5000
                             + "\n\n## Analysis\n" + "y" * 5000, SPANS)
    full, dropped = tab.wb_prompt(brief, AS_OF, limit=10**6)
    assert not dropped and "y" * 5000 in full
    short, dropped = tab.wb_prompt(brief, AS_OF, limit=len(full) - 100)
    assert dropped == ["Analysis"] and "keep me" in short and "y" * 5000 not in short
    assert "Left out to fit the agent's command line: Analysis" in short


def test_research_gets_under_a_third_of_the_run_and_at_most_eight_minutes():
    from ui.tabs import recs as tab

    assert tab.research_budget(20 * 60) == 6 * 60
    assert tab.research_budget(30 * 60) == 8 * 60
    assert tab.research_budget(60 * 60) == 8 * 60
    assert tab.DEFAULT_TIMEOUT == 30 and tab.DEFAULT_TIMEOUT in tab.TIMEOUTS


def test_the_meta_line_says_when_a_run_was_asked_to_wrap_up_and_bills_in_usd():
    from ui.tabs import recs as tab

    recs = tr.parse(_answer(_rec()), date(2026, 10, 11))
    run = {"stamp": "2026-10-11T09:34:00", "model": "claude-opus-5-5", "effort": "max",
           "seconds": 1500, "cost_usd": 12.5}
    line = tab._meta_line(run, recs, date(2026, 10, 11))
    assert "wrapped up early" not in line and "US$12.50 billed" in line
    assert "wrapped up early" in tab._meta_line({**run, "wrapped": True}, recs, date(2026, 10, 11))
    wb = tab._meta_line({**run, "backend": "workbuddy", "cost_usd": None}, recs,
                        date(2026, 10, 11))
    assert "WorkBuddy, one call" in wb and "billed" not in wb


# ------------------------------------------------------------- prompt v5

def test_every_trade_says_its_driver_and_the_one_it_beat():
    got = tr.parse(_answer(
        _rec("event", driver="event", alternative="Receive Feb on the WPI: no catalyst."),
        _rec("meeting", driver="Fundamental"), _rec("medium", driver="vibes")), AS_OF)
    event, meeting, medium = got.recs
    assert event.driver == "event" and event.driver_label == "Event-driven"
    assert event.alternative.startswith("Receive Feb")
    assert meeting.driver == "fundamental" and meeting.driver_label == "Fundamental"
    assert medium.driver == "" and medium.driver_label == ""          # off the scale: unsaid
    assert tr.from_dict(json.loads(json.dumps(tr.to_dict(got)))) == got
    old = tr.to_dict(got)
    for x in old["recs"]:
        x.pop("driver"), x.pop("alternative")
    assert tr.from_dict(old).recs[0].driver == ""                     # a v2 run still loads


def test_the_app_measures_payoff_skew_from_the_scenarios():
    r = tr.parse(_answer(_rec(**V3)), AS_OF).recs[0]
    assert r.skew == pytest.approx(7.5 / 3.5)            # largest gain over largest loss
    stats = dict((label, figure) for figure, label in tr.ticket_stats(r))
    assert stats[": 1 payoff skew"] == "2.1"
    no_loss = tr.parse(_answer(_rec(scenarios=[{"outcome": "a", "prob": 0.5, "pnl_bp": 2},
                                               {"outcome": "b", "prob": 0.5, "pnl_bp": 0}])),
                       AS_OF).recs[0]
    assert no_loss.skew is None                           # cannot lose: no ratio to draw
    broken = tr.parse(_answer(_rec(scenarios=[{"outcome": "a", "prob": 0.5, "pnl_bp": 9},
                                              {"outcome": "b", "prob": 0.2, "pnl_bp": -1}])),
                      AS_OF).recs[0]
    assert broken.skew is None                            # odds that are not one distribution
    assert tr.parse(_answer(_rec()), AS_OF).recs[0].skew is None


def test_the_v5_schema_asks_for_the_driver_and_the_runner_up():
    item = tr.SCHEMA["properties"]["recommendations"]["items"]
    assert item["properties"]["driver"]["enum"] == ["event", "fundamental"]
    assert {"driver", "alternative"} <= set(item["required"])


def test_the_v5_prompt_hunts_asymmetry_and_screens_both_drivers():
    text = tr.prompt("## Pricing", AS_OF, SPANS)
    low = text.lower()
    assert "asymmetr" in low and "skew" in low
    assert "event-driven" in low and "fundamental candidate" in low
    assert '"driver"' in text and '"alternative"' in text
    assert "asymmetric" in tr.SYSTEM.lower()


# ------------------------------------------------------------- prompt v6

def test_the_v6_prompt_starts_from_the_path_and_trades_the_near_meeting_through_the_rba():
    text = tr.prompt("## Pricing", AS_OF, SPANS)
    low = text.lower()
    assert "your own odds" in low and "ladder" in low and "widest" in low
    assert "blackout" in low and "wednesday before" in low
    assert "press conference" in low and "monetary policy board" in low
    assert "vote split" in low and "never attributed" in low
    assert "risk premium" in low and "bbsw-ois basis" in low
    assert "gap" in low and "worst scenario" in low
    assert "not settling" in low
    assert "steps" in low and "positioning" in low          # the asymmetries, named
    assert tr.PROMPT_VERSION == 6


def test_an_event_trade_shows_its_loss_at_the_gap_when_a_stop_cannot_hold_it():
    gap = dict(V3, scenarios=[{"outcome": "Hot print", "prob": 0.3, "pnl_bp": -9.0},
                              {"outcome": "In line", "prob": 0.7, "pnl_bp": 4.0}])
    r = tr.parse(_answer(_rec(**gap)), AS_OF).recs[0]
    assert r.worst_loss_aud == pytest.approx(20 * 24.66 * 9.0)
    stats = dict((label, figure) for figure, label in tr.ticket_stats(r, daily_limit=10_000.0))
    assert stats[" in the worst scenario (gaps the stop)"] == "A$4,439"
    assert tr.ticket_warnings(r, 10_000.0) == []
    assert tr.ticket_warnings(r, 4_000.0) == [
        "The worst scenario loses more than the daily limit — a stop does not hold through "
        "a release; resize before trading it."]
    within = tr.parse(_answer(_rec(**V3)), AS_OF).recs[0]          # worst loss = the stop
    assert all("worst scenario" not in label for _, label in tr.ticket_stats(within))
    assert tr.parse(_answer(_rec()), AS_OF).recs[0].worst_loss_aud is None


def test_the_researchers_look_for_the_signal_the_positioning_and_the_funding():
    asks = {b.key: b.ask for b in tr.BEATS}
    assert "blackout" in asks["rba"] and "press conference" in asks["rba"]
    assert "Rate Tracker" in asks["street"] and "positioning" in asks["street"]
    assert "AOFM" in asks["tape"] and "BBSW" in asks["tape"]


def test_the_ticket_says_the_driver_and_what_it_passed_over():
    from ui.tabs import recs as tab

    r = tr.parse(_answer(_rec(driver="event", alternative="Pay <Feb> outright: no edge.")),
                 AS_OF).recs[0]
    out = tab._ticket(r, None)
    assert "Next tier-1 print · Event-driven" in out
    assert "Passed over" in out and "Pay &lt;Feb&gt; outright" in out
