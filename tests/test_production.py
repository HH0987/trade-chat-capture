"""Failure handling and provider compatibility, without calling a real model."""

import asyncio

import pytest

from tradechat import mcp_agent
from tradechat.mcp_agent import MCPAgent, check_model_config, run_many, usage_summary


class FlakyAgent(MCPAgent):
    """Fails in scripted ways instead of calling a model."""

    def __init__(self, script):
        super().__init__("test:none")
        self.script, self.calls = script, 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    async def run(self, content, item=""):
        self.calls += 1
        action = self.script.get(content, "ok")
        if action == "rate_limit_once" and self.calls == 1:
            raise RuntimeError("429 RESOURCE_EXHAUSTED: rate limit, retry shortly")
        if action == "daily":
            raise RuntimeError("429 RESOURCE_EXHAUSTED quota GenerateRequestsPerDayPerProjectPerModel")
        if action == "boom":
            raise ValueError("bad output")
        return content.upper(), {
            "tool_calls": ["x"],
            "model_calls": 2,
            "input_tokens": 100,
            "output_tokens": 10,
            "seconds": 1.0,
        }


def test_rate_limit_is_retried(monkeypatch):
    monkeypatch.setenv("TRADECHAT_RETRY_WAIT", "0")
    agent = FlakyAgent({"a": "rate_limit_once"})
    out = asyncio.run(run_many(agent, ["a"], concurrency=1))
    assert out[0][0] == "A" and agent.calls == 2


def test_daily_quota_stops_batch_cleanly(monkeypatch):
    monkeypatch.setenv("TRADECHAT_RETRY_WAIT", "0")
    out = asyncio.run(run_many(FlakyAgent({"b": "daily"}), ["a", "b", "c", "d"], concurrency=1))
    assert out[0][0] == "A"
    assert out[1][1]["error"].startswith("quota")
    assert all(m["error"] == "skipped: daily quota" for _, m in out[2:])
    u = usage_summary([m for _, m in out])
    assert (u["completed"], u["failed"], u["skipped_quota"], u["input_tokens"]) == (1, 3, 2, 100)


def test_other_errors_fail_one_item_only():
    out = asyncio.run(run_many(FlakyAgent({"b": "boom"}), ["a", "b", "c"], concurrency=2))
    assert [x for x, _ in out] == ["A", None, "C"] and "ValueError" in out[1][1]["error"]


def test_missing_key_fails_fast(monkeypatch):
    for k in ("GOOGLE_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(RuntimeError, match="GOOGLE_API_KEY"):
        check_model_config("google_genai:gemini-flash-latest")
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    check_model_config("google_genai:gemini-flash-latest")
    import os

    assert os.environ["GOOGLE_API_KEY"] == "x"


def test_all_schemas_reach_gemini_intact():
    """Gemini's schema format drops some JSON Schema features silently; every nested object must survive."""
    from langchain_google_genai._function_utils import convert_to_genai_function_declarations

    from tradechat.ask import BookAnswer
    from tradechat.physical.schema import PhysicalExtraction
    from tradechat.schema import TradeTicket

    def walk(schema, path=""):
        t = str(schema.type)
        if "OBJECT" in t:
            assert schema.properties, f"object with no properties at {path}"
            for k, v in schema.properties.items():
                walk(v, f"{path}.{k}")
        if "ARRAY" in t:
            walk(schema.items, f"{path}[]")

    for model in (TradeTicket, BookAnswer, PhysicalExtraction):
        fd = convert_to_genai_function_declarations([model])[0].function_declarations[0]
        walk(fd.parameters, model.__name__)
    fd = convert_to_genai_function_declarations([PhysicalExtraction])[0].function_declarations[0]
    window = fd.parameters.properties["deal"].properties["price"].properties["window"]
    assert "OBJECT" in str(window.type) and window.properties["kind"].enum


def test_rate_limiter_is_shared(monkeypatch):
    monkeypatch.setenv("TRADECHAT_RPM", "10")
    monkeypatch.setenv("GOOGLE_API_KEY", "x")
    a, b = (
        mcp_agent.make_llm("google_genai:gemini-flash-latest"),
        mcp_agent.make_llm("google_genai:gemini-flash-latest"),
    )
    assert a.rate_limiter is b.rate_limiter is not None


def test_inline_retry_loop_is_bounded_when_database_is_broken(tmp_path):
    """An error before the job's attempt counter moves must not spin forever."""
    from tradechat.store import TradeStore
    from tradechat.worker import process_job_with_retries

    broken = TradeStore(f"sqlite:///{tmp_path}/empty.db")  # no tables
    assert asyncio.run(asyncio.wait_for(process_job_with_retries("job-x", broken), 10)) is None
