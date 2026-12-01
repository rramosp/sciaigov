"""Official MCP Registry REST API v0.1 compatible endpoints."""

from __future__ import annotations

import base64
import json
from typing import Any
from urllib.parse import unquote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from sciaigov.auth import get_current_user_optional, user_can_access_community
from sciaigov.models import CatalogAsset, MaturityState, User
from sciaigov.state import AppState, get_state

router = APIRouter(tags=["Official MCP Registry v0.1"])


def _format_mcp_server_entry(asset: CatalogAsset, base_url: str) -> dict[str, Any]:
    manifest = dict(asset.manifest) if asset.manifest else {}
    server_name = manifest.get("name") or f"ai.fdl.{asset.community_slug}/{asset.asset_id}"
    meta = dict(manifest.get("_meta") or {})
    meta["io.modelcontextprotocol.registry"] = {
        "status": "deprecated" if asset.maturity == MaturityState.DEPRECATED else "active",
        "publishedAt": asset.updated_at.isoformat(),
        "updatedAt": asset.updated_at.isoformat(),
        "isLatest": True,
    }
    meta["ai.fdl.sciaigov"] = {
        "community": asset.community_slug,
        "asset_id": asset.asset_id,
        "maturity": asset.maturity.value,
        "git_tag": asset.git_tag,
        "pr_url": asset.pr_url,
        "server_json_url": (
            f"{base_url}/assets/{asset.community_slug}/mcp_server/{asset.asset_id}"
            f"@v{asset.version}/server.json"
        ),
    }
    out = {
        "$schema": manifest.get(
            "$schema", "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json"
        ),
        "name": server_name,
        "title": manifest.get("title") or asset.title,
        "description": manifest.get("description") or asset.summary,
        "version": asset.version,
        "_meta": meta,
    }
    if manifest.get("repository"):
        out["repository"] = manifest["repository"]
    if manifest.get("packages"):
        out["packages"] = manifest["packages"]
    if manifest.get("remotes"):
        out["remotes"] = manifest["remotes"]
    return out


def _paginate(items: list[dict[str, Any]], limit: int, cursor: str | None) -> tuple[list[dict[str, Any]], str | None]:
    offset = 0
    if cursor:
        try:
            offset = int(json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())["o"])
        except Exception:
            offset = 0
    page = items[offset : offset + limit]
    next_cursor: str | None = None
    if offset + limit < len(items):
        next_cursor = base64.urlsafe_b64encode(
            json.dumps({"o": offset + limit}).encode()
        ).decode()
    return page, next_cursor


@router.get("/api/mcp/v0.1/servers")
async def list_public_mcp_servers(
    request: Request,
    limit: int = Query(default=30, ge=1, le=100),
    cursor: str | None = None,
    search: str | None = None,
    version: str | None = None,
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    """Global PUBLIC MCP Server Registry endpoint conforming to Official MCP Registry v0.1."""
    assets = state.store.list_catalog_assets(
        kind="mcp_server", search=search, include_inactive=False
    )
    public_assets = [
        a
        for a in assets
        if a.maturity == MaturityState.PUBLIC
        or (a.maturity == MaturityState.DEPRECATED and a.branch_name == "public")
    ]
    if version == "latest":
        seen: set[tuple[str, str]] = set()
        deduped: list[CatalogAsset] = []
        for a in public_assets:
            key = (a.community_slug, a.asset_id)
            if key not in seen:
                seen.add(key)
                deduped.append(a)
        public_assets = deduped

    base = state.config.public_base_url or str(request.base_url).rstrip("/")
    entries = [_format_mcp_server_entry(a, base) for a in public_assets]
    page, next_cursor = _paginate(entries, limit, cursor)
    return {
        "servers": page,
        "metadata": {"count": len(page), "total_count": len(entries), "nextCursor": next_cursor},
    }


@router.get("/api/communities/{community_slug}/mcp/v0.1/servers")
async def list_community_mcp_servers(
    community_slug: str,
    request: Request,
    maturity: str = Query(default="public", pattern="^(public|community)$"),
    limit: int = Query(default=30, ge=1, le=100),
    cursor: str | None = None,
    search: str | None = None,
    user: User | None = Depends(get_current_user_optional),
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    comm = state.store.get_community_by_slug(community_slug)
    if not comm:
        raise HTTPException(status_code=404, detail=f"Community '{community_slug}' not found")
    if maturity == "community" and not user_can_access_community(user, state, comm.community_id):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required for community-scoped MCP registry",
        )

    assets = state.store.list_catalog_assets(
        community_slug=community_slug, kind="mcp_server", search=search, include_inactive=False
    )
    if maturity == "public":
        filtered = [
            a
            for a in assets
            if a.maturity == MaturityState.PUBLIC
            or (a.maturity == MaturityState.DEPRECATED and a.branch_name == "public")
        ]
    else:
        filtered = [
            a
            for a in assets
            if a.maturity in {MaturityState.COMMUNITY, MaturityState.PUBLIC, MaturityState.DEPRECATED}
        ]
    base = state.config.public_base_url or str(request.base_url).rstrip("/")
    entries = [_format_mcp_server_entry(a, base) for a in filtered]
    page, next_cursor = _paginate(entries, limit, cursor)
    return {
        "servers": page,
        "metadata": {"count": len(page), "total_count": len(entries), "nextCursor": next_cursor},
    }


@router.get("/api/mcp/v0.1/servers/{server_name:path}/versions/{version}")
async def get_mcp_server_version(
    server_name: str,
    version: str,
    request: Request,
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    decoded = unquote(server_name)
    assets = state.store.list_catalog_assets(kind="mcp_server", include_inactive=False)
    matches = [
        a
        for a in assets
        if (
            (a.manifest.get("name") == decoded)
            or (f"ai.fdl.{a.community_slug}/{a.asset_id}" == decoded)
        )
        and (
            a.maturity == MaturityState.PUBLIC
            or (a.maturity == MaturityState.DEPRECATED and a.branch_name == "public")
        )
    ]
    if not matches:
        raise HTTPException(status_code=404, detail=f"MCP server '{decoded}' not found")
    chosen = matches[0] if version == "latest" else next((m for m in matches if m.version == version), None)
    if not chosen:
        raise HTTPException(status_code=404, detail=f"Version '{version}' not found for '{decoded}'")
    base = state.config.public_base_url or str(request.base_url).rstrip("/")
    return _format_mcp_server_entry(chosen, base)
