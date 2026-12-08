"""Authentication and roles.

Bearer JWTs. In production (TRADECHAT_AUTH_MODE=jwks) tokens come from your identity
provider and are checked against its published keys (JWKS), issuer and audience. In dev
and tests (hs256) they're signed with a shared secret; scripts/mint_token.py makes them.

Claims used:
  sub          who the caller is (written into the audit trail)
  roles        any of: trader, middle_office, viewer, service
  chat_handle  the caller's chat handle, if they trade; used for the segregation-of-duties
               check (you can't approve a trade from a chat you were in)

Role permissions:
  submit extraction jobs      trader, middle_office, service
  confirm / reject / reconcile middle_office
  read trades, ask questions  everyone authenticated
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cache
from typing import Any

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from tradechat.settings import settings

ROLES = {"trader", "middle_office", "viewer", "service"}
bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class Principal:
    """The authenticated caller: token subject, roles, and chat handle if they are a trader."""

    sub: str
    roles: frozenset[str] = field(default_factory=frozenset)
    chat_handle: str | None = None

    @property
    def identity(self) -> str:
        """The name the segregation check compares with the trader on the chat."""
        return self.chat_handle or self.sub


@cache
def _jwks_client(url: str) -> jwt.PyJWKClient:
    return jwt.PyJWKClient(url, cache_keys=True)


def decode(token: str) -> Principal:
    """Verify a bearer token (HS256 or JWKS, per settings) and return who it belongs to. Raises 401 if invalid."""
    cfg = settings()
    opts: Any = {"require": ["exp", "sub"]}
    try:
        if cfg.auth_mode == "jwks":
            key = _jwks_client(cfg.jwks_url).get_signing_key_from_jwt(token).key
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256", "ES256"],
                audience=cfg.jwt_audience,
                issuer=cfg.jwt_issuer,
                options=opts,
            )
        else:
            if not cfg.jwt_secret:
                raise HTTPException(500, "server auth not configured: TRADECHAT_JWT_SECRET is empty")
            claims = jwt.decode(
                token,
                cfg.jwt_secret,
                algorithms=["HS256"],
                audience=cfg.jwt_audience,
                issuer=cfg.jwt_issuer or None,
                options=opts,
            )
    except jwt.PyJWTError as e:
        raise HTTPException(401, f"invalid token: {e}") from e
    roles = frozenset(r for r in claims.get("roles", []) if r in ROLES)
    return Principal(sub=str(claims["sub"]), roles=roles, chat_handle=claims.get("chat_handle"))


def current_user(creds: HTTPAuthorizationCredentials | None = Depends(bearer)) -> Principal:
    """FastAPI dependency: the authenticated caller, or 401. With auth_mode=none, a local dev user."""
    cfg = settings()
    if cfg.auth_mode == "none":  # dev only; settings refuse this in prod
        return Principal(sub="dev-user", roles=frozenset(ROLES))
    if creds is None or creds.scheme.lower() != "bearer":
        raise HTTPException(401, "missing bearer token", headers={"WWW-Authenticate": "Bearer"})
    return decode(creds.credentials)


def require(*roles: str) -> Callable[..., Principal]:
    """Dependency factory: the caller must hold at least one of ``roles``."""

    def dep(user: Principal = Depends(current_user)) -> Principal:
        if roles and not (user.roles & set(roles)):
            raise HTTPException(403, f"needs one of roles: {', '.join(roles)}")
        return user

    return dep
