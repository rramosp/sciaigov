"""Authentication routes: GitHub App OAuth, sessions, PATs, and optional dev persona switcher."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from sciaigov.auth import (
    create_session_token,
    generate_api_token,
    get_current_user_optional,
    require_user,
)
from sciaigov.models import ApiToken, AuditEvent, User
from sciaigov.state import AppState, get_state
from sciaigov.store.protocol import new_id

router = APIRouter(prefix="/api/auth", tags=["Authentication"])


class PersonaSwitchRequest(BaseModel):
    user_id: str


class CreateTokenRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    community_slug: str | None = None
    expires_in_days: int = Field(default=90, ge=1, le=365)


@router.get("/me")
async def get_me(
    user: User | None = Depends(get_current_user_optional),
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    """Return current authenticated user, roles per community, and platform auth capabilities."""
    if user is None:
        return {
            "authenticated": False,
            "user": None,
            "roles_by_community": {},
            "dev_persona_switcher": state.config.auth.dev_persona_switcher,
            "mock_mode": state.config.mock_mode,
            "github_oauth_configured": bool(state.config.github.client_id),
        }

    roles_map: dict[str, list[str]] = {}
    for comm in state.store.list_communities():
        roles = sorted(r.value for r in state.store.get_user_roles(user.user_id, comm.community_id))
        if roles:
            roles_map[comm.slug] = roles

    return {
        "authenticated": True,
        "user": user.model_dump(mode="json"),
        "roles_by_community": roles_map,
        "dev_persona_switcher": state.config.auth.dev_persona_switcher,
        "mock_mode": state.config.mock_mode,
        "github_oauth_configured": bool(state.config.github.client_id),
    }


@router.get("/personas")
async def list_personas(
    user: User | None = Depends(get_current_user_optional),
    state: AppState = Depends(get_state),
) -> list[dict[str, Any]]:
    """List available test personas when dev_persona_switcher is explicitly enabled."""
    if not state.config.auth.dev_persona_switcher:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Dev persona switcher is disabled in config.yaml",
        )
    if not state.config.mock_mode and (user is None or not user.is_platform_admin):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Platform Admin session required for persona switcher",
        )
    out: list[dict[str, Any]] = []
    communities = state.store.list_communities()
    for u in state.store.list_users():
        rmap: dict[str, list[str]] = {}
        for c in communities:
            rs = sorted(r.value for r in state.store.get_user_roles(u.user_id, c.community_id))
            if rs:
                rmap[c.slug] = rs
        out.append(
            {
                "user_id": u.user_id,
                "display_name": u.display_name,
                "github_username": u.github_username,
                "is_platform_admin": u.is_platform_admin,
                "roles_by_community": rmap,
            }
        )
    return out


@router.post("/persona-switch")
async def switch_persona(
    body: PersonaSwitchRequest,
    response: Response,
    user: User | None = Depends(get_current_user_optional),
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    if not state.config.auth.dev_persona_switcher:
        raise HTTPException(status_code=403, detail="Dev persona switcher is disabled")
    if not state.config.mock_mode and (user is None or not user.is_platform_admin):
        raise HTTPException(status_code=403, detail="Platform Admin required to switch personas")
    target = state.store.get_user(body.user_id)
    if not target:
        raise HTTPException(status_code=404, detail="Persona user not found")
    response.set_cookie(
        key="sciaigov_persona",
        value=target.user_id,
        httponly=True,
        samesite="lax",
        max_age=86400 * 7,
    )
    return {"switched_to": target.model_dump(mode="json")}


@router.get("/github/login")
async def github_login(
    request: Request,
    state: AppState = Depends(get_state),
) -> RedirectResponse:
    if not state.config.github.client_id:
        raise HTTPException(
            status_code=400,
            detail="github.client_id is not configured in config.yaml",
        )
    base = state.config.public_base_url or str(request.base_url).rstrip("/")
    params = urlencode(
        {
            "client_id": state.config.github.client_id,
            "redirect_uri": f"{base}/api/auth/github/callback",
            "scope": "read:user user:email",
        }
    )
    return RedirectResponse(url=f"https://github.com/login/oauth/authorize?{params}")


@router.get("/github/callback")
async def github_callback(
    code: str = Query(...),
    state: AppState = Depends(get_state),
) -> RedirectResponse:
    if not state.config.github.client_id or not state.config.secrets.github_app_client_secret:
        raise HTTPException(status_code=400, detail="GitHub OAuth client credentials missing")

    async with httpx.AsyncClient(timeout=15.0) as client:
        tok_resp = await client.post(
            "https://github.com/login/oauth/access_token",
            headers={"Accept": "application/json"},
            data={
                "client_id": state.config.github.client_id,
                "client_secret": state.config.secrets.github_app_client_secret,
                "code": code,
            },
        )
        tok_resp.raise_for_status()
        access_token = tok_resp.json().get("access_token")
        if not access_token:
            raise HTTPException(status_code=401, detail="GitHub OAuth token exchange failed")

        user_resp = await client.get(
            f"{state.config.github.api_base_url}/user",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Accept": "application/vnd.github+json",
            },
        )
        user_resp.raise_for_status()
        gh_u = user_resp.json()

    gh_id = int(gh_u["id"])
    gh_login = str(gh_u["login"])
    existing = state.store.get_user_by_github_id(gh_id) or state.store.get_user_by_github_username(
        gh_login
    )
    is_bootstrap = (
        bool(state.config.auth.bootstrap_admin_github)
        and gh_login.lower() == state.config.auth.bootstrap_admin_github.lower()
    )
    if existing:
        existing.github_user_id = gh_id
        existing.github_username = gh_login
        if is_bootstrap:
            existing.is_platform_admin = True
        user = state.store.upsert_user(existing)
    else:
        user = state.store.upsert_user(
            User(
                user_id=new_id("usr"),
                email=gh_u.get("email") or "",
                display_name=gh_u.get("name") or gh_login,
                github_user_id=gh_id,
                github_username=gh_login,
                is_platform_admin=is_bootstrap,
            )
        )

    jwt_tok = create_session_token(
        user.user_id,
        state.config.secrets.session_secret,
        state.config.auth.session_ttl_seconds,
    )
    resp = RedirectResponse(url="/", status_code=302)
    resp.set_cookie(
        key=state.config.auth.session_cookie_name,
        value=jwt_tok,
        httponly=True,
        samesite="lax",
        max_age=state.config.auth.session_ttl_seconds,
    )
    return resp


@router.post("/logout")
async def logout(response: Response, state: AppState = Depends(get_state)) -> dict[str, str]:
    response.delete_cookie(state.config.auth.session_cookie_name)
    response.delete_cookie("sciaigov_persona")
    return {"status": "logged_out"}


@router.get("/tokens")
async def list_tokens(
    user: User = Depends(require_user),
    state: AppState = Depends(get_state),
) -> list[dict[str, Any]]:
    tokens = state.store.list_user_tokens(user.user_id)
    return [
        {
            "token_id": t.token_id,
            "name": t.name,
            "community_id": t.community_id,
            "scopes": t.scopes,
            "expires_at": t.expires_at.isoformat() if t.expires_at else None,
            "created_at": t.created_at.isoformat(),
        }
        for t in tokens
    ]


@router.post("/tokens", status_code=201)
async def create_token(
    body: CreateTokenRequest,
    user: User = Depends(require_user),
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    comm_id: str | None = None
    if body.community_slug:
        comm = state.store.get_community_by_slug(body.community_slug)
        if not comm:
            raise HTTPException(status_code=404, detail=f"Community '{body.community_slug}' not found")
        comm_id = comm.community_id

    raw_token, token_hash = generate_api_token(state.config.secrets.session_secret)
    tok = ApiToken(
        token_id=new_id("tok"),
        owner_user_id=user.user_id,
        community_id=comm_id,
        name=body.name,
        token_hash=token_hash,
        expires_at=datetime.now(UTC) + timedelta(days=body.expires_in_days),
    )
    state.store.save_api_token(tok)
    state.store.record_audit_event(
        AuditEvent(
            event_id=new_id("aud"),
            actor_user_id=user.user_id,
            actor_source="UI",
            action="API_TOKEN_CREATED",
            community_id=comm_id,
            target_ref=tok.token_id,
            details={"name": tok.name},
        )
    )
    return {
        "token_id": tok.token_id,
        "name": tok.name,
        "token": raw_token,  # Shown once upon creation
        "expires_at": tok.expires_at.isoformat() if tok.expires_at else None,
    }


@router.delete("/tokens/{token_id}")
async def revoke_token(
    token_id: str,
    user: User = Depends(require_user),
    state: AppState = Depends(get_state),
) -> dict[str, str]:
    ok = state.store.revoke_api_token(token_id, user.user_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Token not found")
    return {"status": "revoked", "token_id": token_id}
