"""Trade recs: three Australian STIR trades from the whole desk -- prompt,
schema and parsing.

The brief the model reads is assembled from the app's own tabs (`ui.recs_brief`);
this module only knows how to ask, what shape the answer must take, and how to
read it back without trusting it. It stays pure: no fetching, no Streamlit.

Three horizons, in the order a desk runs them: the next tier-1 ABS print, the
next RBA decision, and a two-to-three-month position. Every trade must carry
the levels it would be put on at, a fair value, the outcomes it is betting
across with their odds, the reasons in two kinds -- fundamental (why the
economy or the Board points this way) and quantitative (the figures that say
the price is wrong) -- and the one thing that would prove it wrong.

Whatever can be computed from the answer is computed here, not taken from it:
expected value and skew from the scenarios, the edge from fair value, the
loss at the stop -- and at the gap through it -- from lots and A$/bp. The
model supplies the judgements, the app does the arithmetic.

The US module at its prompt v6, on the Australian desk:

  * v4: the web is read before the strategist starts. Four researchers, one
    per beat (`BEATS`: the RBA, the next print, the street, the tape), gather
    dated and sourced findings in parallel at the default effort, where a
    search takes seconds; the strategist gets them as a digest (`digest`)
    beside the brief and may fetch a page but not search.
  * v5: asymmetry first, and an event-driven and a fundamental candidate
    built at every horizon, the better kept and the other named.
  * v6: the desk's own path against the ladder before any trade, the next
    meeting traded through the Bank's guidance before the blackout, the
    strip's risk premium (and, for IR, the BBSW-OIS basis) in fair value,
    and an event trade sized on its loss at the gap -- a release jumps a
    stop -- which the app shows when it is worse than the loss at the stop.

What the US version has and this one does not: the desk's morning briefs read
from Gmail (they need the claude.ai Gmail connector). Tickets are STIR only --
IB, IR and RBA-dated OIS. ACGB futures (YM, XM) have no price or DV01 in this
app, so the prompt rules them out rather than letting the model invent one.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from .clock import TZ as SYDNEY
from .holidays import business_days, is_business_day
from .sizing import IB_DV01, IR_DV01, IR_REFERENCE_YIELD
from .speeches import extract_json

#: Numbered as the US prompt it ports, so a run's version says which
#: features it was asked for. Runs saved at v2 still load.
PROMPT_VERSION = 6

#: key -> (label, what the horizon runs to)
HORIZONS: dict[str, tuple[str, str]] = {
    "event": ("Next tier-1 print", "through the release"),
    "meeting": ("To the next RBA", "through the decision"),
    "medium": ("Two to three months", "a position, not an event"),
}
HORIZON_ORDER = tuple(HORIZONS)

DIRECTIONS = ("receive", "pay", "steepener", "flattener", "other")

#: What a trade is betting on: a dated catalyst, or the level being wrong.
DRIVERS = ("event", "fundamental")
DRIVER_LABEL = {"event": "Event-driven", "fundamental": "Fundamental"}

MEDIUM_DAYS = (60, 90)

MAX_REASONS = 6
MAX_SCENARIOS = 5

#: How far the scenario probabilities may sum from 1 and still be read as one
#: distribution (rounding: three outcomes at 33% each).
PROB_TOLERANCE = 0.03

NEW_YORK = ZoneInfo("America/New_York")

SYSTEM = (
    "You are the senior Australian short-rate (STIR) strategist whose trade ideas the "
    "desk actually puts on: ASX 30-day interbank cash rate futures (IB), 90-day bank bill "
    "futures (IR) and RBA-dated OIS. You are known for calls that are specific, levelled "
    "and falsifiable, priced against an explicit fair value, and for saying so when the "
    "price is already right. You hunt for asymmetric payoffs -- an outcome the strip "
    "prices too cheaply, where being right pays several times what being wrong costs -- "
    "and you trade both the event in front of the desk and the fundamental view behind it. "
    "You work from the desk's own numbers first -- the brief you are given is live and "
    "internally consistent -- then from the web research gathered for you for what the "
    "desk cannot see: the latest news, RBA speakers, previews and consensus for the next "
    "ABS release, and the sell-side's newest notes. You never invent a level, a "
    "consensus, a probability source or a quote; a figure you cannot source is left out. "
    "Money is in Australian dollars. You write for traders: short sentences, numbers "
    "with units, no hedging filler."
)


# ------------------------------------------------------------------ horizons

@dataclass(frozen=True)
class Horizon:
    key: str
    label: str
    ends: date                  # the exit date the trade is sized to
    anchor: str                 # what sits at that date, in words


def _business_day_on_or_before(d: date) -> date:
    while not is_business_day(d):
        d -= timedelta(days=1)
    return d


def horizons(as_of: date, event_day: date | None, event_name: str,
             meeting_end: date | None, meeting_label: str) -> list[Horizon]:
    """The three horizons with real dates. The medium one ends at the far edge
    of "two to three months", on the last Sydney business day by then, so it
    spans whatever sits between and never exits on a weekend or a holiday."""
    out: list[Horizon] = []
    if event_day is not None:
        out.append(Horizon("event", HORIZONS["event"][0], event_day, event_name))
    if meeting_end is not None:
        out.append(Horizon("meeting", HORIZONS["meeting"][0], meeting_end,
                           f"{meeting_label} RBA"))
    out.append(Horizon("medium", HORIZONS["medium"][0],
                       _business_day_on_or_before(as_of + timedelta(days=MEDIUM_DAYS[1])),
                       f"{MEDIUM_DAYS[1]} days out"))
    return out


def horizons_from(rows: Any) -> list[Horizon]:
    """A saved run's horizons, skipping any row a hand edit broke."""
    out = []
    for s in rows or []:
        try:
            out.append(Horizon(s["key"], s["label"], date.fromisoformat(s["ends"]),
                               s.get("anchor", "")))
        except (KeyError, ValueError, TypeError, AttributeError):
            continue
    return out


def sessions(as_of: date, ends: date) -> int:
    """ASX sessions from the as-of date to the exit day, both included: the
    Sydney business days a position is exposed for, which is what its
    volatility scales with. The as-of day counts because the brief prices off
    the latest settlement, so that day's move is still ahead of it."""
    return len(business_days(as_of, ends + timedelta(days=1)))


# -------------------------------------------------------------------- schema

_SOURCED = {"type": "object", "additionalProperties": False,
            "required": ["source"]}

SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["regime", "desk_view", "portfolio", "recommendations", "sources"],
    "properties": {
        "regime": {"type": "string",
                   "description": "The regime call in under ten words."},
        "desk_view": {"type": "string",
                      "description": "Three to five sentences: where the economy, the "
                                     "Board and the price stand, and the gap between them."},
        "portfolio": {"type": "string",
                      "description": "Two to four sentences: how the three trades net against "
                                     "each other and against the desk's current position."},
        "recommendations": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["horizon", "title", "expression", "instrument", "direction",
                             "entry", "target", "stop", "entry_bp", "target_bp", "stop_bp",
                             "fair_value", "fair_bp", "scenarios", "carry_bp",
                             "conviction", "lots", "bp_value_aud", "sizing", "exit_by",
                             "catalyst", "thesis", "fundamental", "quantitative", "risks",
                             "wrong_if", "driver", "alternative"],
                "properties": {
                    "horizon": {"type": "string", "enum": list(HORIZON_ORDER)},
                    "driver": {"type": "string", "enum": list(DRIVERS),
                               "description": "event: held through a dated catalyst whose "
                                              "outcome the strip misprices. fundamental: the "
                                              "level is wrong whatever any one release does."},
                    "alternative": {"type": "string",
                                    "description": "The best candidate of the other driver "
                                                   "for this horizon in one line: its "
                                                   "expression and why it lost."},
                    "title": {"type": "string"},
                    "expression": {"type": "string"},
                    "instrument": {"type": "string"},
                    "direction": {"type": "string", "enum": list(DIRECTIONS)},
                    "entry": {"type": "string"},
                    "target": {"type": "string"},
                    "stop": {"type": "string"},
                    "entry_bp": {"type": ["number", "null"]},
                    "target_bp": {"type": ["number", "null"]},
                    "stop_bp": {"type": ["number", "null"]},
                    "fair_value": {"type": "string",
                                   "description": "Where the level should trade, in the "
                                                  "entry's units, and the one-line reason."},
                    "fair_bp": {"type": ["number", "null"]},
                    "scenarios": {"type": "array", "items": {
                        "type": "object", "additionalProperties": False,
                        "required": ["outcome", "prob", "pnl_bp"],
                        "properties": {
                            "outcome": {"type": "string"},
                            "prob": {"type": "number",
                                     "description": "0 to 1; the outcomes sum to 1."},
                            "pnl_bp": {"type": "number",
                                       "description": "The trade's P&L by exit in bp of the "
                                                      "quoted level, + a gain, carry excluded."}}}},
                    "carry_bp": {"type": ["number", "null"],
                                 "description": "Carry and roll-down to exit in bp, + in "
                                                "the trade's favour."},
                    "conviction": {"type": "integer"},
                    "lots": {"type": ["integer", "null"]},
                    "bp_value_aud": {"type": ["number", "null"],
                                     "description": "Australian dollars per bp per lot of the "
                                                    "expression."},
                    "sizing": {"type": "string"},
                    "exit_by": {"type": "string",
                                "description": "The exit date as YYYY-MM-DD."},
                    "catalyst": {"type": "string"},
                    "thesis": {"type": "string"},
                    "fundamental": {"type": "array", "items": {
                        **_SOURCED, "required": ["point", "source"],
                        "properties": {"point": {"type": "string"},
                                       "source": {"type": "string"}}}},
                    "quantitative": {"type": "array", "items": {
                        **_SOURCED, "required": ["figure", "reading", "source"],
                        "properties": {"figure": {"type": "string",
                                                  "description": "The number alone, under 16 "
                                                                 "characters: '+36.9bp', '48% vs 38%'."},
                                       "reading": {"type": "string"},
                                       "source": {"type": "string"}}}},
                    "risks": {"type": "array", "items": {
                        **_SOURCED, "required": ["risk", "source"],
                        "properties": {"risk": {"type": "string"},
                                       "source": {"type": "string"}}}},
                    "wrong_if": {"type": "string"},
                },
            },
        },
        "sources": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["title", "url", "published"],
            "properties": {"title": {"type": "string"}, "url": {"type": "string"},
                           "published": {"type": "string",
                                         "description": "YYYY-MM-DD, or empty when undated."}}}},
    },
}


def answer_format() -> str:
    """The schema as words, for an agent that cannot be handed one (the
    WorkBuddy CLI): the answer is still parsed by `parse`, defensively."""
    return ("ANSWER FORMAT -- reply with the JSON object alone, no prose before or after "
            "it and no code fence, matching this JSON schema exactly:\n"
            + json.dumps(SCHEMA, separators=(",", ":")))


# -------------------------------------------------------------------- prompt

def _clock_line(as_of: date, now: datetime | None) -> str:
    """Sydney and New York both: the ABS and the RBA publish on Sydney time,
    and the US session that moves the ASX overnight runs while Sydney sleeps."""
    if now is None or now.tzinfo is None or now.astimezone(SYDNEY).date() != as_of:
        return (f"The desk's as-of date is {as_of:%A %d %B %Y} (Sydney); treat it as "
                f"today and use nothing published after it.")
    here, ny = now.astimezone(SYDNEY), now.astimezone(NEW_YORK)
    return (f"It is {here:%A %d %B %Y, %H:%M} in Sydney, which is {ny:%A %d %B, %H:%M} "
            f"in New York. ABS releases print at 11:30 and the RBA decides at 14:30 Sydney "
            f"time: one scheduled for later today has not happened yet. The US session "
            f"moves the ASX strip overnight.")


def _horizon_lines(as_of: date, spans: list[Horizon]) -> str:
    return "\n".join(
        f'  - "{h.key}": {h.label[:1].lower() + h.label[1:]}, exit by {h.ends:%Y-%m-%d} ({h.ends:%a %d %b}, '
        f'{sessions(as_of, h.ends)} ASX sessions from today; {h.anchor})'
        for h in spans)


def _web(research: str, search: bool) -> str:
    if research.strip():
        return (f"WEB RESEARCH -- gathered minutes ago by researchers working the web for "
                f"you, one beat each. Each line is dated, graded (primary / press / "
                f"unranked) and linked.\n\n{research}")
    if search:
        return ("WEB RESEARCH -- none gathered in advance: you search the web yourself "
                "(step 1).")
    return ("WEB RESEARCH -- none: the researchers failed. There is no web research; work "
            "from the brief, and say in the desk view that the web was not checked.")


def _first_step(search: bool, clock_note: str) -> str:
    moved = ("If the strip has moved 3bp or more in a meeting step or a contract since "
             "the brief's settlement, say so in the thesis and set entry to the newest "
             "level you can source, with its time.")
    if search:
        return (f"""1. Read the brief end to end, then search the web for what it cannot
   hold: the latest RBA speeches, minutes, Senate Estimates testimony and the
   Governor's press conference, the consensus and bank previews for the next
   ABS release, the newest sell-side RBA calls, and any news since the
   brief's settlement that moves the path. {moved}{clock_note}""")
    return (f"""1. Read the brief and the research end to end.
   You cannot search the web; you can read a page with WebFetch. Fetch only
   what can change a trade: a primary source in full (a speech, the minutes,
   the Statement on Monetary Policy, an ABS release) or the source of a
   figure you would lean on that the research gives only from the press.
   {moved}{clock_note}""")


def prompt(brief: str, as_of: date, spans: list[Horizon], now: datetime | None = None,
           research: str = "", minutes: float | None = None, search: bool = False) -> str:
    """The strategist's brief: the desk's numbers, the web research gathered
    for it (`digest`), then what to recommend. `minutes` is the time it has.
    `search`: no researchers ran and the strategist searches the web itself
    -- the one-call run on an agent without parallel structured runs."""
    clock_note = (f" You have about {minutes:.0f} minutes for the whole answer; the app tells "
                  f"you the time after each fetch and closes fetching well before the end."
                  if minutes and not search else "")
    return f"""{_clock_line(as_of, now)} Recommend exactly one Australian short-rate \
(STIR) trade for each of these horizons:

{_horizon_lines(as_of, spans)}

THE DESK'S BRIEF -- live numbers from the dashboard. Futures prices are the latest \
ASX settlements the brief names. Treat these as the price and the data; quote them exactly.

{brief}

{_web(research, search)}

WHAT TO DO

{_first_step(search, clock_note)}

2. Your path first. Before any trade, put your own odds on each of the next
   four or five RBA meetings against the brief's ladder. The trades live
   where the gap is widest for the contract's volatility; name the two or
   three widest gaps in the desk view. Near meetings are anchored by the
   Bank's own guidance: the Governor's press conference after each
   decision, the minutes two weeks later, Board members' speeches and
   Senate Estimates move the pricing before the blackout, which opens on
   the Wednesday before the meeting. A view against the next decision
   therefore needs a signal before the blackout to move the price; once the
   blackout starts, the risk is in the statement, the published vote split
   of the nine-member Monetary Policy Board (the split is published, the
   votes are never attributed), the Governor's press conference and, at a
   February, May, August or November meeting, the Statement on Monetary
   Policy forecasts. Far meetings trade the data and the reaction function.

3. Sources, best first: the RBA, the ABS, ASX, the Treasury, the AOFM and
   APRA; then the AFR, Reuters, Bloomberg, MNI and named bank research (CBA,
   Westpac, NAB, ANZ, Macquarie and the global houses). A blog, aggregator or
   SEO site is never the only support for a reason -- leave the reason out
   instead. Give every web source its publication date; anything older than
   the brief's data is background, not news. Cite the brief as
   "app:<section>" (for example "app:Pricing", "app:Bills & basis") and the
   web by URL -- a research finding by its URL.

4. Instruments -- STIR only: ASX 30-day interbank cash rate futures (IB,
   e.g. IBF7), 90-day bank bill futures (IR, e.g. IRH7) as outrights,
   calendar spreads or packs, the IB-IR (BBSW-OIS) basis, or RBA-dated OIS.
   No ACGB bond or bond-futures trade (YM, XM): the desk has no price or
   DV01 for them, so the app could not check the levels or the loss -- read
   the 3- and 10-year as context only. Respect how each settles:
   - IB settles on the average of the RBA cash rate over the calendar days
     of its month. A decision takes effect the day after it is announced, so
     a month that contains a meeting carries only the days after it. Express
     a meeting through the contract the brief's ladder names for it.
   - IR settles on ONE 3-month BBSW fix, on the business day before its
     settlement day (the second Friday of the month); the bill then covers
     the 90 days from settlement. Name the decisions in force by the fix and
     those inside the bill's 90 days (the brief lists both), and how much of
     the price is the BBSW-OIS basis -- bank credit and term -- rather than
     policy. A basis trade is a funding view (quarter-end, bank issuance,
     AOFM supply), not a policy one.
   - RBA-dated OIS runs from one decision's effective date to the next on
     the cash rate, with no bank credit in it: the clean expression of one
     decision when no IB month isolates it.
   - Prefer the spread that isolates the meeting or months you have a view
     on -- an IB calendar spread across one decision, or an IR calendar
     spread, where the credit in the two legs largely cancels -- and an
     outright only when the view is on the level. Never a contract the brief
     marks as not settling (!).

5. Asymmetry first. The trades worth the desk's risk are skewed: the strip
   prices a discrete outcome -- a hike or a hold at one meeting, a print
   through a threshold, a move the curve has stopped paying for -- at odds
   well away from yours, so the gain if you are right is a multiple of the
   loss if you are wrong. Where it usually comes from: a live meeting priced
   near 0% or 100% (a hot print adds little to a priced hike; a soft one can
   take all of it); the fast-cut tail -- the RBA moves in 25bp steps but has
   cut fast and in size once growth or markets broke (2008, 2020), so the
   far strip often under-prices that tail; and crowded positioning the next
   catalyst would force out. Express it through the contract or spread that
   isolates that outcome; the loss if it does not happen is bounded by what
   the strip already prices for it, so the stop belongs near there. Between
   two trades of similar expected value take the more skewed; never take
   skew at a negative expected value. Say the skew in the thesis ("risk 5bp
   to make 20bp"). The app measures it from your scenarios: the largest gain
   over the largest loss.

6. Two kinds of trade, every horizon. Before you choose, build one
   candidate of each kind:
   - event-driven: a dated catalyst before the exit -- an ABS print, the
     decision, the minutes, a Board member's speech, Senate Estimates, a
     funding or quarter-end date -- whose outcome the strip misprices; the
     trade is held through it and comes off after.
   - fundamental: the economy or the reaction function says the level is
     wrong whatever any one release does; it pays as the evidence builds
     over the horizon.
   Compare the event-driven and the fundamental candidate on expected value
   per bp risked and on skew, and keep the better. Set "driver" to "event"
   or "fundamental", and give the one that lost in "alternative": its
   expression and, in a clause, why it lost. The "event" horizon need not be
   event-driven, nor the "medium" one fundamental.

7. Fair value. For each trade give fair_value in the entry's units with its
   one-line reason, and fair_bp as the number. The gap between fair value
   and entry is the edge; the app measures it. No edge -- say so. The strip
   is a forecast with a risk premium in it: on average it has sat above the
   path the RBA delivers, so a receiver is paid to wait and a payer pays.
   Allow for it. An IR contract's fair value is the cash path over its 90
   days plus the BBSW-OIS basis you expect at the fix -- not today's basis
   by default.

8. Scenarios. Two to four mutually exclusive outcomes by the exit date --
   for a print, hot / in line / soft with the thresholds; for a meeting,
   the decision, the vote split and the guidance -- each with its
   probability (they sum to 1) and the trade's P&L in bp of the quoted level
   if it happens (+ a gain; carry excluded). A stop caps the loss only while
   the market trades through it: a trade held through a release or a
   decision can gap past its stop, so its P&L in that outcome is the gap.
   The app computes expected value and skew from these, so make them your
   honest odds; for an asymmetric trade the outcome that pays is one of
   them, at your odds, not the strip's.

9. Levels. Entry at or near the brief's level (or the newer one from step 1).
   Put entry, target and stop in entry_bp / target_bp / stop_bp in the SAME
   units the brief prices the instrument in -- bp of step for a meeting,
   implied rate in bp for an outright, bp of spread for a spread; null only
   where no single bp level fits. The stop sits beyond noise: at least one
   standard deviation of the move to exit, where sd = the contract's
   quiet-day vol from the brief (its own settlements where the brief has
   them, else the 3-month BBSW proxy it names) x the square root of the
   sessions to exit, with release days scaled by the square root of their
   variance multipliers. The target is reachable by the exit date. Show
   that arithmetic as a quantitative reason ("stop 1.3 sd").

10. carry_bp: carry and roll-down to the exit date in bp of the quoted level,
    + in the trade's favour; 0 when immaterial (most event trades).

11. Size. lots, and bp_value_aud = Australian dollars per bp per lot of the
    expression: IB A${IB_DV01:.2f}; IR about A${IR_DV01:.2f} at a
    {IR_REFERENCE_YIELD:g}% yield -- a bank bill is priced by discounting, so
    its bp value falls as the yield rises; use the brief's figure for the
    contract when it gives one; a 1:1 IB or IR calendar spread, the same per
    bp of spread; RBA-dated OIS, lots = A$ millions of notional and
    bp_value_aud = A$100 x the swap's days / 365 per A$1m. Size so the loss
    at the stop -- and, for a trade held through a release or a decision,
    the loss in its worst scenario -- fits the desk's risk budget in the
    brief; "sizing" says it in risk terms ("half normal risk").

12. "fundamental": two to five reasons -- the economy, the Board, the
    reaction function -- whatever the trade's driver. "quantitative": three
    to six figures that say the price is wrong: "figure" is the number
    alone, short ("+16.5bp", "54% vs 66%", "1.3 sd"); any working goes in
    "reading". "risks": one to three things that would hurt the trade, and
    whether the street and positioning are with it or against it.
    "wrong_if": the single observable that proves the thesis wrong.

13. conviction, 1 to 5, anchored to the edge against the move to exit:
    1 = priced right or the edge is under half a standard deviation (the
    least-bad expression); 2 = half to one sd; 3 = about one sd with a dated
    catalyst; 4 = more than one sd, and the data and the reaction function
    agree; 5 = more than two sd -- the best trade on the desk.

14. The three trades are one book. In "portfolio", say how they net against
    each other and against the desk's current position, and the book's mix
    of event and fundamental risk. Do not hand back three versions of one
    bet unless that is the call, and never two trades that offset without
    saying which one wins and why.

15. If a horizon is priced right, say so in the thesis and give the
    least-bad expression at conviction 1 -- never force a view. Do not repeat
    the desk's current position back unless the evidence supports it;
    challenge it where it does not.

16. exit_by is the horizon's exit date above unless the trade should come
    off earlier. Keep the thesis to three sentences: what is priced, what you
    think, and what moves the price to you before the exit.

Return the JSON object the output schema describes: the regime call, the desk
view, the portfolio, the three recommendations and every web source you relied
on, each with its publication date."""


# --------------------------------------------------------------------- types

#: Where a fact can stand on one source: the RBA and the agencies that publish
#: the data, the exchange and the Parliament; and, for the US session that
#: moves the strip overnight, the Fed and the US statistical agencies.
PRIMARY_HOSTS = (
    "rba.gov.au", "abs.gov.au", "asx.com.au", "treasury.gov.au", "aofm.gov.au",
    "apra.gov.au", "aph.gov.au", "budget.gov.au", "rbnz.govt.nz",
    "federalreserve.gov", "newyorkfed.org", "bls.gov", "bea.gov", "treasury.gov",
    "cmegroup.com",
)
#: Named wires, financial press and bank or independent research.
PRESS_HOSTS = (
    "afr.com", "reuters.com", "bloomberg.com", "mni-news.com", "marketnews.com", "wsj.com",
    "ft.com", "theaustralian.com.au", "smh.com.au", "abc.net.au", "economist.com",
    "commbank.com.au", "westpac.com.au", "westpaciq.com.au", "nab.com.au", "anz.com",
    "anz.com.au", "macquarie.com", "macquarie.com.au", "goldmansachs.com", "jpmorgan.com",
    "morganstanley.com", "ubs.com", "citigroup.com", "citi.com", "db.com", "barclays.com",
    "hsbc.com", "capitaleconomics.com",
)

GRADES = ("desk", "primary", "press", "other")


def _is_url(s: str) -> bool:
    return isinstance(s, str) and s.strip().lower().startswith(("http://", "https://"))


def source_grade(source: str) -> str:
    """'desk' for an app citation; 'primary', 'press' or 'other' for a URL."""
    s = (source or "").strip()
    if s.lower().startswith("app:"):
        return "desk"
    if not _is_url(s):
        return "other"
    host = urlparse(s).netloc.lower().split(":")[0]

    def under(hosts: tuple[str, ...]) -> bool:
        return any(host == h or host.endswith("." + h) for h in hosts)

    return "primary" if under(PRIMARY_HOSTS) else "press" if under(PRESS_HOSTS) else "other"


@dataclass(frozen=True)
class Point:
    """One sourced reason. `figure` is set for a quantitative one."""
    text: str
    source: str
    figure: str = ""

    @property
    def source_tag(self) -> str:
        return source_tag(self.source)

    @property
    def link(self) -> str:
        return self.source if _is_url(self.source) else ""

    @property
    def grade(self) -> str:
        return source_grade(self.source)

    @property
    def cites(self) -> tuple[Point, ...]:
        """One point per source: the model often cites several in one field,
        joined by '; ', and each needs its own tag, grade and link."""
        return tuple(Point(self.text, s, self.figure) for s in split_sources(self.source))


_CITE_SPLIT = re.compile(r"\s*;\s*(?=(?:app:|https?://))", re.IGNORECASE)


def split_sources(source: str) -> tuple[str, ...]:
    """'app:Pricing; https://...' -> ('app:Pricing', 'https://...'). Split only
    where a new citation starts, so a ';' inside one is left alone."""
    return tuple(p for p in (s.strip() for s in _CITE_SPLIT.split(source or "")) if p)


@dataclass(frozen=True)
class Scenario:
    outcome: str
    prob: float                 # 0-1, as answered
    pnl_bp: float               # the trade's P&L by exit, + a gain, carry excluded


@dataclass(frozen=True)
class Rec:
    horizon: str
    title: str
    expression: str
    instrument: str
    direction: str
    entry: str
    target: str
    stop: str
    entry_bp: float | None
    target_bp: float | None
    stop_bp: float | None
    conviction: int
    sizing: str
    exit_by: date | None
    catalyst: str
    thesis: str
    fundamental: tuple[Point, ...]
    quantitative: tuple[Point, ...]
    risks: tuple[Point, ...]
    wrong_if: str
    # Prompt v6. Defaulted so a run saved at v2 still loads.
    fair_value: str = ""
    fair_bp: float | None = None
    scenarios: tuple[Scenario, ...] = ()
    carry_bp: float | None = None
    lots: int | None = None
    bp_value_aud: float | None = None
    driver: str = ""
    alternative: str = ""

    @property
    def horizon_label(self) -> str:
        return HORIZONS.get(self.horizon, (self.horizon.title(), ""))[0]

    @property
    def driver_label(self) -> str:
        return DRIVER_LABEL.get(self.driver, "")

    @property
    def reward_bp(self) -> float | None:
        if self.entry_bp is None or self.target_bp is None:
            return None
        return abs(self.target_bp - self.entry_bp)

    @property
    def risk_bp(self) -> float | None:
        if self.entry_bp is None or self.stop_bp is None:
            return None
        return abs(self.stop_bp - self.entry_bp)

    @property
    def reward_risk(self) -> float | None:
        r, k = self.reward_bp, self.risk_bp
        return None if r is None or not k else r / k

    @property
    def levels_coherent(self) -> bool:
        """Target and stop on opposite sides of entry -- anything else is a
        typo in the answer, and the ticket says so rather than drawing it."""
        e, t, s = self.entry_bp, self.target_bp, self.stop_bp
        if e is None or t is None or s is None:
            return True
        return (t - e) * (s - e) < 0

    @property
    def edge_bp(self) -> float | None:
        """Fair value less entry, signed so + means fair sits on the target's
        side -- the trade is paid to wait. None without the three levels."""
        e, t, f = self.entry_bp, self.target_bp, self.fair_bp
        if e is None or t is None or f is None or t == e:
            return None
        return (f - e) if t > e else (e - f)

    @property
    def prob_total(self) -> float:
        return sum(s.prob for s in self.scenarios)

    @property
    def scenarios_coherent(self) -> bool:
        """At least two outcomes whose odds describe one distribution."""
        return len(self.scenarios) >= 2 and abs(self.prob_total - 1.0) <= PROB_TOLERANCE

    @property
    def ev_bp(self) -> float | None:
        """Probability-weighted P&L over the scenarios plus carry, computed
        here and never taken from the answer. None when the odds do not sum
        to one -- an EV over a broken distribution is not a number."""
        if not self.scenarios_coherent:
            return None
        ev = sum(s.prob * s.pnl_bp for s in self.scenarios) / self.prob_total
        return ev + (self.carry_bp or 0.0)

    @property
    def ev_risk(self) -> float | None:
        """EV per bp risked to the stop."""
        ev, k = self.ev_bp, self.risk_bp
        return None if ev is None or not k else ev / k

    @property
    def skew(self) -> float | None:
        """Payoff skew: the largest gain over the largest loss across the
        scenarios -- how many times what it risks the trade makes when it is
        right. None over a broken distribution, or one that cannot both win
        and lose."""
        if not self.scenarios_coherent:
            return None
        gain = max(s.pnl_bp for s in self.scenarios)
        loss = -min(s.pnl_bp for s in self.scenarios)
        return gain / loss if gain > 0 and loss > 0 else None

    @property
    def max_loss_aud(self) -> float | None:
        """Lots x A$/bp x the distance to the stop: the loss the stop allows."""
        if self.lots is None or self.bp_value_aud is None or self.risk_bp is None:
            return None
        return self.lots * self.bp_value_aud * self.risk_bp

    @property
    def worst_loss_aud(self) -> float | None:
        """Lots x A$/bp x the worst scenario's loss: what a release that gaps
        through the stop would cost. None without lots, A$/bp or a losing
        scenario."""
        if self.lots is None or self.bp_value_aud is None or not self.scenarios:
            return None
        worst = min(s.pnl_bp for s in self.scenarios)
        return self.lots * self.bp_value_aud * -worst if worst < 0 else None

    @property
    def gaps_the_stop(self) -> bool:
        """The worst scenario loses more than the stop allows."""
        worst, stop = self.worst_loss_aud, self.max_loss_aud
        return worst is not None and (stop is None or worst > stop + 0.5)


@dataclass(frozen=True)
class Source:
    title: str
    url: str
    published: date | None = None

    @property
    def grade(self) -> str:
        return source_grade(self.url)


@dataclass(frozen=True)
class Recs:
    as_of: date
    regime: str = ""
    desk_view: str = ""
    recs: tuple[Rec, ...] = ()
    sources: tuple[Source, ...] = ()
    error: str | None = None
    dropped: tuple[str, ...] = ()       # why a recommendation was not shown
    portfolio: str = ""

    @property
    def ok(self) -> bool:
        return self.error is None and bool(self.recs)

    def for_horizon(self, key: str) -> Rec | None:
        return next((r for r in self.recs if r.horizon == key), None)

    @property
    def grades(self) -> dict[str, int]:
        """How many web sources sit in each grade."""
        out = {g: 0 for g in GRADES if g != "desk"}
        for s in self.sources:
            out[s.grade] = out.get(s.grade, 0) + 1
        return out


def ticket_stats(rec: Rec, daily_limit: float | None = None) -> list[tuple[str, str]]:
    """The app's arithmetic for one ticket as (figure, what it is) pairs, in
    reading order. The screen and the PDF draw this one list."""
    out: list[tuple[str, str]] = []
    if rec.reward_bp is not None:
        out.append((f"{rec.reward_bp:.1f}", "bp to target"))
    if rec.risk_bp is not None:
        out.append((f"{rec.risk_bp:.1f}", "bp to stop"))
    if rec.reward_risk is not None:
        out.append((f"{rec.reward_risk:.1f}", ": 1 reward : risk"))
    if rec.ev_bp is not None:
        out.append((f"{rec.ev_bp:+.1f}", "bp EV"))
    if rec.ev_risk is not None:
        out.append((f"{rec.ev_risk:+.2f}", " EV per bp risked"))
    if rec.skew is not None:
        out.append((f"{rec.skew:.1f}", ": 1 payoff skew"))
    if rec.carry_bp:
        out.append((f"{rec.carry_bp:+.1f}", "bp carry"))
    loss = rec.max_loss_aud
    if loss is not None:
        share = f", {loss / daily_limit:.0%} of the daily limit" if daily_limit else ""
        out.append((f"A${loss:,.0f}", f" at the stop ({rec.lots} lots{share})"))
    if rec.gaps_the_stop:
        out.append((f"A${rec.worst_loss_aud:,.0f}", " in the worst scenario (gaps the stop)"))
    return out


def ticket_warnings(rec: Rec, daily_limit: float | None = None) -> list[str]:
    """What is wrong with a ticket as answered, in words."""
    out = []
    if not rec.levels_coherent:
        out.append("Target and stop sit on the same side of entry — the levels do not "
                   "describe one trade.")
    loss = rec.max_loss_aud
    if loss is not None and daily_limit and loss > daily_limit:
        out.append("The loss at the stop is larger than the daily limit — resize before "
                   "trading it.")
    elif rec.gaps_the_stop and daily_limit and rec.worst_loss_aud > daily_limit:
        out.append("The worst scenario loses more than the daily limit — a stop does not hold "
                   "through a release; resize before trading it.")
    return out


# -------------------------------------------------------------------- parse

def source_tag(source: str) -> str:
    """'Pricing' for an app citation, the domain for a URL, '' for nothing."""
    s = (source or "").strip()
    if not s:
        return ""
    if s.lower().startswith("app:"):
        return s[4:].strip()[:40] or "app"
    if _is_url(s):
        host = urlparse(s).netloc.lower()
        return host[4:] if host.startswith("www.") else host
    return s[:40]


def _text(v: Any, limit: int = 600) -> str:
    if not isinstance(v, str):
        return ""
    return " ".join(v.split()).strip()[:limit]


_SENTENCE_END = re.compile(r"[.!?][\"'”’)]?(?=\s)")


def clip(v: Any, limit: int) -> str:
    """Whole sentences up to `limit` characters: a long answer loses its last
    sentences, never half a word. Also what the brief trims long reads with."""
    text = _text(v, 20_000)
    if len(text) <= limit:
        return text
    cut = text[:limit + 1]
    ends = [m.end() for m in _SENTENCE_END.finditer(cut)]
    if ends and ends[-1] >= limit // 3:
        return cut[:ends[-1]].strip()
    space = cut.rfind(" ", 0, limit)
    return cut[:space if space > 0 else limit].rstrip(",;:—- ") + "…"


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        out = float(v)
    elif isinstance(v, str):
        m = re.search(r"[+-]?\d+(?:\.\d+)?", v.replace(",", ""))
        if not m:
            return None
        out = float(m.group())
    else:
        return None
    return out if math.isfinite(out) else None


def _date(v: Any) -> date | None:
    if not isinstance(v, str):
        return None
    m = re.search(r"\d{4}-\d{2}-\d{2}", v)
    try:
        return date.fromisoformat(m.group()) if m else None
    except ValueError:
        return None


def _points(rows: Any, text_key: str, figure_key: str | None = None) -> tuple[Point, ...]:
    """Sourced reasons only: a reason without a source is an opinion the
    ticket cannot trace, and a quantitative one without a figure is not one."""
    if not isinstance(rows, list):
        return ()
    out: list[Point] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        text, source = clip(row.get(text_key), 600), _text(row.get("source"), 300)
        figure = _text(row.get(figure_key), 60) if figure_key else ""
        if not text or not source or (figure_key and not figure):
            continue
        out.append(Point(text, source, figure))
    return tuple(out[:MAX_REASONS])


def _prob(v: Any) -> float | None:
    """A probability as 0-1, accepting a percentage ("45%", 45)."""
    p = _num(v)
    if p is None or p < 0:
        return None
    if p > 1:
        p /= 100.0
    return p if p <= 1 else None


def _scenarios(rows: Any) -> tuple[Scenario, ...]:
    if not isinstance(rows, list):
        return ()
    out: list[Scenario] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        outcome, p, pnl = _text(row.get("outcome"), 160), _prob(row.get("prob")), _num(row.get("pnl_bp"))
        if outcome and p is not None and pnl is not None:
            out.append(Scenario(outcome, p, pnl))
    return tuple(out[:MAX_SCENARIOS])


def _lots(v: Any) -> int | None:
    n = _num(v)
    return int(round(n)) if n is not None and n >= 1 else None


def _positive(v: Any) -> float | None:
    n = _num(v)
    return n if n is not None and n > 0 else None


def _rec(item: dict) -> tuple[Rec | None, str]:
    horizon = _text(item.get("horizon")).lower()
    if horizon not in HORIZONS:
        return None, f"a recommendation with an unknown horizon ({horizon or 'blank'})"
    label = HORIZONS[horizon][0].lower()
    expression = _text(item.get("expression"), 160)
    entry, target, stop = (_text(item.get(k), 120) for k in ("entry", "target", "stop"))
    fundamental = _points(item.get("fundamental"), "point")
    quantitative = _points(item.get("quantitative"), "reading", "figure")
    if not expression or not (entry and target and stop):
        return None, f"the {label} trade came back without levels"
    if not fundamental or not quantitative:
        return None, f"the {label} trade came back without sourced reasons of both kinds"
    direction = _text(item.get("direction")).lower()
    driver = _text(item.get("driver")).lower()
    conviction = _num(item.get("conviction"))
    return Rec(
        horizon=horizon,
        title=_text(item.get("title"), 90) or expression,
        expression=expression,
        instrument=_text(item.get("instrument"), 120),
        direction=direction if direction in DIRECTIONS else "other",
        entry=entry, target=target, stop=stop,
        entry_bp=_num(item.get("entry_bp")),
        target_bp=_num(item.get("target_bp")),
        stop_bp=_num(item.get("stop_bp")),
        conviction=int(min(max(round(conviction or 1), 1), 5)),
        sizing=clip(item.get("sizing"), 240),
        exit_by=_date(item.get("exit_by")),
        catalyst=clip(item.get("catalyst"), 240),
        thesis=clip(item.get("thesis"), 1200),
        fundamental=fundamental,
        quantitative=quantitative,
        risks=_points(item.get("risks"), "risk"),
        wrong_if=clip(item.get("wrong_if"), 400),
        fair_value=clip(item.get("fair_value"), 240),
        fair_bp=_num(item.get("fair_bp")),
        scenarios=_scenarios(item.get("scenarios")),
        carry_bp=_num(item.get("carry_bp")),
        lots=_lots(item.get("lots")),
        bp_value_aud=_positive(item.get("bp_value_aud")),
        driver=driver if driver in DRIVERS else "",
        alternative=clip(item.get("alternative"), 400),
    ), ""


def _source(s: Any) -> Source | None:
    if not isinstance(s, dict):
        return None
    url = _text(s.get("url"), 400)
    if not _is_url(url):
        return None
    return Source(_text(s.get("title"), 160) or source_tag(url), url, _date(s.get("published")))


def parse(raw: str, as_of: date, spans: list[Horizon] | None = None) -> Recs:
    """The agent's answer, read defensively. Never raises. A trade without an
    exit date takes its horizon's -- the app knows it, the answer need not."""
    payload = extract_json(raw or "")
    if payload is None:
        return Recs(as_of, error="The strategist's reply held no JSON object.")
    exits = {h.key: h.ends for h in spans or ()}
    recs: dict[str, Rec] = {}
    dropped: list[str] = []
    for item in payload.get("recommendations") or []:
        if not isinstance(item, dict):
            continue
        rec, why = _rec(item)
        if rec is None:
            dropped.append(why)
        elif rec.horizon in recs:
            dropped.append(f"a second {rec.horizon_label.lower()} trade (the first is kept)")
        else:
            if rec.exit_by is None and rec.horizon in exits:
                rec = replace(rec, exit_by=exits[rec.horizon])
            recs[rec.horizon] = rec
    sources = tuple(s for s in map(_source, payload.get("sources") or []) if s)
    ordered = tuple(recs[k] for k in HORIZON_ORDER if k in recs)
    return Recs(as_of, regime=_text(payload.get("regime"), 120),
                desk_view=clip(payload.get("desk_view"), 1600),
                recs=ordered, sources=sources,
                error=None if ordered else "No usable recommendation came back.",
                dropped=tuple(dropped),
                portfolio=clip(payload.get("portfolio"), 1000))


# ------------------------------------------------------------ persistence

def _point_dict(p: Point) -> dict:
    return {"text": p.text, "source": p.source, "figure": p.figure}


def to_dict(r: Recs) -> dict:
    return {
        "as_of": r.as_of.isoformat(), "regime": r.regime, "desk_view": r.desk_view,
        "portfolio": r.portfolio, "error": r.error, "dropped": list(r.dropped),
        "sources": [{"title": s.title, "url": s.url,
                     "published": s.published.isoformat() if s.published else None}
                    for s in r.sources],
        "recs": [rec_to_dict(x) for x in r.recs],
    }


def rec_to_dict(x: Rec) -> dict:
    """One recommendation, as a run saves it -- and a flash card keeps it."""
    return {
        "horizon": x.horizon, "title": x.title, "expression": x.expression,
        "instrument": x.instrument, "direction": x.direction,
        "entry": x.entry, "target": x.target, "stop": x.stop,
        "entry_bp": x.entry_bp, "target_bp": x.target_bp, "stop_bp": x.stop_bp,
        "fair_value": x.fair_value, "fair_bp": x.fair_bp,
        "scenarios": [{"outcome": s.outcome, "prob": s.prob, "pnl_bp": s.pnl_bp}
                      for s in x.scenarios],
        "carry_bp": x.carry_bp, "lots": x.lots, "bp_value_aud": x.bp_value_aud,
        "conviction": x.conviction, "sizing": x.sizing,
        "exit_by": x.exit_by.isoformat() if x.exit_by else None,
        "catalyst": x.catalyst, "thesis": x.thesis,
        "fundamental": [_point_dict(p) for p in x.fundamental],
        "quantitative": [_point_dict(p) for p in x.quantitative],
        "risks": [_point_dict(p) for p in x.risks],
        "wrong_if": x.wrong_if,
        "driver": x.driver, "alternative": x.alternative,
    }


def _points_back(rows: Any) -> tuple[Point, ...]:
    return tuple(Point(_text(p.get("text")), _text(p.get("source"), 300), _text(p.get("figure"), 60))
                 for p in rows or [] if isinstance(p, dict))


def rec_from_dict(x: Any) -> Rec | None:
    """One saved recommendation; None for a row a hand edit broke."""
    if not isinstance(x, dict) or x.get("horizon") not in HORIZONS:
        return None
    return Rec(
        horizon=x["horizon"], title=_text(x.get("title"), 90),
        expression=_text(x.get("expression"), 160), instrument=_text(x.get("instrument"), 120),
        direction=x.get("direction") if x.get("direction") in DIRECTIONS else "other",
        entry=_text(x.get("entry"), 120), target=_text(x.get("target"), 120),
        stop=_text(x.get("stop"), 120),
        entry_bp=_num(x.get("entry_bp")), target_bp=_num(x.get("target_bp")),
        stop_bp=_num(x.get("stop_bp")),
        conviction=int(min(max(_num(x.get("conviction")) or 1, 1), 5)),
        sizing=_text(x.get("sizing"), 240), exit_by=_date(x.get("exit_by")),
        catalyst=_text(x.get("catalyst"), 240), thesis=_text(x.get("thesis"), 1200),
        fundamental=_points_back(x.get("fundamental")),
        quantitative=_points_back(x.get("quantitative")),
        risks=_points_back(x.get("risks")), wrong_if=_text(x.get("wrong_if"), 400),
        fair_value=_text(x.get("fair_value"), 240), fair_bp=_num(x.get("fair_bp")),
        scenarios=_scenarios(x.get("scenarios")), carry_bp=_num(x.get("carry_bp")),
        lots=_lots(x.get("lots")), bp_value_aud=_positive(x.get("bp_value_aud")),
        driver=x.get("driver") if x.get("driver") in DRIVERS else "",
        alternative=_text(x.get("alternative"), 400))


def from_dict(d: dict) -> Recs:
    """A saved run, tolerant of a hand-edited or older-shape file."""
    recs = [r for r in (rec_from_dict(x) for x in d.get("recs") or []) if r is not None]
    order = {k: i for i, k in enumerate(HORIZON_ORDER)}
    recs.sort(key=lambda r: order[r.horizon])
    return Recs(_date(d.get("as_of")) or date.min, regime=_text(d.get("regime"), 120),
                desk_view=_text(d.get("desk_view"), 1600), recs=tuple(recs),
                sources=tuple(Source(_text(s.get("title"), 160), _text(s.get("url"), 400),
                                     _date(s.get("published")))
                              for s in d.get("sources") or [] if isinstance(s, dict)),
                error=d.get("error"), dropped=tuple(d.get("dropped") or ()),
                portfolio=_text(d.get("portfolio"), 1000))


# ------------------------------------------------------------ research (v4)

@dataclass(frozen=True)
class Beat:
    key: str
    title: str
    ask: str                    # what to find; {event} and {event_day} filled per run


BEATS: tuple[Beat, ...] = (
    Beat("rba", "RBA communications",
         "Every Monetary Policy Board member's and senior RBA official's public remarks "
         "since the desk's speech roundup ends -- the Governor's press conference after "
         "the last decision, speeches, Senate Estimates and other parliamentary testimony "
         "-- and the latest minutes and Statement on Monetary Policy: what each said about "
         "the next move and the path, in their words where it matters, with the date. The "
         "published vote split of the last decision. Any signal of the next decision "
         "before the blackout (it opens the Wednesday before the meeting), including press "
         "reports of the Bank's thinking (AFR, Reuters, Bloomberg, MNI)."),
    Beat("print", "The next tier-1 print",
         "The {event} due {event_day}: the published consensus and its range, the named "
         "banks' previews with their numbers, and the components the previews say decide "
         "it. There is no nowcast to lean on: anchor on the RBA's latest Statement on "
         "Monetary Policy forecast for the series and say where the consensus sits against "
         "it. What the latest related prints and surveys showed -- the monthly CPI "
         "indicator, the Labour Force, the Wage Price Index, the NAB business survey, "
         "Westpac-MI consumer sentiment and inflation expectations."),
    Beat("street", "Sell-side calls and positioning",
         "The newest named-bank RBA calls -- CBA, Westpac, NAB, ANZ, Macquarie and the "
         "offshore houses -- for the next meeting and the path over the next year, and any "
         "change to them in the last two weeks, with the bank and the date; the latest "
         "reading of the ASX RBA Rate Tracker; published front-end (IB, IR, OIS) trade "
         "recommendations; and what is reported about positioning and flows in ASX bill "
         "and cash-rate futures."),
    Beat("tape", "Market and news since the settlement",
         "What has moved the Australian front end since the brief's settlement date: ACGB "
         "3- and 10-year yields, the AUD, US Treasury and SOFR moves overnight and why, "
         "commodity prices, fiscal and political news touching the RBA, and anything "
         "scheduled before the next tier-1 print that could move it. Funding: 3-month "
         "BBSW against OIS, bank issuance, AOFM bond and note tenders, and any "
         "quarter-end pressure."),
)

RESEARCH_SYSTEM = (
    "You are a research assistant to an Australian short-rate (STIR) strategist. You find "
    "what was published; you do not trade or give views of your own. Every finding is one "
    "fact, figure, quote or named forecast, with its publication date and the URL you read "
    "it at. Primary sources first -- the RBA, the ABS, ASX, the Treasury, the AOFM, APRA -- "
    "then named wires, press and bank research; never an aggregator or SEO site as the only "
    "source of a finding. You never invent a number, a date or a quote: what you cannot "
    "source is left out and named as a gap."
)

RESEARCH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["findings", "gaps"],
    "properties": {
        "findings": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["point", "published", "url", "publisher"],
            "properties": {
                "point": {"type": "string",
                          "description": "One fact, figure, quote or named forecast in a "
                                         "sentence or two: who said it, numbers with units."},
                "published": {"type": "string",
                              "description": "YYYY-MM-DD, or empty when the page has none."},
                "url": {"type": "string"},
                "publisher": {"type": "string"}}}},
        "gaps": {"type": "array", "items": {"type": "string"},
                 "description": "What you looked for and could not find or confirm."},
    },
}

MAX_FINDINGS = 15

_GRADE_WORD = {"primary": "primary", "press": "press", "other": "unranked", "desk": "desk"}


def research_prompt(beat: Beat, brief: str, as_of: date, spans: list[Horizon],
                    now: datetime | None = None, minutes: float | None = None) -> str:
    """One researcher's brief: its beat, the desk's numbers (so it looks for
    what is new, not what the desk already has), and the rules for a finding."""
    event = next((h for h in spans if h.key == "event"), None)
    ask = beat.ask.format(event=event.anchor if event else "next tier-1 release",
                          event_day=f"{event.ends:%Y-%m-%d} ({event.ends:%a %d %b})"
                          if event else "next")
    time_rule = (f"\n- You have about {minutes:.0f} minutes; the app tells you the time after "
                 f"each search or fetch and closes them before the end. Answer with what you "
                 f"have when it does." if minutes else "")
    return f"""{_clock_line(as_of, now)} You are one of {len(BEATS)} researchers working \
the web for the desk's Australian STIR strategist, who will recommend one trade for each \
of these horizons:

{_horizon_lines(as_of, spans)}

YOUR BEAT -- {beat.title}
{ask}

THE DESK'S BRIEF -- what the desk already knows, from its own dashboard. Do not \
re-find these numbers; find what is new, what is missing and what disputes them.

{brief}

RULES
- Search, then read the pages that matter. Primary sources first (the RBA, the
  ABS, ASX, the Treasury, the AOFM, APRA), then named wires, press and bank
  research (AFR, Reuters, Bloomberg, MNI, CBA, Westpac, NAB, ANZ, Macquarie).
  Never an aggregator or SEO site as the only source of a finding.
- Each finding is one fact, figure, quote or named forecast in a sentence or
  two -- who said it, numbers with units -- with the URL you read it at and its
  publication date as YYYY-MM-DD (empty when the page has none).
- Nothing published after {as_of:%d %B %Y}. Older than about two weeks only when
  it is still the latest word.
- Eight to fifteen findings, the most decision-relevant first. In gaps, say
  what you looked for and could not find or confirm.{time_rule}

Return the JSON object the output schema describes."""


@dataclass(frozen=True)
class Finding:
    point: str
    url: str
    published: date | None = None
    publisher: str = ""

    @property
    def grade(self) -> str:
        return source_grade(self.url)


@dataclass(frozen=True)
class Research:
    """One beat's findings, read defensively; `error` when the researcher failed."""
    beat: str
    findings: tuple[Finding, ...] = ()
    gaps: tuple[str, ...] = ()
    error: str | None = None

    @property
    def title(self) -> str:
        return next((b.title for b in BEATS if b.key == self.beat), self.beat)


def parse_research(beat: str, raw: str, as_of: date, error: str | None = None) -> Research:
    """A researcher's answer. A finding needs a URL and may not be dated after
    the as-of day; unranked sources go last, in the researcher's order."""
    if error:
        return Research(beat, error=error)
    payload = extract_json(raw or "")
    if payload is None:
        return Research(beat, error="The researcher's reply held no JSON object.")
    found: list[Finding] = []
    for row in payload.get("findings") or []:
        if not isinstance(row, dict):
            continue
        point, url = clip(row.get("point"), 400), _text(row.get("url"), 400)
        published = _date(row.get("published"))
        if not point or not _is_url(url) or (published and published > as_of):
            continue
        found.append(Finding(point, url, published, _text(row.get("publisher"), 80)))
    found.sort(key=lambda f: f.grade == "other")
    gaps = tuple(g for g in (clip(x, 240) for x in payload.get("gaps") or []) if g)
    return Research(beat, tuple(found[:MAX_FINDINGS]), gaps[:6])


def digest(results: list[Research]) -> str:
    """The research as the strategist reads it: one line per finding, dated,
    graded and linked, and a beat that failed said to have failed."""
    parts = []
    for r in results:
        lines = [f"## {r.title}"]
        if r.error:
            lines.append(f"(This researcher failed: {r.error} Treat this beat as unresearched.)")
        for f in r.findings:
            when = f"{f.published:%Y-%m-%d}" if f.published else "undated"
            lines.append(f"- {when} · {_GRADE_WORD[f.grade]} · {f.publisher or source_tag(f.url)}"
                         f" — {f.point} — {f.url}")
        lines += [f"  Not found: {g}" for g in r.gaps]
        parts.append("\n".join(lines))
    return "\n\n".join(parts)
