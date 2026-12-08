"""Trade ticket schema: the structured record the extractor must produce from a chat."""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator


class Status(str, Enum):
    """Whether a trade was done, cancelled, or only discussed."""

    DONE = "done"  # agreed by both sides and still standing at the end of the chat
    CANCELLED = "cancelled"  # agreed, then cancelled before the chat ended
    DISCUSSED = "discussed"  # prices talked about, nothing agreed


class Side(str, Enum):
    """Whether we buy or sell."""

    BUY = "buy"  # our desk buys
    SELL = "sell"  # our desk sells


class Structure(str, Enum):
    """Outright single month, or a spread between two months."""

    OUTRIGHT = "outright"
    SPREAD = "spread"  # calendar spread: buy = buy first leg, sell second leg


class Product(str, Enum):
    """Futures products the desk trades."""

    BRENT = "BRENT"
    WTI = "WTI"
    GASOIL = "GASOIL"
    TTF = "TTF"
    HH = "HH"


class Message(BaseModel):
    """One line of trader chat."""

    ts: str = Field(description="HH:MM:SS timestamp")
    speaker: str = Field(description="Chat handle of the sender")
    text: str


class Chat(BaseModel):
    """A chat between our trader and a broker or counterparty."""

    chat_id: str
    trade_date: str = Field(description="ISO date the chat took place")
    our_trader: str = Field(description="Handle of our desk's trader; side is from our perspective")
    messages: list[Message]


PLACEHOLDERS = frozenset({"null", "none", "n/a", "na", "unknown", "-", ""})


def blank_to_none(v: Any) -> Any:
    """Turn text a model writes for 'no value' ("null", "n/a", "") into a real empty value."""
    return None if isinstance(v, str) and v.strip().lower() in PLACEHOLDERS else v


class TradeTicket(BaseModel):
    """The trade read from a chat: what a ticket in the book needs."""

    _no_placeholders = field_validator("*", mode="before")(blank_to_none)

    status: Status
    side: Side | None = None
    product: Product | None = None
    structure: Structure | None = None
    tenor: str | None = Field(
        default=None,
        pattern=r"^(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\d{2}(/(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)\d{2})?$",
        description="Canonical tenor: MON + 2-digit year, e.g. FEB27; spreads as FEB27/MAR27",
    )
    volume_lots: float | None = Field(default=None, gt=0, description="Volume in exchange lots")
    price: float | None = Field(default=None, description="Agreed price; for spreads, first leg minus second leg")
    counterparty_trader: str | None = Field(default=None, description="Chat handle of the other side")
    counterparty: str | None = Field(
        default=None, description="Counterparty code from reference data; null if not found"
    )

    @model_validator(mode="after")
    def _consistent(self) -> TradeTicket:
        # Only a standing trade has terms. Cancelled or discussed chats carry status alone.
        if self.status != Status.DONE:
            for f in TERM_FIELDS:
                object.__setattr__(self, f, None)
            return self
        if self.tenor is not None and self.structure is not None:
            if ("/" in self.tenor) != (self.structure == Structure.SPREAD):
                raise ValueError(f"tenor {self.tenor} does not match structure {self.structure.value}")
        return self


TERM_FIELDS = ["side", "product", "structure", "tenor", "volume_lots", "price", "counterparty_trader", "counterparty"]

# Fields scored in the eval, for tickets whose true status is DONE.
SCORED_FIELDS = [
    "side",
    "product",
    "structure",
    "tenor",
    "volume_lots",
    "price",
    "counterparty_trader",
    "counterparty",
]
