"""One way to call the model, used by every reader in the system.

Each extraction is one model call: the reference data the model needs is in the prompt, the
model quotes what the text says under a typed schema, and plain code does the conversions.
There is no tool loop and no tool server for extraction, so a chat costs one request (two if
the answer doesn't fit the schema and has to be redone). The book Q&A agent is the one place
the model calls tools, and those are plain Python functions in this process.

What this module does once, for all of them:
- Builds the model: temperature 0, per-call timeout, thinking budget.
- Takes a token from the shared rate limiter before every request (Redis when configured).
- Retries an item on rate limits and transient provider errors, with backoff; a daily-quota
  error stops the batch cleanly instead of failing every remaining item.
- Caps each item's time and the Q&A agent's number of requests.
- Records usage per item (requests, tokens, tool calls, seconds). Pydantic AI traces each run
  and model call itself (OpenTelemetry gen_ai spans), so there is no tracing code here.

    reader = Reader(SYSTEM_PROMPT, TradeTicket)
    ticket, meta = await reader.run(text)
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Callable, Sequence
from typing import Any

from pydantic_ai import Agent, UsageLimits, capture_run_messages
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models import ModelRequestParameters
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings

from .coordination import rate_limiter
from .settings import settings

DEFAULT_MODEL = settings().model
log = logging.getLogger("tradechat.llm")

KEY_FOR_PROVIDER = {
    "google_genai": ("GOOGLE_API_KEY", "GEMINI_API_KEY"),
    "google-gla": ("GOOGLE_API_KEY", "GEMINI_API_KEY"),
    "anthropic": ("ANTHROPIC_API_KEY",),
    "openai": ("OPENAI_API_KEY",),
}
TRANSIENT = ("503", "500", "unavailable", "overloaded", "internal error", "deadline", "timed out")


def setup_logging() -> None:
    """Configure logging (kept here so eval scripts need one import)."""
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
    if keys and "GOOGLE_API_KEY" in keys and not os.environ.get("GOOGLE_API_KEY") and os.environ.get("GEMINI_API_KEY"):
        os.environ["GOOGLE_API_KEY"] = os.environ["GEMINI_API_KEY"]


def _is_rate_limit(e: Exception) -> bool:
    s = f"{type(e).__name__} {e}".lower()
    return any(k in s for k in ("429", "resource_exhausted", "rate limit", "ratelimit", "quota"))


def _is_daily_quota(e: Exception) -> bool:
    s = str(e).lower()
    # Gemini's free tier says "You exceeded your current quota, please check your plan" when the
    # day's allowance is gone; retrying that only burns time until the reset.
    keys = (
        "perday",
        "per day",
        "per_day",
        "requests per day",
        "daily",
        "exceeded your current quota",
        "check your plan",
    )
    return any(k in s for k in keys)


def _is_transient(e: Exception) -> bool:
    s = f"{type(e).__name__} {e}".lower()
    return any(k in s for k in TRANSIENT)


def provider_model(name: str) -> Any:
    """Turn our model name ("google_genai:gemini-...") into a Pydantic AI model."""
    provider, _, model = name.partition(":")
    if provider != "google_genai":
        return name  # Pydantic AI's own names ("openai:gpt-4o", "anthropic:...") pass straight through
    from pydantic_ai.models.google import GoogleModel
    from pydantic_ai.providers.google import GoogleProvider

    check_model_config(name)  # clear error if the key is missing; maps GEMINI_API_KEY
    return GoogleModel(model, provider=GoogleProvider(api_key=os.environ["GOOGLE_API_KEY"]))


class RateLimited(WrapperModel):
    """The model, taking a token from the shared limiter before every request."""

    def __init__(self, wrapped: Any, limiter_key: str, rpm: float):
        super().__init__(wrapped)
        self._limiter = rate_limiter(limiter_key, rpm)

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        """Wait for a token, then make the request."""
        await self._limiter.aacquire()
        return await super().request(messages, model_settings, model_request_parameters)


def model_settings(model: str) -> ModelSettings:
    """Temperature 0 and the per-call timeout; Gemini also gets the thinking budget."""
    cfg = settings()
    s: dict[str, Any] = {"temperature": 0, "timeout": cfg.timeout}
    if model.startswith("google_genai:") and cfg.thinking_budget is not None:
        s["google_thinking_config"] = {"thinking_budget": cfg.thinking_budget}
    return s  # type: ignore[return-value]


def build_model(name: str) -> Any:
    """Build the provider model, rate-limited when TRADECHAT_RPM is set."""
    model = provider_model(name)
    rpm = settings().rpm
    return RateLimited(model, name, rpm) if rpm > 0 and not isinstance(model, str) else model


class Reader[T]:
    """Reads one text into T with a single model call (plus a re-ask if the answer doesn't fit T).

    Pass ``model`` to swap in a test model; ``tools`` only for the Q&A agent.
    """

    def __init__(
        self,
        instructions: str,
        output_type: type[T],
        model_name: str = DEFAULT_MODEL,
        model: Any = None,
        tools: Sequence[Callable[..., Any]] = (),
    ):
        self.model_name = model_name
        self.output_type = output_type
        self.max_requests = settings().max_steps
        self._agent: Agent[None, T] = Agent(
            model if model is not None else build_model(model_name),
            output_type=output_type,
            instructions=instructions,
            model_settings=model_settings(model_name),
            tools=list(tools),
            retries=2,
            name=type(self).__name__,
        )

    @property
    def actor(self) -> str:
        """Who to record as the author of what this reader writes."""
        return f"agent:{self.model_name}"

    async def run(self, content: str, item: str = "") -> tuple[T, dict[str, Any]]:
        """One item. Returns (result, meta: requests, tool_calls, tokens, seconds).

        The whole item is bounded by TRADECHAT_ITEM_TIMEOUT seconds, on top of the per-call timeout.
        """
        t0 = time.monotonic()
        with capture_run_messages() as messages:  # Pydantic AI traces the run itself (invoke_agent, chat)
            try:
                res = await asyncio.wait_for(
                    self._agent.run(content, usage_limits=UsageLimits(request_limit=self.max_requests)),
                    timeout=settings().item_timeout,
                )
            except BaseException as e:
                setattr(e, "trace", _trace(messages))  # noqa: B010 - run_many reports where it stopped
                raise
        usage = res.usage() if callable(res.usage) else res.usage
        return res.output, {
            "model_calls": usage.requests,
            "tool_calls": [p.tool_name for p in _parts(res.all_messages()) if p.tool_name != "final_result"],
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "seconds": round(time.monotonic() - t0, 2),
        }


def _parts(messages: list[ModelMessage]) -> list[ToolCallPart]:
    return [p for m in messages if isinstance(m, ModelResponse) for p in m.parts if isinstance(p, ToolCallPart)]


def _trace(messages: list[ModelMessage]) -> list[str]:
    """List what the model asked for before the item failed, for the error report."""
    return [f"{p.tool_name}({str(p.args)[:120]})" for p in _parts(messages)][-30:]


async def run_many[T](
    reader: Reader[T], contents: list[str], concurrency: int | None = None, attempts: int = 4
) -> list[tuple[T | None, dict[str, Any]]]:
    """Run a batch. Each failed item returns (None, {"error": ...}).

    Rate-limit and transient errors are retried with backoff. If the daily quota runs out, the
    remaining items return {"error": "skipped: daily quota"} so the caller can score what did complete.
    """
    sem = asyncio.Semaphore(concurrency or settings().concurrency)
    stop = asyncio.Event()

    async def one(i: int, c: str) -> tuple[T | None, dict[str, Any]]:
        async with sem:
            for attempt in range(attempts):
                if stop.is_set():
                    return None, {"error": "skipped: daily quota"}
                try:
                    out = await reader.run(c, item=f"[item {i}]")
                    log.info("[item %d] done in %.1fs", i, out[1]["seconds"])
                    return out
                except TimeoutError:
                    log.warning("[item %d] timed out", i)
                    return None, {"error": "TimeoutError: item exceeded TRADECHAT_ITEM_TIMEOUT"}
                except Exception as e:  # noqa: BLE001 - one bad item must not sink the batch
                    if _is_rate_limit(e) and _is_daily_quota(e):
                        stop.set()
                        log.warning("daily quota exhausted at item %d: %s", i, str(e)[:200])
                        return None, {"error": f"quota: {str(e)[:300]}"}
                    if (_is_rate_limit(e) or _is_transient(e)) and attempt < attempts - 1:
                        wait = settings().retry_wait * (attempt + 1)
                        log.warning("item %d: %s, retrying in %ds", i, type(e).__name__, wait)
                        await asyncio.sleep(wait)
                        continue
                    log.warning("item %d failed: %s", i, str(e)[:300])
                    return None, {"error": f"{type(e).__name__}: {str(e)[:500]}", "trace": getattr(e, "trace", [])}
            return None, {"error": "no attempts made"}  # only reached if attempts < 1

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
