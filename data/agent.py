"""Claude Agent SDK adapter -- runs Claude Code as a library, not the API.

The US module, without its Gmail send and inbox read (they need the claude.ai
Gmail connector and are not part of this app). What it keeps: one locked-down
option set for every run, a paced structured run (`Pace`) that tells the model
the time and asks for its answer before the run is killed, and several of
those at once (`research_structured_many`) for the Trade recs researchers."""

from __future__ import annotations

import asyncio
import sys
import time
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlparse

ALLOWED = ["WebSearch", "WebFetch"]
BLOCKED = ["Bash", "Write", "Edit", "NotebookEdit", "Read", "Glob", "Grep",
           "Task", "TodoWrite", "KillShell", "BashOutput"]

MAX_TURNS = 60

TIMEOUT_SECONDS = 420

MAX_CONCURRENCY = 4

#: Said to a paced run still working when its answer falls due.
WRAP_UP = ("Time is up. Make no more tool calls. Return your final answer now, in the "
           "required format, from what you have already found; leave out anything you "
           "could not confirm.")

#: How long an interrupted turn gets to report that it has stopped.
SETTLE_SECONDS = 30


SIGN_IN_MESSAGE = (
    "The Claude Code CLI is not signed in — its OAuth session has expired and "
    "there is no refresh token left to renew it. Open a terminal, run "
    "`claude`, sign in, then come back and search again. Retrying before that "
    "will fail the same way on every batch, whichever model is selected."
)


def _version(name: str) -> tuple[int, ...]:
    try:
        return tuple(int(x) for x in name.split("."))
    except ValueError:
        return ()


#: The oldest Claude Code the models offered here accept: Opus 5.5 refuses
#: anything before 2.1.280 ("claude_code_version_too_old").
MIN_VERSION = (2, 1, 280)


def _desktop_roots() -> list:
    """Where the Claude desktop app keeps its Claude Code copies.

    %APPDATA%\\Claude\\claude-code for a normal install. The Store (MSIX) build
    writes there only inside its own container: Windows puts the files under
    %LOCALAPPDATA%\\Packages\\Claude_<id>\\LocalCache\\Roaming, and a process
    started outside the app -- the launcher's server -- sees nothing at
    %APPDATA%. Late Oct 2026 builds moved them to
    %LOCALAPPDATA%\\Claude-Data\\claude_<id>\\claude-code. The app has moved
    them twice, so beyond the known places any `claude-code` folder one or
    two levels under %LOCALAPPDATA% or %APPDATA% is searched too (~0.2s)."""
    import os
    from pathlib import Path

    roots = []
    if appdata := os.environ.get("APPDATA"):
        roots.append(Path(appdata) / "Claude" / "claude-code")
    if local := os.environ.get("LOCALAPPDATA"):
        roots += sorted((Path(local) / "Packages").glob(
            "Claude_*/LocalCache/Roaming/Claude/claude-code"))
    for env in ("LOCALAPPDATA", "APPDATA"):
        if base := os.environ.get(env):
            roots += sorted((*Path(base).glob("*/claude-code"),
                             *Path(base).glob("*/*/claude-code")))
    seen, out = set(), []
    for r in roots:
        if str(r).lower() not in seen:
            seen.add(str(r).lower())
            out.append(r)
    return out


def _reported_version(exe: str) -> tuple[int, ...]:
    """What `<exe> --version` says ('2.1.63 (Claude Code)' -> (2, 1, 63)),
    or () when it cannot be asked. Kept per path and mtime: the same binary
    file says the same version, and an update changes the mtime."""
    import os
    import subprocess

    try:
        key = (exe, os.path.getmtime(exe))
    except OSError:
        return ()
    if key not in _VERSIONS:
        try:
            out = subprocess.run([exe, "--version"], capture_output=True, text=True,
                                 timeout=20).stdout
        except (OSError, subprocess.SubprocessError):
            return ()
        _VERSIONS[key] = _version((out.split() or [""])[0])
    return _VERSIONS[key]


_VERSIONS: dict[tuple[str, float], tuple[int, ...]] = {}


def cli_choice() -> tuple[str | None, tuple[int, ...]]:
    """The Claude Code binary to run and its version ((), unknown).

    `CLAUDE_CODE_CLI` in `.env` wins. Otherwise the newest of: the copies the
    Claude desktop app keeps (see `_desktop_roots`) under <version>\\ --
    directly, or (since 2.1.289) one level down in a <hash>\\ folder -- and
    the `claude` first on PATH. (None, ()) when there is none: the SDK's own."""
    import os
    import shutil
    from pathlib import Path

    explicit = os.environ.get("CLAUDE_CODE_CLI", "").strip()
    if explicit and Path(explicit).is_file():
        return explicit, _reported_version(explicit)
    found = [(v, str(p)) for base in _desktop_roots()
             for p in (*base.glob("*/claude.exe"), *base.glob("*/*/claude.exe"))
             if (v := _version(p.relative_to(base).parts[0]))]
    if on_path := shutil.which("claude"):
        found.append((_reported_version(on_path), on_path))
    if not found:
        return None, ()
    v, p = max(found, key=lambda f: f[0])
    return p, v


def cli_path() -> str | None:
    """The Claude Code binary to run, or None for the SDK's own choice."""
    return cli_choice()[0]


def needs_sign_in(message: str | None) -> bool:
    """Is this failure the one a sign-in actually fixes?"""
    return bool(message) and SIGN_IN_MESSAGE in message


def too_old_message(cli: str | None, version: tuple[int, ...]) -> str:
    have = ".".join(map(str, version))
    need = ".".join(map(str, MIN_VERSION))
    return (f"The newest Claude Code this app can find is {have} ({cli}); the models "
            f"here need {need} or newer. Run `claude update` in a terminal, update the "
            "Claude desktop app, or point CLAUDE_CODE_CLI in .env at a newer claude.exe.")


def available() -> tuple[bool, str]:
    """Whether a research run can start, and why not when it cannot: no SDK,
    or a Claude Code too old for the models -- said before a run starts,
    not after each of its searches has been refused."""
    try:
        import claude_agent_sdk  # noqa: F401
    except ImportError:
        return False, ("claude-agent-sdk is not installed. "
                       "Run: pip install claude-agent-sdk")
    cli, version = cli_choice()
    if version and version < MIN_VERSION:
        return False, too_old_message(cli, version)
    return True, ""


def _explain(said: str, cli: str | None = None) -> str:
    """A CLI error message, shortened and, where there is a known fix, said.
    A too-old CLI names the binary that ran: "the one the app found" left no
    way to tell a stale server from a lookup that failed."""
    if not said:
        return ""
    if "claude_code_version_too_old" in said or "does not support this model" in said:
        ran = cli or "the first `claude` on PATH (no newer desktop copy was found)"
        return ("This model needs a newer Claude Code than the one the app found "
                f"({ran}). Update the Claude desktop app or run `claude update`, or point "
                "CLAUDE_CODE_CLI in .env at a newer claude.exe.")
    return f"Claude Code reported: {said[:300]}"


class AgentFailure(Exception):
    """A failure the CLI reported in-band, already phrased for the user."""


FAILURES = {
    "authentication_failed": SIGN_IN_MESSAGE,
    "oauth_token_expired": SIGN_IN_MESSAGE,
}


def _options(system: str, model: str | None, effort: str | None, schema: dict | None,
             max_turns: int, tools: tuple[str, ...] | list[str] = tuple(ALLOWED),
             hooks: dict | None = None) -> Any:
    """One run's options. `tools` is the whole tool set, not a pre-approval:
    left open, the CLI hands a session reading untrusted web pages under
    bypassPermissions its 27 built-ins (PowerShell, Cron, RemoteTrigger...)
    and the user's claude.ai connectors (Gmail, Drive). `strict_mcp_config`
    with no servers shuts the connectors out."""
    from claude_agent_sdk import ClaudeAgentOptions

    cli = cli_path()
    print(f"[agent] Claude Code: {cli or 'first claude on PATH'}", file=sys.stderr, flush=True)
    return ClaudeAgentOptions(
        system_prompt=system,
        tools=list(tools),
        allowed_tools=list(tools),
        disallowed_tools=BLOCKED,
        strict_mcp_config=True,
        permission_mode="bypassPermissions",
        setting_sources=[],
        max_turns=max_turns,
        **({"cli_path": cli} if cli else {}),
        **({"model": model} if model else {}),
        **({"effort": effort} if effort else {}),
        **({"output_format": {"type": "json_schema", "schema": schema}} if schema else {}),
        **({"hooks": hooks} if hooks else {}),
    )


class _Said:
    """What a run has said so far: its answer, the first failure it reported,
    and what it cost. One reader for the one-shot and the paced run."""

    def __init__(self, cli: str | None, meta: dict) -> None:
        self.cli, self.meta = cli, meta
        self.answer, self.failure = "", ""

    def _note(self, reason: str) -> None:
        if not self.failure:
            self.failure = reason

    def take(self, message: Any, settling: bool = False) -> bool:
        """Read one message; True when it is the turn's result. `settling`:
        the turn was interrupted on purpose, so its error result is expected."""
        import json

        from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock

        if isinstance(message, AssistantMessage):
            text = "".join(b.text for b in message.content
                           if isinstance(b, TextBlock)).strip()
            code = getattr(message, "error", None)
            if code:
                # The CLI's own words where it gave any: an "unknown" code
                # carries the real reason (an unsupported model, a 400) in
                # the message text, which "reported: unknown" threw away.
                self._note(FAILURES.get(code) or _explain(text, self.cli)
                           or f"Claude Code reported: {code}.")
            elif text:
                self.answer = text
            return False
        if not isinstance(message, ResultMessage):
            return False
        if getattr(message, "is_error", False) and not settling:
            self._note("Claude Code ended with an error result.")
        result = getattr(message, "result", None)
        if isinstance(result, str) and result.strip():
            self.answer = result.strip()
        structured = getattr(message, "structured_output", None)
        if structured is not None:
            self.answer = json.dumps(structured)
        # Each turn reports its own cost and turns, not a running total.
        for key, value in (("cost_usd", getattr(message, "total_cost_usd", None)),
                           ("turns", getattr(message, "num_turns", None))):
            if value is not None:
                self.meta[key] = (self.meta.get(key) or 0) + value
        self.meta["seconds"] = (self.meta.get("seconds") or 0) + (
            getattr(message, "duration_ms", 0) or 0) / 1000
        return True


async def _run(prompt: str, system: str, model: str | None,
               effort: str | None = None, schema: dict | None = None,
               meta: dict | None = None, max_turns: int = MAX_TURNS) -> str:
    """One agent run. With `schema`, the CLI validates the final answer against
    it and hands it back as `structured_output`, returned here as JSON text so
    every caller parses one shape. `meta`, when given, collects the run's cost,
    turns and duration."""
    from claude_agent_sdk import query

    options = _options(system, model, effort, schema, max_turns)
    said = _Said(options.cli_path, meta if meta is not None else {})
    try:
        async for message in query(prompt=prompt, options=options):
            said.take(message)
    except Exception:                               # noqa: BLE001
        if said.failure:
            raise AgentFailure(said.failure) from None
        raise

    if said.failure:
        raise AgentFailure(said.failure)
    return said.answer


# ------------------------------------------------------------------ pacing

def _mins(seconds: float) -> str:
    return f"{seconds / 60:.0f}"


@dataclass(frozen=True)
class Pace:
    """A run's clock, shown to the model and enforced on it.

    Research tools close at `close_at` of the budget; at `wrap_at` a run with
    no answer yet is interrupted and told to answer; at the budget it is
    stopped. After every tool call the model is told the time, so it paces
    itself rather than being cut off mid-search with nothing to show."""
    seconds: float
    close_at: float = 0.6
    wrap_at: float = 0.85

    def __post_init__(self) -> None:
        if not 0 < self.close_at < self.wrap_at < 1:
            raise ValueError("a pace closes research before it asks for the answer")

    @property
    def close_s(self) -> float:
        return self.seconds * self.close_at

    @property
    def wrap_s(self) -> float:
        return self.seconds * self.wrap_at

    def _used(self, elapsed: float) -> str:
        return f"{_mins(elapsed)} of {_mins(self.seconds)} min used"

    def clock(self, elapsed: float) -> str:
        if elapsed >= self.close_s:
            return f"[clock] {self._used(elapsed)}. Research is closed; write your final answer now."
        return (f"[clock] {self._used(elapsed)}. Research closes at {_mins(self.close_s)} min; "
                f"your final answer is due by {_mins(self.wrap_s)} min.")

    def refusal(self, elapsed: float) -> str | None:
        """None while research is open; the reason handed back in place of a
        tool result once it has closed."""
        if elapsed < self.close_s:
            return None
        return (f"Research is closed: {self._used(elapsed)}. Make no more tool calls; "
                f"write your final answer now from what you have.")


def _describe(call: dict) -> str:
    """A tool call in a few words, for the progress line."""
    name, args = call.get("tool_name", ""), call.get("tool_input") or {}
    if name == "WebFetch":
        host = urlparse(str(args.get("url", ""))).netloc.lower()
        return f"reading {host[4:] if host.startswith('www.') else host}"
    if name == "WebSearch":
        return f"searching “{str(args.get('query', ''))[:60]}”"
    return name


def _pace_hooks(pace: Pace, tools: tuple[str, ...], elapsed: Callable[[], float],
                meta: dict, on_event: Callable[[str], None] | None) -> dict:
    """The clock after each research call and the gate before it. Matched on
    the research tools by name: the answer itself arrives through the
    StructuredOutput tool, which the gate must never refuse."""
    from claude_agent_sdk import HookMatcher

    async def gate(call: dict, _tool_use_id: str | None, _ctx: Any) -> dict:
        why = pace.refusal(elapsed())
        if why is None:
            meta["tools"] = meta.get("tools", 0) + 1
            if on_event:
                on_event(_describe(call))
            return {}
        meta["refused"] = meta.get("refused", 0) + 1
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                       "permissionDecision": "deny",
                                       "permissionDecisionReason": why}}

    async def tick(_call: dict, _tool_use_id: str | None, _ctx: Any) -> dict:
        return {"hookSpecificOutput": {"hookEventName": "PostToolUse",
                                       "additionalContext": pace.clock(elapsed())}}

    matcher = "|".join(tools)
    return {"PreToolUse": [HookMatcher(matcher=matcher, hooks=[gate])],
            "PostToolUse": [HookMatcher(matcher=matcher, hooks=[tick])]}


async def _paced(prompt: str, system: str, schema: dict, model: str | None,
                 effort: str | None, pace: Pace, max_turns: int, tools: tuple[str, ...],
                 meta: dict, on_event: Callable[[str], None] | None,
                 client_cls: Any = None) -> str:
    """One structured run on a clock (see `Pace`). Past the wrap point with no
    answer, the turn is interrupted and the model asked for its answer from
    what it has, in the same session -- so its research is not thrown away."""
    t0 = time.monotonic()

    def elapsed() -> float:
        return time.monotonic() - t0

    meta.update(wrapped=False, tools=0, refused=0)
    options = _options(system, model, effort, schema, max_turns, tools=tools,
                       hooks=_pace_hooks(pace, tools, elapsed, meta, on_event))
    if client_cls is None:
        from claude_agent_sdk import ClaudeSDKClient as client_cls
    client = client_cls(options=options)
    said = _Said(options.cli_path, meta)
    inbox: asyncio.Queue = asyncio.Queue()

    async def pump() -> None:
        # One reader for the whole session, so waiting with a deadline never
        # cancels the SDK's own message iterator.
        try:
            async for message in client.receive_messages():
                await inbox.put(message)
        except Exception as exc:                    # noqa: BLE001
            await inbox.put(exc)
        await inbox.put(None)

    async def until_result(deadline: float | None, settling: bool = False) -> bool:
        """True once the turn's result is in, False if `deadline` passes first."""
        while True:
            left = None if deadline is None else deadline - time.monotonic()
            if left is not None and left <= 0:
                return False
            try:
                message = await asyncio.wait_for(inbox.get(), left)
            except asyncio.TimeoutError:
                return False
            if message is None:
                raise AgentFailure(said.failure or "Claude Code closed the session "
                                                   "without an answer.")
            if isinstance(message, Exception):
                if said.failure:
                    raise AgentFailure(said.failure) from None
                raise message
            if said.take(message, settling=settling):
                return True

    await client.connect()
    reader = asyncio.create_task(pump())
    try:
        await client.query(prompt)
        if not await until_result(t0 + pace.wrap_s):
            meta["wrapped"] = True
            if on_event:
                on_event("asked to wrap up")
            await client.interrupt()
            await until_result(time.monotonic() + SETTLE_SECONDS, settling=True)
            await client.query(WRAP_UP)
            await until_result(None)               # the caller's timeout bounds this
    finally:
        reader.cancel()
        meta["seconds"] = round(elapsed())
        print(f"[agent] paced run: {meta['seconds']}s, {meta['tools']} tool calls, "
              f"{meta['refused']} refused, wrapped={meta['wrapped']}", file=sys.stderr, flush=True)
        try:
            await client.disconnect()
        except Exception:                           # noqa: BLE001
            pass
    if said.failure:
        raise AgentFailure(said.failure)
    return said.answer


def _late(timeout: float, meta: dict) -> str:
    span = f"{_mins(timeout)} minutes" if timeout >= 60 else f"{timeout:.0f} seconds"
    if meta.get("wrapped"):
        return (f"The research agent did not finish within {span}, even after it was "
                f"asked to wrap up and answer from what it had.")
    return f"The research agent did not finish within {span}."


def research_many(prompts: list[str], system: str | list[str] = "",
                  model: str | None = None,
                  timeout: int = TIMEOUT_SECONDS,
                  concurrency: int = MAX_CONCURRENCY,
                  on_progress: Callable[[int, int], None] | None = None
                  ) -> list[tuple[str, str | None]]:
    """Run several research tasks at once. One `(answer, error)` per prompt.
    `system` is one prompt for all, or a list with one per prompt."""
    ok, why = available()
    if not ok:
        return [("", why) for _ in prompts]
    if not prompts:
        return []
    systems = list(system) if isinstance(system, list) else [system] * len(prompts)

    async def gather() -> list[tuple[str, str | None]]:
        limit = asyncio.Semaphore(max(1, concurrency))

        async def one(p: str, sys_prompt: str) -> tuple[str, str | None]:
            async with limit:
                try:
                    return await asyncio.wait_for(
                        _run(p, sys_prompt, model), timeout=timeout), None
                except asyncio.TimeoutError:
                    return "", f"Timed out after {timeout}s."
                except AgentFailure as exc:
                    return "", str(exc)
                except Exception as exc:            # noqa: BLE001
                    return "", f"{type(exc).__name__}: {exc}"

        tasks = [asyncio.create_task(one(p, sp)) for p, sp in zip(prompts, systems)]
        reported = 0
        while tasks:
            _, pending = await asyncio.wait(tasks, timeout=0.5,
                                            return_when=asyncio.FIRST_COMPLETED)
            done_n = len(tasks) - len(pending)
            if on_progress and done_n != reported:
                reported = done_n
                on_progress(done_n, len(tasks))
            if not pending:
                break
        return [t.result() for t in tasks]

    try:
        return asyncio.run(gather())
    except Exception as exc:                        # noqa: BLE001
        return [("", f"{type(exc).__name__}: {exc}") for _ in prompts]


async def _paced_answer(prompt: str, system: str, schema: dict, model: str | None,
                        effort: str | None, timeout: float, max_turns: int, pace: Pace | None,
                        tools: tuple[str, ...], on_event: Callable[[str], None] | None,
                        client_cls: Any) -> tuple[str, str | None, dict]:
    meta: dict = {}
    try:
        answer = await asyncio.wait_for(
            _paced(prompt, system, schema, model, effort, pace or Pace(timeout), max_turns,
                   tools, meta, on_event, client_cls),
            timeout=timeout)
        return answer, None, meta
    except asyncio.TimeoutError:
        return "", _late(timeout, meta), meta
    except AgentFailure as exc:
        return "", str(exc), meta
    except Exception as exc:                        # noqa: BLE001
        return "", f"{type(exc).__name__}: {exc}", meta


def research_structured(prompt: str, system: str, schema: dict,
                        model: str | None = None, effort: str | None = None,
                        timeout: float = TIMEOUT_SECONDS, max_turns: int = MAX_TURNS,
                        pace: Pace | None = None, tools: tuple[str, ...] = tuple(ALLOWED),
                        on_event: Callable[[str], None] | None = None,
                        client_cls: Any = None) -> tuple[str, str | None, dict]:
    """One research task whose answer must match `schema`, run on a clock
    (`pace`, by default the standard one over `timeout`).

    Returns `(answer_json, error, meta)`; never raises. `meta` carries the
    run's cost in USD, its turns, its wall time, how many tool calls it made
    and had refused, and whether it had to be asked to wrap up. `on_event`
    hears each tool call in a few words, for a progress line."""
    ok, why = available()
    if not ok:
        return "", why, {}
    return asyncio.run(_paced_answer(prompt, system, schema, model, effort, timeout,
                                     max_turns, pace, tools, on_event, client_cls))


def research_structured_many(prompts: list[str], system: str, schema: dict,
                             model: str | None = None, effort: str | None = None,
                             timeout: float = TIMEOUT_SECONDS, max_turns: int = MAX_TURNS,
                             pace: Pace | None = None,
                             tools: tuple[str, ...] = tuple(ALLOWED),
                             on_progress: Callable[[int, int], None] | None = None,
                             client_cls: Any = None) -> list[tuple[str, str | None, dict]]:
    """Several `research_structured` tasks at once, on one clock. One
    `(answer_json, error, meta)` per prompt, in order; never raises."""
    ok, why = available()
    if not ok:
        return [("", why, {}) for _ in prompts]
    if not prompts:
        return []

    async def gather() -> list[tuple[str, str | None, dict]]:
        tasks = [asyncio.create_task(_paced_answer(
            p, system, schema, model, effort, timeout, max_turns, pace, tools, None, client_cls))
            for p in prompts]
        reported = 0
        while True:
            done, pending = await asyncio.wait(tasks, timeout=0.5,
                                               return_when=asyncio.FIRST_COMPLETED)
            if on_progress and len(done) != reported:
                reported = len(done)
                on_progress(reported, len(tasks))
            if not pending:
                return [t.result() for t in tasks]

    try:
        return asyncio.run(gather())
    except Exception as exc:                        # noqa: BLE001
        return [("", f"{type(exc).__name__}: {exc}", {}) for _ in prompts]


def research(prompt: str, system: str = "", model: str | None = None,
             timeout: int = TIMEOUT_SECONDS) -> tuple[str, str | None]:
    """Run one research task. Returns `(answer, error)`; never raises."""
    ok, why = available()
    if not ok:
        return "", why
    try:
        return asyncio.run(asyncio.wait_for(
            _run(prompt, system, model), timeout=timeout)), None
    except asyncio.TimeoutError:
        return "", f"The research agent did not finish within {timeout}s."
    except AgentFailure as exc:
        return "", str(exc)                 # already phrased for the user
    except Exception as exc:                        # noqa: BLE001
        return "", f"{type(exc).__name__}: {exc}"
