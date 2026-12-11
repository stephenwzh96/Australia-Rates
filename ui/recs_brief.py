"""The desk brief for Trade recs: every tab's live numbers, as plain text.

The US module, on the Australian tabs. Each section reads the same sources and
core functions its tab draws from, so the strategist sees the numbers on
screen -- not a second computation of them. A section that fails says so in
one line and the brief goes on without it.

Everything is capped at the as-of date, like the tabs themselves.

Volatility, per contract: the ASX feed carries no history, so the app keeps
its own daily settlements (`data.asx_snapshots`, accruing since October 2026).
A contract with enough of them is measured on its own; one without falls back
to the 3-month BBSW quiet-day volatility the desk's simulation runs on, and
the brief says which each contract got.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Callable

from core import contracts as _contracts
from core import publication as pub
from core import (bank_calls, econ_calendar, growth as growth_mod, labor, macro as macro_mod,
                  release_prep, sizing, smp as smp_mod, speeches, strip as stripmod,
                  trade_recs, volatility)
from core.holidays import business_days
from data import asx
from state import store
from ui import sources as src

#: How far ahead the calendar section reads: past the medium horizon's end.
CALENDAR_DAYS = trade_recs.MEDIUM_DAYS[1] + 5
#: IB and IR contracts the volatility section measures.
VOL_IB, VOL_IR = 10, 6
#: Kept settlements a contract needs before it is measured on its own.
MIN_SETTLEMENTS = 10


@dataclass
class Brief:
    as_of: date
    text: str
    spans: list[trade_recs.Horizon]
    sections: list[tuple[str, bool]] = field(default_factory=list)   # (title, loaded)

    @property
    def missing(self) -> list[str]:
        return [t for t, ok in self.sections if not ok]


@dataclass
class _Market:
    """The IB and IR strips as the Pricing section reads them, shared with the
    sections that build on them: the live quotes, the settlement date and the
    ladder the Curve tab solved (`Ctx.path`)."""
    ib: list
    ir: list
    curve_asof: date | None
    size: float
    path: stripmod.StripPath | None


class _Env:
    """What every section may need beyond `ctx`: the horizons, and the strips
    -- read on first use, and a failure re-raised to each section that asks."""

    def __init__(self, ctx, spans: list[trade_recs.Horizon]):
        self.ctx, self.spans = ctx, spans
        self._market: _Market | Exception | None = None

    def market(self) -> _Market:
        if self._market is None:
            try:
                self._market = _load_market(self.ctx)
            except Exception as exc:                            # noqa: BLE001
                self._market = exc
        if isinstance(self._market, Exception):
            raise self._market
        return self._market


def _load_market(ctx) -> _Market:
    mk = ctx.market
    live = [q for q in mk.ib_live if q.ok]
    if not live:
        raise RuntimeError("no IB quotes")
    return _Market(live, [q for q in mk.ir_live if q.ok], asx.latest_asof(live),
                   float(ctx.M.size or 25.0), ctx.path)


def _ordinal(n: float) -> str:
    k = int(round(n))
    tail = "th" if 10 <= k % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(k % 10, "th")
    return f"{k}{tail}"


def _age(stamp: object, as_of: date) -> str:
    """'9 days old' for a saved run, so the strategist knows to look for newer."""
    try:
        d = date.fromisoformat(str(stamp)[:10])
    except ValueError:
        return "age unknown"
    days = (as_of - d).days
    return "today" if days <= 0 else f"{days} day{'s' if days != 1 else ''} old"


def _bp(x: float | None, d: int = 1) -> str:
    return "n/a" if x is None or not math.isfinite(x) else f"{_signed(x, d)}bp"


def _signed(x: float, d: int = 1) -> str:
    """'+0.0' rather than '-0.0' for a move that rounds to nothing."""
    return f"{round(x, d) + 0.0:+.{d}f}"


def _capped(obs, as_of: date, family: str) -> list:
    return src.published(obs, family, as_of)


def latest_run(history: list[dict], key: str) -> dict | None:
    """The newest saved run whose search came back. A failed search is saved
    too, holding only its error, and must not stand in for the last good one."""
    return next((h for h in history
                 if isinstance(h.get(key), dict) and not h[key].get("error")), None)


# ------------------------------------------------------------------ sections

def _desk(ctx, env) -> list[str]:
    M = ctx.M
    opens, closes = M.blackout
    out = [f"As of: {ctx.as_of:%a %d %b %Y} (Sydney); the desk's meeting in focus is "
           f"{M.meeting.label}, {M.days_to_meeting} days to the decision (2:30pm Sydney)"
           f"{' — a Statement on Monetary Policy meeting' if M.meeting.has_smp else ''}.",
           f"Blackout {opens:%d %b}–{closes:%d %b}{' — in blackout now' if M.in_blackout else ''}."]
    if M.priced and M.summary is not None:
        s = M.summary
        of = "" if M.multi_move else f" {M.prob_label}"
        held = (f" (backing the hold is fading the {M.move_direction})"
                if M.event.is_hold and M.trade_side == "back" else
                f" (fading the hold is backing the {M.move_direction})"
                if M.event.is_hold else "")
        out.append(f"The desk's current position (challenge it if the evidence disagrees): "
                   f"{M.leg} -- {M.trade_words}{held}, {M.move_points:g}bp of "
                   f"{M.move_direction} priced on {M.contract_label}; market-implied{of} "
                   f"{s.implied:.0%}, desk{of or ' q'} {s.q:.1%}, EV {s.ev:+.2f}bp.")
        rung = M.sizing_ladder.selected if M.sizing_ladder and M.sizing_ladder.ok else None
        if rung:
            out.append(f"Desk sizing: {rung.label} Kelly = {rung.contracts} lots, "
                       f"A${rung.position_dv01:,.0f}/bp, max loss A${rung.max_loss:,.0f} "
                       f"against an A${M.daily_limit:,.0f} daily limit.")
    if M.daily_limit and M.max_drawdown:
        out.append(f"Risk budget: daily loss limit A${M.daily_limit:,.0f}; Kelly bankroll (max "
                   f"drawdown) A${M.max_drawdown:,.0f}, sized at {M.kelly_fraction:.2f} Kelly "
                   f"over {M.bets_per_year} bets a year.")
    out += _specs(ctx)
    note = (ctx.S.get("path") or {}).get("note")
    if note:
        out.append(f"Desk note: {note.strip()}")
    return out


def _specs(ctx) -> list[str]:
    """What a bp is worth on each instrument the strategist may trade. IR's
    depends on the level: a bank bill is priced by discounting."""
    ir = [q for q in ctx.market.ir_live if q.ok][:VOL_IR]
    out = [f"Contract specs: IB (30-day interbank cash rate) A${sizing.IB_DV01:.2f} per bp per "
           f"lot (A$3m x 30/365), settles on the average of the RBA cash rate over the calendar "
           f"days of its delivery month; IR (90-day bank bill, A$1m face) settles on ONE "
           f"3-month BBSW fix the business day before its settlement day (the second Friday), "
           f"its bp value falling as the yield rises -- about A${sizing.IR_DV01:.2f} at a "
           f"{sizing.IR_REFERENCE_YIELD:g}% yield; RBA-dated OIS A$100 x the swap's days / 365 "
           f"per bp per A$1m on the cash rate, no bank credit in it; a 1:1 IB or IR calendar "
           f"spread is worth its legs' bp value per bp of spread. ACGB futures (YM, XM): no "
           f"price or bp value in this app -- context only, not a ticket."]
    if ir:
        out.append("IR bp value per lot at each contract's own implied yield: " + "; ".join(
            f"{q.code} A${_contracts.ir_dv01(q.implied_rate):.2f}" for q in ir))
    return out


def _pricing(ctx, env) -> list[str]:
    mk = env.market()
    sp, spot = mk.path, ctx.spot
    out = [f"Spot cash rate {spot:.2f}% (RBA target / AONIA)." if spot is not None
           else "Spot cash rate unavailable.",
           f"ASX 30-day interbank (IB) settlements as of {mk.curve_asof:%d %b %Y}."
           if mk.curve_asof else "ASX 30-day interbank (IB) strip."]
    if sp is not None and sp.ok:
        out.append(f"Meeting ladder (step = the change priced at that meeting, cum = since spot "
                   f"and in {mk.size:g}bp moves; P = step / move size; ! = contract not "
                   f"settling):")
        for s in sp.steps:
            out.append(f"  {s.label}: {s.code}{' !' if not s.reliable else ''} step "
                       f"{_bp(s.step_bp)} cum {_bp(s.cum_bp)} ({s.cum_bp / mk.size:+.2f} moves) "
                       f"P {s.prob:.0%} → {s.r_after:.3f}%")
        if sp.terminal is not None:
            pk, tr = sp.peak, sp.trough
            out.append(f"Terminal {sp.terminal:.3f}% ({_bp(sp.total_bp, 0)} total)"
                       + (f"; peak {_bp(pk.cum_bp, 0)} at {pk.label}" if pk else "")
                       + (f"; trough {_bp(tr.cum_bp, 0)} at {tr.label}" if tr else "") + ".")
        try:
            out += _ladder_moves(ctx, mk)
        except Exception as exc:                                 # noqa: BLE001
            out.append(f"(path moves unavailable: {type(exc).__name__})")
    out.append("IB strip (contract: price, implied cash rate, session change): "
               + "; ".join(f"{q.code} {q.price:.3f} ({q.implied_rate:.3f}%"
                           + (f", {q.change_bp:+.1f}bp" if q.change_bp is not None else "") + ")"
                           for q in mk.ib[:14]))
    if mk.ir:
        out.append("90-day bank bill (IR) strip: " + "; ".join(
            f"{q.code} {q.price:.3f} ({q.implied_rate:.3f}%"
            + (f", {q.change_bp:+.1f}bp" if q.change_bp is not None else "") + ")"
            for q in mk.ir[:8]))
    bbsw = src.capped(src.bbsw_history(), ctx.as_of)
    if bbsw:
        out.append(f"3-month BBSW {bbsw[-1][1]:.3f}% ({bbsw[-1][0]:%d %b}).")
    return out


def _spot_on(ctx, quotes, day: date) -> float | None:
    """Spot cash as the Curve tab defines it, on a past day: backed out of that
    day's strip, else the cash rate target in force then."""
    s = stripmod.implied_spot(quotes, ctx.meetings, as_of=day)
    if s is not None:
        return s
    target = [v for d, v in src.cash_target_history() if d <= day]
    return target[-1] if target else None


def _ladder_moves(ctx, mk: _Market) -> list[str]:
    """How the priced path has moved: the rate after each meeting now, less the
    same rate one session ago, a week ago and at the last decision -- each
    ladder re-solved from that day's settlements, as the app kept them."""
    closes = {q.symbol: src.contract_settlements("ib", q.symbol) for q in mk.ib}
    today = mk.curve_asof or ctx.as_of
    days = sorted({d for rows in closes.values() for d, _ in rows if d < today})
    if not days:
        return ["(no earlier IB settlements kept yet: path moves start once the app has seen "
                "two settlement days)"]
    refs = [("1 session", days[-1])]
    week = [d for d in days if d <= today - timedelta(days=7)]
    if week:
        refs.append(("1 week", week[-1]))
    decided = [m for m in ctx.meetings if m.end < today]
    if decided:
        last = max(decided, key=lambda m: m.end)
        on = [d for d in days if d <= last.end]
        if on and on[-1] not in {d for _, d in refs}:
            refs.append((f"the {last.end:%b} RBA", on[-1]))
    then: dict[str, tuple[date, dict]] = {}
    for name, day in refs:
        quotes = stripmod.quotes_on(mk.ib, closes, day)
        if not quotes:
            continue
        spot = _spot_on(ctx, quotes, day)
        if spot is None:
            continue
        past = stripmod.decompose(ctx.meetings, quotes, float(spot), mk.size, as_of=day)
        if past.ok:
            then[name] = (day, {s.key: s for s in past.steps})
    if not then:
        return []
    out = ["Path moves -- the rate after each meeting now less then, in bp, with the step's own "
           "change in brackets -- since " + ", ".join(f"{n} ({d:%d %b})" for n, (d, _) in then.items())
           + ":"]
    for s in mk.path.steps:
        cells = []
        for _, (_, steps) in then.items():
            old = steps.get(s.key)
            cells.append("n/a" if old is None else
                         f"{_signed((s.r_after - old.r_after) * 100)} "
                         f"({_signed(s.step_bp - old.step_bp)})")
        out.append(f"  {s.label}: " + " · ".join(cells))
    return out


def _bills(ctx, env) -> list[str]:
    """The IR strip on the meeting calendar, as the Curve tab maps it: each
    bill's fix, the decisions in it, and how much of the price is basis."""
    cv = ctx.bills
    if cv is None or not cv.ok:
        raise RuntimeError(getattr(cv, "error", None) or "no IR strip")
    out = []
    spot = ctx.market.spot.get("spot_basis_bp")
    if spot is not None:
        out.append(f"3-month BBSW less the cash rate today: {spot:+.1f}bp (the spot "
                   f"bank-credit-and-term spread).")
    out.append("IR contracts -- the BBSW fix it settles on; undecided RBA decisions in force by "
               "the fix; decisions inside the bill's own 90 days; the IB path averaged over those "
               "90 days; basis = IR implied less that path; session change:")
    for p in cv.periods:
        bits = [f"{p.code} {p.price:.3f} ({p.implied:.3f}%){' !' if p.stale else ''}",
                f"fix {p.fix_date:%a %d %b}",
                "decided by the fix: "
                + (", ".join(f"{m.end:%b}" for m in p.meetings_before) or "none"),
                f"inside the bill ({p.window_label}): {p.covered_label}"]
        if p.comparable:
            bits.append(f"path {p.expected:.3f}%, basis {p.basis_bp:+.1f}bp")
        elif p.beyond_horizon:
            bits.append("beyond the IB strip, no basis")
        if p.change_bp is not None:
            bits.append(f"1d {p.change_bp:+.1f}bp")
        out.append("  " + "; ".join(bits))
    if cv.mean_basis_bp is not None:
        out.append(f"Mean basis {cv.mean_basis_bp:+.1f}bp over {len(cv.comparable_periods)} "
                   f"comparable bills.")
    spreads = [s for s in cv.spreads if s.diff_bp is not None]
    if spreads:
        out.append("IR calendar spreads, far less near in bp, market vs the IB path (difference): "
                   + "; ".join(f"{s.label} {s.market_bp:+.1f} vs {s.path_bp:+.1f} ({s.diff_bp:+.1f})"
                               for s in spreads[:6]))
    return out


def _quiet_sigma(rows: list[tuple[date, float]], loud: set[date]) -> tuple[float, int] | None:
    """Quiet-day volatility in bp a session from kept settlements: release and
    decision days left out, the level from the last `LEVEL_WINDOW_DAYS` as
    `core.volatility` takes it, and a change across days the app did not run
    scaled to one session. None below `MIN_SETTLEMENTS` or too few quiet days."""
    rows = sorted(rows)
    if len(rows) < MIN_SETTLEMENTS:
        return None
    cut = rows[-1][0] - timedelta(days=volatility.LEVEL_WINDOW_DAYS)
    sq = []
    for (d0, p0), (d1, p1) in zip(rows, rows[1:]):
        if d1 < cut or d1 in loud:
            continue
        sessions = max(len(business_days(d0, d1)), 1)
        sq.append(((p1 - p0) * 100.0) ** 2 / sessions)
    if len(sq) < volatility.MIN_OBSERVATIONS:
        return None
    return math.sqrt(sum(sq) / len(sq)), len(sq)


def _vol(ctx, env) -> list[str]:
    M = ctx.M
    out = []
    if M.quiet_sigma_bp is not None:
        out.append(f"3-month BBSW quiet-day volatility (the proxy the desk's simulation runs on): "
                   f"{M.quiet_sigma_bp:.2f}bp/day.")
        mult = sorted(M.vol_multipliers.items(), key=lambda kv: -kv[1].applied)
        if mult:
            out.append("Release-day variance vs a quiet day (applied, shrunk by sample size): "
                       + "; ".join(f"{n} {m.applied:.2f}x (n={m.n_event})" for n, m in mult[:8]))
    try:
        out += _contract_vols(ctx, env.market(), M.quiet_sigma_bp)
    except Exception as exc:                                     # noqa: BLE001
        out.append(f"(per-contract volatility unavailable: {type(exc).__name__})")
    out.append("ASX (Sydney) sessions to each exit: " + "; ".join(
        f"{h.label} {trade_recs.sessions(ctx.as_of, h.ends)} ({h.ends:%a %d %b})"
        for h in env.spans))
    return out


def _contract_vols(ctx, mk: _Market, proxy: float | None) -> list[str]:
    """Quiet-day volatility for each contract a trade might use and for the
    calendar spreads, from the app's own kept settlements; a contract without
    enough of them takes the BBSW proxy, and the brief names which."""
    legs = [("ib", q) for q in mk.ib[:VOL_IB]] + [("ir", q) for q in mk.ir[:VOL_IR]]
    closes = {q.symbol: src.capped(src.contract_settlements(kind, q.symbol), ctx.as_of)
              for kind, q in legs}
    starts = [rows[0][0] for rows in closes.values() if rows]
    kept = {kind: src.settlement_coverage(kind) for kind in ("ib", "ir")}
    first = min((c[0] for c in kept.values() if c[0]), default=None)
    since = (f"kept since {first:%d %b %Y}, up to {max(c[1] for c in kept.values())} days"
             if first else "none kept yet")
    proxy_txt = f"{proxy:.2f}bp/day" if proxy is not None else "unavailable"
    if not starts:
        return [f"Per-contract volatility: no ASX settlements kept yet ({since}); every contract "
                f"takes the 3-month BBSW proxy, {proxy_txt}."]
    events = [e.when for e in econ_calendar.recurring_events(
        min(starts), ctx.as_of, ctx.meetings, src.release_dates(ctx.today)) if e.release]
    loud = (set(events) | {m.end for m in ctx.meetings}
            | {m.end + timedelta(days=1) for m in ctx.meetings})

    own, short = [], []
    for _kind, q in legs:
        got = _quiet_sigma(closes.get(q.symbol) or [], loud)
        if got is None:
            short.append(q.code)
        else:
            own.append(f"{q.code} {got[0]:.2f} (n={got[1]})")
    out = []
    if own:
        out.append(f"Quiet-day volatility by contract, bp a session, from the app's own ASX "
                   f"settlements ({since}; release and decision days left out, a gap the app "
                   f"did not run scaled to one session): " + ", ".join(own))
    if short:
        out.append(f"Fewer than {MIN_SETTLEMENTS} usable kept settlements, so the 3-month BBSW "
                   f"proxy ({proxy_txt}) stands in for: " + ", ".join(short)
                   + (". IR adds the BBSW-OIS basis on top of policy; the proxy carries both."
                      if any(c.startswith("IR") for c in short) else "."))
    spreads = []
    for kind, n in (("ib", VOL_IB), ("ir", VOL_IR)):
        strip = (mk.ib if kind == "ib" else mk.ir)[:n]
        for near, far in zip(strip, strip[1:]):
            a, b = dict(closes.get(near.symbol) or []), dict(closes.get(far.symbol) or [])
            got = _quiet_sigma(sorted((d, a[d] - b[d]) for d in set(a) & set(b)), loud)
            if got is not None:
                spreads.append(f"{near.code}/{far.code} {got[0]:.2f}")
    if spreads:
        out.append("Calendar spreads, same measure: " + ", ".join(spreads))
    return out


def _calendar(ctx, env) -> list[str]:
    end = ctx.as_of + timedelta(days=CALENDAR_DAYS)
    events = econ_calendar.merged_calendar(ctx.as_of, end, [], ctx.meetings,
                                           src.release_dates(ctx.today))
    cards = store.load_release_cards()
    out = ["Horizons: " + "; ".join(f"{h.label} → {h.ends:%a %d %b} ({h.anchor})"
                                    for h in env.spans)]
    out.append("Scheduled ABS releases and RBA events, tier 1 and 2 (1 = market-moving):")
    seen = set()
    for e in events:
        if e.weight > 2 or (e.when, e.label) in seen:
            continue
        seen.add((e.when, e.label))
        out.append(f"  {e.when:%a %d %b}: {e.label} (tier {e.weight})")
    meetings = [m for m in ctx.meetings if ctx.as_of <= m.end <= end]
    out.append("RBA decisions in the window (2:30pm Sydney, the Governor's press conference "
               "after; minutes two weeks later): "
               + ", ".join(f"{m.label}{' (SMP)' if m.has_smp else ''}" for m in meetings))
    for key, card in sorted(cards.items()):
        when = key.split("|")[0]
        if when < ctx.as_of.isoformat():
            continue
        subs = card.get("sub_releases") or {}
        typed = [f"{k}: expect {v.get('expectation')}, dovish {v.get('dovish')}, "
                 f"hawkish {v.get('hawkish')}" for k, v in subs.items()
                 if isinstance(v, dict) and v.get("expectation") is not None]
        if typed:
            out.append(f"Desk reaction card {key}: " + "; ".join(typed))
    return out


def _board(ctx, env) -> list[str]:
    M = ctx.M
    a, d = M.arithmetic, M.decomposition
    out = [f"Monetary Policy Board: {a.total_voters} members, all vote; a {M.move_direction} needs "
           f"{a.votes_needed}; {a.mover_count} move candidates. Blocs: "
           + "; ".join(f"{b.bloc} {b.count} (mean hawk score {b.mean_score:.1f})" for b in a.blocs),
           f"Desk read: P(bloc votes for the {M.move_direction}) {d.p_bloc:.0%} × "
           f"P(centre joins) {d.p_centre:.0%} = {d.q:.1%}"
           + (f", so P(hold) {1 - d.q:.1%}." if M.event.is_hold else "."),
           "Roster (hawk-dove score 0 dove – 5 hawk; M = move candidate; the RBA never "
           "attributes a vote, so this is the desk's read):"]
    for v in sorted(M.roster, key=lambda v: -v.score):
        out.append(f"  {v.name} ({v.role}, {v.bloc}) {v.score:.1f}{' M' if v.is_mover else ''}")
    votes = [x for x in src.fetch_board_votes(ctx.as_of) if x.votes][-6:]
    if votes:
        out.append("Published vote splits, latest six decisions: " + "; ".join(
            f"{x.when:%b %y} {x.action} to {x.level:.2f}% ({x.split}"
            + (f", {x.dissents} {x.dissent_side}" if x.dissents and x.dissent_side else "") + ")"
            for x in votes))
    run = latest_run(store.load_speech_history(), "roundup")
    if run:
        roundup = speeches.roundup_from_dict(run["roundup"])
        out.append(f"RBA speakers {roundup.start:%d %b}–{roundup.end:%d %b} (desk's last "
                   f"speech roundup, {_age(run.get('stamp'), ctx.as_of)} -- search for anything "
                   f"said since):")
        for ap in sorted(roundup.appearances, key=lambda x: x.when or date.min, reverse=True)[:12]:
            out.append(f"  {ap.when:%d %b} {ap.member} — {ap.lean}, policy {ap.rate_stance}; "
                       f"inflation: {ap.inflation[:140]}; labour: {ap.labour[:120]}"
                       if ap.when else f"  {ap.member} — {ap.lean}")
    return out


def _smp(ctx, env) -> list[str]:
    released = tuple(((m.end.year, m.end.month), m.end) for m in ctx.meetings if m.has_smp)
    rounds = src.fetch_smp_rounds(ctx.as_of, released)
    if not rounds:
        raise RuntimeError("no Statement forecast round")
    table = smp_mod.build(rounds[0], rounds[1] if len(rounds) > 1 else None)
    if not table.ok:
        raise RuntimeError("the forecast table did not parse")
    out = [f"Statement on Monetary Policy forecasts ({table.latest}), change vs "
           f"{table.prior or 'the prior round'} in brackets; columns {', '.join(table.columns)}:"]
    for row in table.rows:
        out.append(f"  {row.metric.label}: " + ", ".join(
            ("—" if c.value is None else f"{c.value:.1f}")
            + (f" ({c.change:+.1f})" if c.change else "") for c in row.cells))
    return out


def _calls(ctx, env) -> list[str]:
    run = latest_run(store.load_call_history(), "book")
    if run is None:
        return ["No saved sell-side call book; search the web for the latest RBA calls "
                "(CBA, Westpac, NAB, ANZ, Macquarie and the global houses)."]
    book = bank_calls.book_from_dict(run["book"])
    tally = bank_calls.tally(book)
    out = [f"Desk's last street-call search, {_age(run.get('stamp'), ctx.as_of)} "
           f"(for the {run.get('meeting', '')} meeting -- search for newer notes): "
           + ", ".join(f"{k} {v}" for k, v in tally.items())
           + f"; consensus {bank_calls.consensus_call(book)}; median net path "
           f"6m {bank_calls.median_path(book, '6m')} moves, 12m "
           f"{bank_calls.median_path(book, '12m')} moves."]
    for c in book.calls:
        out.append(f"  {c.bank}: next {c.next_call}; 6m {c.path_6m}, 12m {c.path_12m}"
                   + (f", end rate {c.end_rate:.2f}%" if c.end_rate is not None else "")
                   + (f"; changed from {c.prev_call}" if c.move else "")
                   + (f" (note {c.as_of:%d %b})" if c.as_of else ""))
    return out


def _macro(ctx, env) -> list[str]:
    bundle = src.macro_published(ctx.as_of)
    readings = macro_mod.dashboard(bundle)
    groups = macro_mod.groups(readings)
    total = macro_mod.total(readings)
    out = [f"Momentum z-scores vs 2000–2020 (+ = stronger economy): total {total:+.2f}; "
           + "; ".join(f"{g.group} {g.z:+.2f}" for g in groups if g.z is not None)]
    for r in readings:
        if r.ok:
            out.append(f"  {r.indicator.label}: {r.last:,.2f} ({r.indicator.transform_label}, "
                       f"{r.as_of:%b %Y}{'' if r.live else ', slide reading'}), z {r.z:+.2f}")
    return out


def _labour(ctx, env) -> list[str]:
    live = labor.as_published(src.fetch_labor_series(), src.cut_as_of(ctx.as_of), {},
                              src.fetch_lf_release_dates())
    month = labor.complete_month(live, labor.CHANGE_MONTHS)
    readings = labor.dashboard(labor.through_month(live, month), change_months=labor.CHANGE_MONTHS)
    s = labor.summarise(readings)
    out = [f"Slack dashboard ({s['n']} indicators, data through {month:%b %Y}, percentile vs "
           f"{labor.BASE_START:%Y}–now, higher = tighter): median {_ordinal(s['median_pct'])}; "
           f"over {labor.CHANGE_MONTHS} months {s['tightening']} tightening, {s['cooling']} "
           f"cooling, {s['flat']} little changed."]
    for r in sorted((r for r in readings if r.ok), key=lambda r: r.current_pct)[:6]:
        out.append(f"  loosest: {r.indicator.label} {_ordinal(r.current_pct)} ({r.travel})")
    return out


def _inflation(ctx, env) -> list[str]:
    cpi = src.cpi_published(ctx.as_of)
    out = []
    for key, label in (("trimmed_q", "Trimmed mean CPI, q/q"),
                       ("trimmed_yr", "Trimmed mean CPI, year-ended"),
                       ("headline_q", "Headline CPI, q/q"),
                       ("monthly_trimmed_yr", "Monthly CPI trimmed mean, year-ended"),
                       ("monthly_ex_volatiles_yr", "Monthly CPI ex volatiles, year-ended")):
        rows = cpi.get(key) or []
        if rows:
            d, v = rows[-1]
            out.append(f"{label}: {v:.2f}% ({d:%b %Y})")
    g3 = src.rba_table("g3")
    for code, label in (("GCONEXP", "Consumer inflation expectations (Melbourne Institute)"),
                        ("GMAREXPY", "Market economists' expectations, 1 year"),
                        ("GMAREXPYY", "Market economists' expectations, 2 years")):
        rows = src.published(g3.get(code) or [], pub.EXPECTATIONS, ctx.as_of)
        if rows:
            out.append(f"{label}: {rows[-1][1]:.1f}% ({rows[-1][0]:%b %Y})")
    wpi = src.published(src.rba_table("h4").get("GWPIQP") or [], pub.WPI, ctx.as_of)
    if wpi:
        out.append(f"Wage Price Index: {wpi[-1][1]:+.2f}% q/q ({wpi[-1][0]:%b %Y})")
    if not out:
        raise RuntimeError("no CPI series")
    return out


def _growth(ctx, env) -> list[str]:
    hours, h1 = src.fetch_growth_inputs()
    series = growth_mod.build(_capped(hours, ctx.as_of, pub.LABOUR_FORCE),
                              {k: _capped(v, ctx.as_of, pub.NATIONAL_ACCOUNTS)
                               for k, v in h1.items()})
    live = [s for s in series if s.ok]
    out = [f"{r['indicator']}: {r['value']:+.2f}% y/y ({r['date']:%d %b %Y})"
           for r in growth_mod.latest_readings(live)]
    gap = growth_mod.gap(live)
    if gap is not None:
        out.append(f"Hours-worked tracker less GDP: {gap:+.2f}pp.")
    if not out:
        raise RuntimeError("no growth series")
    return out


def _analysis(ctx, env) -> list[str]:
    from ui.tabs import analysis

    res = analysis.result(ctx.as_of)
    if not res.ok:
        raise RuntimeError(res.message)
    L = res.live
    out = [f"Next unemployment print ({L['month']:%B %Y}, out {L['release']:%a %d %b}) — the "
           f"desk's out-of-sample model: last {L['prior_u']:.2f}% unrounded (printed "
           f"{L['prior_print']:.1f}%), expected change {L['forecast']:+.2f}pp."
           if L.get("month") and L.get("release") else "Next unemployment print model:"]
    if "likely_print" in L:
        out.append(f"Most likely print {L['likely_print']:.1f}% ({L['likely_p']:.0%}); "
                   f"P(higher) {L['p_up']:.0%}, P(unchanged) {L['p_flat']:.0%}, "
                   f"P(lower) {L['p_down']:.0%}.")
    street, _ = analysis.street_reads(res)
    if street:
        out.append(f"Street consensus for that print: {street['consensus']:.1f}%.")
    return out


SECTIONS: tuple[tuple[str, Callable], ...] = (
    ("Desk", _desk), ("Pricing", _pricing), ("Bills & basis", _bills),
    ("Event volatility", _vol), ("Calendar", _calendar), ("Board & RBA speak", _board),
    ("SMP & forecasts", _smp), ("Street calls", _calls), ("Macro", _macro),
    ("Labour", _labour), ("Inflation", _inflation), ("Growth", _growth),
    ("Analysis", _analysis),
)


# ---------------------------------------------------------------- horizons

def spans(ctx) -> list[trade_recs.Horizon]:
    """The three horizons with real dates: the next tier-1 day, the next
    decision, and 90 days out."""
    end = ctx.as_of + timedelta(days=CALENDAR_DAYS)
    events = econ_calendar.merged_calendar(ctx.as_of, end, [], ctx.meetings,
                                           src.release_dates(ctx.today))
    days = release_prep.upcoming_tier1(events, ctx.as_of)
    first = min(days, key=lambda d: d.when) if days else None
    if first is None:
        tier1 = sorted((e for e in events if e.weight == 1), key=lambda e: e.when)
        ev_day, ev_name = (tier1[0].when, tier1[0].label) if tier1 else (None, "")
    else:
        same = sorted({d.release for d in days if d.when == first.when})
        ev_day, ev_name = first.when, " & ".join(same)
    nxt = next((m for m in sorted(ctx.meetings, key=lambda m: m.end) if m.end >= ctx.as_of), None)
    return trade_recs.horizons(ctx.as_of, ev_day, ev_name,
                               nxt.end if nxt else None, nxt.label if nxt else "")


def build(ctx, on_section: Callable[[str], None] | None = None) -> Brief:
    """The whole brief. Never raises: a failed section is one line saying so."""
    env = _Env(ctx, spans(ctx))
    parts, loaded = [], []
    for title, fn in SECTIONS:
        if on_section:
            on_section(title)
        try:
            lines, ok = fn(ctx, env), True
        except Exception as exc:                            # noqa: BLE001
            lines, ok = [f"(unavailable: {type(exc).__name__}: {exc})"[:200]], False
        loaded.append((title, ok))
        parts.append(f"## {title}\n" + "\n".join(lines))
    return Brief(ctx.as_of, "\n\n".join(parts), env.spans, loaded)
