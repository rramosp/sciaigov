"""Session JWTs, HMAC-hashed PATs, optional solo-testing persona switcher, and RBAC checks."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from datetime import UTC, datetime

import jwt
from fastapi import Depends, HTTPException, Request, status

from sciaigov.models import Role, User
from sciaigov.state import AppState, get_state


def hash_api_token(raw_token: str, pepper: str) -> str:
    return hmac.new(pepper.encode("utf-8"), raw_token.encode("utf-8"), hashlib.sha256).hexdigest()


def generate_api_token(pepper: str) -> tuple[str, str]:
    raw = f"sciaigov_{secrets.token_urlsafe(32)}"
    return raw, hash_api_token(raw, pepper)


def create_session_token(user_id: str, secret: str, ttl_seconds: int = 86400 * 7) -> str:
    now = int(time.time())
    return jwt.encode({"sub": user_id, "iat": now, "exp": now + ttl_seconds}, secret, algorithm="HS256")


def decode_session_token(token: str, secret: str) -> str | None:
    try:
        payload = jwt.decode(token, secret, algorithms=["HS256"])
        sub = payload.get("sub")
        return str(sub) if sub else None
    except Exception:
        return None


def get_current_user_optional(
    request: Request,
    state: AppState = Depends(get_state),
) -> User | None:
    """Resolve current user from Bearer PAT, signed session cookie, or enabled dev persona switcher."""
    # 1. Authorization: Bearer sciaigov_... (Machine / AI Agent PAT)
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        raw_tok = auth_header[7:].strip()
        if raw_tok:
            thash = hash_api_token(raw_tok, state.config.secrets.session_secret)
            api_tok = state.store.get_api_token_by_hash(thash)
            if api_tok and (
                api_tok.expires_at is None or api_tok.expires_at > datetime.now(UTC)
            ):
                user = state.store.get_user(api_tok.owner_user_id)
                if user and user.status == "ACTIVE":
                    return user
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired Bearer API token",
            )

    # 2. Signed session cookie
    cookie_val = request.cookies.get(state.config.auth.session_cookie_name)
    session_user: User | None = None
    if cookie_val:
        uid = decode_session_token(cookie_val, state.config.secrets.session_secret)
        if uid:
            u = state.store.get_user(uid)
            if u and u.status == "ACTIVE":
                session_user = u

    # 3. Optional dev_persona_switcher (for solo testing of all 5 roles & 3-reviewer quorums)
    if state.config.auth.dev_persona_switcher:
        requested_persona = request.headers.get("x-sciaigov-persona") or request.cookies.get(
            "sciaigov_persona"
        )
        # In mock mode allow direct persona switching; in non-mock require authenticated Platform Admin
        can_impersonate = state.config.mock_mode or (
            session_user is not None and session_user.is_platform_admin
        )
        if requested_persona and can_impersonate:
            p_user = state.store.get_user(requested_persona)
            if p_user and p_user.status == "ACTIVE":
                return p_user
        if session_user is None and state.config.mock_mode:
            # Default demo user in local mock mode when unauthenticated UI loads
            if request.headers.get("x-sciaigov-anonymous", "").lower() != "true":
                default_admin = state.store.get_user("usr_platform_admin")
                if default_admin:
                    return default_admin

    return session_user


def require_user(user: User | None = Depends(get_current_user_optional)) -> User:
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )
    return user


def require_platform_admin(user: User = Depends(require_user)) -> User:
    if not user.is_platform_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Platform Administrator role required",
        )
    return user


def user_can_access_community(user: User | None, state: AppState, community_id: str) -> bool:
    if user is None:
        return False
    if user.is_platform_admin:
        return True
    return len(state.store.get_user_roles(user.user_id, community_id)) > 0


def require_community_role(
    user: User,
    state: AppState,
    community_id: str,
    allowed_roles: set[Role],
    allow_platform_admin: bool = True,
) -> None:
    if allow_platform_admin and user.is_platform_admin:
        return
    roles = state.store.get_user_roles(user.user_id, community_id)
    if not (roles & allowed_roles):
        needed = ", ".join(sorted(r.value for r in allowed_roles))
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Requires one of [{needed}] role(s) in this community",
        )
