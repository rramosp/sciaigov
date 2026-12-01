"""In-memory MetadataStore implementation for fast unit tests and zero-cloud --mock mode."""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from typing import Any

from sciaigov.config import AppConfig
from sciaigov.models import (
    ApiToken,
    AuditEvent,
    CatalogAsset,
    Community,
    CommunityBranding,
    EffectivePolicy,
    InlineComment,
    MaturityState,
    PolicyRule,
    PolicyScope,
    ReviewAttestation,
    ReviewDecision,
    ReviewSource,
    Role,
    RoleAssignment,
    UsageTelemetry,
    User,
    merge_strictest_policy,
)
from sciaigov.store.protocol import (
    build_community_default_policies,
    build_default_platform_policies,
    new_id,
)


class InMemoryMetadataStore:
    """Thread-safe in-memory MetadataStore mirroring BigQuery append-only semantics."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._users: dict[str, User] = {}
        self._communities: dict[str, Community] = {}
        self._role_events: list[RoleAssignment] = []
        self._policy_rules: list[PolicyRule] = []
        self._reviews: list[ReviewAttestation] = []
        self._catalog: dict[tuple[str, str, str, str], CatalogAsset] = {}
        self._tokens: dict[str, ApiToken] = {}
        self._audit_events: list[AuditEvent] = []
        self._telemetry: list[UsageTelemetry] = []
        self._migrations: list[str] = ["001_initial_schema"]

    def ping(self) -> bool:
        return True

    def apply_migrations(self) -> list[str]:
        return []

    def invalidate_cache(self) -> None:
        return None

    # -- Users ---------------------------------------------------------------

    def upsert_user(self, user: User) -> User:
        with self._lock:
            user.updated_at = datetime.now(UTC)
            self._users[user.user_id] = user.model_copy(deep=True)
            return user

    def get_user(self, user_id: str) -> User | None:
        with self._lock:
            u = self._users.get(user_id)
            return u.model_copy(deep=True) if u else None

    def get_user_by_github_id(self, github_user_id: int) -> User | None:
        with self._lock:
            for u in self._users.values():
                if u.github_user_id == github_user_id:
                    return u.model_copy(deep=True)
            return None

    def get_user_by_github_username(self, github_username: str) -> User | None:
        target = github_username.lower()
        with self._lock:
            for u in self._users.values():
                if u.github_username and u.github_username.lower() == target:
                    return u.model_copy(deep=True)
            return None

    def list_users(self) -> list[User]:
        with self._lock:
            return sorted(
                [u.model_copy(deep=True) for u in self._users.values()],
                key=lambda x: x.display_name,
            )

    # -- Communities ---------------------------------------------------------

    def upsert_community(self, community: Community) -> Community:
        with self._lock:
            community.updated_at = datetime.now(UTC)
            self._communities[community.community_id] = community.model_copy(deep=True)
            return community

    def get_community(self, community_id: str) -> Community | None:
        with self._lock:
            c = self._communities.get(community_id)
            return c.model_copy(deep=True) if c else None

    def get_community_by_slug(self, slug: str) -> Community | None:
        with self._lock:
            for c in self._communities.values():
                if c.slug == slug:
                    return c.model_copy(deep=True)
            return None

    def get_community_by_repo_id(self, github_repo_id: int) -> Community | None:
        with self._lock:
            for c in self._communities.values():
                if c.github_repo_id == github_repo_id:
                    return c.model_copy(deep=True)
            return None

    def list_communities(self) -> list[Community]:
        with self._lock:
            return sorted(
                [c.model_copy(deep=True) for c in self._communities.values()],
                key=lambda x: x.slug,
            )

    # -- RBAC ----------------------------------------------------------------

    def record_role_event(self, event: RoleAssignment) -> RoleAssignment:
        with self._lock:
            self._role_events.append(event.model_copy(deep=True))
            return event

    def get_user_roles(self, user_id: str, community_id: str) -> set[Role]:
        with self._lock:
            latest: dict[Role, RoleAssignment] = {}
            for ev in self._role_events:
                if ev.user_id == user_id and ev.community_id == community_id:
                    prev = latest.get(ev.role)
                    if prev is None or (ev.effective_at, ev.event_id) >= (
                        prev.effective_at,
                        prev.event_id,
                    ):
                        latest[ev.role] = ev
            return {role for role, ev in latest.items() if ev.action == "GRANT"}

    def list_community_members(self, community_id: str) -> list[tuple[User, list[Role]]]:
        with self._lock:
            user_ids = {ev.user_id for ev in self._role_events if ev.community_id == community_id}
            members: list[tuple[User, list[Role]]] = []
            for uid in user_ids:
                roles = sorted(self.get_user_roles(uid, community_id), key=lambda r: r.value)
                user = self._users.get(uid)
                if user and roles:
                    members.append((user.model_copy(deep=True), roles))
            return sorted(members, key=lambda pair: pair[0].display_name)

    # -- Policies ------------------------------------------------------------

    def save_policy_rule(self, rule: PolicyRule) -> PolicyRule:
        with self._lock:
            self._policy_rules.append(rule.model_copy(deep=True))
            return rule

    def list_policy_rules(
        self, scope: PolicyScope | None = None, community_id: str | None = None
    ) -> list[PolicyRule]:
        with self._lock:
            latest: dict[tuple[str, str, str, str, str], PolicyRule] = {}
            for rule in self._policy_rules:
                key = (
                    rule.scope.value,
                    rule.community_id or "__GLOBAL__",
                    rule.asset_kind,
                    rule.source_maturity.value,
                    rule.target_maturity.value,
                )
                prev = latest.get(key)
                if prev is None or (rule.effective_at, rule.policy_version_id) >= (
                    prev.effective_at,
                    prev.policy_version_id,
                ):
                    latest[key] = rule
            out = list(latest.values())
            if scope is not None:
                out = [r for r in out if r.scope == scope]
            if community_id is not None:
                out = [r for r in out if r.community_id == community_id]
            return [r.model_copy(deep=True) for r in out]

    def resolve_effective_policy(
        self,
        community_id: str,
        asset_kind: str,
        source: MaturityState,
        target: MaturityState,
    ) -> EffectivePolicy:
        global_rules = self.list_policy_rules(scope=PolicyScope.GLOBAL)
        comm_rules = self.list_policy_rules(scope=PolicyScope.COMMUNITY, community_id=community_id)

        def _pick(rules: list[PolicyRule]) -> PolicyRule | None:
            for r in rules:
                if (
                    r.source_maturity == source
                    and r.target_maturity == target
                    and r.asset_kind == asset_kind
                ):
                    return r
            for r in rules:
                if (
                    r.source_maturity == source
                    and r.target_maturity == target
                    and r.asset_kind == "*"
                ):
                    return r
            return None

        floor = _pick(global_rules) or PolicyRule(
            policy_version_id=new_id("pol"),
            scope=PolicyScope.GLOBAL,
            asset_kind=asset_kind,
            source_maturity=source,
            target_maturity=target,
            min_peer_approvals=0,
        )
        override = _pick(comm_rules)
        return merge_strictest_policy(community_id, asset_kind, floor, override)

    # -- Review Attestations -------------------------------------------------

    def add_review_attestation(self, review: ReviewAttestation) -> ReviewAttestation:
        with self._lock:
            self._reviews.append(review.model_copy(deep=True))
            return review

    def list_reviews_for_pr(
        self, community_id: str, pr_number: int, head_sha: str | None = None
    ) -> list[ReviewAttestation]:
        with self._lock:
            res = [
                r.model_copy(deep=True)
                for r in self._reviews
                if r.community_id == community_id
                and r.pr_number == pr_number
                and (head_sha is None or r.head_sha == head_sha)
            ]
            return sorted(res, key=lambda x: x.created_at)

    def list_reviews_for_asset(
        self, community_id: str, asset_kind: str, asset_id: str, version: str | None = None
    ) -> list[ReviewAttestation]:
        with self._lock:
            res = [
                r.model_copy(deep=True)
                for r in self._reviews
                if r.community_id == community_id
                and r.asset_kind == asset_kind
                and r.asset_id == asset_id
                and (version is None or r.version == version)
            ]
            return sorted(res, key=lambda x: x.created_at, reverse=True)

    # -- Catalog Projection --------------------------------------------------

    def upsert_catalog_asset(self, asset: CatalogAsset) -> CatalogAsset:
        with self._lock:
            asset.updated_at = datetime.now(UTC)
            key = (asset.community_id, asset.kind, asset.asset_id, asset.version)
            self._catalog[key] = asset.model_copy(deep=True)
            return asset

    def list_catalog_assets(
        self,
        community_slug: str | None = None,
        kind: str | None = None,
        maturity: MaturityState | None = None,
        search: str | None = None,
        tag: str | None = None,
        include_inactive: bool = False,
    ) -> list[CatalogAsset]:
        with self._lock:
            items = list(self._catalog.values())
            if not include_inactive:
                items = [a for a in items if a.is_active]
            if community_slug:
                items = [a for a in items if a.community_slug == community_slug]
            if kind:
                items = [a for a in items if a.kind == kind]
            if maturity:
                items = [a for a in items if a.maturity == maturity]
            if tag:
                items = [a for a in items if tag in a.tags]
            if search:
                q = search.lower()
                items = [
                    a
                    for a in items
                    if q in a.asset_id.lower()
                    or q in a.title.lower()
                    or q in a.summary.lower()
                    or any(q in t.lower() for t in a.tags)
                ]
            return sorted(
                [a.model_copy(deep=True) for a in items],
                key=lambda x: x.updated_at,
                reverse=True,
            )

    def get_catalog_asset(
        self,
        community_slug: str,
        kind: str,
        asset_id: str,
        maturity: MaturityState | None = None,
        version: str | None = None,
    ) -> CatalogAsset | None:
        versions = self.list_asset_versions(community_slug, kind, asset_id)
        if version:
            for item in versions:
                if item.version == version:
                    return item
            return None
        if maturity:
            for item in versions:
                if item.maturity == maturity and item.is_active:
                    return item
            return None
        return versions[0] if versions else None

    def list_asset_versions(
        self, community_slug: str, kind: str, asset_id: str
    ) -> list[CatalogAsset]:
        with self._lock:
            items = [
                a.model_copy(deep=True)
                for a in self._catalog.values()
                if a.community_slug == community_slug
                and a.kind == kind
                and a.asset_id == asset_id
            ]
            return sorted(items, key=lambda x: x.updated_at, reverse=True)

    # -- API Tokens ----------------------------------------------------------

    def save_api_token(self, token: ApiToken) -> ApiToken:
        with self._lock:
            self._tokens[token.token_id] = token.model_copy(deep=True)
            return token

    def get_api_token_by_hash(self, token_hash: str) -> ApiToken | None:
        with self._lock:
            for tok in self._tokens.values():
                if tok.token_hash == token_hash and tok.revoked_at is None:
                    return tok.model_copy(deep=True)
            return None

    def list_user_tokens(self, user_id: str) -> list[ApiToken]:
        with self._lock:
            return [
                t.model_copy(deep=True)
                for t in self._tokens.values()
                if t.owner_user_id == user_id and t.revoked_at is None
            ]

    def revoke_api_token(self, token_id: str, owner_user_id: str) -> bool:
        with self._lock:
            tok = self._tokens.get(token_id)
            if tok and tok.owner_user_id == owner_user_id and tok.revoked_at is None:
                tok.revoked_at = datetime.now(UTC)
                return True
            return False

    # -- Audit & Telemetry ---------------------------------------------------

    def record_audit_event(self, event: AuditEvent) -> AuditEvent:
        with self._lock:
            self._audit_events.append(event.model_copy(deep=True))
            return event

    def list_audit_events(
        self, community_id: str | None = None, limit: int = 100
    ) -> list[AuditEvent]:
        with self._lock:
            events = self._audit_events
            if community_id:
                events = [e for e in events if e.community_id == community_id]
            return [
                e.model_copy(deep=True)
                for e in sorted(events, key=lambda x: x.timestamp, reverse=True)[:limit]
            ]

    def record_telemetry(self, telemetry: UsageTelemetry) -> None:
        with self._lock:
            self._telemetry.append(telemetry.model_copy(deep=True))

    def get_telemetry_summary(self, community_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            items = self._telemetry
            if community_id:
                items = [t for t in items if t.community_id == community_id]
            counts: dict[tuple[str, str], list[float]] = {}
            for item in items:
                counts.setdefault((item.kind, item.asset_id), []).append(item.latency_ms)
            top = [
                {
                    "kind": k,
                    "asset_id": aid,
                    "requests": len(lats),
                    "avg_latency_ms": round(sum(lats) / len(lats), 2),
                }
                for (k, aid), lats in sorted(
                    counts.items(), key=lambda kv: len(kv[1]), reverse=True
                )[:25]
            ]
            return {"total_requests": len(items), "top_assets": top}


def seed_demo_data(store: InMemoryMetadataStore, config: AppConfig) -> None:
    """Seed Platform Floor policies, initial communities, test personas, and sample review history."""
    # 1. Platform Floor policies
    for rule in build_default_platform_policies(config):
        store.save_policy_rule(rule)

    # 2. Seed personas covering all 5 roles + 3 independent reviewers for quorum=3 testing
    personas = [
        User(
            user_id="usr_platform_admin",
            email="admin@fdl.ai",
            display_name="Dr. Elena Vance (Platform Admin)",
            orcid="0000-0001-0000-0001",
            github_user_id=1001,
            github_username=config.auth.bootstrap_admin_github or "elena-admin",
            is_platform_admin=True,
        ),
        User(
            user_id="usr_comm_admin",
            email="helio-lead@fdl.ai",
            display_name="Dr. Marcus Chen (Community Admin)",
            orcid="0000-0001-0000-0002",
            github_user_id=1002,
            github_username="marcus-lead",
        ),
        User(
            user_id="usr_dev_alice",
            email="alice@fdl.ai",
            display_name="Alice Patel (AI Asset Developer)",
            orcid="0000-0001-0000-0003",
            github_user_id=1003,
            github_username="alice-dev",
        ),
        User(
            user_id="usr_rev_bob",
            email="bob@fdl.ai",
            display_name="Dr. Bob Kowalski (Reviewer 1)",
            orcid="0000-0001-0000-0004",
            github_user_id=1004,
            github_username="bob-reviewer",
        ),
        User(
            user_id="usr_rev_carol",
            email="carol@fdl.ai",
            display_name="Dr. Carol Okafor (Reviewer 2 — UI Only)",
            orcid="0000-0001-0000-0005",
            github_user_id=None,  # Demonstrates UI-only scientist without GitHub account
            github_username=None,
        ),
        User(
            user_id="usr_rev_dave",
            email="dave@fdl.ai",
            display_name="Dr. Dave Morales (Reviewer 3)",
            orcid="0000-0001-0000-0006",
            github_user_id=1006,
            github_username="dave-reviewer",
        ),
        User(
            user_id="usr_sci_eve",
            email="eve@fdl.ai",
            display_name="Dr. Eve Sato (Science User)",
            orcid="0000-0001-0000-0007",
            github_user_id=None,
            github_username=None,
        ),
    ]
    for user in personas:
        store.upsert_user(user)

    # 3. Seed initial communities (helio-physics & lunar-mission-planning) with quorum=3
    repo_id_counter = 50001
    for comm_cfg in config.initial_communities:
        cid = f"comm_{comm_cfg.slug.replace('-', '_')}"
        comm = Community(
            community_id=cid,
            slug=comm_cfg.slug,
            name=comm_cfg.name,
            description=comm_cfg.description,
            github_org=config.github.organization,
            github_repo_name=config.github.repo_name_for(comm_cfg.slug),
            github_repo_id=repo_id_counter,
            repo_visibility=config.github.default_repo_visibility,
            branding=CommunityBranding(
                accent_color=comm_cfg.accent_color,
                badge_text=comm_cfg.slug.upper(),
            ),
            created_by="usr_platform_admin",
        )
        repo_id_counter += 1
        store.upsert_community(comm)

        for rule in build_community_default_policies(
            community_id=cid,
            quorums=comm_cfg.default_review_quorums,
            updated_by="usr_platform_admin",
        ):
            store.save_policy_rule(rule)

        # Grant roles across all test personas in each community
        role_grants = [
            ("usr_comm_admin", Role.COMMUNITY_ADMIN),
            ("usr_comm_admin", Role.REVIEWER),
            ("usr_dev_alice", Role.AI_ASSET_DEVELOPER),
            ("usr_rev_bob", Role.REVIEWER),
            ("usr_rev_carol", Role.REVIEWER),
            ("usr_rev_dave", Role.REVIEWER),
            ("usr_sci_eve", Role.SCIENCE_USER),
        ]
        for uid, role in role_grants:
            store.record_role_event(
                RoleAssignment(
                    event_id=new_id("rol"),
                    user_id=uid,
                    community_id=cid,
                    role=role,
                    action="GRANT",
                    granted_by="usr_platform_admin",
                    reason="Initial community bootstrap",
                )
            )

    # 4. Seed sample historical permanent review attestations for demo provenance
    helio = store.get_community_by_slug("helio-physics")
    if helio:
        for idx, (uid, name, gid, orcid, src, comment) in enumerate(
            [
                (
                    "usr_rev_bob",
                    "Dr. Bob Kowalski (Reviewer 1)",
                    1004,
                    "0000-0001-0000-0004",
                    ReviewSource.GITHUB,
                    "Validated GOES X-ray flux schema and HTTPS TLS endpoint.",
                ),
                (
                    "usr_rev_carol",
                    "Dr. Carol Okafor (Reviewer 2 — UI Only)",
                    None,
                    "0000-0001-0000-0005",
                    ReviewSource.UI,
                    "Confirmed flare class nomenclature matches NOAA SWPC catalog.",
                ),
                (
                    "usr_rev_dave",
                    "Dr. Dave Morales (Reviewer 3)",
                    1006,
                    "0000-0001-0000-0006",
                    ReviewSource.GITHUB,
                    "Checked rate-limit resilience and SPDX Apache-2.0 license.",
                ),
            ],
            start=1,
        ):
            store.add_review_attestation(
                ReviewAttestation(
                    attestation_id=f"rev_seed_helio_{idx}",
                    pr_number=1,
                    pr_url=f"https://github.com/{helio.github_repo_full_name}/pull/1",
                    github_repo_id=helio.github_repo_id,
                    head_sha="seed000000000000000000000000000000000001",
                    community_id=helio.community_id,
                    asset_kind="mcp_server",
                    asset_id="solar-flare-mcp",
                    version="1.0.0",
                    source_maturity=MaturityState.UNDER_REVIEW,
                    target_maturity=MaturityState.PUBLIC,
                    reviewer_user_id=uid,
                    reviewer_display_name=name,
                    reviewer_github_id=gid,
                    reviewer_orcid=orcid,
                    source=src,
                    decision=ReviewDecision.APPROVE,
                    checklist={
                        "Scientific accuracy and domain soundness verified": True,
                        "No hardcoded credentials, private data, or unsafe tool instructions": True,
                        "Reproducibility metadata (version, license, dependencies) is complete": True,
                    },
                    comment=comment,
                    inline_comments=[
                        InlineComment(
                            path="assets/mcp_server/solar-flare-mcp/server.json",
                            line=12,
                            body="Confirmed streamable-http transport and TLS endpoint.",
                        )
                    ]
                    if idx == 1
                    else [],
                )
            )

    store.record_audit_event(
        AuditEvent(
            event_id=new_id("aud"),
            actor_user_id="usr_platform_admin",
            actor_source="SYSTEM",
            action="PLATFORM_BOOTSTRAPPED",
            target_ref="sciaigov",
            details={
                "communities": [c.slug for c in config.initial_communities],
                "mode": "mock",
            },
        )
    )
