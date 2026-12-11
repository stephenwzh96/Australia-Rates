"""Every ASX settlement the app has seen, kept day by day -- a contract history
the exchange does not publish.

The US Curve tab charts a contract's trailing six months off Yahoo's daily
closes. The ASX feed carries no history (its `days` parameter is inert), so
here each successful strip fetch files its settlement prices under the
settlement date they are for. Run the app on a trading day and that day's
marks are kept; over weeks a real per-contract history accrues.

Only true settlements are kept -- not a bid/ask midpoint or a last trade the
feed fell back to, which are not daily marks. A day is written once and later
fetches of the same settlement date only fill contracts it lacked.

Stored outside `data/cache/` on purpose: "Refresh all data" clears the cache,
and this is the one file that cannot be refetched. So every write is atomic
and keeps the file it replaces under `snapshots/backups/`; a damaged file is
read from its newest backup and set aside, never written over.

The app keeps a day only when it runs. `scripts/keep_settlements.py` keeps one
without opening it, and `backfill` takes another source's closes for days
already missed (ASX's feed carries only the latest settlement).
"""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path

DIR = Path(__file__).resolve().parent / "snapshots"

#: Copies of each file as it stood before a write, newest kept. The file is
#: the one thing here that cannot be refetched, so a bad write must never be
#: the only copy left.
BACKUPS = "backups"
KEEP_BACKUPS = 30


def _path(kind: str) -> Path:
    return DIR / f"asx-{kind}.json"


def _backup_dir() -> Path:
    return DIR / BACKUPS


def _backups(kind: str) -> list[Path]:
    """This kind's backups, newest first (named by the last day they hold)."""
    return sorted(_backup_dir().glob(f"asx-{kind}-*.json"), reverse=True)


def _load(path: Path) -> dict[str, dict[str, float]] | None:
    """The days in `path`; {} when there is no file; None when there is one
    that cannot be read -- which is not the same as an empty history."""
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def _read(kind: str) -> dict[str, dict[str, float]]:
    """The kept days, or the newest readable backup if the file itself has
    been damaged; {} only when there is neither."""
    days = _load(_path(kind))
    if days is not None:
        return days
    for b in _backups(kind):
        days = _load(b)
        if days:
            return days
    return {}


def _write(kind: str, days: dict) -> bool:
    """Back up the file as it stands, then replace it in one step: a crash
    mid-write leaves the old file whole, never half of a new one."""
    path = _path(kind)
    try:
        DIR.mkdir(parents=True, exist_ok=True)
        current = _load(path)
        if current:
            bdir = _backup_dir()
            bdir.mkdir(exist_ok=True)
            (bdir / f"asx-{kind}-{max(current)}.json").write_text(
                path.read_text(encoding="utf-8"), encoding="utf-8")
            for old in _backups(kind)[KEEP_BACKUPS:]:
                old.unlink(missing_ok=True)
        elif current is None:
            # Unreadable: set it aside rather than write over it -- `_read`
            # rebuilt `days` from the newest backup, and the damaged file may
            # still be recoverable by hand.
            path.replace(path.with_suffix(".unreadable.json"))
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(days, sort_keys=True, indent=0), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        return False
    return True


def record(kind: str, quotes) -> int:
    """File the settlements in `quotes` under their own settlement dates.
    Returns how many prices were added. Never raises."""
    days = _read(kind)
    added = 0
    for q in quotes:
        if q.source != "settlement" or q.price is None or q.asof is None:
            continue
        day = days.setdefault(q.asof.isoformat(), {})
        if q.symbol not in day:
            day[q.symbol] = float(q.price)
            added += 1
    if added and not _write(kind, days):
        return 0
    return added


def backfill(kind: str, rows) -> int:
    """File `(day, symbol, price)` rows from another source -- a broker's
    daily closes, say -- on days the ASX feed never gave. A day already kept
    is left exactly as it is: a filed settlement is never overwritten or
    topped up from a different source. Returns how many prices were added."""
    days = _read(kind)
    fresh: dict[str, dict[str, float]] = {}
    for day, symbol, price in rows:
        key = day.isoformat()
        if key in days or price is None:
            continue
        fresh.setdefault(key, {})[symbol] = float(price)
    if not fresh:
        return 0
    days.update(fresh)
    return sum(len(v) for v in fresh.values()) if _write(kind, days) else 0


def merge(kind: str, days) -> int:
    """Fold in another copy of this history -- an export from the app running
    elsewhere. The same source, so a day held in both is topped up with the
    contracts it lacks; a price already kept is never changed. Returns how
    many prices were added; nothing is written for a copy that is not one."""
    if not isinstance(days, dict):
        return 0
    have = _read(kind)
    added = 0
    for day, prices in days.items():
        try:
            date.fromisoformat(day)
        except (TypeError, ValueError):
            continue
        if not isinstance(prices, dict):
            continue
        row = have.setdefault(day, {})
        for symbol, price in prices.items():
            if symbol in row or not isinstance(price, (int, float)):
                continue
            row[symbol] = float(price)
            added += 1
    if added and not _write(kind, have):
        return 0
    return added


KINDS = ("ib", "ir")
EXPORT_VERSION = 1


def export_all() -> dict:
    """Every kind's history in one document, for `merge` on another machine."""
    return {"version": EXPORT_VERSION, **{k: _read(k) for k in KINDS}}


def import_all(doc) -> dict[str, int]:
    """`merge` each kind in an `export_all` document: prices added by kind."""
    if not isinstance(doc, dict):
        return {}
    return {k: merge(k, doc.get(k)) for k in KINDS if isinstance(doc.get(k), dict)}


def missing_days(kind: str, through: date) -> list[date]:
    """Sydney business days from the first kept day to `through` with no
    settlement kept: what a backfill has to supply. Empty before the first
    day is kept. Sydney business days stand in for ASX 24's trading days,
    which differ on a holiday or two a year."""
    from core.holidays import business_days
    kept = {d for d in _read(kind)}
    if not kept:
        return []
    first = date.fromisoformat(min(kept))
    return [d for d in business_days(first, date.fromordinal(through.toordinal() + 1))
            if d.isoformat() not in kept]


def history(kind: str, symbol: str) -> list[tuple[date, float]]:
    """One contract's settlement prices, oldest first."""
    out = []
    for day, prices in _read(kind).items():
        if symbol in prices:
            try:
                out.append((date.fromisoformat(day), float(prices[symbol])))
            except (ValueError, TypeError):
                continue
    return sorted(out)


def coverage(kind: str) -> tuple[date | None, int]:
    """(first settlement date kept, number of days kept)."""
    days = sorted(_read(kind))
    return (date.fromisoformat(days[0]) if days else None), len(days)


def quotes_by_day(kind: str, until: date | None = None) -> dict[date, list]:
    """Every kept day as the strip it was: one `data.asx.Quote` per contract
    settled that day, under that day's date -- what `core.meeting_spreads`
    re-solves a day of history from. Days after `until` are left out."""
    from . import asx                       # asx files its fetches here
    out: dict[date, list] = {}
    for day, prices in _read(kind).items():
        try:
            when = date.fromisoformat(day)
        except ValueError:
            continue
        if until is not None and when > until:
            continue
        quotes = []
        for symbol, price in (prices or {}).items():
            month = asx.month_from_symbol(symbol)
            try:
                value = float(price)
            except (TypeError, ValueError):
                continue
            if month is not None:
                quotes.append(asx.Quote(month=month, symbol=symbol, price=value, asof=when,
                                        source="settlement", kind=kind))
        if quotes:
            out[when] = sorted(quotes, key=lambda q: q.month)
    return out
