"""The paced agent run: a clock the model can see, research that closes on
time, and an answer asked for before the run is killed.

The US app's 11 Oct 2026 trade-rec run was killed at 45 minutes mid-research with
nothing to show: at max effort every web search took three to four minutes,
and nothing told the model the time or asked it to stop. These pin the
controls that stop that happening again, against a fake client so no test
spends money.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from data import agent


# ------------------------------------------------------------------ the pace

def test_the_pace_closes_research_then_asks_for_the_answer():
    pace = agent.Pace(seconds=1200, close_at=0.6, wrap_at=0.85)
    assert pace.close_s == pytest.approx(720) and pace.wrap_s == pytest.approx(1020)
    assert pace.refusal(719) is None
    why = pace.refusal(721)
    assert why and "12 of 20 min" in why and "final answer now" in why


def test_the_clock_says_time_used_and_when_research_closes():
    pace = agent.Pace(seconds=1200, close_at=0.6, wrap_at=0.85)
    note = pace.clock(300)
    assert "5 of 20 min used" in note
    assert "closes at 12 min" in note and "due by 17 min" in note
    assert "Research is closed" in pace.clock(800)


def test_a_pace_must_close_before_it_wraps():
    with pytest.raises(ValueError):
        agent.Pace(seconds=60, close_at=0.9, wrap_at=0.8)


# --------------------------------------------------------------- isolation

def test_every_agent_is_locked_to_the_tools_it_is_given():
    """The CLI offers 27 built-in tools (PowerShell, Cron, RemoteTrigger...) and
    the user's claude.ai connectors (Gmail, Drive) to any session that does not
    say otherwise. An agent reading untrusted web pages under
    bypassPermissions gets search and fetch, nothing else."""
    opts = agent._options("sys", None, None, None, 10)
    assert opts.tools == ["WebSearch", "WebFetch"]
    assert opts.strict_mcp_config is True and not opts.mcp_servers
    fetch_only = agent._options("sys", None, "max", {"type": "object"}, 10, tools=("WebFetch",))
    assert fetch_only.tools == ["WebFetch"]
    assert fetch_only.output_format == {"type": "json_schema", "schema": {"type": "object"}}


def test_the_research_gate_never_covers_the_answer_tool():
    """With an output schema the answer arrives through the StructuredOutput
    tool. A gate on every tool would refuse the answer it asks for."""
    opts = agent._options("sys", None, None, {"type": "object"}, 10,
                          hooks=agent._pace_hooks(agent.Pace(60), ("WebSearch", "WebFetch"),
                                                  lambda: 0.0, {}, None))
    for matchers in opts.hooks.values():
        for m in matchers:
            assert m.matcher == "WebSearch|WebFetch"


def test_the_gate_refuses_late_research_and_counts_it():
    now = [0.0]
    meta: dict = {}
    events: list[str] = []
    hooks = agent._pace_hooks(agent.Pace(100, close_at=0.5, wrap_at=0.8), ("WebFetch",),
                              lambda: now[0], meta, events.append)
    pre, post = hooks["PreToolUse"][0].hooks[0], hooks["PostToolUse"][0].hooks[0]
    call = {"tool_name": "WebFetch", "tool_input": {"url": "https://www.rba.gov.au/speeches/x"}}
    assert asyncio.run(pre(call, "t1", {})) == {}
    tick = asyncio.run(post(call, "t1", {}))["hookSpecificOutput"]
    assert tick["hookEventName"] == "PostToolUse" and "of 2 min used" in tick["additionalContext"]
    now[0] = 60.0
    out = asyncio.run(pre(call, "t2", {}))["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny" and "Research is closed" in out["permissionDecisionReason"]
    assert meta == {"tools": 1, "refused": 1}
    assert any("rba.gov.au" in e for e in events)


# ------------------------------------------------------------ the run itself

class _Fake:
    """Stands in for ClaudeSDKClient: replays a script of messages per query,
    optionally stalling (the model thinking) until interrupted."""

    def __init__(self, turns, stall_first=False):
        self.turns = list(turns)
        self.stall_first = stall_first
        self.sent: list[str] = []
        self.interrupted = False
        self.queue: asyncio.Queue = asyncio.Queue()
        self.disconnected = False

    def __call__(self, options=None):
        self.options = options
        return self

    async def connect(self, prompt=None):
        return None

    async def query(self, prompt, session_id="default"):
        self.sent.append(prompt)
        turn = self.turns.pop(0)
        if self.stall_first and len(self.sent) == 1:
            self._stalled = turn                       # nothing until interrupted
            return
        for m in turn:
            await self.queue.put(m)

    async def interrupt(self):
        self.interrupted = True
        await self.queue.put(_result(None, is_error=True, subtype="error_during_execution", cost=0.5))

    async def receive_messages(self):
        while True:
            yield await self.queue.get()

    async def disconnect(self):
        self.disconnected = True


def _result(structured, is_error=False, subtype="success", cost=1.0, turns=3):
    from claude_agent_sdk import ResultMessage
    return ResultMessage(subtype=subtype, duration_ms=1000, duration_api_ms=900, is_error=is_error,
                         num_turns=turns, session_id="s", total_cost_usd=cost,
                         result=json.dumps(structured) if structured else None,
                         structured_output=structured)


def test_an_answer_before_the_wrap_comes_straight_back():
    fake = _Fake([[_result({"ok": 1})]])
    answer, err, meta = agent.research_structured(
        "p", "s", {"type": "object"}, timeout=5, pace=agent.Pace(5), client_cls=fake)
    assert err is None and json.loads(answer) == {"ok": 1}
    assert meta["wrapped"] is False and not fake.interrupted and fake.disconnected
    assert meta["cost_usd"] == pytest.approx(1.0)


def test_a_run_still_thinking_at_the_wrap_is_interrupted_and_asked_to_answer():
    fake = _Fake([[], [_result({"ok": "late"}, cost=0.25)]], stall_first=True)
    answer, err, meta = agent.research_structured(
        "p", "s", {"type": "object"}, timeout=2, pace=agent.Pace(2, close_at=0.1, wrap_at=0.2),
        client_cls=fake)
    assert err is None and json.loads(answer) == {"ok": "late"}
    assert fake.interrupted and meta["wrapped"] is True
    assert fake.sent[1] == agent.WRAP_UP
    assert meta["cost_usd"] == pytest.approx(0.75)            # both turns, summed


def test_no_answer_even_after_the_wrap_is_a_timeout_that_says_so():
    fake = _Fake([[], []], stall_first=True)
    answer, err, meta = agent.research_structured(
        "p", "s", {"type": "object"}, timeout=1, pace=agent.Pace(1, close_at=0.1, wrap_at=0.2),
        client_cls=fake)
    assert answer == "" and "did not finish" in err and "asked to wrap up" in err
    assert fake.disconnected


def test_an_in_band_auth_failure_is_the_sign_in_message():
    from claude_agent_sdk import AssistantMessage, TextBlock

    bad = AssistantMessage(content=[TextBlock("expired")], model="m", error="authentication_failed")
    fake = _Fake([[bad, _result(None, is_error=True, subtype="error_during_execution")]])
    _answer, err, _meta = agent.research_structured(
        "p", "s", {"type": "object"}, timeout=5, pace=agent.Pace(5), client_cls=fake)
    assert agent.needs_sign_in(err)


def test_many_paced_runs_go_in_parallel_and_report_each():
    fakes = iter([_Fake([[_result({"n": 1})]]), _Fake([[_result({"n": 2})]])])
    got = agent.research_structured_many(
        ["a", "b"], "s", {"type": "object"}, timeout=5, pace=agent.Pace(5),
        client_cls=lambda options=None: next(fakes)(options))
    assert [json.loads(a)["n"] for a, _e, _m in got] == [1, 2]
