"""Mint a dev/test JWT signed with TRADECHAT_JWT_SECRET (auth_mode=hs256).

Not for production, where tokens come from your identity provider.

    TRADECHAT_JWT_SECRET=... python scripts/mint_token.py --sub alice --roles middle_office
    TRADECHAT_JWT_SECRET=... python scripts/mint_token.py --sub jfox --roles trader --chat-handle jfox
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import jwt

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tradechat.settings import settings  # noqa: E402


def mint(sub: str, roles: list[str], chat_handle: str | None = None, ttl: int = 3600, secret: str | None = None) -> str:
    """Sign a development JWT with the given subject, roles and chat handle."""
    cfg = settings()
    claims = {"sub": sub, "roles": roles, "aud": cfg.jwt_audience, "exp": int(time.time()) + ttl}
    if cfg.jwt_issuer:
        claims["iss"] = cfg.jwt_issuer
    if chat_handle:
        claims["chat_handle"] = chat_handle
    return jwt.encode(claims, secret or cfg.jwt_secret, algorithm="HS256")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--sub", required=True)
    ap.add_argument("--roles", nargs="+", default=["viewer"])
    ap.add_argument("--chat-handle")
    ap.add_argument("--ttl", type=int, default=3600)
    a = ap.parse_args()
    if not settings().jwt_secret:
        sys.exit("set TRADECHAT_JWT_SECRET")
    print(mint(a.sub, a.roles, a.chat_handle, a.ttl))
