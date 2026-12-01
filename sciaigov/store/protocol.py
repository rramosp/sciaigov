"""Typed MetadataStore protocol and baseline policy builders."""

from __future__ import annotations

import uuid
from typing import Protocol, runtime_checkable

from sciaigov.config import AppConfig
from sciaigov.models import (
    ApiToken,
    AuditEvent,
    CatalogAsset,
    Community,
    EffectivePolicy,
    MaturityState,
    PolicyGateConfig,
    PolicyRule,
    PolicyScope,
    ReviewAttestation,
    Role,
    RoleAssignment,
    UsageTelemetry,
    User,
)

DEFAULT_REQUIRED_CHECKS: dict[MaturityState, list[str]] = {
    MaturityState.DRAFT: ["envelope-schema", "kind-schema", "secret-scan", "size-and-binary-guard"],
    MaturityState.UNDER_REVIEW: [
        "envelope-schema",
        "kind-schema",
        "secret-scan",
        "size-and-binary-guard",
        "semver-monotonicity",
        "license-spdx",
    ],
    MaturityState.COMMUNITY: [
        "envelope-schema",
        "kind-schema",
        "secret-scan",
        "size-and-binary-guard",
        "semver-monotonicity",
        "license-spdx",
        "static-safety",
        "single-asset-scope",
    ],
    MaturityState.PUBLIC: [
        "envelope-schema",
        "kind-schema",
        "secret-scan",
        "size-and-binary-guard",
        "semver-monotonicity",
        "license-spdx",
        "static-safety",
        "single-asset-scope",
        "public-docs-complete",
    ],
}

DEFAULT_CHECKLIST: list[str] = [
    "Scientific accuracy and domain soundness verified",
    "No hardcoded credentials, private data, or unsafe tool instructions",
    "Reproducibility metadata (version, license, dependencies) is complete",
]


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


def build_default_platform_policies(config: AppConfig) -> list[PolicyRule]:
    """Construct baseline GLOBAL Platform Floor PolicyRules from config.yaml."""
    rules: list[PolicyRule] = []
    floor_cfg = config.platform_policy_floor
    for key, min_approvals in floor_cfg.min_peer_approvals.items():
        if "->" not in key:
            continue
        src_str, tgt_str = key.split("->", 1)
        src = MaturityState(src_str.strip())
        tgt = MaturityState(tgt_str.strip())
        checks = list(DEFAULT_REQUIRED_CHECKS.get(tgt, ["envelope-schema", "secret-scan"]))
        gates = [
            PolicyGateConfig(gate_type="automated_check", name="baseline-guardrails"),
        ]
        if min_approvals > 0:
            gates.append(
                PolicyGateConfig(
                    gate_type="peer_review_quorum",
                    name="peer-review-quorum",
                    config={"min_peer_approvals": min_approvals},
                )
            )
        rules.append(
            PolicyRule(
                policy_version_id=new_id("pol"),
                scope=PolicyScope.GLOBAL,
                community_id=None,
                asset_kind="*",
                source_maturity=src,
                target_maturity=tgt,
                min_peer_approvals=min_approvals,
                allow_fast_track_public=floor_cfg.allow_fast_track_public,
                enforce_sod=True,
                require_non_root_sandbox=(tgt in {MaturityState.COMMUNITY, MaturityState.PUBLIC}),
                block_critical_cves=(tgt == MaturityState.PUBLIC),
                required_checks=checks,
                review_checklist=list(DEFAULT_CHECKLIST) if min_approvals > 0 else [],
                gates=gates,
                updated_by="system",
            )
        )
    return rules


def build_community_default_policies(
    community_id: str,
    quorums: dict[str, int],
    updated_by: str = "system",
) -> list[PolicyRule]:
    """Build per-workflow-step Community PolicyRules (defaulting to quorum 3 on review steps)."""
    rules: list[PolicyRule] = []
    for key, quorum in quorums.items():
        if "->" not in key:
            continue
        src_str, tgt_str = key.split("->", 1)
        src = MaturityState(src_str.strip())
        tgt = MaturityState(tgt_str.strip())
        rules.append(
            PolicyRule(
                policy_version_id=new_id("pol"),
                scope=PolicyScope.COMMUNITY,
                community_id=community_id,
                asset_kind="*",
                source_maturity=src,
                target_maturity=tgt,
                min_peer_approvals=quorum,
                allow_fast_track_public=True,
                enforce_sod=True,
                require_non_root_sandbox=(tgt in {MaturityState.COMMUNITY, MaturityState.PUBLIC}),
                block_critical_cves=(tgt == MaturityState.PUBLIC),
                required_checks=list(DEFAULT_REQUIRED_CHECKS.get(tgt, [])),
                review_checklist=list(DEFAULT_CHECKLIST),
                gates=[
                    PolicyGateConfig(
                        gate_type="peer_review_quorum",
                        name="community-review-quorum",
                        config={"min_peer_approvals": quorum},
                    )
                ],
                updated_by=updated_by,
            )
        )
    return rules


@runtime_checkable
class MetadataStore(Protocol):
    """Abstract storage interface implemented by BigQueryMetadataStore and InMemoryMetadataStore."""

    # Health & Migrations
    def ping(self) -> bool: ...
    def apply_migrations(self) -> list[str]: ...
    def invalidate_cache(self) -> None: ...

    # Users
    def upsert_user(self, user: User) -> User: ...
    def get_user(self, user_id: str) -> User | None: ...
    def get_user_by_github_id(self, github_user_id: int) -> User | None: ...
    def get_user_by_github_username(self, github_username: str) -> User | None: ...
    def list_users(self) -> list[User]: ...

    # Communities
    def upsert_community(self, community: Community) -> Community: ...
    def get_community(self, community_id: str) -> Community | None: ...
    def get_community_by_slug(self, slug: str) -> Community | None: ...
    def get_community_by_repo_id(self, github_repo_id: int) -> Community | None: ...
    def list_communities(self) -> list[Community]: ...

    # RBAC Roles
    def record_role_event(self, event: RoleAssignment) -> RoleAssignment: ...
    def get_user_roles(self, user_id: str, community_id: str) -> set[Role]: ...
    def list_community_members(self, community_id: str) -> list[tuple[User, list[Role]]]: ...

    # Policies
    def save_policy_rule(self, rule: PolicyRule) -> PolicyRule: ...
    def list_policy_rules(
        self, scope: PolicyScope | None = None, community_id: str | None = None
    ) -> list[PolicyRule]: ...
    def resolve_effective_policy(
        self,
        community_id: str,
        asset_kind: str,
        source: MaturityState,
        target: MaturityState,
    ) -> EffectivePolicy: ...

    # Review Attestations (Permanent Ledger)
    def add_review_attestation(self, review: ReviewAttestation) -> ReviewAttestation: ...
    def list_reviews_for_pr(
        self, community_id: str, pr_number: int, head_sha: str | None = None
    ) -> list[ReviewAttestation]: ...
    def list_reviews_for_asset(
        self, community_id: str, asset_kind: str, asset_id: str, version: str | None = None
    ) -> list[ReviewAttestation]: ...

    # Catalog Projection
    def upsert_catalog_asset(self, asset: CatalogAsset) -> CatalogAsset: ...
    def list_catalog_assets(
        self,
        community_slug: str | None = None,
        kind: str | None = None,
        maturity: MaturityState | None = None,
        search: str | None = None,
        tag: str | None = None,
        include_inactive: bool = False,
    ) -> list[CatalogAsset]: ...
    def get_catalog_asset(
        self,
        community_slug: str,
        kind: str,
        asset_id: str,
        maturity: MaturityState | None = None,
        version: str | None = None,
    ) -> CatalogAsset | None: ...
    def list_asset_versions(
        self, community_slug: str, kind: str, asset_id: str
    ) -> list[CatalogAsset]: ...

    # API Tokens
    def save_api_token(self, token: ApiToken) -> ApiToken: ...
    def get_api_token_by_hash(self, token_hash: str) -> ApiToken | None: ...
    def list_user_tokens(self, user_id: str) -> list[ApiToken]: ...
    def revoke_api_token(self, token_id: str, owner_user_id: str) -> bool: ...

    # Audit & Telemetry
    def record_audit_event(self, event: AuditEvent) -> AuditEvent: ...
    def list_audit_events(
        self, community_id: str | None = None, limit: int = 100
    ) -> list[AuditEvent]: ...
    def record_telemetry(self, telemetry: UsageTelemetry) -> None: ...
    def get_telemetry_summary(self, community_id: str | None = None) -> dict: ...
