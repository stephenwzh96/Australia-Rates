"""Duration of job search after Labour Force Detailed ceased (Mar 2026): the
UDJ1 pivot, summed over the states, continues the ceased Table 14a."""

from __future__ import annotations

import io
import sys
from datetime import date, datetime
from pathlib import Path

import openpyxl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data import abs as absmod
from data.common import Observation


def _pivot(rows_1, rows_2=()) -> bytes:
    """A UDJ1-shaped workbook: four header rows, then month, duration, state,
    full-time, part-time, total."""
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for name, rows in (("Data 1", rows_1), ("Data 2", rows_2)):
        ws = wb.create_sheet(name)
        for _ in range(3):
            ws.append(["header"])
        ws.append(["Month", "Duration", "State", "FT", "PT", "Unemployed total ('000)"])
        for r in rows:
            ws.append(list(r))
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def test_pivot_sums_states_and_maps_both_sheets_onto_14a_buckets():
    oct26, jan91 = datetime(2026, 10, 1), datetime(1991, 1, 1)
    blob = _pivot(
        [(oct26, "1-3 months", "New South Wales", 0, 0, 60.0),
         (oct26, "1-3 months", "Victoria", 0, 0, 40.0),
         (oct26, "1-2 years", "Victoria", 0, 0, 10.0),
         (oct26, "More than 2 years", "Victoria", 0, 0, 5.0),
         (oct26, "Some new category", "Victoria", 0, 0, 999.0)],
        [(jan91, "4 weeks and under 13 weeks (1-3 months)", "Queensland", 0, 0, 7.0),
         (jan91, "104 weeks and over (2 years and over)", "Queensland", 0, 0, 3.0)])
    wb = absmod._parse_duration_pivot(blob, "oct-2026")
    b = absmod.DURATION_BUCKETS
    assert wb.find(b[1], "Original") == [Observation(date(1991, 1, 1), 7.0),
                                          Observation(date(2026, 10, 1), 100.0)]
    # The pivot splits the long-term unemployed; 14a's last bucket is both.
    assert wb.find(b[4], "Original")[-1] == Observation(date(2026, 10, 1), 15.0)
    assert wb.find(b[0], "Original") == []          # an unknown category is dropped


def test_14a_runs_to_its_last_month_and_udj1_continues_it(monkeypatch):
    key = (absmod.DURATION_BUCKETS[1], "Original")
    hist = absmod.Workbook("mar-2026", {key: [Observation(date(2018, 1, 1), 150.0),
                                              Observation(date(2026, 3, 1), 206.8)]}, {})
    pivot = absmod.Workbook("oct-2026", {key: [Observation(date(2018, 1, 1), 120.0),
                                               Observation(date(2026, 3, 1), 205.7),
                                               Observation(date(2026, 4, 1), 200.0),
                                               Observation(date(2026, 10, 1), 195.0)]}, {})
    monkeypatch.setattr(absmod, "_duration_pivot", lambda: pivot)
    monkeypatch.setattr(absmod, "workbook", lambda *a, **k: hist)
    got = absmod.duration_counts().find(*key)
    # 14a wins wherever it printed (its 2016-18 one-month boundary is in
    # weeks, the pivot's in months); the pivot only extends it.
    assert [o.value for o in got] == [150.0, 206.8, 200.0, 195.0]

    monkeypatch.setattr(absmod, "_duration_pivot", lambda: absmod.Workbook("", {}, {}))
    assert absmod.duration_counts() is hist         # offline: the ceased table alone
