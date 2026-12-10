"""Shared plumbing for agents that get their tools from one MCP server.

Production concerns handled here, once, for all three agents:
- One MCP session per run (the adapter's default starts a server process per tool call).
- Rate limiting to the provider's quota (TRADECHAT_RPM requests per minute).
- Retries: the provider client retries transient errors; on top of that each item is retried
  with backoff on rate-limit errors, and a daily-quota error stops the batch cleanly instead
  of failing every remaining item.
- Timeouts per model call (TRADECHAT_TIMEOUT) and a cap on agent steps (TRADECHAT_MAX_STEPS),
  so one confused conversation can't loop or hang.
- Usage per item: tool calls, input/output tokens, model calls, seconds.
- Fails fast with a clear message if the provider's API key isn't set.

    async with TicketAgent() as agent:          # one MCP server process for the whole batch
        ticket, meta = await agent.extract(chat)
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any, Self
from uuid import UUID

from langchain.agents import create_agent
from langchain.agents.structured_output import ToolStrategy
from langchain.chat_models import init_chat_model
from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langchain_core.outputs import LLMResult
from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools
from opentelemetry.trace import Span

from . import telemetry
from .coordination import rate_limiter
from .settings import settings

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODEL = settings().model
log = logging.getLogger("tradechat.agent")

KEY_FOR_PROVIDER = {
    "google_genai": ("GOOGLE_API_KEY", "GEMINI_API_KEY"),
    "anthropic": ("ANTHROPIC_API_KEY",),
    "openai": ("OPENAI_API_KEY",),
}


class CallLogger(AsyncCallbackHandler):
    """Logs every model and tool call with timing, so a slow or stuck run can be diagnosed from CI logs."""

    def __init__(self, item: str = "", model: str = ""):
        self.item = item
        self.model = model
        self.t: dict[Any, float] = {}
        self.trace: list[str] = []  # compact record, attached to the error if the item fails
        self.spans: dict[Any, Span] = {}  # OpenTelemetry span per model or tool call

    def _start(self, run_id: UUID, name: str, **attributes: Any) -> None:
        self.spans[run_id] = telemetry.tracer.start_span(name)
        telemetry.set_attributes(self.spans[run_id], **attributes)

    def _end(self, run_id: UUID, error: BaseException | None = None, /, **attributes: Any) -> None:
        s = self.spans.pop(run_id, None)
        if s is not None:
            telemetry.set_attributes(s, **attributes)
            if error is not None:
                telemetry.mark_error(s, error)
            s.end()

    async def on_chat_model_start(
        self, serialized: dict[str, Any], messages: list[list[BaseMessage]], *, run_id: UUID, **kw: Any
    ) -> None:
        """Start the clock (and a span) on a model call."""
        self.t[run_id] = time.monotonic()
        provider, _, model = self.model.partition(":")
        self._start(
            run_id,
            f"chat {model or self.model}",
            **{"gen_ai.operation.name": "chat", "gen_ai.provider.name": provider, "gen_ai.request.model": model},
        )
        log.info("%s model call start (%d messages)", self.item, len(messages[0]) if messages else 0)

    async def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kw: Any) -> None:
        """Log how long the model call took, its tokens, and which tools it chose."""
        dt = time.monotonic() - self.t.pop(run_id, time.monotonic())
        try:
            msg = getattr(response.generations[0][0], "message", None)
        except IndexError:
            msg = None
        usage: dict[str, Any] = dict(getattr(msg, "usage_metadata", None) or {})
        calls = [tc["name"] for tc in (getattr(msg, "tool_calls", None) or [])]
        self.trace.append(f"model {dt:.1f}s -> {calls or 'text'}")
        self._end(
            run_id,
            None,
            **{
                "gen_ai.usage.input_tokens": usage.get("input_tokens"),
                "gen_ai.usage.output_tokens": usage.get("output_tokens"),
                "tradechat.tools_chosen": calls or None,
            },
        )
        log.info(
            "%s model call done %.1fs tokens in/out %s/%s -> %s",
            self.item,
            dt,
            usage.get("input_tokens"),
            usage.get("output_tokens"),
            calls or "text",
        )

    async def on_llm_error(self, error: BaseException, *, run_id: UUID, **kw: Any) -> None:
        """Log a failed model call."""
        dt = time.monotonic() - self.t.pop(run_id, time.monotonic())
        self._end(run_id, error)
        log.warning("%s model call FAILED after %.1fs: %s", self.item, dt, str(error)[:300])

    async def on_tool_start(self, serialized: dict[str, Any], input_str: str, *, run_id: UUID, **kw: Any) -> None:
        """Start the clock (and a span) on a tool call and record it in the trace."""
        self.t[run_id] = time.monotonic()
        name = (serialized or {}).get("name")
        self._start(
            run_id, f"execute_tool {name}", **{"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": name}
        )
        self.trace.append(f"tool {(serialized or {}).get('name')}({str(input_str)[:80]})")
        log.info("%s tool %s(%s)", self.item, (serialized or {}).get("name"), str(input_str)[:120])

    async def on_tool_end(self, output: Any, *, run_id: UUID, **kw: Any) -> None:
        """Log how long the tool call took."""
        self._end(run_id)
        log.info("%s tool done %.2fs", self.item, time.monotonic() - self.t.pop(run_id, time.monotonic()))

    async def on_tool_error(self, error: BaseException, *, run_id: UUID, **kw: Any) -> None:
        """Log a failed tool call and record it in the trace."""
        self.trace.append(f"tool error: {str(error)[:120]}")
        self._end(run_id, error)
        log.warning("%s tool FAILED: %s", self.item, str(error)[:300])


def setup_logging() -> None:
    """Configure logging (kept here so agent scripts need one import)."""
    from .logs import setup_logging as _setup

    _setup()


class QuotaExhausted(RuntimeError):
    """The provider's daily quota is used up; retrying today won't help."""


def check_model_config(model: str) -> None:
    """Fail early with a clear message if the model's API key is not set."""
    provider = model.split(":", 1)[0]
    keys = KEY_FOR_PROVIDER.get(provider)
    if keys and not any(os.environ.get(k) for k in keys):
        raise RuntimeError(f"model {model!r} needs one of {', '.join(keys)} set in the environment")
    if provider == "google_genai" and not os.environ.get("GOOGLE_API_KEY") and os.environ.get("GEMINI_API_KEY"):
        os.environ["GOOGLE_API_KEY"] = os.environ["GEMINI_API_KEY"]


def make_llm(model: str) -> BaseChatModel:
    """Build the chat model with temperature 0, timeouts, retries and the shared rate limiter."""
    check_model_config(model)
    cfg = settings()
    rpm = cfg.rpm
    kw: dict[str, Any] = {
        "temperature": 0,
        "max_retries": cfg.max_retries,
        "timeout": cfg.timeout,
    }
    if model.startswith("google_genai:") and cfg.thinking_budget is not None:
        kw["thinking_budget"] = cfg.thinking_budget
    if rpm > 0:
        kw["rate_limiter"] = rate_limiter(model, rpm)  # shared across workers when Redis is set
    llm: BaseChatModel = init_chat_model(model, **kw)
    return llm


def stdio_client(name: str, module: str, extra_env: dict[str, Any] | None = None) -> MultiServerMCPClient:
    """MCP client that starts the given server module as a subprocess over stdio."""
    return MultiServerMCPClient(
        {
            name: {
                "transport": "stdio",
                "command": sys.executable,
                "args": ["-m", module],
                "cwd": str(ROOT),
                "env": {**os.environ, "PYTHONPATH": str(ROOT), **(extra_env or {})},
            }
        }
    )


def _is_rate_limit(e: Exception) -> bool:
    s = f"{type(e).__name__} {e}".lower()
    return any(k in s for k in ("429", "resource_exhausted", "rate limit", "ratelimit", "quota"))


def _is_daily_quota(e: Exception) -> bool:
    s = str(e).lower()
    return any(k in s for k in ("perday", "per day", "per_day", "requests per day", "daily"))


class MCPAgent[T]:
    """Base for the agents: a LangChain agent over one persistent MCP session, returning type T."""

    server_name: str
    system_prompt: str
    response_format: type[T]

    def __init__(self, model: str = DEFAULT_MODEL):
        self.model_name = model
        self._stack: AsyncExitStack | None = None
        self._agent: Any = None  # the compiled LangGraph agent
        self.max_steps = settings().max_steps

    def client(self) -> MultiServerMCPClient:
        """Return the MCP client for this agent's server. Subclasses provide it."""
        raise NotImplementedError

    def build(self, tools: list[BaseTool]) -> Any:
        """Make the agent graph. Override to swap in a different model (tests use a scripted one).

        ToolStrategy returns the structured answer as a final tool call, which works the same
        on every provider that supports tool calling.
        """
        return create_agent(
            make_llm(self.model_name),
            tools,
            system_prompt=self.system_prompt,
            response_format=ToolStrategy(self.response_format),
        )

    @property
    def actor(self) -> str:
        """Who to record as the author of what this agent writes."""
        return f"agent:{self.model_name}"

    async def __aenter__(self) -> Self:
        """Open the MCP session and build the agent with its tools."""
        self._stack = AsyncExitStack()
        session = await self._stack.enter_async_context(self.client().session(self.server_name))
        self._agent = self.build(await load_mcp_tools(session))
        return self

    async def __aexit__(self, *exc: object) -> None:
        """Close the MCP session."""
        if self._stack is not None:
            await self._stack.aclose()
        self._stack, self._agent = None, None

    async def run(self, content: str, item: str = "") -> tuple[T, dict[str, Any]]:
        """One item. Returns (structured result, meta: tool_calls, tokens, model_calls, seconds).

        The whole item is bounded by TRADECHAT_ITEM_TIMEOUT seconds, on top of the per-call timeout.
        """
        if self._agent is None:
            async with self:
                return await self.run(content, item)
        t0 = time.monotonic()
        cb = CallLogger(item, self.model_name)
        with telemetry.span(
            f"invoke_agent {type(self).__name__}",
            **{
                "gen_ai.operation.name": "invoke_agent",
                "gen_ai.agent.name": type(self).__name__,
                "tradechat.item": item,
            },
        ) as agent_span:
            try:
                res = await asyncio.wait_for(
                    self._agent.ainvoke(
                        {"messages": [{"role": "user", "content": content}]},
                        config={"recursion_limit": self.max_steps, "callbacks": [cb]},
                    ),
                    timeout=settings().item_timeout,
                )
            except BaseException as e:
                # Attach the call trace so run_many can report where the item got stuck.
                setattr(e, "trace", cb.trace[-30:])  # noqa: B010
                raise
            meta: dict[str, Any] = {"tool_calls": [], "model_calls": 0, "input_tokens": 0, "output_tokens": 0}
            for m in res["messages"]:
                meta["tool_calls"] += [tc["name"] for tc in (getattr(m, "tool_calls", None) or [])]
                u = getattr(m, "usage_metadata", None)
                if u:
                    meta["model_calls"] += 1
                    meta["input_tokens"] += u.get("input_tokens", 0)
                    meta["output_tokens"] += u.get("output_tokens", 0)
            meta["seconds"] = round(time.monotonic() - t0, 2)
            telemetry.set_attributes(
                agent_span,
                **{
                    "tradechat.model_calls": meta["model_calls"],
                    "gen_ai.usage.input_tokens": meta["input_tokens"],
                    "gen_ai.usage.output_tokens": meta["output_tokens"],
                },
            )
            if res.get("structured_response") is None:
                raise RuntimeError("agent finished without a structured answer")
            return res["structured_response"], meta


async def run_many[T](
    agent: MCPAgent[T], contents: list[str], concurrency: int | None = None, attempts: int = 3
) -> list[tuple[T | None, dict[str, Any]]]:
    """Run a batch over one shared MCP session.

    Each failed item returns (None, {"error": ...}). Rate-limit errors are retried with backoff.
    If the daily quota runs out, the remaining items return {"error": "skipped: daily quota"}
    so the caller can score what did complete.
    """
    concurrency = concurrency or settings().concurrency
    sem = asyncio.Semaphore(concurrency)
    stop = asyncio.Event()

    async def one(i: int, c: str) -> tuple[T | None, dict[str, Any]]:
        async with sem:
            for attempt in range(attempts):
                if stop.is_set():
                    return None, {"error": "skipped: daily quota"}
                try:
                    t0 = time.monotonic()
                    out = await agent.run(c, item=f"[item {i}]")
                    log.info("[item %d] done in %.1fs", i, time.monotonic() - t0)
                    return out
                except TimeoutError:
                    log.warning("[item %d] timed out", i)
                    return None, {"error": "TimeoutError: item exceeded TRADECHAT_ITEM_TIMEOUT"}
                except Exception as e:  # noqa: BLE001 - one bad item must not sink the batch
                    if _is_rate_limit(e) and _is_daily_quota(e):
                        stop.set()
                        log.warning("daily quota exhausted at item %d: %s", i, str(e)[:200])
                        return None, {"error": f"quota: {str(e)[:300]}"}
                    if _is_rate_limit(e) and attempt < attempts - 1:
                        wait = settings().retry_wait * (attempt + 1)
                        log.warning("rate limited on item %d, retrying in %ds", i, wait)
                        await asyncio.sleep(wait)
                        continue
                    log.warning("item %d failed: %s", i, str(e)[:300])
                    return None, {"error": f"{type(e).__name__}: {str(e)[:500]}", "trace": getattr(e, "trace", [])}
            return None, {"error": "no attempts made"}  # only reached if attempts < 1

    async with agent:
        return list(await asyncio.gather(*(one(i, c) for i, c in enumerate(contents))))


def usage_summary(metas: list[dict[str, Any]]) -> dict[str, Any]:
    """Totals across a batch: items done and failed, model calls, tokens, time."""
    done = [m for m in metas if "error" not in m]
    errors = [m["error"] for m in metas if "error" in m]
    return {
        "completed": len(done),
        "failed": len(errors),
        "skipped_quota": sum(e.startswith("skipped") for e in errors),
        "model_calls": sum(m.get("model_calls", 0) for m in done),
        "input_tokens": sum(m.get("input_tokens", 0) for m in done),
        "output_tokens": sum(m.get("output_tokens", 0) for m in done),
        "avg_seconds": round(sum(m.get("seconds", 0) for m in done) / max(len(done), 1), 2),
        "error_samples": errors[:5],
    }
