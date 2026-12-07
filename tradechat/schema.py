"""Trade ticket schema: the structured record the extractor must produce from a chat."""
from __future__ import annotations

from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


class Status(str, Enum):
    DONE = "done"            # agreed by both sides and still standing at the end of the chat
    CANCELLED = "cancelled"  # agreed, then cancelled before the chat ended
    DISCUSSED = "discussed"  # prices talked about, nothing agreed


class Side(str, Enum):
    BUY = "buy"    # our desk buys
    SELL = "sell"  # our desk sells


class Structure(str, Enum):
    OUTRIGHT = "outright"
    SPREAD = "spread"  # calendar spread: buy = buy first leg, sell second leg


class Product(str, Enum):
    BRENT = "BRENT"
    WTI = "WTI"
    GASOIL = "GASOIL"
    TTF = "TTF"
    HH = "HH"


class Message(BaseModel):
    ts: str = Field(description="HH:MM:SS timestamp")
    speaker: str = Field(description="Chat handle of the sender")
    text: str


class Chat(BaseModel):
    chat_id: str
    trade_date: str = Field(description="ISO date the chat took place")
    our_trader: str = Field(description="Handle of our desk's trader; side is from our perspective")
    messages: list[Message]


class TradeTicket(BaseModel):
    status: Status
    side: Optional[Side] = None
    product: Optional[Product] = None
    structure: Optional[Structure] = None
    tenor: Optional[str] = Field(
        default=None,
        description="Canonical tenor: MON + 2-digit year, e.g. FEB27; spreads as FEB27/MAR27",
    )
    volume_lots: Optional[float] = Field(default=None, description="Volume in exchange lots")
    price: Optional[float] = Field(
        default=None, description="Agreed price; for spreads, first leg minus second leg"
    )
    counterparty_trader: Optional[str] = Field(default=None, description="Chat handle of the other side")
    counterparty: Optional[str] = Field(
        default=None, description="Counterparty code from reference data; null if not found"
    )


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
