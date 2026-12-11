"""The IR scenario grid remembers what was typed: paths reopen only at the move
size and direction they were typed at, on the RBA meetings still ahead."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ui import scenarios


def test_saved_paths_reopen_at_their_size_and_direction():
    names = {"2027-02-09": "09 Feb 27", "2027-03-23": "23 Mar 27"}
    saved = {"paths": {"size": 25.0, "sign": -1,
                       "rows": [{"2027-02-09": -25.0, "2027-03-23": -25.0},
                                {"2026-12-08": -25.0}]}}       # Dec since decided
    rows = scenarios._saved_paths(saved, names, 25.0, -1)
    assert rows == [{"2027-02-09": -25.0, "2027-03-23": -25.0},
                    {"2027-02-09": 0.0, "2027-03-23": 0.0}]
    assert scenarios._saved_paths(saved, names, 50.0, -1) is None    # new size: the ladder
    assert scenarios._saved_paths(saved, names, 25.0, 1) is None     # new direction too
    assert scenarios._saved_paths({}, names, 25.0, -1) is None
    assert scenarios._saved_paths({"paths": None}, names, 25.0, -1) is None


def test_ui_prefs_round_trip_and_never_raise(tmp_path, monkeypatch):
    from state import store
    monkeypatch.setattr(store, "UI_PREFS_FILE", tmp_path / ".ui_prefs.json")
    assert store.ui_pref("x", {"d": 1}) == {"d": 1}
    store.set_ui_pref("x", {"size": 25.0})
    assert store.ui_pref("x") == {"size": 25.0}
    (tmp_path / ".ui_prefs.json").write_text("not json", encoding="utf-8")
    assert store.ui_pref("x", "fallback") == "fallback"
    store.set_ui_pref("y", 1)                     # overwrites the corrupt file
    assert store.ui_pref("y") == 1
