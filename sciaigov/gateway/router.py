"""Deterministic, standards-compliant HTTP Artifact Delivery Gateway for AI Agents."""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
import time
import zipfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse

from sciaigov.auth import get_current_user_optional, user_can_access_community
from sciaigov.models import (
    AssetEnvelope,
    CatalogAsset,
    MaturityState,
    RevocationMode,
    UsageTelemetry,
    User,
    parse_skill_markdown,
)
from sciaigov.state import AppState, get_state

router = APIRouter(prefix="/assets", tags=["Agent Artifact Gateway"])

MUTABLE_CHANNELS = {
    "public": MaturityState.PUBLIC,
    "community": MaturityState.COMMUNITY,
    "under-review": MaturityState.UNDER_REVIEW,
    "draft": MaturityState.DRAFT,
    "under-development": MaturityState.UNDER_DEVELOPMENT,
}


def _base_url(request: Request, state: AppState) -> str:
    if state.config.public_base_url:
        return state.config.public_base_url
    return str(request.base_url).rstrip("/")


def _split_asset_ref(asset_ref: str) -> tuple[str, str]:
    if "@" in asset_ref:
        aid, ref = asset_ref.split("@", 1)
        return aid, ref
    return asset_ref, "public"


def _build_governance_headers(
    community_slug: str,
    kind: str,
    version: str,
    maturity: MaturityState,
    commit_sha: str,
    payload: bytes,
    is_public: bool,
    is_pinned: bool,
    envelope: AssetEnvelope | None = None,
    base_url: str = "",
) -> dict[str, str]:
    digest = hashlib.sha256(payload).hexdigest()
    headers = {
        "X-SciAIGov-Community": community_slug,
        "X-SciAIGov-Kind": kind,
        "X-SciAIGov-Version": version,
        "X-SciAIGov-Maturity": maturity.value,
        "X-SciAIGov-Commit-SHA": commit_sha,
        "X-SciAIGov-Digest": f"sha256:{digest}",
        "ETag": f'"{digest[:24]}"',
    }
    if not is_public:
        headers["Cache-Control"] = "private, no-store"
    elif is_pinned:
        headers["Cache-Control"] = "public, max-age=31536000, immutable"
    else:
        headers["Cache-Control"] = "public, max-age=60"

    if maturity == MaturityState.DEPRECATED:
        headers["Deprecation"] = "true"
        reason = (
            envelope.lifecycle.deprecation_reason
            if envelope and envelope.lifecycle.deprecation_reason
            else "Asset is deprecated"
        )
        headers["Warning"] = f'299 - "Asset deprecated: {reason}"'
        if envelope and envelope.lifecycle.sunset_at:
            headers["Sunset"] = envelope.lifecycle.sunset_at.strftime("%a, %d %b %Y %H:%M:%S GMT")
        if envelope and envelope.lifecycle.replaced_by:
            headers["Link"] = (
                f'<{base_url}/assets/{envelope.lifecycle.replaced_by}@public/asset.yaml>; '
                'rel="successor-version"'
            )
    elif maturity == MaturityState.RETIRED:
        headers["X-SciAIGov-Status"] = "RETIRED"
        headers["Warning"] = '299 - "Asset retired; pinned version served for reproducibility only"'
    return headers


@router.get("/{community_slug}/skill/index.json")
async def skill_progressive_disclosure_index(
    community_slug: str,
    request: Request,
    maturity: str = Query(default="public", pattern="^(public|community|all)$"),
    user: User | None = Depends(get_current_user_optional),
    state: AppState = Depends(get_state),
) -> JSONResponse:
    """Lightweight agentskills.io progressive-disclosure index (name + description + URLs only)."""
    comm = state.store.get_community_by_slug(community_slug)
    if not comm:
        raise HTTPException(status_code=404, detail=f"Community '{community_slug}' not found")

    if maturity != "public" and not user_can_access_community(user, state, comm.community_id):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication and community membership required for non-public skill index",
        )

    all_skills = state.store.list_catalog_assets(
        community_slug=community_slug, kind="skill", include_inactive=False
    )
    if maturity == "public":
        filtered = [
            s
            for s in all_skills
            if s.maturity == MaturityState.PUBLIC
            or (s.maturity == MaturityState.DEPRECATED and s.branch_name == "public")
        ]
    elif maturity == "community":
        filtered = [
            s
            for s in all_skills
            if s.maturity
            in {MaturityState.COMMUNITY, MaturityState.PUBLIC, MaturityState.DEPRECATED}
        ]
    else:
        filtered = all_skills

    base = _base_url(request, state)
    entries: list[dict[str, Any]] = []
    for sk in filtered:
        # Attempt to pull exact agentskills.io frontmatter description
        desc = sk.summary
        raw_md = await state.github.get_file(
            comm.github_repo_full_name,
            f"assets/skill/{sk.asset_id}/SKILL.md",
            sk.git_tag or sk.branch_name,
        )
        if raw_md:
            try:
                desc = parse_skill_markdown(raw_md.decode("utf-8")).frontmatter.description
            except Exception:
                pass
        channel = "public" if sk.branch_name == "public" else "community"
        entries.append(
            {
                "name": sk.asset_id,
                "title": sk.title,
                "description": desc,
                "version": sk.version,
                "maturity": sk.maturity.value,
                "urls": {
                    "skill_md": f"{base}/assets/{community_slug}/skill/{sk.asset_id}@{channel}/SKILL.md",
                    "pinned_skill_md": f"{base}/assets/{community_slug}/skill/{sk.asset_id}@v{sk.version}/SKILL.md",
                    "bundle_tar_gz": f"{base}/assets/{community_slug}/skill/{sk.asset_id}@v{sk.version}/bundle.tar.gz",
                    "manifest": f"{base}/assets/{community_slug}/skill/{sk.asset_id}@v{sk.version}/manifest.json",
                },
            }
        )

    cache_ctrl = "public, max-age=60" if maturity == "public" else "private, no-store"
    return JSONResponse(
        content={
            "schema": "agentskills.io/index/v1",
            "community": community_slug,
            "maturity_filter": maturity,
            "skills": entries,
        },
        headers={"Cache-Control": cache_ctrl},
    )


async def _resolve_asset_files(
    state: AppState,
    community_slug: str,
    kind: str,
    asset_id: str,
    ref: str,
    user: User | None,
) -> tuple[CatalogAsset, dict[str, bytes], bool, bool]:
    """Resolve ref -> (CatalogAsset, relative_files, is_public, is_pinned)."""
    comm = state.store.get_community_by_slug(community_slug)
    if not comm:
        raise HTTPException(status_code=404, detail=f"Community '{community_slug}' not found")

    versions = state.store.list_asset_versions(community_slug, kind, asset_id)
    if not versions:
        raise HTTPException(
            status_code=404, detail=f"Asset '{community_slug}/{kind}/{asset_id}' not found"
        )

    chosen: CatalogAsset | None = None
    git_ref = ""
    is_pinned = False
    is_public = False

    if ref in MUTABLE_CHANNELS:
        target_state = MUTABLE_CHANNELS[ref]
        if target_state == MaturityState.PUBLIC:
            chosen = next(
                (
                    v
                    for v in versions
                    if v.is_active
                    and (
                        v.maturity == MaturityState.PUBLIC
                        or (v.maturity == MaturityState.DEPRECATED and v.branch_name == "public")
                    )
                ),
                None,
            )
            if chosen:
                git_ref = "public"
                is_public = True
        elif target_state == MaturityState.COMMUNITY:
            # Transparently resolves COMMUNITY OR PUBLIC so agents never break on promotion!
            chosen = next(
                (
                    v
                    for v in versions
                    if v.is_active
                    and v.maturity
                    in {MaturityState.COMMUNITY, MaturityState.PUBLIC, MaturityState.DEPRECATED}
                ),
                None,
            )
            if chosen:
                git_ref = chosen.branch_name
                is_public = False
        else:
            chosen = next((v for v in versions if v.maturity == target_state), None)
            if chosen:
                git_ref = chosen.branch_name
                is_public = False
    elif ref.startswith("v"):
        ver = ref[1:]
        is_pinned = True
        chosen = next((v for v in versions if v.version == ver), None)
        if chosen:
            git_ref = chosen.git_tag or chosen.commit_sha
            is_public = chosen.branch_name == "public" and chosen.maturity in {
                MaturityState.PUBLIC,
                MaturityState.DEPRECATED,
                MaturityState.RETIRED,
            }
    else:
        # Commit SHA pin
        is_pinned = True
        chosen = next((v for v in versions if v.commit_sha.startswith(ref)), None)
        if chosen:
            git_ref = chosen.commit_sha
            is_public = chosen.branch_name == "public" and chosen.maturity in {
                MaturityState.PUBLIC,
                MaturityState.DEPRECATED,
                MaturityState.RETIRED,
            }

    if chosen is None:
        raise HTTPException(
            status_code=404,
            detail=f"Ref '@{ref}' not found for '{community_slug}/{kind}/{asset_id}'",
        )

    # Access Control Check
    if not is_public and not user_can_access_community(user, state, comm.community_id):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=(
                f"Asset '{community_slug}/{kind}/{asset_id}@{ref}' is not PUBLIC; "
                "provide a valid Bearer API token or authenticated community session."
            ),
        )

    # Retirement Tombstone Enforcement
    if chosen.maturity == MaturityState.RETIRED:
        if not is_pinned:
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail={
                    "error": "asset_retired",
                    "message": "This asset is retired and removed from active channel URLs.",
                    "reason": chosen.manifest.get("retirement_reason", ""),
                },
            )
        if chosen.revocation_mode == RevocationMode.HARD_TOMBSTONE:
            raise HTTPException(
                status_code=status.HTTP_410_GONE,
                detail={
                    "error": "security_revocation_tombstone",
                    "message": "This version was emergency-revoked and is unavailable for download.",
                    "reason": chosen.manifest.get("retirement_reason", ""),
                },
            )

    cache_key = f"{community_slug}/{kind}/{asset_id}@{ref}:{git_ref}"
    cached = state.artifact_cache.get(cache_key)
    if cached is not None:
        return chosen, cached, is_public, is_pinned

    prefix = f"assets/{kind}/{asset_id}/"
    raw_files = await state.github.list_directory_files(
        comm.github_repo_full_name, prefix, git_ref
    )
    if not raw_files:
        raise HTTPException(
            status_code=404,
            detail=f"Artifact files not found in repository at ref '{git_ref}'",
        )
    rel_files = {
        (k[len(prefix) :] if k.startswith(prefix) else k): v for k, v in raw_files.items()
    }
    ttl = 3600.0 if is_pinned else 60.0
    state.artifact_cache.set(cache_key, rel_files, ttl=ttl)
    return chosen, rel_files, is_public, is_pinned


def _build_client_config(
    client_name: str,
    asset_id: str,
    server_json: dict[str, Any],
) -> dict[str, Any]:
    remotes = server_json.get("remotes") or []
    packages = server_json.get("packages") or []

    entry: dict[str, Any]
    if remotes:
        rem = remotes[0]
        entry = {"type": rem.get("type", "streamable-http"), "url": rem["url"]}
    elif packages:
        pkg = packages[0]
        hint = pkg.get("runtimeHint") or ("uvx" if pkg.get("registryType") == "pypi" else "npx")
        ident = pkg["identifier"]
        ver = pkg.get("version")
        arg = f"{ident}=={ver}" if hint == "uvx" and ver else (f"{ident}@{ver}" if ver else ident)
        env = {
            ev["name"]: f"<SET_{ev['name']}>"
            for ev in pkg.get("environmentVariables", [])
            if ev.get("isRequired")
        }
        entry = {"command": hint, "args": [arg]}
        if env:
            entry["env"] = env
    else:
        entry = {}

    if client_name == "vscode":
        return {"servers": {asset_id: entry}}
    return {"mcpServers": {asset_id: entry}}


@router.get("/{community_slug}/{kind}/{asset_ref}/{artifact_path:path}")
async def serve_artifact(
    community_slug: str,
    kind: str,
    asset_ref: str,
    artifact_path: str,
    request: Request,
    fmt: str | None = Query(default=None, alias="format"),
    client: str = Query(default="claude", pattern="^(claude|cursor|gemini|vscode)$"),
    user: User | None = Depends(get_current_user_optional),
    state: AppState = Depends(get_state),
) -> Response:
    """Serve raw manifests, SKILL.md, bundled files, tarballs, Docker contexts, or client configs."""
    t0 = time.perf_counter()
    asset_id, ref = _split_asset_ref(asset_ref)
    chosen, rel_files, is_public, is_pinned = await _resolve_asset_files(
        state, community_slug, kind, asset_id, ref, user
    )
    envelope = (
        AssetEnvelope.from_yaml(rel_files["asset.yaml"].decode("utf-8"))
        if "asset.yaml" in rel_files
        else None
    )
    base = _base_url(request, state)

    payload: bytes
    media_type = "text/plain; charset=utf-8"

    if artifact_path == "asset.yaml":
        raw = rel_files.get("asset.yaml")
        if raw is None:
            raise HTTPException(status_code=404, detail="asset.yaml not found")
        if fmt == "json" and envelope:
            payload = envelope.model_dump_json(indent=2).encode("utf-8")
            media_type = "application/json"
        else:
            payload = raw
            media_type = "application/yaml; charset=utf-8"

    elif artifact_path == "manifest.json":
        file_entries = {
            p: {
                "size_bytes": len(b),
                "sha256": hashlib.sha256(b).hexdigest(),
                "url": f"{base}/assets/{community_slug}/{kind}/{asset_id}@v{chosen.version}/files/{p}",
            }
            for p, b in sorted(rel_files.items())
        }
        payload = json.dumps(
            {
                "community": community_slug,
                "kind": kind,
                "asset_id": asset_id,
                "version": chosen.version,
                "maturity": chosen.maturity.value,
                "commit_sha": chosen.commit_sha,
                "git_tag": chosen.git_tag,
                "files": file_entries,
            },
            indent=2,
        ).encode("utf-8")
        media_type = "application/json"

    elif artifact_path == "client-config" and kind == "mcp_server":
        raw_srv = rel_files.get("server.json")
        if not raw_srv:
            raise HTTPException(status_code=404, detail="server.json not found")
        cfg_obj = _build_client_config(client, asset_id, json.loads(raw_srv.decode("utf-8")))
        payload = json.dumps(cfg_obj, indent=2).encode("utf-8")
        media_type = "application/json"

    elif artifact_path in {"bundle.tar.gz", "context.tar.gz"}:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            for p, b in sorted(rel_files.items()):
                arcname = f"{asset_id}/{p}" if artifact_path == "bundle.tar.gz" else p
                info = tarfile.TarInfo(name=arcname)
                info.size = len(b)
                info.mtime = 0
                tf.addfile(info, io.BytesIO(b))
        payload = buf.getvalue()
        media_type = "application/gzip"

    elif artifact_path == "bundle.zip":
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for p, b in sorted(rel_files.items()):
                zf.writestr(f"{asset_id}/{p}", b)
        payload = buf.getvalue()
        media_type = "application/zip"

    elif artifact_path.startswith("files/"):
        sub = artifact_path[len("files/") :]
        if ".." in Path(sub).parts:
            raise HTTPException(status_code=400, detail="Invalid file path")
        raw = rel_files.get(sub)
        if raw is None:
            raise HTTPException(status_code=404, detail=f"Bundled file '{sub}' not found")
        payload = raw
        if sub.endswith(".json"):
            media_type = "application/json"
        elif sub.endswith(".md"):
            media_type = "text/markdown; charset=utf-8"

    else:
        raw = rel_files.get(artifact_path)
        if raw is None:
            raise HTTPException(status_code=404, detail=f"Artifact '{artifact_path}' not found")
        payload = raw
        if artifact_path.endswith(".json"):
            media_type = "application/json"
        elif artifact_path.endswith(".md"):
            media_type = "text/markdown; charset=utf-8"
        elif artifact_path.endswith((".yaml", ".yml")):
            media_type = "application/yaml; charset=utf-8"

    headers = _build_governance_headers(
        community_slug=community_slug,
        kind=kind,
        version=chosen.version,
        maturity=chosen.maturity,
        commit_sha=chosen.commit_sha,
        payload=payload,
        is_public=is_public,
        is_pinned=is_pinned,
        envelope=envelope,
        base_url=base,
    )

    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    state.store.record_telemetry(
        UsageTelemetry(
            community_id=chosen.community_id,
            kind=kind,
            asset_id=asset_id,
            ref_requested=ref,
            resolved_version=chosen.version,
            client_agent=request.headers.get("user-agent", "")[:120],
            http_status=200,
            latency_ms=latency_ms,
        )
    )
    return Response(content=payload, media_type=media_type, headers=headers)
