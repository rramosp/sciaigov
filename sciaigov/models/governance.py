"""Governance, RBAC, monotonic policy resolution, review ledger, and catalog models."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from sciaigov.models.enums import (
    MaturityState,
    PolicyScope,
    ReviewDecision,
    ReviewSource,
    RevocationMode,
    Role,
)


def utc_now() -> datetime:
    return datetime.now(UTC)


class User(BaseModel):
    user_id: str
    email: str = ""
    display_name: str
    orcid: str | None = None
    github_user_id: int | None = None
    github_username: str | None = None
    is_platform_admin: bool = False
    status: Literal["ACTIVE", "SUSPENDED"] = "ACTIVE"
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class CommunityBranding(BaseModel):
    accent_color: str = "#00D1FF"
    logo_url: str | None = None
    badge_text: str | None = None


class Community(BaseModel):
    community_id: str
    slug: str = Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=64)
    name: str
    description: str = ""
    github_org: str
    github_repo_name: str
    github_repo_id: int | None = None
    repo_visibility: Literal["private", "public"] = "private"
    branding: CommunityBranding = Field(default_factory=CommunityBranding)
    status: Literal["ACTIVE", "ARCHIVED"] = "ACTIVE"
    created_by: str
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)

    @property
    def github_repo_full_name(self) -> str:
        return f"{self.github_org}/{self.github_repo_name}"


class RoleAssignment(BaseModel):
    event_id: str
    user_id: str
    community_id: str
    role: Role
    action: Literal["GRANT", "REVOKE"] = "GRANT"
    granted_by: str
    reason: str = ""
    effective_at: datetime = Field(default_factory=utc_now)


class PolicyGateConfig(BaseModel):
    """Extensible workflow gate descriptor (future-proofed for HITL & webhooks)."""

    gate_type: Literal[
        "automated_check",
        "peer_review_quorum",
        "domain_expert_signoff",
        "hitl_approval_gate",
        "external_webhook_gate",
    ]
    name: str
    config: dict[str, Any] = Field(default_factory=dict)


class PolicyRule(BaseModel):
    """Per-workflow-step policy configuration (GLOBAL floor or COMMUNITY override)."""

    policy_version_id: str
    scope: PolicyScope
    community_id: str | None = None  # None when scope == GLOBAL
    asset_kind: str = "*"  # "*" applies to all asset kinds, or specific kind
    source_maturity: MaturityState
    target_maturity: MaturityState
    min_peer_approvals: int = Field(default=0, ge=0)
    allow_fast_track_public: bool = True
    enforce_sod: bool = True
    require_non_root_sandbox: bool = True
    block_critical_cves: bool = True
    required_checks: list[str] = Field(default_factory=list)
    allowed_spdx_licenses: list[str] = Field(default_factory=list)
    review_checklist: list[str] = Field(default_factory=list)
    gates: list[PolicyGateConfig] = Field(default_factory=list)
    updated_by: str = "system"
    effective_at: datetime = Field(default_factory=utc_now)


class EffectivePolicy(BaseModel):
    """Monotonically merged effective policy for a specific transition."""

    community_id: str
    asset_kind: str
    source_maturity: MaturityState
    target_maturity: MaturityState
    min_peer_approvals: int
    platform_floor_min_peer_approvals: int
    allow_fast_track_public: bool
    enforce_sod: bool
    require_non_root_sandbox: bool
    block_critical_cves: bool
    required_checks: list[str]
    allowed_spdx_licenses: list[str]
    review_checklist: list[str]
    gates: list[PolicyGateConfig]


def merge_strictest_policy(
    community_id: str,
    asset_kind: str,
    platform_floor: PolicyRule,
    community_override: PolicyRule | None = None,
) -> EffectivePolicy:
    """Monotonically compose Platform Floor + Community Policy (community can never weaken floor)."""
    if community_override is None:
        return EffectivePolicy(
            community_id=community_id,
            asset_kind=asset_kind,
            source_maturity=platform_floor.source_maturity,
            target_maturity=platform_floor.target_maturity,
            min_peer_approvals=platform_floor.min_peer_approvals,
            platform_floor_min_peer_approvals=platform_floor.min_peer_approvals,
            allow_fast_track_public=platform_floor.allow_fast_track_public,
            enforce_sod=platform_floor.enforce_sod,
            require_non_root_sandbox=platform_floor.require_non_root_sandbox,
            block_critical_cves=platform_floor.block_critical_cves,
            required_checks=sorted(set(platform_floor.required_checks)),
            allowed_spdx_licenses=sorted(set(platform_floor.allowed_spdx_licenses)),
            review_checklist=list(platform_floor.review_checklist),
            gates=list(platform_floor.gates),
        )

    # Numeric thresholds: max(floor, community)
    min_approvals = max(platform_floor.min_peer_approvals, community_override.min_peer_approvals)

    # Required checks: union(floor, community)
    checks = sorted(set(platform_floor.required_checks) | set(community_override.required_checks))

    # Allowed lists: intersection when both non-empty; otherwise whichever constrains
    floor_lic = set(platform_floor.allowed_spdx_licenses)
    comm_lic = set(community_override.allowed_spdx_licenses)
    if floor_lic and comm_lic:
        licenses = sorted(floor_lic & comm_lic)
    else:
        licenses = sorted(floor_lic | comm_lic)

    # Checklist: preserve floor items + unique community items
    checklist: list[str] = list(platform_floor.review_checklist)
    for item in community_override.review_checklist:
        if item not in checklist:
            checklist.append(item)

    # Gates: preserve floor gates + extra community gates
    gates: list[PolicyGateConfig] = list(platform_floor.gates)
    seen_gate_names = {(g.gate_type, g.name) for g in gates}
    for gate in community_override.gates:
        if (gate.gate_type, gate.name) not in seen_gate_names:
            gates.append(gate)

    # Boolean safety flags: OR for safety enforcements, AND for permissive flags (fast-track)
    return EffectivePolicy(
        community_id=community_id,
        asset_kind=asset_kind,
        source_maturity=platform_floor.source_maturity,
        target_maturity=platform_floor.target_maturity,
        min_peer_approvals=min_approvals,
        platform_floor_min_peer_approvals=platform_floor.min_peer_approvals,
        allow_fast_track_public=(
            platform_floor.allow_fast_track_public and community_override.allow_fast_track_public
        ),
        enforce_sod=platform_floor.enforce_sod or community_override.enforce_sod,
        require_non_root_sandbox=(
            platform_floor.require_non_root_sandbox or community_override.require_non_root_sandbox
        ),
        block_critical_cves=(
            platform_floor.block_critical_cves or community_override.block_critical_cves
        ),
        required_checks=checks,
        allowed_spdx_licenses=licenses,
        review_checklist=checklist,
        gates=gates,
    )


class InlineComment(BaseModel):
    path: str
    line: int | None = None
    body: str


class ReviewAttestation(BaseModel):
    """Permanent immutable peer-review record (3-layer preservation ledger)."""

    attestation_id: str
    pr_number: int
    pr_url: str = ""
    github_repo_id: int | None = None
    head_sha: str
    community_id: str
    asset_kind: str
    asset_id: str
    version: str
    source_maturity: MaturityState
    target_maturity: MaturityState
    reviewer_user_id: str
    reviewer_display_name: str = ""
    reviewer_github_id: int | None = None
    reviewer_orcid: str | None = None
    source: ReviewSource
    decision: ReviewDecision
    checklist: dict[str, bool] = Field(default_factory=dict)
    comment: str = ""
    inline_comments: list[InlineComment] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utc_now)


class CatalogAsset(BaseModel):
    """Materialized catalog projection of an asset at a specific maturity & version."""

    community_id: str
    community_slug: str = ""
    kind: str
    asset_id: str
    maturity: MaturityState
    version: str
    branch_name: str
    commit_sha: str
    git_tag: str | None = None
    pr_number: int | None = None
    pr_url: str | None = None
    revocation_mode: RevocationMode = RevocationMode.NONE
    title: str
    summary: str
    license: str = "Apache-2.0"
    tags: list[str] = Field(default_factory=list)
    authors: list[dict[str, Any]] = Field(default_factory=list)
    dependencies: list[dict[str, Any]] = Field(default_factory=list)
    manifest: dict[str, Any] = Field(default_factory=dict)
    is_active: bool = True
    updated_at: datetime = Field(default_factory=utc_now)


class ApiToken(BaseModel):
    token_id: str
    owner_user_id: str
    community_id: str | None = None  # None = user's cross-community PAT
    name: str
    token_hash: str
    scopes: list[str] = Field(default_factory=lambda: ["assets:read"])
    expires_at: datetime | None = None
    revoked_at: datetime | None = None
    created_at: datetime = Field(default_factory=utc_now)


class AuditEvent(BaseModel):
    event_id: str
    timestamp: datetime = Field(default_factory=utc_now)
    actor_user_id: str
    actor_source: Literal["UI", "GITHUB", "API", "OPS", "SYSTEM"] = "UI"
    action: str
    community_id: str | None = None
    target_ref: str = ""
    details: dict[str, Any] = Field(default_factory=dict)
    correlation_id: str = ""


class UsageTelemetry(BaseModel):
    timestamp: datetime = Field(default_factory=utc_now)
    community_id: str
    kind: str
    asset_id: str
    ref_requested: str
    resolved_version: str
    client_agent: str = ""
    http_status: int = 200
    latency_ms: float = 0.0
