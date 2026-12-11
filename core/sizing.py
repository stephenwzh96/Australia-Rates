"""Step 5 -- from a Kelly fraction to a lot count, via the position's DV01.

The arithmetic here is jurisdiction-free -- a Kelly fraction times a bankroll
divided by a DV01 is the same chain in any currency -- so only the contract
table below changed in the port. Two Australian specifics do change the
numbers it produces:

  * ACT/365, so IB's value per basis point is A$24.66 rather than the A$25.00
    a 360 basis would give.
  * IR's DV01 is NOT a constant. A bank bill is priced by discounting, so its
    bp value drifts with the level (A$24.30 at 3%, A$23.94 at 6%), where the
    US contract it replaces is a flat $25.00 by construction. `dv01_for` takes
    a live yield for that reason.

TWO RISK NUMBERS, NOT ONE
-------------------------
This is the thing an earlier version got wrong. Kelly is a fraction of a
*bankroll*, and for a rates book the bankroll is the **drawdown you can survive**
-- not the daily loss limit. Those are different quantities doing different jobs:

  * `max_drawdown`  the Kelly bankroll. Sets the position.
  * `daily_limit`   a hard cap. Does not size anything; it VETOES.

Sizing off the daily limit understates the position by the ratio between them
(5x in the reference sheet) and hides the case that actually matters: full Kelly
sizing to $76k of risk against a $50k daily limit is a **breach**, and the tool
has to say so rather than quietly producing a smaller number that looks safe.

THE CHAIN
---------
    f          = f* x fraction                    share of bankroll
    max loss   = f x max_drawdown                 dollars risked
    DV01 risk  = max loss / loss_bp               dollars per bp of POSITION
    lots       = DV01 risk / contract DV01        position

The third line is the step a rates trader actually thinks in, and it is why
`f` multiplies dollars rather than DV01: `f` is dimensionless, so it scales the
bankroll, and DV01 only converts the resulting dollars-per-bp into lots.

WHY FRACTIONAL KELLY
--------------------
    g(f) = p ln(1 + f b) + (1 - p) ln(1 - f)

is flat approaching its peak and falls off a cliff past it, reaching zero growth
-- the same as not trading -- while carrying the most risk on the curve.
`zero_growth_fraction` solves for that point rather than assuming the textbook
"2 x f*", which only holds in the continuous limit.

No Streamlit imports: every number here is callable from a test.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Sequence

from . import contracts as _contracts
from .rba_calendar import Meeting
from .pricing import (Side, expected_value, kelly_fraction, max_gain, max_loss,
                      net_odds)

# --------------------------------------------------------------------------
# Contract specifications
# --------------------------------------------------------------------------

# Both from `core.contracts`, which derives them from the ASX specifications
# on an ACT/365 basis. IB is fixed at A$24.66; IR is level-dependent because a
# bank bill is priced by discounting, so it is quoted at a reference yield here
# and recomputed against the live curve wherever one is available.
IB_DV01 = _contracts.ib_dv01()                       # A$24.66, fixed
IR_REFERENCE_YIELD = 4.5                             # only a fallback -- see `dv01_for`
IR_DV01 = _contracts.ir_dv01(IR_REFERENCE_YIELD)     # A$~24.12 at 4.5%

DEFAULT_MAX_DRAWDOWN = 250_000.0                     # A$
DEFAULT_DAILY_LIMIT = 50_000.0                       # A$
DEFAULT_BETS_PER_YEAR = 8                            # eight scheduled RBA meetings

# At exactly breakeven f* solves to floating-point residue (~5e-17) rather than
# a clean zero, which is enough to slip past a `<= 0` guard and produce a ladder
# of absurd numbers. Anything under this is no edge.
EDGE_EPSILON = 1e-9

# Ascending in risk, so reading down the table is "stepping up a rung".
DEFAULT_FRACTIONS: tuple[float, ...] = (0.25, 1.0 / 3.0, 0.5, 1.0)


IB_STRIP_MONTHS = 18            # matches the live ASX IB strip depth
IR_STRIP_QUARTERS = 12          # the ASX IR strip runs deeper than IB
QUARTERLY_MONTHS = (3, 6, 9, 12)


@dataclass(frozen=True)
class Contract:
    key: str
    label: str
    dv01: float
    note: str
    kind: str = "ib"            # "ib" | "ir" | "custom"
    month: date | None = None


CUSTOM_CONTRACT = Contract("custom", "Custom DV01", 0.0,
                           "Type the DV01 per lot.", kind="custom")

# Family-level keys, kept so a saved meeting that predates the per-contract
# dropdown still resolves.
LEGACY_CONTRACTS: dict[str, Contract] = {
    "ib": Contract("ib", "30 day interbank cash rate futures (IB)", IB_DV01,
                   "A$3,000,000 notional, 30/365.", kind="ib"),
    "ir": Contract("ir", "90 day bank bill futures (IR)", IR_DV01,
                   "A$1,000,000 face, 90/365.", kind="ir"),
    "custom": CUSTOM_CONTRACT,
}


def _ib_contract(month: date) -> Contract:
    return Contract(
        key=f"ib:{month:%Y-%m}", label=f"{_contracts.ib_contract_code(month)} — {month:%b %Y}",
        dv01=IB_DV01,
        note="A$3,000,000 notional, 30/365 -- A$24.66 per bp per lot, fixed. "
             "Settles on the average cash rate across the delivery month.",
        kind="ib", month=month,
    )


def _ir_contract(month: date) -> Contract:
    return Contract(
        key=f"ir:{month:%Y-%m}", label=f"{_contracts.ir_contract_code(month)} — {month:%b %Y}",
        dv01=IR_DV01,
        note="A$1,000,000 face, 90/365 -- about A$24 per bp per lot, but the "
             "bank bill discount formula makes it level-dependent, so the live "
             "yield sets it. Settles on one 3-month BBSW fix.",
        kind="ir", month=month,
    )


def contract_universe(anchor: date,
                      ib_months: int = IB_STRIP_MONTHS,
                      ir_quarters: int = IR_STRIP_QUARTERS) -> list[Contract]:
    """Every contract the Curve tab quotes, nearest delivery first.

    The same 18 IB months and 12 IR quarters the strips are built from, so the
    sizing dropdown cannot offer an instrument the curve has no price for. Codes are generated from the calendar rather than the live quotes:
    a dropdown should not need the network to populate, and it must render
    identically whether or not the strip fetch succeeded.

    Sorted by delivery month ascending -- nearest to `anchor` first -- with the
    IB contract ahead of the IR one when both land in the same month.
    """
    from .contracts import add_month

    first = date(anchor.year, anchor.month, 1)
    out: list[Contract] = []

    m = first
    for _ in range(max(0, ib_months)):
        out.append(_ib_contract(m))
        m = add_month(m)

    q = first
    while q.month not in QUARTERLY_MONTHS:
        q = add_month(q)
    for _ in range(max(0, ir_quarters)):
        out.append(_ir_contract(q))
        q = add_month(add_month(add_month(q)))

    out.sort(key=lambda c: (c.month, 0 if c.kind == "ib" else 1))
    return out


def contract_for(key: str, anchor: date | None = None) -> Contract:
    """Resolve a saved key to its spec, tolerating legacy and stale keys."""
    if key in LEGACY_CONTRACTS:
        return LEGACY_CONTRACTS[key]
    if anchor is not None:
        match = next((c for c in contract_universe(anchor) if c.key == key), None)
        if match:
            return match
    # A contract that has rolled off the front of the strip still has to render.
    if ":" in key:
        kind, _, stamp = key.partition(":")
        try:
            month = date.fromisoformat(f"{stamp}-01")
        except ValueError:
            return CUSTOM_CONTRACT
        return _ir_contract(month) if kind == "ir" else _ib_contract(month)
    return CUSTOM_CONTRACT


def dv01_for(key: str, custom: float | None = None,
             yield_pct: float | None = None) -> float:
    """DV01 per lot. Keyed off the contract family, so a rolled-off month still
    prices correctly rather than silently falling back to the wrong instrument.

    `yield_pct` matters only for IR, and only because a bank bill is a discount
    security: its bp value moves with the level, unlike IB's fixed A$24.66 and
    unlike the flat $25.00 of the SOFR contract this replaces. Pass the live
    yield off the curve; without one it falls back to `IR_REFERENCE_YIELD`,
    which is right to about 1.5% across a plausible rate range.
    """
    if key == "custom":
        return float(custom or 0.0)
    if key.startswith("ir"):
        return _contracts.ir_dv01(yield_pct if yield_pct is not None
                                  else IR_REFERENCE_YIELD)
    return IB_DV01


def _window(contract: Contract) -> tuple[date, date] | None:
    """`[start, end)` of the span a contract settles on, or None if it has none.

    IB: the delivery month, whose daily cash rates it averages. IR: the 90 days
    of the bill delivered at its fix -- 3-month BBSW on that morning is the
    market's cash rate over exactly those days, plus credit."""
    if contract.month is None or contract.kind not in ("ib", "ir"):
        return None
    if contract.kind == "ib":
        return contract.month, _contracts.add_month(contract.month)
    start = _contracts.ir_settlement_day(contract.month)
    return start, start + timedelta(days=_contracts.IR_TENOR_DAYS)


def contract_meeting(contract: Contract, meetings: Sequence[Meeting]) -> Meeting | None:
    """The RBA meeting a contract's price is actually a read on.

    The meeting whose new rate governs the largest share of the contract's span,
    provided that share clears the strip's own capture threshold; otherwise the
    last meeting already in force when the span opens -- the US rule, on the
    IB month and the IR bill's 90 days."""
    from .strip import CAPTURE_THRESHOLD

    window = _window(contract)
    if window is None:
        return None
    start, end = window
    span = (end - start).days
    events = sorted(((_contracts.effective_date(m.end), m) for m in meetings),
                    key=lambda t: t[0])
    inside = [(eff, m) for eff, m in events if start <= eff < end]
    bounds = [eff for eff, _ in inside] + [end]
    governed = [(bounds[i + 1] - bounds[i]).days for i in range(len(inside))]
    carries = [(days, m) for days, (_, m) in zip(governed, inside)
               if span and days / span >= CAPTURE_THRESHOLD]
    if carries:
        return max(carries, key=lambda t: t[0])[1]
    return next((m for eff, m in reversed(events) if eff <= start), None)


def contract_horizon(contract: Contract, meetings: Sequence[Meeting],
                     as_of: date) -> list[Meeting]:
    """Every still-undecided meeting whose outcome lands in a contract's price:
    each one up to and including the meeting the contract reads on."""
    governing = contract_meeting(contract, meetings)
    if governing is None:
        return []
    last = _contracts.effective_date(governing.end)
    return sorted((m for m in meetings
                   if m.end >= as_of and _contracts.effective_date(m.end) <= last),
                  key=lambda m: m.end)


def contract_for_meeting(meeting: Meeting, meetings: Sequence[Meeting], anchor: date,
                         kind: str = "ib") -> Contract | None:
    """The nearest contract of `kind` whose price reads on `meeting` -- what a
    freshly opened meeting sizes in, rather than whatever the meeting it was
    cloned from was sized in."""
    for c in contract_universe(anchor):
        if c.kind == kind and contract_meeting(c, meetings) == meeting:
            return c
    return None


def fraction_label(multiple: float) -> str:
    """1.0 -> "Full", 0.5 -> "Half", 1/3 -> "Third", 0.25 -> "Quarter"."""
    named = {1.0: "Full", 0.5: "Half", 1.0 / 3.0: "Third", 0.25: "Quarter"}
    for value, name in named.items():
        if abs(multiple - value) < 1e-6:
            return name
    inverse = 1.0 / multiple if multiple else 0.0
    nearest = round(inverse)
    if nearest and abs(inverse - nearest) < 1e-6:
        return f"1/{nearest}"
    return f"{multiple:.3g}x"


def snap_fraction(value: float | None,
                  options: Sequence[float] = DEFAULT_FRACTIONS) -> float:
    """Nearest offered rung. Saved meetings predate this option set."""
    if value is None:
        return 0.25
    return min(options, key=lambda o: abs(o - float(value)))


# --------------------------------------------------------------------------
# The Kelly growth curve
# --------------------------------------------------------------------------

def growth_rate(f: float, p_win: float, b: float) -> float:
    """Expected log growth per bet at bankroll fraction `f`.

    `p_win >= 1.0` (a riskless bet -- q lands at exactly 0% or 100%) has no
    losing branch to blow up on, so `f >= 1.0` must not hit the blanket ruin
    case below: that would floor every rung's `growth_share` at zero even
    though there is nothing to be ruined by. The loss term drops out
    entirely rather than being computed and zero-weighted, because
    `math.log(1.0 - f)` at `f == 1.0` raises before the weight is ever
    applied.
    """
    if f <= 0.0:
        return 0.0
    if p_win >= 1.0:
        return math.log(1.0 + f * (1e9 if b == float("inf") else b))
    if f >= 1.0:
        return float("-inf")
    if b == float("inf"):
        return p_win * math.log(1.0 + f * 1e9) + (1.0 - p_win) * math.log(1.0 - f)
    return p_win * math.log(1.0 + f * b) + (1.0 - p_win) * math.log(1.0 - f)


def annualised_growth(g: float, bets_per_year: int = DEFAULT_BETS_PER_YEAR) -> float:
    """Compound `bets_per_year` bets of log growth `g` into an annual return.

    g is a LOG growth rate, so the year's wealth multiple is exp(n g) and the
    annual return is that less one. Simply multiplying by n would report the
    annual log growth instead, which is a smaller and different number.
    """
    if bets_per_year <= 0 or not math.isfinite(g):
        return 0.0
    return math.exp(bets_per_year * g) - 1.0


def zero_growth_fraction(f_star: float, p_win: float, b: float,
                         tol: float = 1e-9) -> float | None:
    """The over-betting point: the f > f* where expected growth returns to zero."""
    if f_star <= 0 or not 0 < p_win < 1:
        return None
    lo, hi = f_star, 1.0 - 1e-12
    if growth_rate(hi, p_win, b) > 0:
        return None
    while hi - lo > tol:
        mid = (lo + hi) / 2.0
        if growth_rate(mid, p_win, b) > 0:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2.0


# --------------------------------------------------------------------------
# The rung ladder
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Rung:
    multiple: float
    label: str
    f: float                        # share of the bankroll staked
    max_loss: float                 # f x max_drawdown -- positive dollars risked
    position_dv01: float            # max_loss / loss_bp -- $ per bp of position
    contracts: int
    max_gain: float
    expected_pnl: float
    growth: float                   # g(f), log growth per bet
    growth_share: float             # g(f) / g(f*)
    annualised: float
    within_daily_limit: bool
    delta_loss: float | None        # extra risk over the next-lighter rung
    delta_growth_share: float | None
    growth_per_10k: float | None    # growth-share bought per $10k more at risk
    is_selected: bool = False
    lot_loss: float = 0.0           # what the whole lots lose in the bad state

    @property
    def at_risk(self) -> float:
        """The loss the limit is checked against: the Kelly dollars, or the
        rounded lots' own loss when rounding carried them higher."""
        return max(self.max_loss, self.lot_loss)

    @property
    def status(self) -> str:
        return "pass" if self.within_daily_limit else "breach"

    @property
    def tradeable(self) -> bool:
        return self.contracts > 0


@dataclass(frozen=True)
class SizingLadder:
    f_star: float
    p_win: float
    b: float
    dv01: float
    max_drawdown: float
    daily_limit: float
    bets_per_year: int
    loss_bp: float
    gain_bp: float
    ev_bp: float
    loss_per_contract: float        # one lot, in the bad state
    peak_growth: float
    zero_growth_f: float | None
    daily_cap_contracts: int        # most lots the daily limit allows
    rungs: list[Rung] = field(default_factory=list)
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and bool(self.rungs)

    def rung_for(self, multiple: float) -> Rung | None:
        return next((r for r in self.rungs if abs(r.multiple - multiple) < 1e-6), None)

    @property
    def selected(self) -> Rung | None:
        return next((r for r in self.rungs if r.is_selected), None)

    @property
    def breaches(self) -> list[Rung]:
        return [r for r in self.rungs if not r.within_daily_limit]

    @property
    def largest_within_limit(self) -> Rung | None:
        ok = [r for r in self.rungs if r.within_daily_limit]
        return ok[-1] if ok else None


def build_ladder(points: float, size: float, q: float, side: Side = "fade",
                 max_drawdown: float = DEFAULT_MAX_DRAWDOWN,
                 dv01: float = IB_DV01,
                 daily_limit: float = DEFAULT_DAILY_LIMIT,
                 bets_per_year: int = DEFAULT_BETS_PER_YEAR,
                 fractions: Sequence[float] = DEFAULT_FRACTIONS,
                 selected: float | None = None) -> SizingLadder:
    """Every Kelly rung costed out in DV01, lots and dollars."""
    p_win = (1.0 - q) if side == "fade" else q
    b = net_odds(points, size, side)
    f_star = kelly_fraction(points, size, q, side)

    loss_bp = abs(max_loss(points, size, side))
    gain_bp = max_gain(points, size, side)
    ev_bp = expected_value(points, size, q, side)
    loss_per_contract = loss_bp * dv01

    base = SizingLadder(
        f_star=f_star, p_win=p_win, b=b, dv01=dv01, max_drawdown=max_drawdown,
        daily_limit=daily_limit, bets_per_year=bets_per_year,
        loss_bp=loss_bp, gain_bp=gain_bp, ev_bp=ev_bp,
        loss_per_contract=loss_per_contract, peak_growth=0.0,
        zero_growth_f=None, daily_cap_contracts=0,
    )
    if f_star <= EDGE_EPSILON:
        return replace(base, error="No edge at this probability -- Kelly says do not "
                                   "put the trade on at any size.")
    if loss_bp <= 0 or max_drawdown <= 0 or dv01 <= 0:
        return replace(base, error="Need a positive DV01, drawdown budget and downside "
                                   "to size a position.")

    peak = growth_rate(f_star, p_win, b)
    zero_f = zero_growth_fraction(f_star, p_win, b)
    daily_cap = int(math.floor(daily_limit / loss_per_contract)) if loss_per_contract else 0

    rungs: list[Rung] = []
    prev_loss: float | None = None
    prev_share: float | None = None
    for mult in sorted(fractions):
        f = f_star * mult
        risked = f * max_drawdown
        position_dv01 = risked / loss_bp
        # Rounded, not floored: the daily limit -- not lot rounding -- is what
        # enforces the cap, and it is checked explicitly below.
        contracts = int(round(position_dv01 / dv01))
        g = growth_rate(f, p_win, b)
        share = (g / peak) if peak > 0 else 0.0

        d_loss = None if prev_loss is None else risked - prev_loss
        d_share = None if prev_share is None else share - prev_share
        per_10k = (d_share / (d_loss / 10_000.0)
                   if d_loss and d_loss > 0 and d_share is not None else None)

        rungs.append(Rung(
            multiple=mult, label=fraction_label(mult), f=f,
            max_loss=risked, position_dv01=position_dv01, contracts=contracts,
            max_gain=gain_bp * position_dv01,
            expected_pnl=ev_bp * position_dv01,
            growth=g, growth_share=share,
            annualised=annualised_growth(g, bets_per_year),
            # The lots are rounded to the nearest whole one, so the loss they
            # actually carry can sit a little above `risked`: the veto has to
            # hold for the position put on, not only for the Kelly dollars.
            within_daily_limit=(risked <= daily_limit
                                and contracts * loss_per_contract <= daily_limit + 1e-6),
            delta_loss=d_loss, delta_growth_share=d_share, growth_per_10k=per_10k,
            is_selected=selected is not None and abs(mult - selected) < 1e-6,
            lot_loss=contracts * loss_per_contract,
        ))
        prev_loss, prev_share = risked, share

    return replace(base, peak_growth=peak, zero_growth_f=zero_f,
                   daily_cap_contracts=daily_cap, rungs=rungs)


def growth_curve(f_star: float, p_win: float, b: float,
                 points_n: int = 160) -> list[tuple[float, float]]:
    """(f, growth) samples out to the over-betting zone, for plotting."""
    if f_star <= 0:
        return []
    far = min(0.99, max(f_star * 2.4, f_star + 0.05))
    return [((i / points_n) * far, growth_rate((i / points_n) * far, p_win, b))
            for i in range(points_n + 1)]


def step_up_verdict(frm: Rung, to: Rung) -> str:
    """One sentence on whether stepping up a rung is worth it."""
    extra = to.max_loss - frm.max_loss
    gained = (to.growth_share - frm.growth_share) * 100.0
    if extra <= 0:
        return ""
    flag = "" if to.within_daily_limit else "  — but that breaches the daily limit."
    return (f"{frm.label} to {to.label}: A${extra:,.0f} more at risk buys "
            f"{gained:+.1f}pp of growth.{flag}")


# --------------------------------------------------------------------------
# Several outcomes -- a trade rec's scenarios -- sized the desk's way
# --------------------------------------------------------------------------

#: Bisection cap for the outcome Kelly: 1e-12 is reached in about 40 steps.
MAX_BISECT_STEPS = 200


def growth_rate_outcomes(f: float, outcomes: Sequence[tuple[float, float]],
                         loss_bp: float) -> float:
    """Expected log growth per bet at bankroll fraction `f`, over outcomes
    (probability, P&L in bp), `f` being what the worst one (`loss_bp`) loses.
    With two outcomes it is `growth_rate` exactly."""
    if f <= 0.0:
        return 0.0
    total = 0.0
    for p, x in outcomes:
        w = 1.0 + f * x / loss_bp
        if w <= 0.0:
            return float("-inf")
        total += p * math.log(w)
    return total


def kelly_fraction_outcomes(outcomes: Sequence[tuple[float, float]]) -> float:
    """The growth-optimal bankroll fraction over several outcomes: where the
    slope of `growth_rate_outcomes` is zero. 0 when the bet has no edge."""
    loss_bp = -min(x for _, x in outcomes)
    if loss_bp <= 0:
        return 0.0

    def slope(f: float) -> float:
        return sum(p * (x / loss_bp) / (1.0 + f * x / loss_bp) for p, x in outcomes)

    if slope(0.0) <= EDGE_EPSILON:
        return 0.0
    lo, hi = 0.0, 1.0 - 1e-12
    if slope(hi) > 0:
        return hi
    for _ in range(MAX_BISECT_STEPS):
        mid = (lo + hi) / 2.0
        if slope(mid) > 0:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-12:
            break
    return (lo + hi) / 2.0


@dataclass(frozen=True)
class OutcomeSize:
    """A trade with several outcomes on the desk's own sizing rung: the same
    arithmetic as `build_ladder`'s, so a trade rec's card and the desk's read
    the same. Dollars are A$. `error` says why there is no size."""
    label: str
    f_star: float = 0.0
    f: float = 0.0
    max_loss: float = 0.0              # f x max_drawdown -- A$ lost in the worst outcome
    position_dv01: float = 0.0
    contracts: int = 0
    max_gain: float = 0.0
    expected_pnl: float = 0.0
    growth_share: float = 0.0
    annualised: float = 0.0
    within_daily_limit: bool = True
    error: str | None = None

    @property
    def status(self) -> str:
        return "pass" if self.within_daily_limit else "breach"


def size_outcomes(outcomes: Sequence[tuple[float, float]], ev_bp: float, dv01: float,
                  max_drawdown: float = DEFAULT_MAX_DRAWDOWN,
                  daily_limit: float = DEFAULT_DAILY_LIMIT,
                  bets_per_year: int = DEFAULT_BETS_PER_YEAR,
                  multiple: float = 1.0 / 3.0) -> OutcomeSize:
    """The desk's Kelly rung for a trade with several outcomes: stake
    `multiple` of the growth-optimal fraction of `max_drawdown`, lost in the
    worst outcome; the lots, dollars and growth follow as on the desk. The
    limit check is `build_ladder`'s: the Kelly dollars and the rounded lots'
    own loss both inside the daily limit."""
    label = fraction_label(multiple)
    if not outcomes:
        return OutcomeSize(label, error="no outcomes to size on")
    loss_bp = -min(x for _, x in outcomes)
    gain_bp = max(x for _, x in outcomes)
    if loss_bp <= 0 or dv01 <= 0 or max_drawdown <= 0:
        return OutcomeSize(label, error="no downside, DV01 or drawdown budget to size on")
    f_star = kelly_fraction_outcomes(outcomes)
    if f_star <= EDGE_EPSILON:
        return OutcomeSize(label, error="no edge — do not size")
    f = f_star * multiple
    risked = f * max_drawdown
    position_dv01 = risked / loss_bp
    contracts = int(round(position_dv01 / dv01))
    peak = growth_rate_outcomes(f_star, outcomes, loss_bp)
    g = growth_rate_outcomes(f, outcomes, loss_bp)
    return OutcomeSize(
        label=label, f_star=f_star, f=f, max_loss=risked, position_dv01=position_dv01,
        contracts=contracts, max_gain=gain_bp * position_dv01,
        expected_pnl=ev_bp * position_dv01,
        growth_share=(g / peak) if peak > 0 else 0.0,
        annualised=annualised_growth(g, bets_per_year),
        within_daily_limit=(risked <= daily_limit
                            and contracts * loss_bp * dv01 <= daily_limit + 1e-6))
