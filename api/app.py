"""HTTP API: POST a chat, get back a trade ticket and the desk's validation flags.

Local:   uvicorn api.app:app --reload
Lambda:  handler = api.app.handler (container image, see infra/template.yaml)

Set API_TOKEN to require an x-api-token header (do this before exposing it; every agent
call spends model tokens).
"""
from __future__ import annotations

import os
from typing import Literal

from fastapi import FastAPI, Header, HTTPException
from mangum import Mangum
from pydantic import BaseModel

from tradechat import baseline
from tradechat.schema import Chat, TradeTicket
from tradechat.validate import validate

app = FastAPI(title="Trade chat capture", version="0.1.0")
_agent = None


class ExtractResponse(BaseModel):
    engine: str
    ticket: TradeTicket
    flags: list[dict]
    needs_review: bool
    tool_calls: list[str] = []


def _check_token(token: str | None) -> None:
    expected = os.environ.get("API_TOKEN")
    if expected and token != expected:
        raise HTTPException(status_code=401, detail="bad or missing x-api-token")


@app.get("/health")
def health() -> dict:
    return {"ok": True}


@app.post("/extract", response_model=ExtractResponse)
async def extract(
    chat: Chat,
    engine: Literal["agent", "baseline"] = "agent",
    x_api_token: str | None = Header(default=None),
) -> ExtractResponse:
    _check_token(x_api_token)
    meta: dict = {}
    if engine == "baseline":
        ticket = baseline.extract(chat)
    else:
        global _agent
        if _agent is None:
            from tradechat.agent import TicketAgent
            _agent = TicketAgent()
        try:
            ticket, meta = await _agent.extract(chat)
        except Exception as e:
            raise HTTPException(status_code=502, detail=f"agent failed: {type(e).__name__}: {e}")
    flags = validate(ticket)
    return ExtractResponse(engine=engine, ticket=ticket, flags=flags,
                           needs_review=bool(flags), tool_calls=meta.get("tool_calls", []))


handler = Mangum(app, lifespan="off")
