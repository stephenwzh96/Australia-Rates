"""The meeting-spread matrix -- every forward rate against every other.

Ported from the US app's matrix (fed funds meetings, SR3 quarters) onto the
Australian instruments. Three node sets, one grid:

  * MEETINGS. Spot cash, then the cash rate after each RBA meeting as the IB
    strip solves it (`core.strip`). A meeting-to-meeting cell is what an
    RBA-dated OIS forward spread pays -- the OIS that starts the day one
    decision takes effect and runs to the next -- which is how an Australian
    desk trades a meeting spread. A node holds every meeting up to it whole.

  * IB CONTRACTS. Each 30-day interbank contract at its own implied rate. IB
    settles on the simple average of the cash rate over its calendar month, so
    its exposure to a meeting is the capture fraction: days at the new rate
    over days in the month, the decision effective the next day
    (`contracts.ib_capture_share`). An IB calendar spread (IBG7/IBH7) carries
    each meeting by the difference of the two months' captures -- the analogue
    of the US matrix's per-window SR3 exposure. Exact, since an IB month is a
    simple average and the strip's own path is solved from the same months;
    the residual is fixings already in the front month and any drift a
    meeting-free month shows (`strip.Reconciliation`).

  * IR CONTRACTS. Each 90-day bank bill contract at the 3-month BBSW it prices
    for its one fix. That BBSW is the expected cash rate over the bill's own
    90 days plus a bank credit spread, so its exposure to a meeting is the
    share of those 90 days after the decision takes effect -- the averaging
    `core.bbsw` and `core.bill_scenarios` already do. An IR spread is NOT a
    pure policy spread: each leg carries its BBSW-OIS basis, and the
    difference between the two is in every cell, as the residual.

History. ASX publishes no contract price history; the app keeps its own daily
settlements (`data.asx_snapshots`). `path_history` re-solves the strip on each
kept day exactly as today's grid is solved, and every z-score, spread history
and decision-day reaction reads those days and nothing else -- with too few of
them the panels say so rather than draw a line through a handful of points.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from . import sizing
from .bbsw import BillCurve, BillPeriod
from .contracts import add_month, effective_date, ib_capture_share, month_code
from .strip import StripPath, decompose, implied_spot

SPOT_KEY = "__spot__"

Series = list[tuple[date, float]]

#: The node sets: one row per RBA meeting, per IB contract, per IR contract.
AXES = ("meeting", "ib", "ir")

#: A$ per bp per lot on IB, fixed: 3,000,000 x 30/365 x 0.0001.
IB_DV01 = sizing.IB_DV01


@dataclass(frozen=True)
class Node:
    """One point on both axes: a forward rate with something to call it."""
    key: str
    label: str            # the axis label -- "03 Nov 26", "IBF7", "IRZ6"
    tag: str              # the contract behind it -- "IBX6", "Jan 27", "Dec–Mar 27"
    rate: float           # percent
    when: date | None
    is_spot: bool = False
    reliable: bool = True
    # Undecided RBA meetings in force by this node, counted from spot: the
    # n-th meeting on the meeting axis; on a contract axis, every undecided
    # meeting effective before the end of the contract's window.
    meetings_in: int = 0
    # How much of each undecided meeting's move this node's rate carries, by
    # meeting key: 1 once it is in force for all of the node, a share of the
    # days for an IB month or a bill's 90 days it lands inside, nothing
    # before it lands.
    exposure: tuple[tuple[str, float], ...] = ()
    # The last day of the contract's window (exclusive) on a contract axis;
    # None on the meeting axis and for spot.
    end: date | None = None
    # A$ per bp per lot. IB's fixed A$24.66 on the meeting and IB axes (a
    # meeting leg counts in IB lots of DV01); IR's level DV01 at the
    # contract's own yield, since a bill is priced by discounting.
    dv01: float = IB_DV01


#: Below this a spread is too small to divide among its meetings: shares of
#: a tenth of a basis point read as noise in the hundreds of percent.
MIN_SHARE_BP = 0.5

#: A cell covering less than this much of a meeting has nothing to price a
#: meeting by: dividing by a few days of one turns a basis point into dozens.
MIN_COVERED = 0.25


@dataclass(frozen=True)
class Move:
    """One undecided meeting and the move the IB strip prices at it."""
    key: str
    when: date            # the decision day
    bp: float
    reliable: bool = True

    @property
    def label(self) -> str:
        return f"{self.when:%b %y}"


@dataclass(frozen=True)
class Contribution:
    """One meeting's part of a spread: the move priced at it times how much
    more of it the long leg carries than the short -- or, last, the residual
    the policy path does not explain."""
    label: str
    when: date | None
    bp: float
    share: float | None   # of the spread; None when it is too small to divide
    weight: float = 0.0   # long's exposure less short's
    move_bp: float | None = None
    reliable: bool = True
    residual: bool = False


@dataclass(frozen=True)
class SpreadMatrix:
    nodes: list[Node]
    axis: str             # "meeting" | "ib" | "ir"
    spot: float | None = None
    moves: tuple[Move, ...] = ()

    @property
    def ok(self) -> bool:
        return len(self.nodes) >= 2

    @property
    def partial(self) -> bool:
        """A contract axis, where a node holds a meeting by a share of its days."""
        return self.axis != "meeting"

    @property
    def priced(self) -> list[Node]:
        """Everything except the spot node -- the forwards themselves."""
        return [n for n in self.nodes if not n.is_spot]

    def bp(self, row: int, col: int) -> float:
        """The cell: column rate less row rate, in basis points."""
        return round((self.nodes[col].rate - self.nodes[row].rate) * 100.0, 4)

    def meetings_between(self, row: int, col: int) -> int:
        """Meetings that fall between the two legs: on a contract axis, the
        meetings effective before the later leg's window ends and not before
        the earlier one's."""
        return abs(self.nodes[col].meetings_in - self.nodes[row].meetings_in)

    def contributions(self, row: int, col: int) -> list[Contribution]:
        """The cell split by the meetings that make it, in date order, then
        whatever the path leaves unexplained -- so the parts add up to the
        cell. The meeting axis telescopes exactly; an IB month carries a
        meeting by its capture, an IR bill by its days after the move, and the
        residual is fixings already in, a meeting-free month's drift, the
        BBSW-OIS basis between two bills, and any meeting past the IB strip.
        Empty with no moves to split by."""
        total = self.bp(row, col)
        if not self.moves or abs(total) < 1e-9:
            return []
        short, long = dict(self.nodes[row].exposure), dict(self.nodes[col].exposure)
        divide = abs(total) >= MIN_SHARE_BP
        out: list[Contribution] = []
        for m in self.moves:
            w = long.get(m.key, 0.0) - short.get(m.key, 0.0)
            if abs(w) < 1e-9:
                continue
            bp = w * m.bp
            out.append(Contribution(m.label, m.when, bp, bp / total if divide else None,
                                    w, m.bp, m.reliable))
        rest = total - sum(c.bp for c in out)
        if abs(rest) >= 0.05:
            out.append(Contribution("Residual", None, rest, rest / total if divide else None,
                                    residual=True))
        return out

    def meetings_covered(self, row: int, col: int) -> float:
        """How many meetings the cell covers, each counted by the share of its
        move the long leg holds less the short leg's: whole on the meeting
        axis, so the count between the legs; on IB a month holds a meeting by
        its capture, so IBG7/IBH7 covers Feb 0.32 + Mar 0.26 = 0.58. Without
        the strip's moves to weigh by, the count between the legs."""
        if not self.moves:
            return float(self.meetings_between(row, col))
        short, long = dict(self.nodes[row].exposure), dict(self.nodes[col].exposure)
        return sum(abs(long.get(m.key, 0.0) - short.get(m.key, 0.0)) for m in self.moves)

    def per_meeting(self, row: int, col: int) -> float | None:
        """What the cell prices a meeting: the spread over the meetings it
        covers, in bp. None when it covers less than MIN_COVERED of a meeting
        -- too little to divide by -- or a leg runs past the last meeting the
        strip prices, so the meetings it covers cannot all be counted."""
        n = self.meetings_covered(row, col)
        if n < MIN_COVERED or past_the_strip(self, row, col):
            return None
        return round(self.bp(row, col) / n, 4)

    @property
    def extreme_per_meeting(self) -> float:
        """Largest absolute per-meeting value -- the heatmap's scale in that view."""
        n = range(len(self.nodes))
        vals = [abs(v) for i in n for j in n if (v := self.per_meeting(i, j)) is not None]
        return max(vals, default=0.0)

    @property
    def grid(self) -> list[list[float]]:
        n = range(len(self.nodes))
        return [[self.bp(i, j) for j in n] for i in n]

    @property
    def extreme_bp(self) -> float:
        """Largest absolute spread anywhere -- what a heatmap scales against."""
        if not self.ok:
            return 0.0
        rates = [n.rate for n in self.nodes]
        return round((max(rates) - min(rates)) * 100.0, 4)

    @property
    def first_spread(self) -> float | None:
        """Spot to the nearest forward -- what is priced for the next one."""
        rest = self.priced
        return None if not rest or self.spot is None else round(
            (rest[0].rate - self.spot) * 100.0, 4)

    @property
    def end_move(self) -> float | None:
        """Spot to the last RELIABLE forward: the whole priced cycle."""
        rel = [n for n in self.priced if n.reliable]
        return None if not rel or self.spot is None else round(
            (rel[-1].rate - self.spot) * 100.0, 4)

    def head(self, count: int | None) -> "SpreadMatrix":
        """The spot node plus the nearest `count` forwards."""
        rest = self.priced
        if count is None or count >= len(rest):
            return self
        spot = [n for n in self.nodes if n.is_spot][:1]
        return SpreadMatrix(spot + rest[:count], self.axis, self.spot, self.moves)

    @property
    def peak(self) -> Node | None:
        rel = [n for n in self.priced if n.reliable]
        return max(rel, key=lambda n: n.rate) if rel else None

    @property
    def trough(self) -> Node | None:
        rel = [n for n in self.priced if n.reliable]
        return min(rel, key=lambda n: n.rate) if rel else None


def _spot_node(spot: float) -> Node:
    return Node(SPOT_KEY, "Cash rate", "Spot", spot, None, is_spot=True)


def _moves(path: StripPath | None) -> tuple[Move, ...]:
    """Each step's move, read off the rates either side of it so the moves
    telescope into exactly the spreads between the strip's own rates."""
    if path is None or not path.ok:
        return ()
    out, before = [], path.spot
    for s in path.steps:
        out.append(Move(s.key, s.meeting.end, (s.r_after - before) * 100.0, s.reliable))
        before = s.r_after
    return tuple(out)


def from_strip(path: StripPath, limit: int | None = None) -> SpreadMatrix:
    """The meeting matrix, off the IB strip: each node the RBA-dated OIS
    forward from that meeting's effective date to the next one's."""
    if not path.ok:
        return SpreadMatrix([], "meeting", path.spot)
    steps = path.steps[:limit] if limit else path.steps
    nodes = [_spot_node(path.spot)] + [
        Node(key=s.key, label=f"{s.meeting.end:%d %b %y}", tag=s.code,
             rate=s.r_after, when=s.meeting.end, reliable=s.reliable, meetings_in=k,
             exposure=tuple((t.key, 1.0) for t in steps[:k]))
        for k, s in enumerate(steps, start=1)
    ]
    return SpreadMatrix(nodes, "meeting", path.spot, _moves(path))


def _month_exposure(month: date, path: StripPath | None) -> tuple[tuple[str, float], ...]:
    """The capture of an IB month for each of the strip's meetings: the share
    of its calendar days at the new rate. Exact -- IB settles on the simple
    average over every calendar day."""
    if path is None or not path.ok:
        return ()
    out = []
    for s in path.steps:
        share = ib_capture_share(month, effective_date(s.meeting.end))[2]
        if share > 0:
            out.append((s.key, share))
    return tuple(out)


def from_ib(quotes, spot: float, path: StripPath | None = None,
            stale_codes: set[str] | None = None, limit: int | None = None) -> SpreadMatrix:
    """The IB contract matrix: one node per 30-day interbank contract, at the
    average cash rate it prices for its month. `path`, the IB strip solved,
    lets a cell be split by the meetings each month captures."""
    live = sorted((q for q in quotes if q.ok), key=lambda q: q.month)
    if not live:
        return SpreadMatrix([], "ib", spot)
    live = live[:limit] if limit else live
    stale = stale_codes or set()
    nodes = [_spot_node(spot)]
    for q in live:
        exp = _month_exposure(q.month, path)
        nodes.append(Node(key=q.symbol, label=q.code, tag=f"{q.month:%b %y}",
                          rate=q.implied_rate, when=q.month, reliable=q.code not in stale,
                          meetings_in=len(exp), exposure=exp, end=add_month(q.month)))
    return SpreadMatrix(nodes, "ib", spot, _moves(path))


def ir_symbol(month: date) -> str:
    """The feed's own form of an IR contract, e.g. IRZ2026 -- the key its
    settlements are kept under."""
    return f"IR{month_code(month)}{month.year}"


def _bill_exposure(p: BillPeriod, path: StripPath | None) -> tuple[tuple[str, float], ...]:
    """The share of a bill's 90 days each of the strip's meetings is in force
    for: all of it once in force before the bill starts, none if it lands
    after the bill matures. Calendar days, as a simple-yield bill averages."""
    days = (p.covers_end - p.covers_start).days
    if path is None or not path.ok or days <= 0:
        return ()
    out = []
    for s in path.steps:
        eff = effective_date(s.meeting.end)
        share = min(max((p.covers_end - max(p.covers_start, eff)).days / days, 0.0), 1.0)
        if share > 0:
            out.append((s.key, share))
    return tuple(out)


def from_bills(curve: BillCurve, spot: float, limit: int | None = None,
               path: StripPath | None = None) -> SpreadMatrix:
    """The IR contract matrix: one node per bill contract, at the 3-month
    BBSW it prices for its fix. A bill spans 90 days, so a node is a contract,
    not a meeting -- and BBSW carries the bank credit spread the cash rate
    does not, so every cell includes the BBSW-OIS basis between its legs.
    `path`, the IB strip, lets a cell be split by the meetings inside it."""
    if not curve.ok:
        return SpreadMatrix([], "ir", spot)
    periods = curve.periods[:limit] if limit else curve.periods
    nodes = [_spot_node(spot)]
    for p in periods:
        held = {m.key for m in p.meetings_before} | {m.key for m in p.meetings_covered}
        nodes.append(Node(key=ir_symbol(p.month), label=p.code,
                          tag=f"{p.covers_start:%b}–{p.covers_end:%b %y}",
                          rate=p.implied, when=p.covers_start, reliable=not p.stale,
                          meetings_in=len(held), exposure=_bill_exposure(p, path),
                          end=p.covers_end, dv01=sizing.dv01_for("ir", yield_pct=p.implied)))
    return SpreadMatrix(nodes, "ir", spot, _moves(path))


# --------------------------------------------------------------------------
# History -- one cell of the grid, through time
# --------------------------------------------------------------------------


def path_history(meetings, quotes_by_day: dict[date, list], size: float = 25.0,
                 fallback_spot: dict[date, float] | None = None) -> dict[str, Series]:
    """Each meeting's solved rate, day by day, keyed as `from_strip` keys its
    nodes, plus the spot under SPOT_KEY.

    The strip is re-solved from each kept day's own settlements, exactly as
    today's grid is from today's quotes, so a history line and today's cell
    mean the same thing. A kept day holds that day's whole strip, front month
    included, so the spot the strip backs out is the cash rate that day; where
    it cannot be backed out, the day's cash rate target. A day whose strip does
    not solve is left out, not filled."""
    out: dict[str, Series] = {}
    for day in sorted(quotes_by_day):
        quotes = quotes_by_day[day]
        spot = implied_spot(quotes, meetings, day)
        if spot is None:
            spot = (fallback_spot or {}).get(day)
        if spot is None:
            continue
        path = decompose(meetings, quotes, spot, size, as_of=day)
        if not path.ok:
            continue
        out.setdefault(SPOT_KEY, []).append((day, spot))
        for step in path.steps:
            out.setdefault(step.key, []).append((day, step.r_after))
    return out


def spread_series(row: Series, col: Series) -> Series:
    """Column less row, in bp, on the days both have a rate -- the grid's own
    sign convention, through time."""
    base = dict(row)
    return [(d, round((v - base[d]) * 100.0, 4)) for d, v in col if d in base]


#: Fewest closes a window needs before a z-score is worth printing -- and the
#: fewest kept settlement days before any history panel draws at all.
Z_MIN_POINTS = 10


@dataclass(frozen=True)
class SpreadZ:
    z: float              # (now - mean) / sd
    mean: float           # bp
    sd: float             # bp, sample
    points: int


def spread_z(row: Series, col: Series, now: float, start: date, end: date,
             min_points: int = Z_MIN_POINTS) -> SpreadZ | None:
    """Where `now` sits against the cell's own history on start <= day < end,
    in standard deviations. None when the window holds too few closes, or the
    spread never moved, to say."""
    vals = [v for d, v in spread_series(row, col) if start <= d < end]
    if len(vals) < max(min_points, 2):
        return None
    mean = sum(vals) / len(vals)
    sd = (sum((v - mean) ** 2 for v in vals) / (len(vals) - 1)) ** 0.5
    if sd < 1e-9:
        return None
    return SpreadZ(z=round((now - mean) / sd, 4), mean=mean, sd=sd, points=len(vals))


def series_z(series: Series, min_points: int = Z_MIN_POINTS) -> float | None:
    """The last close against the window it ends, in standard deviations.
    None when the window is too short, or too flat, to say."""
    vals = [v for _, v in series]
    if len(vals) < max(min_points, 2):
        return None
    mean = sum(vals) / len(vals)
    sd = (sum((v - mean) ** 2 for v in vals) / (len(vals) - 1)) ** 0.5
    if sd < 1e-9:
        return None
    return round((vals[-1] - mean) / sd, 4)


def rank_by_abs_z(zs: dict) -> list:
    """The keys of `zs`, the most stretched first: largest |z| down, ties in
    the dict's own order (the strip's, nearest first)."""
    return sorted(zs, key=lambda k: -abs(zs[k]))


@dataclass(frozen=True)
class SpreadStats:
    now: float            # bp
    low: float
    high: float
    percentile: float     # 0-100: share of the window at or below now
    change: float         # now less the window's first day
    start: date
    days: int


def spread_stats(series: Series, now: float | None = None) -> SpreadStats | None:
    """Where `now` sits in the window. `now` defaults to the last day; the grid
    passes today's live cell, which the kept closes do not have yet."""
    if not series:
        return None
    vals = [v for _, v in series]
    cur = vals[-1] if now is None else now
    return SpreadStats(
        now=cur, low=min(vals + [cur]), high=max(vals + [cur]),
        percentile=100.0 * sum(v <= cur for v in vals) / len(vals),
        change=cur - vals[0], start=series[0][0], days=len(series))


# --------------------------------------------------------------------------
# Decision exposure -- what each meeting does to one cell, and what decision
# days have done to it
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Carry:
    """One undecided meeting as one cell sees it: how much of its move the
    long leg holds less the short leg, and what the strip prices at it.

    A meeting in force for all of both legs has a carry of 0: its decision
    shifts both legs alike and leaves the spread where it was."""
    key: str
    label: str
    when: date
    weight: float          # long's exposure less short's, -1..1
    move_bp: float         # what the strip prices at the meeting
    short_share: float = 0.0
    long_share: float = 0.0
    reliable: bool = True
    # The next meeting's carry less this one's: what pushing this meeting's
    # move one meeting later does, per unit of move. None at the strip's end.
    delay_weight: float | None = None
    next_when: date | None = None      # the meeting a delay pushes the move to
    # Each leg's share of the next meeting, for the A$ of a delay when the
    # legs' DV01s differ (IR). None at the strip's end.
    next_short_share: float | None = None
    next_long_share: float | None = None

    def per_move(self, move_bp: float) -> float:
        """The cell's change if this meeting reprices by `move_bp`."""
        return self.weight * move_bp

    def delay(self, move_bp: float) -> float | None:
        """The cell's change if `move_bp` at this meeting moves to the next."""
        return None if self.delay_weight is None else self.delay_weight * move_bp


def carries(mx: SpreadMatrix, row: int, col: int) -> list[Carry]:
    """Every undecided meeting from the next one to the last either leg
    holds, in date order -- carries of 0 included, because a meeting the
    spread does not carry is half of what it says. Empty without moves."""
    if not mx.moves:
        return []
    short, long = dict(mx.nodes[row].exposure), dict(mx.nodes[col].exposure)
    weights = [long.get(m.key, 0.0) - short.get(m.key, 0.0) for m in mx.moves]
    held = [k for k, m in enumerate(mx.moves) if m.key in short or m.key in long]
    if not held:
        return []
    out = []
    for k, m in enumerate(mx.moves[:held[-1] + 1]):
        last = k + 1 >= len(weights)
        nxt = None if last else mx.moves[k + 1]
        out.append(Carry(m.key, m.label, m.when, weights[k], m.bp,
                         short.get(m.key, 0.0), long.get(m.key, 0.0), m.reliable,
                         None if last else weights[k + 1] - weights[k],
                         None if last else nxt.when,
                         None if last else short.get(nxt.key, 0.0),
                         None if last else long.get(nxt.key, 0.0)))
    return out


def lot_value(c: Carry, move_bp: float, short: Node, long: Node,
              delay: bool = False) -> float | None:
    """A$ per lot, one lot a leg, of `move_bp` at this meeting -- repriced, or
    with `delay` pushed to the next meeting. Each leg's rate change times its
    own DV01, so an IR pair at two yields is costed on each; signed as the
    spread (column less row), so a rise is a gain to a position paying the
    column rate and receiving the row's -- on futures, short the column
    contract and long the row's. None for a delay at the strip's end."""
    if delay:
        if c.next_short_share is None or c.next_long_share is None:
            return None
        ds, dl = c.next_short_share - c.short_share, c.next_long_share - c.long_share
    else:
        ds, dl = c.short_share, c.long_share
    return (dl * long.dv01 - ds * short.dv01) * move_bp


#: The shortest gap between two RBA decisions, in days: Sep -> Nov and Nov ->
#: Dec on the published 2026 and 2027 calendars (`rba_calendar`). Eight
#: meetings a year run about six weeks apart, but those two pairs sit five
#: weeks apart. A window running further than this past the last meeting the
#: strip prices may hold a meeting the split cannot see.
MIN_MEETING_GAP_DAYS = 35


def past_the_strip(mx: SpreadMatrix, row: int, col: int) -> list[Node]:
    """The legs whose windows run past the last meeting the strip prices by
    more than the shortest gap between meetings: a meeting may sit inside
    them that no carry accounts for. Contract axes only -- on the meeting
    axis every node is one of the strip's own meetings."""
    if not mx.partial or not mx.moves:
        return []
    edge = effective_date(mx.moves[-1].when) + timedelta(days=MIN_MEETING_GAP_DAYS)
    return [n for n in (mx.nodes[row], mx.nodes[col])
            if not n.is_spot and n.end is not None and n.end > edge]


def lean(mx: SpreadMatrix) -> int:
    """+1 when the strip leans to hikes, -1 to cuts: the move to quote carry
    per when no trade names one. The whole strip's, so the label holds still
    from pair to pair."""
    return 1 if sum(m.bp for m in mx.moves) >= 0 else -1


@dataclass(frozen=True)
class DecisionCase:
    """A decision's direct effect on one cell, against what is priced."""
    hold_bp: float        # the meeting holds
    move_bp: float        # it moves by `size` the way the strip leans there
    direction: int        # +1 hike, -1 cut


def decision_case(c: Carry, size: float) -> DecisionCase:
    """A hold takes the priced step out; a move puts the rest of it in. Both
    times the carry -- 0 for a meeting before both legs."""
    d = 1 if c.move_bp >= 0 else -1
    return DecisionCase(hold_bp=round(-c.weight * c.move_bp, 6),
                        move_bp=round(c.weight * (d * size - c.move_bp), 6), direction=d)


#: A realised change in the cash rate target this large, in bp, counts as a
#: move. The RBA moves in 25bp steps (15bp at the 2020 floor).
OUTCOME_BP = 10.0

#: Two kept closes further apart than this, in calendar days, do not make a
#: one-day change: the snapshots have a gap wherever the app was not opened.
MAX_GAP_DAYS = 5

#: Fewest ordinary days a normal day's deviation is worth quoting on.
QUIET_MIN_POINTS = 10

#: A decision-day change smaller than this, in bp, prints as 0.0: it counts
#: as neither higher nor lower.
FLAT_BP = 0.05


@dataclass(frozen=True)
class Reaction:
    """One cell on one decision day: its close-to-close change, and the next
    day's, beside what the Board actually did."""
    when: date
    day_bp: float
    next_bp: float | None = None
    decided_bp: float | None = None   # cash target once in effect less the decision day's

    @property
    def outcome(self) -> str:
        if self.decided_bp is None:
            return "unknown"
        if self.decided_bp >= OUTCOME_BP:
            return "hike"
        if self.decided_bp <= -OUTCOME_BP:
            return "cut"
        return "hold"


def _realised(rates: Series, day: date) -> float | None:
    """The cash rate target the day the decision took effect, or the first
    print after, less the last print on or before the decision day, in bp.
    `rates` sorted."""
    before = [v for d, v in rates if d <= day]
    after = [v for d, v in rates if d >= effective_date(day)]
    if not before or not after:
        return None
    return round((after[0] - before[-1]) * 100.0, 4)


def decision_reactions(series: Series, decisions, cash: Series | None = None) -> list[Reaction]:
    """Each decision day the cell has a kept close for, with a close no more
    than MAX_GAP_DAYS before it: the change into that close and out of it.
    `cash` is the RBA's daily cash rate target, which reads the outcome."""
    rows = sorted(series)
    rates = sorted(cash or [])
    at = {d: k for k, (d, _) in enumerate(rows)}
    out = []
    for day in sorted(set(decisions)):
        k = at.get(day)
        if not k:                       # no close that day, or nothing before it
            continue
        if (day - rows[k - 1][0]).days > MAX_GAP_DAYS:
            continue
        nxt = None
        if k + 1 < len(rows) and (rows[k + 1][0] - day).days <= MAX_GAP_DAYS:
            nxt = round(rows[k + 1][1] - rows[k][1], 4)
        out.append(Reaction(day, round(rows[k][1] - rows[k - 1][1], 4), nxt,
                            _realised(rates, day) if rates else None))
    return out


def quiet_sd(series: Series, decisions) -> float | None:
    """The cell's ordinary day: the deviation of its one-day changes, leaving
    out each decision day and the day after it. None on too few days."""
    rows = sorted(series)
    loud = sorted(set(decisions))
    changes, prev_loud = [], False
    for (d0, v0), (d1, v1) in zip(rows, rows[1:]):
        if (d1 - d0).days > MAX_GAP_DAYS:
            prev_loud = False
            continue
        # Loud when a decision falls inside the change -- on its closing day,
        # or on a day with no close of its own that the change spans.
        is_loud = any(d0 < x <= d1 for x in loud)
        if not is_loud and not prev_loud:
            changes.append(v1 - v0)
        prev_loud = is_loud
    if len(changes) < QUIET_MIN_POINTS:
        return None
    mean = sum(changes) / len(changes)
    sd = (sum((c - mean) ** 2 for c in changes) / (len(changes) - 1)) ** 0.5
    return sd if sd > 1e-9 else None


@dataclass(frozen=True)
class ReactionSummary:
    n: int
    mean_day: float
    mean_next: float | None
    up: int                     # decision days the cell closed higher, by FLAT_BP or more
    quiet_sd: float | None
    loudness: float | None      # mean |decision-day change| over a normal day's sd


def summarise_reactions(rs: list[Reaction], sd: float | None) -> ReactionSummary | None:
    if not rs:
        return None
    nexts = [r.next_bp for r in rs if r.next_bp is not None]
    mean_abs = sum(abs(r.day_bp) for r in rs) / len(rs)
    return ReactionSummary(
        n=len(rs), mean_day=sum(r.day_bp for r in rs) / len(rs),
        mean_next=sum(nexts) / len(nexts) if nexts else None,
        up=sum(r.day_bp >= FLAT_BP for r in rs), quiet_sd=sd,
        loudness=mean_abs / sd if sd else None)
