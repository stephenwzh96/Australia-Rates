"""ASX settlements kept day by day: only true settlements, each day once."""

from datetime import date

from data import asx, asx_snapshots as S


def _q(symbol, price, day, source="settlement"):
    return asx.Quote(month=asx.month_from_symbol(symbol), symbol=symbol, price=price,
                     asof=day, source=source, kind="ib")


def test_record_keeps_settlements_once(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "DIR", tmp_path)
    d1, d2 = date(2026, 10, 1), date(2026, 10, 2)
    assert S.record("ib", [_q("IBV2026", 95.40, d1), _q("IBX2026", 95.30, d1, "midpoint")]) == 1
    assert S.record("ib", [_q("IBV2026", 95.41, d1)]) == 0          # a day is written once
    S.record("ib", [_q("IBV2026", 95.42, d2)])
    assert S.history("ib", "IBV2026") == [(d1, 95.40), (d2, 95.42)]
    assert S.history("ib", "IBX2026") == []                          # midpoints never kept
    assert S.coverage("ib") == (d1, 2)


def test_contract_history_chart_renders():
    from ui import charts
    from ui.theme import active
    c = charts.contract_history_chart([(date(2026, 10, 1), 95.40), (date(2026, 10, 2), 95.42)],
                                      "IBV6", active(), moves_bp=[(date(2026, 10, 1), 0.0),
                                                                  (date(2026, 10, 2), -2.0)])
    assert c.to_dict()


def test_a_damaged_file_is_read_from_its_backup_and_never_written_over(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "DIR", tmp_path)
    d1, d2, d3 = date(2026, 10, 1), date(2026, 10, 2), date(2026, 10, 5)
    S.record("ib", [_q("IBV2026", 95.40, d1)])
    S.record("ib", [_q("IBV2026", 95.42, d2)])            # backs up the d1 file first
    assert [p.name for p in (tmp_path / "backups").iterdir()] == ["asx-ib-2026-10-01.json"]
    (tmp_path / "asx-ib.json").write_text("{half a fi", encoding="utf-8")
    assert S.coverage("ib") == (d1, 1)                      # read from the backup
    assert S.record("ib", [_q("IBV2026", 95.45, d3)]) == 1
    assert (tmp_path / "asx-ib.unreadable.json").read_text(encoding="utf-8") == "{half a fi"
    assert S.history("ib", "IBV2026") == [(d1, 95.40), (d3, 95.45)]
    assert not list(tmp_path.glob("*.tmp"))                 # the write was atomic


def test_backups_are_capped(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "DIR", tmp_path)
    monkeypatch.setattr(S, "KEEP_BACKUPS", 2)
    for day in range(1, 6):
        S.record("ib", [_q("IBV2026", 95.0 + day / 100, date(2026, 10, day))])
    names = sorted(p.name for p in (tmp_path / "backups").iterdir())
    assert names == ["asx-ib-2026-10-03.json", "asx-ib-2026-10-04.json"]


def test_backfill_fills_only_days_never_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "DIR", tmp_path)
    d1, d2 = date(2026, 10, 1), date(2026, 10, 2)
    S.record("ib", [_q("IBV2026", 95.40, d1)])
    added = S.backfill("ib", [(d1, "IBV2026", 99.0), (d1, "IBX2026", 99.0),
                              (d2, "IBV2026", 95.41), (d2, "IBX2026", None)])
    assert added == 1
    assert S.history("ib", "IBV2026") == [(d1, 95.40), (d2, 95.41)]   # d1 untouched
    assert S.history("ib", "IBX2026") == []


def test_export_merges_into_another_machine_without_changing_a_kept_price(tmp_path, monkeypatch):
    here, there = tmp_path / "here", tmp_path / "there"
    d1, d2 = date(2026, 10, 1), date(2026, 10, 2)
    monkeypatch.setattr(S, "DIR", here)
    S.record("ib", [_q("IBV2026", 95.40, d1), _q("IBX2026", 95.30, d1)])
    S.record("ib", [_q("IBV2026", 95.42, d2)])
    doc = S.export_all()
    monkeypatch.setattr(S, "DIR", there)
    S.record("ib", [_q("IBV2026", 95.99, d1)])
    assert S.import_all(doc) == {"ib": 2, "ir": 0}
    assert S.history("ib", "IBV2026") == [(d1, 95.99), (d2, 95.42)]   # its own d1 kept
    assert S.history("ib", "IBX2026") == [(d1, 95.30)]
    assert S.import_all("not an export") == {}
    assert S.import_all({"ib": {"not a day": {"IBV2026": 1.0}}}) == {"ib": 0}


def test_missed_days_are_the_business_days_without_a_settlement(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "DIR", tmp_path)
    assert S.missing_days("ib", date(2026, 10, 9)) == []                # nothing kept yet
    S.record("ib", [_q("IBV2026", 95.40, date(2026, 10, 1))])
    S.record("ib", [_q("IBV2026", 95.40, date(2026, 10, 7))])
    # 2-6 Oct: Fri 2 and Tue 6 are business days; Mon 5 Oct is NSW Labour Day.
    assert S.missing_days("ib", date(2026, 10, 8)) == [date(2026, 10, 2), date(2026, 10, 6),
                                                       date(2026, 10, 8)]


def test_the_keeper_stays_off_under_tests():
    from ui import sources as src
    assert src.settlement_keeper() is None
