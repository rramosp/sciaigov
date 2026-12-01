"""Portal REST API routes: communities, RBAC, per-step policies, authoring, reviews, audit."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from sciaigov.auth import (
    get_current_user_optional,
    require_community_role,
    require_platform_admin,
    require_user,
    user_can_access_community,
)
from sciaigov.gitops.lifecycle import LifecycleError
from sciaigov.gitops.webhooks import parse_asset_coords_from_branch
from sciaigov.models import (
    AuditEvent,
    Community,
    CommunityBranding,
    InlineComment,
    MaturityState,
    PolicyRule,
    PolicyScope,
    ReviewDecision,
    RevocationMode,
    Role,
    RoleAssignment,
    User,
)
from sciaigov.state import AppState, get_state
from sciaigov.store.protocol import build_community_default_policies, new_id

router = APIRouter(prefix="/api/v1", tags=["SciAIGov Portal API"])


# ---------------------------------------------------------------------------
# Request Schemas
# ---------------------------------------------------------------------------


class CreateCommunityRequest(BaseModel):
    slug: str = Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=64)
    name: str = Field(min_length=2, max_length=120)
    description: str = ""
    accent_color: str = "#00D1FF"
    repo_visibility: Literal["private", "public"] = "private"
    default_quorum: int = Field(default=3, ge=1, le=20)


class MemberRoleRequest(BaseModel):
    user_id: str
    role: Role
    action: Literal["GRANT", "REVOKE"] = "GRANT"
    reason: str = ""


class PolicyStepUpdateRequest(BaseModel):
    asset_kind: str = "*"
    source_maturity: MaturityState
    target_maturity: MaturityState
    min_peer_approvals: int = Field(ge=0, le=20)
    allow_fast_track_public: bool = True
    enforce_sod: bool = True
    require_non_root_sandbox: bool = True
    block_critical_cves: bool = True
    required_checks: list[str] = Field(default_factory=list)
    allowed_spdx_licenses: list[str] = Field(default_factory=list)
    review_checklist: list[str] = Field(default_factory=list)


class SaveAssetRequest(BaseModel):
    version: str
    files: dict[str, str]  # relative path -> UTF-8 text content
    target_channel: MaturityState = MaturityState.COMMUNITY
    commit_message: str | None = None


class TransitionTargetRequest(BaseModel):
    version: str
    target_maturity: MaturityState = MaturityState.COMMUNITY


class CompletePromotionRequest(BaseModel):
    pr_number: int
    version: str
    source_maturity: MaturityState
    target_maturity: MaturityState


class SubmitReviewRequest(BaseModel):
    asset_kind: str
    asset_id: str
    version: str
    source_maturity: MaturityState
    target_maturity: MaturityState
    decision: ReviewDecision
    comment: str = ""
    checklist: dict[str, bool] = Field(default_factory=dict)
    inline_comments: list[InlineComment] = Field(default_factory=list)
    return_to_draft: bool = False


class DeprecateRequest(BaseModel):
    version: str
    reason: str = Field(min_length=3)
    sunset_at: datetime | None = None
    replaced_by: str | None = None


class RetireRequest(BaseModel):
    version: str
    reason: str = Field(min_length=3)
    revocation_mode: RevocationMode = RevocationMode.EOL


# ---------------------------------------------------------------------------
# Communities & RBAC
# ---------------------------------------------------------------------------


@router.get("/communities")
async def list_communities(state: AppState = Depends(get_state)) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for comm in state.store.list_communities():
        assets = state.store.list_catalog_assets(community_slug=comm.slug, include_inactive=False)
        members = state.store.list_community_members(comm.community_id)
        out.append(
            {
                **comm.model_dump(mode="json"),
                "github_repo_full_name": comm.github_repo_full_name,
                "asset_count": len(assets),
                "public_asset_count": sum(1 for a in assets if a.maturity == MaturityState.PUBLIC),
                "member_count": len(members),
            }
        )
    return out


@router.post("/communities", status_code=201)
async def create_community(
    body: CreateCommunityRequest,
    admin: User = Depends(require_platform_admin),
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    if state.store.get_community_by_slug(body.slug):
        raise HTTPException(status_code=409, detail=f"Community '{body.slug}' already exists")

    repo_name = state.config.github.repo_name_for(body.slug)
    repo_info = await state.github.ensure_repo(
        org=state.config.github.organization,
        repo_name=repo_name,
        description=body.description or f"SciAIGov curated AI assets for {body.name}",
        private=(body.repo_visibility == "private"),
    )
    await state.github.ensure_branch(repo_info.full_name, "community")
    await state.github.ensure_branch(repo_info.full_name, "public")
    await state.github.set_branch_protection(repo_info.full_name, "community")
    await state.github.set_branch_protection(repo_info.full_name, "public")

    comm = Community(
        community_id=f"comm_{body.slug.replace('-', '_')}",
        slug=body.slug,
        name=body.name,
        description=body.description,
        github_org=state.config.github.organization,
        github_repo_name=repo_name,
        github_repo_id=repo_info.repo_id,
        repo_visibility=body.repo_visibility,
        branding=CommunityBranding(accent_color=body.accent_color, badge_text=body.slug.upper()),
        created_by=admin.user_id,
    )
    state.store.upsert_community(comm)

    quorums = {
        "UNDER_REVIEW->COMMUNITY": body.default_quorum,
        "UNDER_REVIEW->PUBLIC": body.default_quorum,
        "COMMUNITY->PUBLIC": body.default_quorum,
        "DEPRECATED->COMMUNITY": body.default_quorum,
        "DEPRECATED->PUBLIC": body.default_quorum,
    }
    for rule in build_community_default_policies(comm.community_id, quorums, admin.user_id):
        state.store.save_policy_rule(rule)

    state.store.record_role_event(
        RoleAssignment(
            event_id=new_id("rol"),
            user_id=admin.user_id,
            community_id=comm.community_id,
            role=Role.COMMUNITY_ADMIN,
            action="GRANT",
            granted_by=admin.user_id,
            reason="Initial community creator",
        )
    )
    state.store.record_audit_event(
        AuditEvent(
            event_id=new_id("aud"),
            actor_user_id=admin.user_id,
            actor_source="UI",
            action="COMMUNITY_CREATED",
            community_id=comm.community_id,
            target_ref=comm.slug,
            details={"github_repo": repo_info.full_name, "default_quorum": body.default_quorum},
        )
    )
    return comm.model_dump(mode="json")


@router.get("/communities/{slug}/members")
async def list_community_members(
    slug: str,
    user: User = Depends(require_user),
    state: AppState = Depends(get_state),
) -> list[dict[str, Any]]:
    comm = state.store.get_community_by_slug(slug)
    if not comm:
        raise HTTPException(status_code=404, detail=f"Community '{slug}' not found")
    if not user_can_access_community(user, state, comm.community_id):
        raise HTTPException(status_code=403, detail="Not a member of this community")
    members = state.store.list_community_members(comm.community_id)
    return [
        {
            "user": u.model_dump(mode="json"),
            "roles": [r.value for r in roles],
        }
        for u, roles in members
    ]


@router.post("/communities/{slug}/members")
async def update_member_role(
    slug: str,
    body: MemberRoleRequest,
    user: User = Depends(require_user),
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    comm = state.store.get_community_by_slug(slug)
    if not comm:
        raise HTTPException(status_code=404, detail=f"Community '{slug}' not found")
    require_community_role(user, state, comm.community_id, {Role.COMMUNITY_ADMIN})
    if not state.store.get_user(body.user_id):
        raise HTTPException(status_code=404, detail=f"User '{body.user_id}' not found")

    ev = RoleAssignment(
        event_id=new_id("rol"),
        user_id=body.user_id,
        community_id=comm.community_id,
        role=body.role,
        action=body.action,
        granted_by=user.user_id,
        reason=body.reason,
    )
    state.store.record_role_event(ev)
    state.store.record_audit_event(
        AuditEvent(
            event_id=new_id("aud"),
            actor_user_id=user.user_id,
            actor_source="UI",
            action=f"ROLE_{body.action}",
            community_id=comm.community_id,
            target_ref=f"{body.user_id}:{body.role.value}",
            details={"reason": body.reason},
        )
    )
    return ev.model_dump(mode="json")


@router.get("/users")
async def list_all_users(
    user: User = Depends(require_user),
    state: AppState = Depends(get_state),
) -> list[dict[str, Any]]:
    return [u.model_dump(mode="json") for u in state.store.list_users()]


# ---------------------------------------------------------------------------
# Policies (Platform Floor + Configurable Per-Workflow-Step Community Rules)
# ---------------------------------------------------------------------------


@router.get("/policies/floor")
async def get_platform_floor_policies(
    state: AppState = Depends(get_state),
) -> list[dict[str, Any]]:
    rules = state.store.list_policy_rules(scope=PolicyScope.GLOBAL)
    return [r.model_dump(mode="json") for r in rules]


@router.put("/policies/floor")
async def update_platform_floor_policy(
    body: PolicyStepUpdateRequest,
    admin: User = Depends(require_platform_admin),
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    rule = PolicyRule(
        policy_version_id=new_id("pol"),
        scope=PolicyScope.GLOBAL,
        community_id=None,
        asset_kind=body.asset_kind,
        source_maturity=body.source_maturity,
        target_maturity=body.target_maturity,
        min_peer_approvals=body.min_peer_approvals,
        allow_fast_track_public=body.allow_fast_track_public,
        enforce_sod=body.enforce_sod,
        require_non_root_sandbox=body.require_non_root_sandbox,
        block_critical_cves=body.block_critical_cves,
        required_checks=body.required_checks,
        allowed_spdx_licenses=body.allowed_spdx_licenses,
        review_checklist=body.review_checklist,
        updated_by=admin.user_id,
    )
    state.store.save_policy_rule(rule)
    state.store.record_audit_event(
        AuditEvent(
            event_id=new_id("aud"),
            actor_user_id=admin.user_id,
            actor_source="UI",
            action="PLATFORM_FLOOR_UPDATED",
            target_ref=f"{body.source_maturity.value}->{body.target_maturity.value}",
            details={"min_peer_approvals": body.min_peer_approvals},
        )
    )
    return rule.model_dump(mode="json")


@router.get("/communities/{slug}/policies")
async def get_community_effective_policies(
    slug: str,
    asset_kind: str = "*",
    state: AppState = Depends(get_state),
) -> list[dict[str, Any]]:
    comm = state.store.get_community_by_slug(slug)
    if not comm:
        raise HTTPException(status_code=404, detail=f"Community '{slug}' not found")
    transitions = [
        (MaturityState.UNDER_DEVELOPMENT, MaturityState.DRAFT),
        (MaturityState.DRAFT, MaturityState.UNDER_REVIEW),
        (MaturityState.UNDER_REVIEW, MaturityState.COMMUNITY),
        (MaturityState.UNDER_REVIEW, MaturityState.PUBLIC),
        (MaturityState.COMMUNITY, MaturityState.PUBLIC),
        (MaturityState.DEPRECATED, MaturityState.COMMUNITY),
        (MaturityState.DEPRECATED, MaturityState.PUBLIC),
    ]
    return [
        state.store.resolve_effective_policy(comm.community_id, asset_kind, s, t).model_dump(
            mode="json"
        )
        for s, t in transitions
    ]


@router.put("/communities/{slug}/policies")
async def update_community_policy_step(
    slug: str,
    body: PolicyStepUpdateRequest,
    user: User = Depends(require_user),
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    comm = state.store.get_community_by_slug(slug)
    if not comm:
        raise HTTPException(status_code=404, detail=f"Community '{slug}' not found")
    require_community_role(user, state, comm.community_id, {Role.COMMUNITY_ADMIN})

    # Verify community value does not attempt to weaken Platform Floor
    current_eff = state.store.resolve_effective_policy(
        comm.community_id, body.asset_kind, body.source_maturity, body.target_maturity
    )
    if body.min_peer_approvals < current_eff.platform_floor_min_peer_approvals:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Cannot set min_peer_approvals={body.min_peer_approvals} below Platform Floor "
                f"({current_eff.platform_floor_min_peer_approvals}) for "
                f"{body.source_maturity.value}->{body.target_maturity.value}."
            ),
        )

    rule = PolicyRule(
        policy_version_id=new_id("pol"),
        scope=PolicyScope.COMMUNITY,
        community_id=comm.community_id,
        asset_kind=body.asset_kind,
        source_maturity=body.source_maturity,
        target_maturity=body.target_maturity,
        min_peer_approvals=body.min_peer_approvals,
        allow_fast_track_public=body.allow_fast_track_public,
        enforce_sod=body.enforce_sod,
        require_non_root_sandbox=body.require_non_root_sandbox,
        block_critical_cves=body.block_critical_cves,
        required_checks=body.required_checks,
        allowed_spdx_licenses=body.allowed_spdx_licenses,
        review_checklist=body.review_checklist,
        updated_by=user.user_id,
    )
    state.store.save_policy_rule(rule)
    eff = state.store.resolve_effective_policy(
        comm.community_id, body.asset_kind, body.source_maturity, body.target_maturity
    )
    state.store.record_audit_event(
        AuditEvent(
            event_id=new_id("aud"),
            actor_user_id=user.user_id,
            actor_source="UI",
            action="COMMUNITY_POLICY_UPDATED",
            community_id=comm.community_id,
            target_ref=f"{body.source_maturity.value}->{body.target_maturity.value}",
            details={"min_peer_approvals": eff.min_peer_approvals},
        )
    )
    return eff.model_dump(mode="json")


# ---------------------------------------------------------------------------
# Asset Catalog, Authoring & Lifecycle Actions
# ---------------------------------------------------------------------------


@router.get("/assets")
async def list_assets(
    community: str | None = None,
    kind: str | None = None,
    maturity: MaturityState | None = None,
    search: str | None = None,
    tag: str | None = None,
    include_retired: bool = False,
    user: User | None = Depends(get_current_user_optional),
    state: AppState = Depends(get_state),
) -> list[dict[str, Any]]:
    items = state.store.list_catalog_assets(
        community_slug=community,
        kind=kind,
        maturity=maturity,
        search=search,
        tag=tag,
        include_inactive=include_retired,
    )
    # Enforce visibility: unauthenticated visitors see ONLY PUBLIC (and public DEPRECATED)
    visible = []
    for a in items:
        is_pub = a.maturity == MaturityState.PUBLIC or (
            a.maturity == MaturityState.DEPRECATED and a.branch_name == "public"
        )
        if is_pub or user_can_access_community(user, state, a.community_id):
            visible.append(a.model_dump(mode="json"))
    return visible


@router.get("/communities/{slug}/assets/{kind}/{asset_id}")
async def get_asset_detail(
    slug: str,
    kind: str,
    asset_id: str,
    version: str | None = None,
    user: User | None = Depends(get_current_user_optional),
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    comm = state.store.get_community_by_slug(slug)
    if not comm:
        raise HTTPException(status_code=404, detail=f"Community '{slug}' not found")
    versions = state.store.list_asset_versions(slug, kind, asset_id)
    if not versions:
        raise HTTPException(status_code=404, detail="Asset not found")
    selected = (
        next((v for v in versions if v.version == version), None) if version else versions[0]
    )
    if not selected:
        raise HTTPException(status_code=404, detail=f"Version '{version}' not found")

    is_pub = selected.maturity == MaturityState.PUBLIC or (
        selected.maturity == MaturityState.DEPRECATED and selected.branch_name == "public"
    )
    if not is_pub and not user_can_access_community(user, state, comm.community_id):
        raise HTTPException(status_code=401, detail="Community membership required")

    prefix = f"assets/{kind}/{asset_id}/"
    ref = selected.git_tag or selected.branch_name
    raw_files = await state.github.list_directory_files(comm.github_repo_full_name, prefix, ref)
    files_text = {
        (k[len(prefix) :] if k.startswith(prefix) else k): v.decode("utf-8", errors="replace")
        for k, v in sorted(raw_files.items())
    }
    reviews = state.store.list_reviews_for_asset(comm.community_id, kind, asset_id)
    tag_info = (
        await state.github.get_tag(comm.github_repo_full_name, selected.git_tag)
        if selected.git_tag
        else None
    )
    return {
        "asset": selected.model_dump(mode="json"),
        "versions": [v.model_dump(mode="json") for v in versions],
        "files": files_text,
        "reviews": [r.model_dump(mode="json") for r in reviews],
        "git_tag_provenance": tag_info.message if tag_info else "",
    }


@router.post("/communities/{slug}/assets/{kind}/{asset_id}/save", status_code=201)
async def save_asset(
    slug: str,
    kind: str,
    asset_id: str,
    body: SaveAssetRequest,
    user: User = Depends(require_user),
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    comm = state.store.get_community_by_slug(slug)
    if not comm:
        raise HTTPException(status_code=404, detail=f"Community '{slug}' not found")
    require_community_role(
        user, state, comm.community_id, {Role.AI_ASSET_DEVELOPER, Role.COMMUNITY_ADMIN}
    )
    try:
        entry = await state.lifecycle.create_or_update_asset(
            actor=user,
            community_slug=slug,
            asset_kind=kind,
            asset_id=asset_id,
            version=body.version,
            files={k: v.encode("utf-8") for k, v in body.files.items()},
            target_channel=body.target_channel,
            commit_message=body.commit_message,
        )
    except (LifecycleError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    state.evict_asset_cache(slug, kind, asset_id)
    return entry.model_dump(mode="json")


@router.post("/communities/{slug}/assets/{kind}/{asset_id}/submit-draft")
async def submit_draft_endpoint(
    slug: str,
    kind: str,
    asset_id: str,
    body: TransitionTargetRequest,
    user: User = Depends(require_user),
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    comm = state.store.get_community_by_slug(slug)
    if not comm:
        raise HTTPException(status_code=404, detail=f"Community '{slug}' not found")
    require_community_role(
        user, state, comm.community_id, {Role.AI_ASSET_DEVELOPER, Role.COMMUNITY_ADMIN}
    )
    try:
        pr, ev = await state.lifecycle.submit_draft(
            user, slug, kind, asset_id, body.version, body.target_maturity
        )
    except LifecycleError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    state.evict_asset_cache(slug, kind, asset_id)
    return {"pr": pr.model_dump(mode="json"), "policy_gate": ev.model_dump(mode="json")}


@router.post("/communities/{slug}/assets/{kind}/{asset_id}/request-review")
async def request_review_endpoint(
    slug: str,
    kind: str,
    asset_id: str,
    body: TransitionTargetRequest,
    user: User = Depends(require_user),
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    comm = state.store.get_community_by_slug(slug)
    if not comm:
        raise HTTPException(status_code=404, detail=f"Community '{slug}' not found")
    require_community_role(
        user, state, comm.community_id, {Role.AI_ASSET_DEVELOPER, Role.COMMUNITY_ADMIN}
    )
    try:
        pr, ev = await state.lifecycle.request_review(
            user, slug, kind, asset_id, body.version, body.target_maturity
        )
    except LifecycleError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    state.evict_asset_cache(slug, kind, asset_id)
    return {"pr": pr.model_dump(mode="json"), "policy_gate": ev.model_dump(mode="json")}


@router.post("/communities/{slug}/assets/{kind}/{asset_id}/promote-public")
async def start_promote_public_endpoint(
    slug: str,
    kind: str,
    asset_id: str,
    body: TransitionTargetRequest,
    user: User = Depends(require_user),
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    comm = state.store.get_community_by_slug(slug)
    if not comm:
        raise HTTPException(status_code=404, detail=f"Community '{slug}' not found")
    require_community_role(
        user,
        state,
        comm.community_id,
        {Role.AI_ASSET_DEVELOPER, Role.REVIEWER, Role.COMMUNITY_ADMIN},
    )
    try:
        pr, ev = await state.lifecycle.start_promote_community_to_public(
            user, slug, kind, asset_id, body.version
        )
    except LifecycleError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"pr": pr.model_dump(mode="json"), "policy_gate": ev.model_dump(mode="json")}


@router.post("/communities/{slug}/assets/{kind}/{asset_id}/complete-promotion")
async def complete_promotion_endpoint(
    slug: str,
    kind: str,
    asset_id: str,
    body: CompletePromotionRequest,
    user: User = Depends(require_user),
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    comm = state.store.get_community_by_slug(slug)
    if not comm:
        raise HTTPException(status_code=404, detail=f"Community '{slug}' not found")
    require_community_role(
        user,
        state,
        comm.community_id,
        {Role.AI_ASSET_DEVELOPER, Role.REVIEWER, Role.COMMUNITY_ADMIN},
    )
    try:
        entry = await state.lifecycle.complete_promotion(
            actor=user,
            community_slug=slug,
            pr_number=body.pr_number,
            asset_kind=kind,
            asset_id=asset_id,
            version=body.version,
            source_maturity=body.source_maturity,
            target_maturity=body.target_maturity,
        )
    except LifecycleError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    state.evict_asset_cache(slug, kind, asset_id)
    return entry.model_dump(mode="json")


@router.post("/communities/{slug}/assets/{kind}/{asset_id}/deprecate")
async def deprecate_asset_endpoint(
    slug: str,
    kind: str,
    asset_id: str,
    body: DeprecateRequest,
    user: User = Depends(require_user),
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    comm = state.store.get_community_by_slug(slug)
    if not comm:
        raise HTTPException(status_code=404, detail=f"Community '{slug}' not found")
    require_community_role(
        user, state, comm.community_id, {Role.AI_ASSET_DEVELOPER, Role.COMMUNITY_ADMIN}
    )
    try:
        entry = await state.lifecycle.deprecate_asset(
            actor=user,
            community_slug=slug,
            asset_kind=kind,
            asset_id=asset_id,
            version=body.version,
            reason=body.reason,
            sunset_at=body.sunset_at,
            replaced_by=body.replaced_by,
        )
    except LifecycleError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    state.evict_asset_cache(slug, kind, asset_id)
    return entry.model_dump(mode="json")


@router.post("/communities/{slug}/assets/{kind}/{asset_id}/retire")
async def retire_asset_endpoint(
    slug: str,
    kind: str,
    asset_id: str,
    body: RetireRequest,
    user: User = Depends(require_user),
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    comm = state.store.get_community_by_slug(slug)
    if not comm:
        raise HTTPException(status_code=404, detail=f"Community '{slug}' not found")
    require_community_role(user, state, comm.community_id, {Role.COMMUNITY_ADMIN})
    try:
        entry = await state.lifecycle.retire_asset(
            actor=user,
            community_slug=slug,
            asset_kind=kind,
            asset_id=asset_id,
            version=body.version,
            reason=body.reason,
            revocation_mode=body.revocation_mode,
        )
    except LifecycleError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    state.evict_asset_cache(slug, kind, asset_id)
    return entry.model_dump(mode="json")


# ---------------------------------------------------------------------------
# Review Workbench & Permanent Review Ledger
# ---------------------------------------------------------------------------


@router.get("/communities/{slug}/prs")
async def list_community_prs(
    slug: str,
    pr_state: str = Query(default="open", alias="state", pattern="^(open|closed|all)$"),
    user: User = Depends(require_user),
    state: AppState = Depends(get_state),
) -> list[dict[str, Any]]:
    comm = state.store.get_community_by_slug(slug)
    if not comm:
        raise HTTPException(status_code=404, detail=f"Community '{slug}' not found")
    if not user_can_access_community(user, state, comm.community_id):
        raise HTTPException(status_code=403, detail="Community membership required")
    prs = await state.github.list_pull_requests(comm.github_repo_full_name, state=pr_state)
    out: list[dict[str, Any]] = []
    for pr in prs:
        coords = parse_asset_coords_from_branch(pr.head_branch)
        entry: dict[str, Any] = {
            **pr.model_dump(mode="json"),
            "community_slug": comm.slug,
            "asset_kind": coords[0] if coords else None,
            "asset_id": coords[1] if coords else None,
            "version": coords[2] if coords else None,
        }
        if coords and pr.state == "open":
            ev = await state.policy_gate.evaluate_pr(
                comm, pr, coords[0], coords[1], emit_check_run=False
            )
            entry["policy_gate"] = ev.model_dump(mode="json")
        out.append(entry)
    return out


@router.get("/communities/{slug}/prs/{pr_number}")
async def get_pr_workbench_detail(
    slug: str,
    pr_number: int,
    user: User = Depends(require_user),
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    comm = state.store.get_community_by_slug(slug)
    if not comm:
        raise HTTPException(status_code=404, detail=f"Community '{slug}' not found")
    if not user_can_access_community(user, state, comm.community_id):
        raise HTTPException(status_code=403, detail="Community membership required")
    pr = await state.github.get_pull_request(comm.github_repo_full_name, pr_number)
    if not pr:
        raise HTTPException(status_code=404, detail=f"PR #{pr_number} not found")
    coords = parse_asset_coords_from_branch(pr.head_branch)
    diffs = await state.github.get_pr_diff(comm.github_repo_full_name, pr_number)
    reviews = state.store.list_reviews_for_pr(comm.community_id, pr_number)
    evaluation = (
        await state.policy_gate.evaluate_pr(comm, pr, coords[0], coords[1], emit_check_run=False)
        if coords
        else None
    )
    return {
        "pr": pr.model_dump(mode="json"),
        "asset_kind": coords[0] if coords else None,
        "asset_id": coords[1] if coords else None,
        "version": coords[2] if coords else None,
        "diffs": [d.model_dump(mode="json") for d in diffs],
        "reviews": [r.model_dump(mode="json") for r in reviews],
        "policy_gate": evaluation.model_dump(mode="json") if evaluation else None,
    }


@router.post("/communities/{slug}/prs/{pr_number}/reviews", status_code=201)
async def submit_pr_review_endpoint(
    slug: str,
    pr_number: int,
    body: SubmitReviewRequest,
    user: User = Depends(require_user),
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    comm = state.store.get_community_by_slug(slug)
    if not comm:
        raise HTTPException(status_code=404, detail=f"Community '{slug}' not found")
    require_community_role(
        user, state, comm.community_id, {Role.REVIEWER, Role.COMMUNITY_ADMIN}, allow_platform_admin=False
    )
    try:
        att, ev = await state.lifecycle.submit_ui_review(
            reviewer=user,
            community_slug=slug,
            pr_number=pr_number,
            asset_kind=body.asset_kind,
            asset_id=body.asset_id,
            version=body.version,
            source_maturity=body.source_maturity,
            target_maturity=body.target_maturity,
            decision=body.decision,
            comment=body.comment,
            checklist=body.checklist,
            inline_comments=body.inline_comments,
            return_to_draft=body.return_to_draft,
        )
    except LifecycleError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"attestation": att.model_dump(mode="json"), "policy_gate": ev.model_dump(mode="json")}


@router.get("/communities/{slug}/assets/{kind}/{asset_id}/reviews")
async def list_permanent_asset_reviews(
    slug: str,
    kind: str,
    asset_id: str,
    version: str | None = None,
    state: AppState = Depends(get_state),
) -> list[dict[str, Any]]:
    comm = state.store.get_community_by_slug(slug)
    if not comm:
        raise HTTPException(status_code=404, detail=f"Community '{slug}' not found")
    reviews = state.store.list_reviews_for_asset(comm.community_id, kind, asset_id, version=version)
    return [r.model_dump(mode="json") for r in reviews]


# ---------------------------------------------------------------------------
# Audit & Telemetry
# ---------------------------------------------------------------------------


@router.get("/audit")
async def list_audit_events(
    community: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    user: User = Depends(require_user),
    state: AppState = Depends(get_state),
) -> list[dict[str, Any]]:
    comm_id: str | None = None
    if community:
        comm = state.store.get_community_by_slug(community)
        if not comm:
            raise HTTPException(status_code=404, detail=f"Community '{community}' not found")
        if not user_can_access_community(user, state, comm.community_id):
            raise HTTPException(status_code=403, detail="Community membership required")
        comm_id = comm.community_id
    elif not user.is_platform_admin:
        raise HTTPException(status_code=403, detail="Platform Admin required for global audit log")
    events = state.store.list_audit_events(community_id=comm_id, limit=limit)
    return [e.model_dump(mode="json") for e in events]


@router.get("/telemetry")
async def get_telemetry(
    community: str | None = None,
    user: User = Depends(require_user),
    state: AppState = Depends(get_state),
) -> dict[str, Any]:
    comm_id: str | None = None
    if community:
        comm = state.store.get_community_by_slug(community)
        if not comm:
            raise HTTPException(status_code=404, detail=f"Community '{community}' not found")
        comm_id = comm.community_id
    return state.store.get_telemetry_summary(community_id=comm_id)
