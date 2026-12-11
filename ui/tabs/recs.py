"""Trade recs: three trades from the whole desk, one per horizon.

One click runs two phases on one clock. Four researchers (Claude Agent SDK,
default effort, where a web search takes seconds) work the web in parallel,
one beat each -- the RBA, the next ABS print, the street, the tape -- and
return dated, sourced findings. Then the strategist (Claude Opus 5.5 at the
chosen effort) reads a brief built from every tab's live numbers
(`ui.recs_brief`) plus that research, may fetch a page to check it but not
search, and returns one trade for the next tier-1 print, one to the next RBA
decision, and one for two to three months -- each with levels, its driver
(event or fundamental) and its reasons in two kinds, fundamental and
quantitative.

The strategist runs on a pace (`data.agent.Pace`): it is told the time after
every fetch, fetching closes at 60% of its budget, and at 85% a run with no
answer is interrupted and asked for it, so a slow run still returns trades.

On WorkBuddy the run degrades to one call: its CLI has no hooks and no output
schema, so there are no parallel researchers and no pace -- the strategist
searches the web itself and the answer is parsed as JSON (`tr.parse`).

Runs only on the button: a run is billed and takes minutes. Every run is saved
(`state.store.save_recs_run`) with the brief and the research it was given, so
an old recommendation can always be read against the numbers it was made on.
"""

from __future__ import annotations

import hashlib
import html
import sys
import time
from datetime import date, datetime
from typing import Callable

import streamlit as st

from core import clock, trade_recs as tr
from data import agent as claude_agent
from export import recs_pdf
from state import store
from ui import components as C
from ui import flash_cards, recs_brief, theme, verdict
from ui import sources as src
from ui.context import Ctx

MODELS = ("claude-opus-5-5", "claude-opus-5", "claude-sonnet-5")
#: Max by default: three trades the desk may put on are worth the slowest,
#: most expensive thinking the model has.
EFFORTS = ("max", "xhigh", "high", "medium")
TIMEOUTS = (20, 30, 45, 60)
#: The whole run, research and strategist.
DEFAULT_TIMEOUT = 30
#: Turns the strategist may take. A run that hits the cap fails after it has
#: been billed; the pace, not the cap, is what ends a long run.
MAX_TURNS = 100
CACHE_TTL = 3600
STALE_HOURS = 24

#: The research phase gets this share of the run, capped: enough for four
#: beats of eight to fifteen findings at seconds a search.
RESEARCH_SHARE = 0.3
RESEARCH_CAP = 8 * 60
RESEARCH_TURNS = 40
#: Research is reused for this long on the same as-of day, so a retry after a
#: failed strategist does not pay for the web twice.
RESEARCH_TTL = 2 * 3600

#: The agents a run may use: the Claude SDK runs the full flow, WorkBuddy one call.
BACKENDS = ("claude", "workbuddy")
#: The WorkBuddy CLI takes the prompt as one command-line argument, and
#: Windows caps a command line at 32,767 characters: a prompt past this loses
#: brief sections from the end, and the run says which.
WB_PROMPT_LIMIT = 30_000

_DIRECTION_WORD = {"receive": "Receive", "pay": "Pay", "steepener": "Steepener",
                   "flattener": "Flattener", "other": "Trade"}


@st.cache_resource
def _run_cache() -> dict:
    """Hand-rolled, like the speech roundup's: keyed on the exact brief, so a
    rerun a minute later is free and a changed number asks again."""
    return {}


@st.cache_resource
def _research_cache() -> dict:
    """(as-of, model, prompt version) -> (monotonic time, Sydney HH:MM, results)."""
    return {}


def research_budget(total_seconds: float) -> float:
    """Seconds the research phase may take out of the whole run."""
    return min(RESEARCH_CAP, total_seconds * RESEARCH_SHARE)


def _log(line: str) -> None:
    """One line to the server log. The launcher's console is cp1252, so text
    from the model (an arrow, a curly quote) is replaced, never raised on."""
    enc = getattr(sys.stderr, "encoding", None) or "utf-8"
    sys.stderr.write(f"[recs] {line}\n".encode(enc, "replace").decode(enc))
    sys.stderr.flush()


def _esc(s: object) -> str:
    return html.escape(str(s or ""))


# -------------------------------------------------------------------- render

def render(ctx: Ctx) -> None:
    C.heading("Trade recs", "three trades from every tab's numbers · Claude Opus 5.5 with "
                            "live web research", help=(
        "", "The strategist is given a brief built from this app's own live figures -- the "
            "IB and IR strips, the bills' basis, the calendar, the vote count, the SMP, the "
            "street calls, macro, labour, inflation, growth and the next-print model -- and "
            "the findings of four researchers who first search the web, in parallel, for what "
            "the app cannot see: RBA speakers, previews and consensus for the next ABS "
            "release, the newest bank notes, the tape. It looks for asymmetric payoffs first, "
            "weighs an event-driven against a fundamental trade at every horizon, and returns "
            "the better one with levels, fundamental and quantitative reasons, the trade it "
            "passed over, and the observable that would prove it wrong. On WorkBuddy the run "
            "is one call that searches the web itself.",
        "", "recs"))

    history = store.load_recs_history()
    run = _controls(ctx, history)

    if run is None:
        spans = recs_brief.spans(ctx)
        st.markdown(_ruler(spans, None, ctx.as_of), unsafe_allow_html=True)
        st.markdown(_empty(spans), unsafe_allow_html=True)
        return
    _show(ctx, run)


def _label(entry: dict) -> str:
    try:
        when = datetime.fromisoformat(entry["stamp"]).strftime("%d %b %H:%M")
    except (KeyError, ValueError):
        when = "an earlier run"
    return f"{when} · {entry.get('model', '')}"


def _controls(ctx: Ctx, history: list[dict]) -> dict | None:
    """The run picker and the generate controls. Returns the run to show."""
    # A fresh run lands at the top of the history; point the picker there
    # before it is drawn (its key cannot be written once it exists).
    if st.session_state.pop("_recs_new", False):
        st.session_state.pop("recs_view", None)
    c_hist, c_agent, c_model, c_eff, c_time, c_go = st.columns(
        [1.5, 1.0, 1.15, 0.8, 0.8, 1.2], vertical_alignment="bottom")
    with c_hist:
        options = list(range(len(history)))
        pick = st.selectbox("Run", options or [None], key="recs_view",
                            format_func=lambda i: "No saved runs" if i is None
                            else ("Latest · " if i == 0 else "") + _label(history[i]),
                            disabled=not history,
                            help="Every run is kept with the brief it was given.")
    with c_agent:
        st.session_state.setdefault("recs_backend", "claude")
        backend = st.selectbox("Agent", BACKENDS, key="recs_backend",
                               format_func=src.RESEARCH_AGENT_LABELS.get,
                               help="The Claude SDK runs four researchers in parallel, then a "
                                    "paced strategist. WorkBuddy has no hooks or output "
                                    "schema: one call that searches the web itself.")
    wb = backend == "workbuddy"
    with c_model:
        if wb:
            model = st.selectbox("Model", src.RESEARCH_AGENT_MODEL_CHOICES["workbuddy"],
                                 key="recs_wb_model", help="Passed to the CLI's --model flag.")
        else:
            model = st.selectbox("Model", MODELS, key="recs_model",
                                 help="Claude Opus 5.5 by default, through the Claude Agent SDK.")
    with c_eff:
        effort = st.selectbox("Effort", EFFORTS, key="recs_effort", disabled=wb,
                              help="How hard the strategist thinks (Claude SDK only). Max by "
                                   "default; lower is faster and costs less.")
    with c_time:
        st.session_state.setdefault("recs_timeout", DEFAULT_TIMEOUT)
        minutes = st.selectbox("Timeout", TIMEOUTS, key="recs_timeout",
                               format_func=lambda m: f"{m} min")
    agent_ok, why = src.RESEARCH_AGENTS[backend].available()
    with c_go:
        go = st.button("Generate recommendations", type="primary", width="stretch",
                       disabled=not agent_ok, key="recs_go")
    if not agent_ok:
        st.info(why)

    if go:
        fresh = _generate(ctx, backend, model, "" if wb else effort, int(minutes) * 60)
        if fresh is not None:
            st.session_state["_recs_new"] = True
            return fresh
    if pick is None or not history:
        return None
    return history[pick]


def _research(as_of: date, brief: recs_brief.Brief, model: str, total: float,
              status) -> tuple[list[tr.Research], str, float]:
    """The web, one beat per researcher, in parallel. Returns the findings,
    when they were gathered (Sydney) and what gathering them cost now -- 0
    when the last two hours' research for this day is reused."""
    key = (as_of, model, tr.PROMPT_VERSION)
    cache = _research_cache()
    made, stamp, results = cache.get(key, (0.0, "", None))
    if results is not None and time.monotonic() - made < RESEARCH_TTL:
        status.update(label=f"Reusing the web research gathered at {stamp}…")
        return results, stamp, 0.0
    budget = research_budget(total)
    n = len(tr.BEATS)
    status.update(label=f"Researching the web · {n} beats in parallel, up to "
                        f"{budget / 60:.0f} min…")
    prompts = [tr.research_prompt(b, brief.text, as_of, brief.spans, now=clock.now(),
                                  minutes=budget / 60) for b in tr.BEATS]
    answers = claude_agent.research_structured_many(
        prompts, tr.RESEARCH_SYSTEM, tr.RESEARCH_SCHEMA, model=model, timeout=budget,
        max_turns=RESEARCH_TURNS,
        on_progress=lambda done, of: status.update(
            label=f"Researching the web · {done} of {of} beats done…"))
    results = [tr.parse_research(b.key, raw, as_of, error=err)
               for b, (raw, err, _meta) in zip(tr.BEATS, answers)]
    stamp = clock.now().strftime("%H:%M")
    cost = sum(m.get("cost_usd") or 0.0 for _raw, _err, m in answers)
    for r in results:
        if r.error:
            _log(f"researcher '{r.beat}' failed: {r.error}")
    if any(r.findings for r in results):
        cache[key] = (time.monotonic(), stamp, results)
    return results, stamp, cost


def wb_prompt(brief: recs_brief.Brief, as_of: date,
              limit: int = WB_PROMPT_LIMIT) -> tuple[str, list[str]]:
    """The one-call prompt for WorkBuddy: the strategist searches the web
    itself, and the schema travels as words. A prompt past `limit` loses brief
    sections from the end (the least market-near first). Returns the prompt
    and the sections it dropped."""
    parts = brief.text.split("\n\n## ")
    dropped: list[str] = []

    def build(text: str) -> str:
        return (tr.prompt(text, as_of, brief.spans, now=clock.now(), search=True)
                + "\n\n" + tr.answer_format())

    text = brief.text
    prompt = build(text)
    while len(prompt) + len(tr.SYSTEM) > limit and len(parts) > 1:
        dropped.insert(0, parts.pop().split("\n", 1)[0].removeprefix("## "))
        text = "\n\n## ".join(parts) + (
            f"\n\n(Left out to fit the agent's command line: {', '.join(dropped)}.)")
        prompt = build(text)
    return prompt, dropped


class Report:
    """A status box that is only a callback: lets `execute` run off the
    script thread, where Streamlit cannot be called, and report through
    whatever is watching. `update` takes st.status's arguments."""

    def __init__(self, on_label: Callable[[str], None] | None = None):
        self.on_label = on_label

    def update(self, label: str | None = None, **_ignored) -> None:
        if label and self.on_label:
            self.on_label(label)


def prepare(ctx: Ctx, backend: str, model: str, effort: str,
            status) -> tuple[recs_brief.Brief, tuple, dict | None]:
    """The desk brief from every tab's numbers, its run key, and the run in
    the last hour for the same brief, if any. Needs the script thread."""
    brief = recs_brief.build(ctx, on_section=lambda t: status.update(
        label=f"Assembling the desk brief · {t}…"))
    # Keyed on the brief, not the prompt: the prompt carries the time of
    # day, which would make every rerun a new question.
    key = (hashlib.sha256(brief.text.encode("utf-8")).hexdigest(), backend, model, effort,
           tr.PROMPT_VERSION)
    answered, cached = _run_cache().get(key, (0.0, None))
    fresh = cached is not None and time.monotonic() - answered < CACHE_TTL
    return brief, key, (cached if fresh else None)


def _claude_run(brief: recs_brief.Brief, as_of: date, model: str, effort: str,
                timeout: float, t0: float, status):
    """Research, then the paced strategist. Returns (raw, error, meta,
    research, gathered, research cost)."""
    research, gathered, research_cost = _research(as_of, brief, model, timeout, status)
    signed_out = [r.error for r in research if claude_agent.needs_sign_in(r.error)]
    found = sum(len(r.findings) for r in research)
    left = timeout - (time.monotonic() - t0)
    work = f"The strategist is working ({model}, {effort} effort)"
    status.update(label=f"{work} · {found} findings to read, {left / 60:.0f} min left…")

    def heard(event: str) -> None:
        used = (time.monotonic() - t0) / 60
        status.update(label=f"{work} · {used:.0f} of {timeout / 60:.0f} min · {event}…")

    if signed_out:
        return "", signed_out[0], {}, research, gathered, research_cost
    digest = tr.digest(research) if found else ""
    prompt = tr.prompt(brief.text, as_of, brief.spans, now=clock.now(),
                       research=digest, minutes=left / 60)
    raw, err, meta = claude_agent.research_structured(
        prompt, tr.SYSTEM, tr.SCHEMA, model=model, effort=effort, timeout=left,
        max_turns=MAX_TURNS, pace=claude_agent.Pace(left), tools=("WebFetch",),
        on_event=heard)
    return raw, err, meta, research, gathered, research_cost


def execute(brief: recs_brief.Brief, key: tuple, as_of: date, meeting: str,
            limits: dict, backend: str, model: str, effort: str, timeout: float,
            status) -> tuple[dict | None, str | None]:
    """Research then strategist inside `timeout` seconds -- or, on WorkBuddy,
    one call -- and save a good run. Returns (record, failure). Never calls
    Streamlit, so it may run off the script thread."""
    t0 = time.monotonic()
    research: list[tr.Research] = []
    gathered, research_cost, dropped = "", 0.0, []
    if backend == "workbuddy":
        prompt, dropped = wb_prompt(brief, as_of)
        status.update(label=f"WorkBuddy is researching and writing in one call ({model}) — "
                            f"up to {timeout / 60:.0f} min…")
        raw, err = src.RESEARCH_AGENTS["workbuddy"].research(
            prompt, tr.SYSTEM, model=model or None, timeout=int(timeout))
        meta: dict = {}
    else:
        raw, err, meta, research, gathered, research_cost = _claude_run(
            brief, as_of, model, effort, timeout, t0, status)
    recs = tr.Recs(as_of, error=err) if err else tr.parse(raw, as_of, brief.spans)
    elapsed = time.monotonic() - t0
    if not recs.ok:
        failure = recs.error or "No usable recommendation came back."
        status.update(label=f"The run did not produce recommendations "
                            f"({C.fmt_secs(elapsed)}).", state="error", expanded=True)
        _log(f"no recommendations after {elapsed:.0f}s: {failure}")
        return None, failure
    record = {
        "stamp": clock.stamp(), "as_of": as_of.isoformat(), "meeting": meeting,
        "backend": backend, "model": model, "effort": effort,
        "prompt_version": tr.PROMPT_VERSION, "seconds": round(elapsed),
        "cost_usd": ((meta.get("cost_usd") or 0.0) + research_cost
                     if backend != "workbuddy" else None),
        "turns": meta.get("turns"), "wrapped": bool(meta.get("wrapped")),
        "fetches": meta.get("tools"), "refused": meta.get("refused"),
        "brief": brief.text, "missing": brief.missing, "left_out": dropped,
        "research": tr.digest(research) if research else "", "research_at": gathered,
        "research_beats": [{"beat": r.beat, "findings": len(r.findings),
                            "error": r.error} for r in research],
        "limits": limits,
        "spans": [{"key": h.key, "label": h.label, "ends": h.ends.isoformat(),
                   "anchor": h.anchor} for h in brief.spans],
        "recs": tr.to_dict(recs),
    }
    store.save_recs_run(record)
    _run_cache()[key] = (time.monotonic(), record)
    status.update(label=f"Done in {C.fmt_secs(elapsed)}.", state="complete")
    return record, None


def _generate(ctx: Ctx, backend: str, model: str, effort: str, timeout: int) -> dict | None:
    """One run inside `timeout` seconds. A failure is said outside the status
    box, which opens to show where it stopped."""
    with st.status("Assembling the desk brief…", expanded=False) as status:
        brief, key, cached = prepare(ctx, backend, model, effort, status)
        if cached is not None:
            status.update(label="Same brief as a run in the last hour — showing it.",
                          state="complete")
            return cached
        record, failure = execute(
            brief, key, ctx.as_of, ctx.key,
            {"daily_limit": ctx.M.daily_limit, "max_drawdown": ctx.M.max_drawdown},
            backend, model, effort, timeout, status)
    if failure is not None:
        st.error(failure.replace("$", r"\$"))
        if backend == "claude" and claude_agent.needs_sign_in(failure):
            st.code("claude", language="bash")
    return record


def _show(ctx: Ctx, run: dict) -> None:
    recs = tr.from_dict(run.get("recs") or {})
    spans = tr.horizons_from(run.get("spans"))
    run_as_of = recs.as_of
    daily_limit = (run.get("limits") or {}).get("daily_limit")
    c_meta, c_pdf = st.columns([6, 1], vertical_alignment="center")
    with c_meta:
        st.markdown(_meta_line(run, recs, ctx.as_of), unsafe_allow_html=True)
    with c_pdf:
        _export_pdf(run)
    if recs.regime or recs.desk_view or recs.portfolio:
        st.markdown(_view(recs), unsafe_allow_html=True)
    st.markdown(_ruler(spans, recs, run_as_of), unsafe_allow_html=True)
    flash_cards.pin_bar(run, recs.recs)
    for rec in recs.recs:
        span = next((s for s in spans if s.key == rec.horizon), None)
        # The trade as the desk's own card, field for field -- the same
        # renderer as a flash card on the rail -- with the case beside it.
        # The meta line above already says how old the run is.
        view = flash_cards.card_view(flash_cards.make_card(run, rec), ctx.as_of,
                                     ctx.M.daily_limit, ctx.P, age_note=False,
                                     bank=flash_cards.Bankroll.of(ctx.M))
        with st.container(border=True, key=f"rx_card_{rec.horizon}"):
            card, case = st.columns([1, 2.1], gap="medium")
            with card:
                verdict.card_body(ctx, view)
            with case:
                st.markdown(_ticket(rec, span, daily_limit), unsafe_allow_html=True)
    if recs.dropped:
        C.note("Left out of this run: " + "; ".join(recs.dropped) + ".")
    if recs.sources:
        g = recs.grades
        with st.expander(f"Sources · {len(recs.sources)} on the web: {g['primary']} primary, "
                         f"{g['press']} press, {g['other']} unranked"):
            st.markdown(_sources(recs), unsafe_allow_html=True)
    with st.expander("What the strategist was given"):
        missing = run.get("missing") or []
        left_out = run.get("left_out") or []
        C.note("The brief, exactly as sent. Every figure is the dashboard's own, capped at "
               f"{run_as_of:%d %b %Y}."
               + (f" Sections that failed to load: {', '.join(missing)}." if missing else "")
               + (f" Left out to fit WorkBuddy's command line: {', '.join(left_out)}."
                  if left_out else ""))
        st.code(run.get("brief") or "(not saved with this run)", language=None,
                wrap_lines=True, height=420)
        if run.get("research"):
            beats = run.get("research_beats") or []
            failed = [b["beat"] for b in beats if b.get("error")]
            C.note(f"The web research, gathered at {run.get('research_at') or '—'} (Sydney) by "
                   f"{len(beats)} researchers: {sum(b.get('findings') or 0 for b in beats)} "
                   f"findings." + (f" Failed: {', '.join(failed)}." if failed else ""))
            st.code(run["research"], language=None, wrap_lines=True, height=420)
        elif run.get("backend") == "workbuddy":
            C.note("A WorkBuddy run: no researchers -- the strategist searched the web itself "
                   "in the same call.")
    C.note("Model-generated trade ideas for the desk to test, not advice. Check every level "
           "against the Curve tab before acting on it.")


# ------------------------------------------------------------------- pieces

def _export_pdf(run: dict) -> None:
    """Export PDF of the run on screen. Built on the click, not on every rerun,
    and printed in the light palette whatever the screen's theme."""
    st.download_button(
        "Export PDF",
        lambda: recs_pdf.recs_pdf(run, palette=theme.LIGHT,
                                  now=clock.now().replace(tzinfo=None)),
        file_name=recs_pdf.filename(run), mime="application/pdf", on_click="ignore",
        width="content", key="recs_pdf",
        help="This run as an A4 PDF: the call, the three tickets with their arithmetic, "
             "the sources, and the web research the strategist read as an appendix.")


def _meta_line(run: dict, recs: tr.Recs, as_of: date) -> str:
    try:
        made = datetime.fromisoformat(run["stamp"])
    except (KeyError, ValueError):
        made = None
    bits = []
    if made:
        bits.append(f"Generated {made:%a %d %b, %H:%M}")
    bits.append(f"numbers as of {recs.as_of:%d %b %Y}")
    if run.get("backend") == "workbuddy":
        bits.append("WorkBuddy, one call")
    bits.append(str(run.get("model") or ""))
    if run.get("effort"):
        bits.append(f"{run['effort']} effort")
    if run.get("seconds"):
        bits.append(C.fmt_secs(float(run["seconds"])))
    if run.get("cost_usd") is not None:
        bits.append(f"US${float(run['cost_usd']):,.2f} billed")
    if run.get("wrapped"):
        bits.append("wrapped up early: asked to answer before its research was done")
    stale = ""
    if made is not None:
        hours = (clock.now().replace(tzinfo=None) - made).total_seconds() / 3600
        if recs.as_of != as_of or hours >= STALE_HOURS:
            age = f"{hours / 24:.0f} days" if hours >= 48 else f"{hours:.0f} hours"
            stale = (f'<span class="rx-stale">{age} old — prices have moved since; '
                     f'generate again before trading it</span>')
    return (f'<div class="rx-meta">{" · ".join(_esc(b) for b in bits if b)}{stale}</div>')


def _view(recs: tr.Recs) -> str:
    return ('<div class="rx-view">'
            + (f'<div class="rx-eyebrow">Regime call</div>'
               f'<div class="rx-regime">{_esc(recs.regime)}</div>' if recs.regime else "")
            + (f'<p class="rx-desk">{_esc(recs.desk_view)}</p>' if recs.desk_view else "")
            + (f'<div class="rx-eyebrow rx-book">The book</div>'
               f'<p class="rx-desk">{_esc(recs.portfolio)}</p>' if recs.portfolio else "")
            + "</div>")


_GRADE_WORD = {"desk": "desk", "primary": "primary", "press": "press", "other": "unranked"}


def _sources(recs: tr.Recs) -> str:
    order = {"primary": 0, "press": 1, "other": 2}
    items = "".join(
        f'<li><span class="rx-src {s.grade}">{_GRADE_WORD[s.grade]}</span>'
        f'<a href="{_esc(s.url)}" target="_blank" rel="noopener">{_esc(s.title)}</a>'
        f'<span class="rx-date">{f"{s.published:%d %b %Y}" if s.published else "undated"}</span></li>'
        for s in sorted(recs.sources, key=lambda s: (order.get(s.grade, 3),
                                                     -(s.published or date.min).toordinal())))
    return f'<ul class="rx-sources">{items}</ul>'


def _scenarios(rec: tr.Rec) -> str:
    if not rec.scenarios:
        return ""
    rows = "".join(
        f'<tr><td>{_esc(s.outcome)}</td><td class="n">{s.prob:.0%}</td>'
        f'<td class="n {"up" if s.pnl_bp > 0 else "dn" if s.pnl_bp < 0 else ""}">'
        f'{s.pnl_bp:+.1f}bp</td></tr>' for s in rec.scenarios)
    ev = rec.ev_bp
    foot = (f'<tr class="ev"><td>Expected value{" incl. carry" if rec.carry_bp else ""}</td>'
            f'<td class="n">{rec.prob_total:.0%}</td><td class="n">{ev:+.1f}bp</td></tr>'
            if ev is not None else
            f'<tr class="ev bad"><td>Odds sum to {rec.prob_total:.0%} — no expected value '
            f'drawn</td><td></td><td></td></tr>')
    return (f'<div class="rx-scen"><div class="rx-eyebrow">Scenarios to exit</div><table>'
            f'<thead><tr><th>Outcome</th><th class="n">Odds</th><th class="n">P&amp;L</th></tr>'
            f'</thead><tbody>{rows}{foot}</tbody></table></div>')


def _dir_class(direction: str) -> str:
    return {"receive": "rx-rec", "pay": "rx-pay"}.get(direction, "rx-curve")


#: Horizons closer than this share of the ruler (about one label's width)
#: share one row of labels, side by side in date order; their ticks stay put.
RULER_SHARE = 18.0


def _ruler(spans: list[tr.Horizon], recs: tr.Recs | None, start: date) -> str:
    """Today to the medium horizon's end on one hairline, each horizon pinned
    at its real exit date -- the spacing is the calendar's, not a layout's."""
    if not spans:
        return ""
    end = max(s.ends for s in spans)
    total = max((end - start).days, 1)
    marks, groups = [], []
    for s in sorted(spans, key=lambda s: s.ends):
        pos = min(max((s.ends - start).days / total, 0.0), 1.0) * 100
        rec = recs.for_horizon(s.key) if recs else None
        cls = _dir_class(rec.direction) if rec else "rx-open"
        what = (f'{_esc(_DIRECTION_WORD.get(rec.direction, "Trade"))} · '
                f'{_meter(rec.conviction, small=True)}' if rec else "to come")
        marks.append(f'<span class="rx-pin-mark {cls}" style="left:{pos:.2f}%"></span>')
        label = (f'<div class="rx-pin {cls}">'
                 f'<span class="rx-pin-date">{s.ends:%a %d %b}</span>'
                 f'<span class="rx-pin-name">{_esc(s.label)}</span>'
                 f'<span class="rx-pin-what">{what}</span></div>')
        if groups and pos - groups[-1][-1][0] < RULER_SHARE:
            groups[-1].append((pos, label))
        else:
            groups.append([(pos, label)])
    rows = []
    for g in groups:
        lo, hi = g[0][0], g[-1][0]
        edge, at = ((" near-start", lo) if lo < 12 else (" near-end", hi) if hi > 88
                    else ("", (lo + hi) / 2))
        rows.append(f'<div class="rx-pins{edge}" style="left:{at:.2f}%">'
                    f'{"".join(label for _pos, label in g)}</div>')
    return (f'<div class="rx-ruler" role="img" aria-label="Horizons from {start:%d %b} '
            f'to {end:%d %b}"><div class="rx-rule"></div>'
            f'<div class="rx-today"><span>{"today" if start == clock.today() else "as of"} · '
            f'{start:%d %b}</span></div>{"".join(marks)}{"".join(rows)}</div>')


def _meter(conviction: int, small: bool = False) -> str:
    bars = "".join(f'<i class="{"on" if i < conviction else ""}"></i>' for i in range(5))
    return (f'<span class="rx-meter{" sm" if small else ""}" '
            f'title="Conviction {conviction} of 5">{bars}</span>')


def _ticket(rec: tr.Rec, span: tr.Horizon | None, daily_limit: float | None = None) -> str:
    """The case beside a trade's card, flattened to a single line: Markdown
    reads an indented line inside an HTML block as a code block."""
    return "".join(line.strip() for line in _ticket_html(rec, span, daily_limit).splitlines())


def _fair(rec: tr.Rec) -> str:
    if not rec.fair_value and rec.fair_bp is None:
        return ""
    edge = rec.edge_bp
    tone = "" if edge is None else "up" if edge > 0 else "dn"
    return (f'<div class="rx-fair"><span class="rx-eyebrow">Fair value</span>'
            f'<span>{_esc(rec.fair_value) or f"{rec.fair_bp:g}"}</span>'
            + (f'<b class="{tone}">edge {edge:+.1f}bp</b>' if edge is not None else "")
            + "</div>")


def _ticket_html(rec: tr.Rec, span: tr.Horizon | None, daily_limit: float | None = None) -> str:
    """What the desk card has no row for: which horizon and driver, the
    conviction, fair value and the reasoning for the size, then the case --
    thesis, the fundamental and quantitative evidence, scenarios, risks. The
    levels, odds, size and limit are the card's, beside it."""
    # No source tag on a reason: inline they broke every line and read as
    # noise. The run's sources stay one click away, under the tickets.
    fund = "".join(f"<li>{_esc(p.text)}</li>" for p in rec.fundamental)
    quant = "".join(f'<li><span class="rx-fig">{_esc(p.figure)}</span>'
                    f'<span class="rx-read">{_esc(p.text)}</span></li>'
                    for p in rec.quantitative)
    risks = "".join(f"<li>{_esc(p.text)}</li>" for p in rec.risks)
    eyebrow = " · ".join(b for b in (rec.horizon_label, rec.driver_label) if b)
    warn = "".join(f'<div class="rx-warn">{_esc(w)}</div>'
                   for w in tr.ticket_warnings(rec, daily_limit))
    passed = (f'<p class="rx-alt"><span class="rx-eyebrow">Passed over</span>'
              f'{_esc(rec.alternative)}</p>' if rec.alternative else "")
    return f"""
<section class="rx-case rx-solo {_dir_class(rec.direction)}">
  <div class="rx-head">
    <span class="rx-eyebrow">{_esc(eyebrow)}</span>
    <span class="rx-conv">{_meter(rec.conviction)}<span>conviction {rec.conviction}/5</span></span>
  </div>
  {_fair(rec)}
  <div class="rx-size"><span class="rx-eyebrow">Strategist's size</span>{_esc(rec.sizing)}</div>{warn}
  <p class="rx-thesis">{_esc(rec.thesis)}</p>{passed}
  <div class="rx-cols">
    <div><div class="rx-eyebrow">Fundamental case</div><ul class="rx-fund">{fund}</ul></div>
    <div><div class="rx-eyebrow">Quantitative case</div><ul class="rx-quant">{quant}</ul></div>
  </div>
  {_scenarios(rec)}
  <div class="rx-foot">
    <div><div class="rx-eyebrow">What hurts it</div><ul class="rx-risks">{risks or "<li>—</li>"}</ul></div>
    <div class="rx-wrong"><div class="rx-eyebrow">Wrong if</div><p>{_esc(rec.wrong_if) or "—"}</p></div>
  </div>
</section>"""


def _empty(spans: list[tr.Horizon]) -> str:
    items = "".join(f"<li><b>{_esc(s.label)}</b> — exit by {s.ends:%a %d %b} "
                    f"<span>({_esc(s.anchor)})</span></li>" for s in spans)
    return (f'<div class="rx-empty"><p>No recommendations yet. Generate them and four '
            f'researchers search the web for what the app cannot see, then the strategist '
            f'reads it with every tab\'s numbers and comes back with three trades:</p>'
            f'<ul>{items}</ul>'
            f'<p class="rx-empty-note">A run takes up to the timeout you pick and is billed. '
            f'Each one is saved with the brief and the research it was given.</p></div>')
