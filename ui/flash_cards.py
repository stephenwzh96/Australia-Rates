"""Flash cards: trades taken off a recs run onto the rail.

A card is a snapshot -- the recommendation and the run it came from -- saved
in `state.store`, so it outlives the run history and keeps its own age. The
rail steps through the desk's own trade and every card (`switcher`); the
Trade recs tab puts a run's three trades on and off it (`pin_bar`).

Money is in Australian dollars, as on the desk's own card.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime

import streamlit as st

from core import clock, pricing, sizing, trade_recs as tr
from state import store
from ui import components as C
from ui.theme import pnl_colour

#: Session key for what the rail shows: a card's id, or None for the desk's trade.
RAIL_KEY = "rail_card"

_DIRECTION_WORD = {"receive": "Receive", "pay": "Pay", "steepener": "Steepener",
                   "flattener": "Flattener", "other": "Trade"}


def card_id(run: dict, rec: tr.Rec) -> str:
    return f"{run.get('stamp', '')}#{rec.horizon}"


def make_card(run: dict, rec: tr.Rec) -> dict:
    """The card for one of a run's trades: the trade as the run saved it, the
    horizon it was sized to, and enough of the run to say where it came from."""
    span = next((s for s in run.get("spans") or [] if s.get("key") == rec.horizon), None)
    return {
        "id": card_id(run, rec), "pinned_at": clock.stamp(),
        "run_stamp": run.get("stamp"), "as_of": run.get("as_of"),
        "meeting": run.get("meeting"), "model": run.get("model"),
        "daily_limit": (run.get("limits") or {}).get("daily_limit"),
        "span": span, "rec": tr.rec_to_dict(rec),
    }


# ------------------------------------------------------------- recs tab


def _toggle(card: dict, on: bool) -> None:
    if on:
        store.remove_flash_card(card["id"])
        if st.session_state.get(RAIL_KEY) == card["id"]:
            st.session_state[RAIL_KEY] = None
    else:
        store.save_flash_card(card)
        st.session_state[RAIL_KEY] = card["id"]     # the rail turns to it


def pin_bar(run: dict, recs: tuple[tr.Rec, ...]) -> None:
    """One button per trade in the run on screen: puts it on the rail as a
    flash card, or, once there, takes it off."""
    if not recs:
        return
    held = {c["id"] for c in store.load_flash_cards()}
    with C.bar("rx_pins"):
        cols = st.columns([0.9] + [1.6] * len(recs) + [1], vertical_alignment="center")
    with cols[0]:
        st.markdown('<span class="fc-bar-label">Flash cards</span>', unsafe_allow_html=True)
    for col, rec in zip(cols[1:], recs):
        card = make_card(run, rec)
        on = card["id"] in held
        with col:
            st.button(("✓ " if on else "＋ ") + rec.horizon_label, key=f"fc_pin_{card['id']}",
                      type="secondary", width="content", on_click=_toggle, args=(card, on),
                      help=(f"On the rail. Click to take {rec.title!r} off it." if on else
                            f"Put {rec.title!r} on the rail as a flash card, with this "
                            "run's levels and its age."))


# ------------------------------------------------------------------ rail


def _step(ids: list, d: int) -> None:
    now = st.session_state.get(RAIL_KEY)
    at = ids.index(now) if now in ids else 0
    st.session_state[RAIL_KEY] = ids[(at + d) % len(ids)]


def switcher() -> dict | None:
    """The rail's stepper: the desk's trade first, then every card, wrapping.
    Draws nothing without a card. Returns the card to show, or None for the
    desk's trade."""
    cards = store.load_flash_cards()
    if not cards:
        st.session_state[RAIL_KEY] = None
        return None
    ids = [None] + [c["id"] for c in cards]
    # A fresh session, or a card removed elsewhere, opens on the desk's trade.
    now = st.session_state.get(RAIL_KEY)
    if now not in ids:
        now = st.session_state[RAIL_KEY] = None
    at = ids.index(now)
    pips = "".join(f'<i class="{"desk" if k == 0 else ""}{" on" if k == at else ""}"></i>'
                   for k in range(len(ids)))
    what = "Desk trade" if at == 0 else f"Flash card {at} of {len(cards)}"
    # The arrows at the card's two edges, where a stepper's are looked for,
    # and what is showing between them.
    with st.container(key="rail_step", horizontal=True, horizontal_alignment="distribute",
                      vertical_alignment="center"):
        st.button("‹", key="rail_prev", on_click=_step, args=(ids, -1), width="content",
                  help="The previous card; the desk's trade comes first.")
        st.markdown(f'<div class="fc-step"><span>{what}</span>'
                    f'<span class="fc-pips" aria-hidden="true">{pips}</span></div>',
                    unsafe_allow_html=True, width="content")
        st.button("›", key="rail_next", on_click=_step, args=(ids, 1), width="content",
                  help="The next card, wrapping back to the desk's trade.")
    return cards[at - 1] if at else None


def _remove(card_id: str) -> None:
    store.remove_flash_card(card_id)
    st.session_state[RAIL_KEY] = None


def _age_days(card: dict, as_of: date) -> int | None:
    try:
        made = datetime.fromisoformat(card["run_stamp"])
    except (KeyError, TypeError, ValueError):
        return None
    return (as_of - made.date()).days


@dataclass(frozen=True)
class Bankroll:
    """The desk's sizing inputs (sidebar Sizing): a card sizes a rec on the
    same bankroll, Kelly fraction and bet count as the desk's own trade."""
    max_drawdown: float = sizing.DEFAULT_MAX_DRAWDOWN
    kelly_fraction: float = pricing.DEFAULT_KELLY_FRACTION
    bets_per_year: int = sizing.DEFAULT_BETS_PER_YEAR

    @classmethod
    def of(cls, M) -> "Bankroll":
        return cls(M.max_drawdown, M.kelly_fraction, M.bets_per_year)


@dataclass(frozen=True)
class CardView:
    """A card in the desk card's own shape: its title line, its first three
    sections as (label, rows), and the warnings under them. `ends` and
    `anchor` carry the exit into the shared What to watch section; `sections`
    is None for a card that could not be read."""
    title: str
    qualifier: str
    sections: list[tuple[str, list[str]]] | None
    warnings: list[str]
    ends: date | None = None
    anchor: str = ""


#: A desk-card row a trade rec has nothing for: the label stays, the value is
#: left blank (the rail's CSS drops an empty value).
NONE = ""


def _bp(x: float) -> str:
    return f"{x:+.1f}bp"


def card_view(card: dict, as_of: date, daily_limit: float | None, P,
              age_note: bool = True, bank: Bankroll | None = None) -> CardView:
    """The desk card's rows, filled from a trade rec: the same labels in the
    same order, left blank where the rec has nothing to say. The desk's own
    figures (its implied and your probability, its Kelly rung) have no
    counterpart in a rec; P(win) is the rec's scenarios' odds of a gain.
    `age_note` adds the warning that the levels are from an older run --
    off where the page already says how old the run is. `bank` is the desk's
    sizing inputs; the size is the desk's Kelly rung on the rec's scenarios."""
    bank = bank or Bankroll()
    rec = tr.rec_from_dict(card.get("rec"))
    if rec is None:
        return CardView("Flash card", "", None, [])
    row = C.verdict_row
    span = card.get("span") or {}
    try:
        ends = date.fromisoformat(span["ends"])
    except (KeyError, TypeError, ValueError):
        ends = rec.exit_by
    anchor = span.get("anchor") or rec.catalyst
    side = _DIRECTION_WORD.get(rec.direction, "Trade")

    # ---- the title line: the desk's month, then what the trade is
    title = f"{ends:%b %Y}" if ends else "Flash card"
    qualifier = " · ".join(b for b in (rec.title, f"{rec.entry_bp:g}bp entry"
                                       if rec.entry_bp is not None else "") if b)

    # ---- The trade
    if ends is None:
        to_exit = NONE
    else:
        left = (ends - as_of).days
        to_exit = (f"{left}d" if left > 0 else "today" if left == 0
                   else f"passed {ends:%d %b}") + (f" · {anchor}" if anchor else "")
    reward, risk = rec.reward_bp, rec.risk_bp
    # The leg names the trade, not its size -- as on the desk's card: the
    # size is the Kelly row's, and the strategist's own count would contradict it.
    leg = re.sub(r"^(\w+)\s+\d[\d,]*\s+(?:lots?\s+(?:of\s+)?)?", r"\1 ", rec.expression or "")
    trade = [row("Leg", f"{side} — {leg}", P.accent, emph=True),
             row("To the decision", to_exit),
             row("Take profit", f"{rec.target_bp:g}bp · {_bp(reward)}"
                 if rec.target_bp is not None and reward is not None else NONE,
                 pnl_colour(reward or 0, P)),
             row("Partial TP", NONE),
             row("Stop loss", f"{rec.stop_bp:g}bp · {_bp(-risk)}"
                 if rec.stop_bp is not None and risk is not None else NONE,
                 pnl_colour(-(risk or 0), P)),
             row("Review level", NONE),
             row("Hard floor", NONE)]

    # ---- The view and the edge
    win = (sum(s.prob for s in rec.scenarios if s.pnl_bp > 0) / rec.prob_total
           if rec.scenarios_coherent else None)
    ev = rec.ev_bp
    # Max gain / max loss as the desk's card defines it (core.pricing.max_gain
    # / max_loss): the best and worst outcome held to the end -- there the
    # decision, here the exit -- whatever the take profit and stop say; those
    # are the exit plan, in their own rows. A rec's outcomes are its
    # scenarios; without a usable set, the target and the stop stand in.
    outcomes = [s.pnl_bp for s in rec.scenarios] if rec.scenarios_coherent else []
    best = max(outcomes) if outcomes else reward
    worst = -min(outcomes) if outcomes else risk          # a loss, as a positive bp
    view = [row("Market-implied P(win)", NONE),
            row("Your P(win)", f"{win:.1%}" if win is not None else NONE, P.accent),
            row("Margin of safety", NONE),
            row("Expected value", f"{ev:+.2f}bp" if ev is not None else NONE,
                pnl_colour(ev or 0, P), emph=True),
            row("Max gain / max loss", f"{best:+g} / {-worst:+g}"
                + (f"  (1 : {worst / best:.1f})" if best > 0 and worst > 0 else "")
                if best is not None and worst is not None else NONE),
            row("EV if the bloc votes yes", NONE)]

    # ---- The size: the desk's Kelly rung on the rec's own outcomes, against
    # the desk's bankroll (core.sizing.size_outcomes is build_ladder's
    # arithmetic over several outcomes; with two it is the desk's exactly).
    bpv = rec.bp_value_aud
    cap = daily_limit if daily_limit is not None else (card.get("daily_limit") or 0)
    # Carry is earned in every outcome, so it is sized as well as counted in
    # the EV; no cap on the card is no limit, not a limit of zero.
    carry = rec.carry_bp or 0.0
    sized = (sizing.size_outcomes([(s.prob / rec.prob_total, s.pnl_bp + carry)
                                   for s in rec.scenarios],
                                  ev or 0.0, bpv or 0.0, bank.max_drawdown,
                                  cap if (cap or 0) > 0 else float("inf"),
                                  bank.bets_per_year, bank.kelly_fraction)
             if rec.scenarios_coherent and ev is not None else
             sizing.OutcomeSize(sizing.fraction_label(bank.kelly_fraction),
                                error="scenario odds do not add up — cannot size"))
    if sized.error:
        size = [row(f"{sized.label} Kelly", sized.error)]
    else:
        util = f"{sized.max_loss / cap:.0%} of A${cap:,.0f}" if cap > 0 else "no cap"
        size = [row("Instrument", (rec.instrument or "the trade") + f" (A${bpv:,.2f}/bp)",
                    P.accent),
                row(f"{sized.label} Kelly size", f"{sized.contracts:,} lots "
                    f"(A${sized.position_dv01:,.0f}/bp)", P.accent, emph=True),
                row("Max gain / max loss (A$)",
                    f"+{sized.max_gain:,.0f} / -{sized.max_loss:,.0f}"),
                row("Expected P&L (A$)", f"{sized.expected_pnl:+,.0f}",
                    pnl_colour(sized.expected_pnl, P)),
                row("Growth captured", f"{sized.growth_share:.0%} of full "
                    f"({sized.annualised:.0%} a.r.)"),
                row("Daily limit", f"{sized.status} · {util}",
                    P.good if sized.within_daily_limit else P.critical,
                    emph=not sized.within_daily_limit)]

    # ---- warnings: the ticket's own, and how old the levels are
    warnings = ([] if rec.levels_coherent else
                ["Target and stop sit on the same side of entry — the levels do not "
                 "describe one trade."])
    days = _age_days(card, as_of)
    if age_note and days is not None and days >= 1:
        warnings.append(f"These levels are from {days} day{'' if days == 1 else 's'} ago "
                        "(the run's as-of). Check them on the Curve tab before trading.")
    return CardView(title, qualifier, [("The trade", trade), ("The view and the edge", view),
                                       ("The size", size)], warnings, ends, anchor)


def delete_button(card: dict) -> None:
    """Where the desk card has its export buttons: the card's one action."""
    if st.button("Delete card", key=f"fc_rm_{card['id']}", width="stretch",
                 help="Delete this card from the rail. The run it came from keeps the trade."):
        _remove(card["id"])
        # The rail is a fragment; the Trade recs tab shows which trades are
        # on it, so a delete refreshes the whole page, not the rail alone.
        st.rerun(scope="app")
