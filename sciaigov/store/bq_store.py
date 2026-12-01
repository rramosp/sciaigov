"""Authoritative Google BigQuery MetadataStore implementation."""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from google.cloud import bigquery

from sciaigov.cache import TTLMemoryCache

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
    RevocationMode,
    Role,
    RoleAssignment,
    UsageTelemetry,
    User,
    merge_strictest_policy,
)
from sciaigov.store.protocol import new_id

logger = logging.getLogger(__name__)
MIGRATIONS_DIR = Path(__file__).parent / "migrations"


class BigQueryMetadataStore:
    """Append-only BigQuery MetadataStore with latest-row views and bounded TTL caching."""

    def __init__(
        self,
        project_id: str,
        dataset_id: str,
        location: str = "US",
        cache_ttl_seconds: int = 45,
        max_bytes_billed: int = 100 * 1024 * 1024,
        client: bigquery.Client | None = None,
    ) -> None:
        self.project_id = project_id
        self.dataset_id = dataset_id
        self.location = location
        self.max_bytes_billed = max_bytes_billed
        self._client = client or bigquery.Client(project=project_id, location=location)
        self._cache: TTLMemoryCache[str, Any] = TTLMemoryCache(
            maxsize=512, ttl=float(cache_ttl_seconds)
        )

    @property
    def dataset_ref(self) -> str:
        return f"{self.project_id}.{self.dataset_id}"

    def _query(
        self,
        sql: str,
        params: list[bigquery.ScalarQueryParameter] | None = None,
    ) -> list[dict[str, Any]]:
        job_config = bigquery.QueryJobConfig(
            query_parameters=params or [],
            maximum_bytes_billed=self.max_bytes_billed,
        )
        job = self._client.query(sql, job_config=job_config, location=self.location)
        return [dict(row.items()) for row in job.result()]

    def _insert_row(self, table_name: str, row: dict[str, Any]) -> None:
        """Append one immutable row using parameterized DML INSERT (zero streaming buffer lock)."""
        columns = list(row.keys())
        placeholders: list[str] = []
        params: list[bigquery.QueryParameter] = []
        for col, val in row.items():
            if isinstance(val, list):
                placeholders.append(f"@{col}")
                params.append(bigquery.ArrayQueryParameter(col, "STRING", [str(v) for v in val]))
            elif isinstance(val, bool):
                placeholders.append(f"@{col}")
                params.append(bigquery.ScalarQueryParameter(col, "BOOL", val))
            elif isinstance(val, int):
                placeholders.append(f"@{col}")
                params.append(bigquery.ScalarQueryParameter(col, "INT64", val))
            elif isinstance(val, float):
                placeholders.append(f"@{col}")
                params.append(bigquery.ScalarQueryParameter(col, "FLOAT64", val))
            elif isinstance(val, datetime):
                placeholders.append(f"@{col}")
                params.append(bigquery.ScalarQueryParameter(col, "TIMESTAMP", val))
            elif val is None:
                placeholders.append("NULL")
            else:
                placeholders.append(f"@{col}")
                params.append(bigquery.ScalarQueryParameter(col, "STRING", str(val)))

        sql = (
            f"INSERT INTO `{self.dataset_ref}.{table_name}` ({', '.join(columns)}) "
            f"VALUES ({', '.join(placeholders)})"
        )
        job_config = bigquery.QueryJobConfig(query_parameters=params)
        self._client.query(sql, job_config=job_config, location=self.location).result()

    def invalidate_cache(self) -> None:
        self._cache.clear()

    def ping(self) -> bool:
        try:
            self._query("SELECT 1 AS ok")
            return True
        except Exception:
            logger.exception("BigQuery ping failed")
            return False

    def ensure_dataset(self) -> None:
        dataset = bigquery.Dataset(self.dataset_ref)
        dataset.location = self.location
        self._client.create_dataset(dataset, exists_ok=True)

    def apply_migrations(self) -> list[str]:
        self.ensure_dataset()
        applied: list[str] = []
        migration_files = sorted(MIGRATIONS_DIR.glob("*.sql"))

        # Check already-applied migrations if table exists
        existing: set[str] = set()
        try:
            rows = self._query(
                f"SELECT migration_id FROM `{self.dataset_ref}.schema_migrations`"
            )
            existing = {r["migration_id"] for r in rows}
        except Exception:
            existing = set()

        for sql_file in migration_files:
            mig_id = sql_file.stem
            if mig_id in existing:
                continue
            raw_sql = sql_file.read_text(encoding="utf-8")
            checksum = hashlib.sha256(raw_sql.encode("utf-8")).hexdigest()
            rendered = raw_sql.replace("{dataset}", self.dataset_ref)
            for stmt in [s.strip() for s in rendered.split(";") if s.strip()]:
                self._client.query(stmt, location=self.location).result()
            self._insert_row(
                "schema_migrations",
                {
                    "migration_id": mig_id,
                    "checksum": checksum,
                    "applied_by": "sciaigov",
                    "applied_at": datetime.now(UTC),
                    "description": sql_file.name,
                },
            )
            applied.append(mig_id)
        self.invalidate_cache()
        return applied

    # -- Users ---------------------------------------------------------------

    @staticmethod
    def _row_to_user(row: dict[str, Any]) -> User:
        return User(
            user_id=row["user_id"],
            email=row.get("email") or "",
            display_name=row["display_name"],
            orcid=row.get("orcid"),
            github_user_id=row.get("github_user_id"),
            github_username=row.get("github_username"),
            is_platform_admin=bool(row.get("is_platform_admin", False)),
            status=row.get("status") or "ACTIVE",
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def upsert_user(self, user: User) -> User:
        user.updated_at = datetime.now(UTC)
        self._insert_row(
            "users",
            {
                "user_id": user.user_id,
                "email": user.email,
                "display_name": user.display_name,
                "orcid": user.orcid,
                "github_user_id": user.github_user_id,
                "github_username": user.github_username,
                "is_platform_admin": user.is_platform_admin,
                "status": user.status,
                "created_at": user.created_at,
                "updated_at": user.updated_at,
            },
        )
        self.invalidate_cache()
        return user

    def get_user(self, user_id: str) -> User | None:
        key = f"user:{user_id}"
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        rows = self._query(
            f"SELECT * FROM `{self.dataset_ref}.v_users` WHERE user_id = @uid LIMIT 1",
            [bigquery.ScalarQueryParameter("uid", "STRING", user_id)],
        )
        res = self._row_to_user(rows[0]) if rows else None
        if res is not None:
            self._cache.set(key, res)
        return res

    def get_user_by_github_id(self, github_user_id: int) -> User | None:
        rows = self._query(
            f"SELECT * FROM `{self.dataset_ref}.v_users` WHERE github_user_id = @gid LIMIT 1",
            [bigquery.ScalarQueryParameter("gid", "INT64", github_user_id)],
        )
        return self._row_to_user(rows[0]) if rows else None

    def get_user_by_github_username(self, github_username: str) -> User | None:
        rows = self._query(
            f"SELECT * FROM `{self.dataset_ref}.v_users` "
            "WHERE LOWER(github_username) = LOWER(@uname) LIMIT 1",
            [bigquery.ScalarQueryParameter("uname", "STRING", github_username)],
        )
        return self._row_to_user(rows[0]) if rows else None

    def list_users(self) -> list[User]:
        rows = self._query(f"SELECT * FROM `{self.dataset_ref}.v_users` ORDER BY display_name")
        return [self._row_to_user(r) for r in rows]

    # -- Communities ---------------------------------------------------------

    @staticmethod
    def _row_to_community(row: dict[str, Any]) -> Community:
        branding_raw = json.loads(row["branding_json"]) if row.get("branding_json") else {}
        return Community(
            community_id=row["community_id"],
            slug=row["slug"],
            name=row["name"],
            description=row.get("description") or "",
            github_org=row["github_org"],
            github_repo_name=row["github_repo_name"],
            github_repo_id=row.get("github_repo_id"),
            repo_visibility=row.get("repo_visibility") or "private",
            branding=CommunityBranding.model_validate(branding_raw),
            status=row.get("status") or "ACTIVE",
            created_by=row["created_by"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def upsert_community(self, community: Community) -> Community:
        community.updated_at = datetime.now(UTC)
        self._insert_row(
            "communities",
            {
                "community_id": community.community_id,
                "slug": community.slug,
                "name": community.name,
                "description": community.description,
                "github_org": community.github_org,
                "github_repo_name": community.github_repo_name,
                "github_repo_id": community.github_repo_id,
                "repo_visibility": community.repo_visibility,
                "branding_json": community.branding.model_dump_json(),
                "status": community.status,
                "created_by": community.created_by,
                "created_at": community.created_at,
                "updated_at": community.updated_at,
            },
        )
        self.invalidate_cache()
        return community

    def get_community(self, community_id: str) -> Community | None:
        rows = self._query(
            f"SELECT * FROM `{self.dataset_ref}.v_communities` WHERE community_id = @cid LIMIT 1",
            [bigquery.ScalarQueryParameter("cid", "STRING", community_id)],
        )
        return self._row_to_community(rows[0]) if rows else None

    def get_community_by_slug(self, slug: str) -> Community | None:
        key = f"comm_slug:{slug}"
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        rows = self._query(
            f"SELECT * FROM `{self.dataset_ref}.v_communities` WHERE slug = @slug LIMIT 1",
            [bigquery.ScalarQueryParameter("slug", "STRING", slug)],
        )
        res = self._row_to_community(rows[0]) if rows else None
        if res is not None:
            self._cache.set(key, res)
        return res

    def get_community_by_repo_id(self, github_repo_id: int) -> Community | None:
        rows = self._query(
            f"SELECT * FROM `{self.dataset_ref}.v_communities` WHERE github_repo_id = @rid LIMIT 1",
            [bigquery.ScalarQueryParameter("rid", "INT64", github_repo_id)],
        )
        return self._row_to_community(rows[0]) if rows else None

    def list_communities(self) -> list[Community]:
        key = "communities:all"
        cached = self._cache.get(key)
        if cached is not None:
            return list(cached)
        rows = self._query(f"SELECT * FROM `{self.dataset_ref}.v_communities` ORDER BY slug")
        res = [self._row_to_community(r) for r in rows]
        self._cache.set(key, res)
        return list(res)

    # -- RBAC Roles ----------------------------------------------------------

    def record_role_event(self, event: RoleAssignment) -> RoleAssignment:
        self._insert_row(
            "role_assignments_events",
            {
                "event_id": event.event_id,
                "user_id": event.user_id,
                "community_id": event.community_id,
                "role": event.role.value,
                "action": event.action,
                "granted_by": event.granted_by,
                "reason": event.reason,
                "effective_at": event.effective_at,
            },
        )
        self.invalidate_cache()
        return event

    def get_user_roles(self, user_id: str, community_id: str) -> set[Role]:
        key = f"roles:{user_id}:{community_id}"
        cached = self._cache.get(key)
        if cached is not None:
            return set(cached)
        rows = self._query(
            f"SELECT role FROM `{self.dataset_ref}.v_active_role_assignments` "
            "WHERE user_id = @uid AND community_id = @cid",
            [
                bigquery.ScalarQueryParameter("uid", "STRING", user_id),
                bigquery.ScalarQueryParameter("cid", "STRING", community_id),
            ],
        )
        roles = {Role(r["role"]) for r in rows}
        self._cache.set(key, roles)
        return set(roles)

    def list_community_members(self, community_id: str) -> list[tuple[User, list[Role]]]:
        rows = self._query(
            f"SELECT r.user_id, r.role FROM `{self.dataset_ref}.v_active_role_assignments` r "
            "WHERE r.community_id = @cid",
            [bigquery.ScalarQueryParameter("cid", "STRING", community_id)],
        )
        by_user: dict[str, list[Role]] = {}
        for r in rows:
            by_user.setdefault(r["user_id"], []).append(Role(r["role"]))
        result: list[tuple[User, list[Role]]] = []
        for uid, roles in by_user.items():
            user = self.get_user(uid)
            if user:
                result.append((user, sorted(roles, key=lambda x: x.value)))
        return result

    # -- Policies ------------------------------------------------------------

    @staticmethod
    def _row_to_policy(row: dict[str, Any]) -> PolicyRule:
        rules_data = json.loads(row["rules_json"])
        return PolicyRule(
            policy_version_id=row["policy_version_id"],
            scope=PolicyScope(row["scope"]),
            community_id=row.get("community_id"),
            asset_kind=row["asset_kind"],
            source_maturity=MaturityState(row["source_maturity"]),
            target_maturity=MaturityState(row["target_maturity"]),
            updated_by=row["updated_by"],
            effective_at=row["effective_at"],
            **rules_data,
        )

    def save_policy_rule(self, rule: PolicyRule) -> PolicyRule:
        payload = rule.model_dump(
            mode="json",
            exclude={
                "policy_version_id",
                "scope",
                "community_id",
                "asset_kind",
                "source_maturity",
                "target_maturity",
                "updated_by",
                "effective_at",
            },
        )
        self._insert_row(
            "policy_rules_versions",
            {
                "policy_version_id": rule.policy_version_id,
                "scope": rule.scope.value,
                "community_id": rule.community_id,
                "asset_kind": rule.asset_kind,
                "source_maturity": rule.source_maturity.value,
                "target_maturity": rule.target_maturity.value,
                "rules_json": json.dumps(payload),
                "updated_by": rule.updated_by,
                "effective_at": rule.effective_at,
            },
        )
        self.invalidate_cache()
        return rule

    def list_policy_rules(
        self, scope: PolicyScope | None = None, community_id: str | None = None
    ) -> list[PolicyRule]:
        clauses: list[str] = []
        params: list[bigquery.ScalarQueryParameter] = []
        if scope is not None:
            clauses.append("scope = @scope")
            params.append(bigquery.ScalarQueryParameter("scope", "STRING", scope.value))
        if community_id is not None:
            clauses.append("community_id = @cid")
            params.append(bigquery.ScalarQueryParameter("cid", "STRING", community_id))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._query(f"SELECT * FROM `{self.dataset_ref}.v_active_policies` {where}", params)
        return [self._row_to_policy(r) for r in rows]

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
            exact = [
                r
                for r in rules
                if r.source_maturity == source
                and r.target_maturity == target
                and r.asset_kind == asset_kind
            ]
            if exact:
                return exact[0]
            wildcard = [
                r
                for r in rules
                if r.source_maturity == source
                and r.target_maturity == target
                and r.asset_kind == "*"
            ]
            return wildcard[0] if wildcard else None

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

    @staticmethod
    def _row_to_review(row: dict[str, Any]) -> ReviewAttestation:
        checklist = json.loads(row["checklist_json"]) if row.get("checklist_json") else {}
        inline_raw = (
            json.loads(row["inline_comments_json"]) if row.get("inline_comments_json") else []
        )
        return ReviewAttestation(
            attestation_id=row["attestation_id"],
            pr_number=int(row["pr_number"]),
            pr_url=row.get("pr_url") or "",
            github_repo_id=row.get("github_repo_id"),
            head_sha=row["head_sha"],
            community_id=row["community_id"],
            asset_kind=row["asset_kind"],
            asset_id=row["asset_id"],
            version=row["version"],
            source_maturity=MaturityState(row["source_maturity"]),
            target_maturity=MaturityState(row["target_maturity"]),
            reviewer_user_id=row["reviewer_user_id"],
            reviewer_display_name=row.get("reviewer_display_name") or "",
            reviewer_github_id=row.get("reviewer_github_id"),
            reviewer_orcid=row.get("reviewer_orcid"),
            source=ReviewSource(row["source"]),
            decision=ReviewDecision(row["decision"]),
            checklist=checklist,
            comment=row.get("comment") or "",
            inline_comments=[InlineComment.model_validate(c) for c in inline_raw],
            created_at=row["created_at"],
        )

    def add_review_attestation(self, review: ReviewAttestation) -> ReviewAttestation:
        self._insert_row(
            "review_attestations",
            {
                "attestation_id": review.attestation_id,
                "pr_number": review.pr_number,
                "pr_url": review.pr_url,
                "github_repo_id": review.github_repo_id,
                "head_sha": review.head_sha,
                "community_id": review.community_id,
                "asset_kind": review.asset_kind,
                "asset_id": review.asset_id,
                "version": review.version,
                "source_maturity": review.source_maturity.value,
                "target_maturity": review.target_maturity.value,
                "reviewer_user_id": review.reviewer_user_id,
                "reviewer_display_name": review.reviewer_display_name,
                "reviewer_github_id": review.reviewer_github_id,
                "reviewer_orcid": review.reviewer_orcid,
                "source": review.source.value,
                "decision": review.decision.value,
                "checklist_json": json.dumps(review.checklist),
                "comment": review.comment,
                "inline_comments_json": json.dumps(
                    [c.model_dump() for c in review.inline_comments]
                ),
                "created_at": review.created_at,
            },
        )
        return review

    def list_reviews_for_pr(
        self, community_id: str, pr_number: int, head_sha: str | None = None
    ) -> list[ReviewAttestation]:
        clauses = ["community_id = @cid", "pr_number = @pr"]
        params: list[bigquery.ScalarQueryParameter] = [
            bigquery.ScalarQueryParameter("cid", "STRING", community_id),
            bigquery.ScalarQueryParameter("pr", "INT64", pr_number),
        ]
        if head_sha:
            clauses.append("head_sha = @sha")
            params.append(bigquery.ScalarQueryParameter("sha", "STRING", head_sha))
        rows = self._query(
            f"SELECT * FROM `{self.dataset_ref}.review_attestations` "
            f"WHERE {' AND '.join(clauses)} ORDER BY created_at ASC",
            params,
        )
        return [self._row_to_review(r) for r in rows]

    def list_reviews_for_asset(
        self, community_id: str, asset_kind: str, asset_id: str, version: str | None = None
    ) -> list[ReviewAttestation]:
        clauses = ["community_id = @cid", "asset_kind = @kind", "asset_id = @aid"]
        params: list[bigquery.ScalarQueryParameter] = [
            bigquery.ScalarQueryParameter("cid", "STRING", community_id),
            bigquery.ScalarQueryParameter("kind", "STRING", asset_kind),
            bigquery.ScalarQueryParameter("aid", "STRING", asset_id),
        ]
        if version:
            clauses.append("version = @ver")
            params.append(bigquery.ScalarQueryParameter("ver", "STRING", version))
        rows = self._query(
            f"SELECT * FROM `{self.dataset_ref}.review_attestations` "
            f"WHERE {' AND '.join(clauses)} ORDER BY created_at DESC",
            params,
        )
        return [self._row_to_review(r) for r in rows]

    # -- Catalog Projection --------------------------------------------------

    @staticmethod
    def _row_to_catalog(row: dict[str, Any]) -> CatalogAsset:
        return CatalogAsset(
            community_id=row["community_id"],
            community_slug=row["community_slug"],
            kind=row["kind"],
            asset_id=row["asset_id"],
            maturity=MaturityState(row["maturity"]),
            version=row["version"],
            branch_name=row["branch_name"],
            commit_sha=row["commit_sha"],
            git_tag=row.get("git_tag"),
            pr_number=row.get("pr_number"),
            pr_url=row.get("pr_url"),
            revocation_mode=RevocationMode(row.get("revocation_mode") or "none"),
            title=row["title"],
            summary=row["summary"],
            license=row["license"],
            tags=list(row.get("tags") or []),
            authors=json.loads(row["authors_json"]) if row.get("authors_json") else [],
            dependencies=(
                json.loads(row["dependencies_json"]) if row.get("dependencies_json") else []
            ),
            manifest=json.loads(row["manifest_json"]) if row.get("manifest_json") else {},
            is_active=bool(row.get("is_active", True)),
            updated_at=row["updated_at"],
        )

    def upsert_catalog_asset(self, asset: CatalogAsset) -> CatalogAsset:
        asset.updated_at = datetime.now(UTC)
        self._insert_row(
            "catalog_assets",
            {
                "community_id": asset.community_id,
                "community_slug": asset.community_slug,
                "kind": asset.kind,
                "asset_id": asset.asset_id,
                "maturity": asset.maturity.value,
                "version": asset.version,
                "branch_name": asset.branch_name,
                "commit_sha": asset.commit_sha,
                "git_tag": asset.git_tag,
                "pr_number": asset.pr_number,
                "pr_url": asset.pr_url,
                "revocation_mode": asset.revocation_mode.value,
                "title": asset.title,
                "summary": asset.summary,
                "license": asset.license,
                "tags": asset.tags,
                "authors_json": json.dumps(asset.authors),
                "dependencies_json": json.dumps(asset.dependencies),
                "manifest_json": json.dumps(asset.manifest),
                "is_active": asset.is_active,
                "updated_at": asset.updated_at,
            },
        )
        self.invalidate_cache()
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
        clauses: list[str] = []
        params: list[bigquery.ScalarQueryParameter] = []
        if not include_inactive:
            clauses.append("is_active = TRUE")
        if community_slug:
            clauses.append("community_slug = @cslug")
            params.append(bigquery.ScalarQueryParameter("cslug", "STRING", community_slug))
        if kind:
            clauses.append("kind = @kind")
            params.append(bigquery.ScalarQueryParameter("kind", "STRING", kind))
        if maturity:
            clauses.append("maturity = @mat")
            params.append(bigquery.ScalarQueryParameter("mat", "STRING", maturity.value))
        if tag:
            clauses.append("@tag IN UNNEST(tags)")
            params.append(bigquery.ScalarQueryParameter("tag", "STRING", tag))
        if search:
            clauses.append(
                "(LOWER(asset_id) LIKE @q OR LOWER(title) LIKE @q OR LOWER(summary) LIKE @q)"
            )
            params.append(bigquery.ScalarQueryParameter("q", "STRING", f"%{search.lower()}%"))

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._query(
            f"SELECT * FROM `{self.dataset_ref}.v_catalog_assets` {where} "
            "ORDER BY updated_at DESC",
            params,
        )
        return [self._row_to_catalog(r) for r in rows]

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
        rows = self._query(
            f"SELECT * FROM `{self.dataset_ref}.v_catalog_assets` "
            "WHERE community_slug = @cslug AND kind = @kind AND asset_id = @aid "
            "ORDER BY updated_at DESC",
            [
                bigquery.ScalarQueryParameter("cslug", "STRING", community_slug),
                bigquery.ScalarQueryParameter("kind", "STRING", kind),
                bigquery.ScalarQueryParameter("aid", "STRING", asset_id),
            ],
        )
        return [self._row_to_catalog(r) for r in rows]

    # -- API Tokens ----------------------------------------------------------

    @staticmethod
    def _row_to_token(row: dict[str, Any]) -> ApiToken:
        return ApiToken(
            token_id=row["token_id"],
            owner_user_id=row["owner_user_id"],
            community_id=row.get("community_id"),
            name=row["name"],
            token_hash=row["token_hash"],
            scopes=json.loads(row["scopes_json"]) if row.get("scopes_json") else ["assets:read"],
            expires_at=row.get("expires_at"),
            revoked_at=row.get("revoked_at"),
            created_at=row["created_at"],
        )

    def save_api_token(self, token: ApiToken) -> ApiToken:
        self._insert_row(
            "api_tokens",
            {
                "token_id": token.token_id,
                "owner_user_id": token.owner_user_id,
                "community_id": token.community_id,
                "name": token.name,
                "token_hash": token.token_hash,
                "scopes_json": json.dumps(token.scopes),
                "expires_at": token.expires_at,
                "revoked_at": token.revoked_at,
                "created_at": token.created_at,
            },
        )
        self.invalidate_cache()
        return token

    def get_api_token_by_hash(self, token_hash: str) -> ApiToken | None:
        rows = self._query(
            f"SELECT * FROM `{self.dataset_ref}.v_active_api_tokens` "
            "WHERE token_hash = @thash LIMIT 1",
            [bigquery.ScalarQueryParameter("thash", "STRING", token_hash)],
        )
        return self._row_to_token(rows[0]) if rows else None

    def list_user_tokens(self, user_id: str) -> list[ApiToken]:
        rows = self._query(
            f"SELECT * FROM `{self.dataset_ref}.v_active_api_tokens` "
            "WHERE owner_user_id = @uid ORDER BY created_at DESC",
            [bigquery.ScalarQueryParameter("uid", "STRING", user_id)],
        )
        return [self._row_to_token(r) for r in rows]

    def revoke_api_token(self, token_id: str, owner_user_id: str) -> bool:
        tokens = self.list_user_tokens(owner_user_id)
        for tok in tokens:
            if tok.token_id == token_id:
                tok.revoked_at = datetime.now(UTC)
                self.save_api_token(tok)
                return True
        return False

    # -- Audit & Telemetry ---------------------------------------------------

    def record_audit_event(self, event: AuditEvent) -> AuditEvent:
        self._insert_row(
            "audit_log",
            {
                "event_id": event.event_id,
                "timestamp": event.timestamp,
                "actor_user_id": event.actor_user_id,
                "actor_source": event.actor_source,
                "action": event.action,
                "community_id": event.community_id,
                "target_ref": event.target_ref,
                "details_json": json.dumps(event.details),
                "correlation_id": event.correlation_id,
            },
        )
        return event

    def list_audit_events(
        self, community_id: str | None = None, limit: int = 100
    ) -> list[AuditEvent]:
        clauses = ["community_id = @cid"] if community_id else []
        params: list[bigquery.ScalarQueryParameter] = [
            bigquery.ScalarQueryParameter("lim", "INT64", limit)
        ]
        if community_id:
            params.append(bigquery.ScalarQueryParameter("cid", "STRING", community_id))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._query(
            f"SELECT * FROM `{self.dataset_ref}.audit_log` {where} "
            "ORDER BY timestamp DESC LIMIT @lim",
            params,
        )
        return [
            AuditEvent(
                event_id=r["event_id"],
                timestamp=r["timestamp"],
                actor_user_id=r["actor_user_id"],
                actor_source=r["actor_source"],
                action=r["action"],
                community_id=r.get("community_id"),
                target_ref=r.get("target_ref") or "",
                details=json.loads(r["details_json"]) if r.get("details_json") else {},
                correlation_id=r.get("correlation_id") or "",
            )
            for r in rows
        ]

    def record_telemetry(self, telemetry: UsageTelemetry) -> None:
        self._insert_row(
            "usage_telemetry",
            {
                "timestamp": telemetry.timestamp,
                "community_id": telemetry.community_id,
                "kind": telemetry.kind,
                "asset_id": telemetry.asset_id,
                "ref_requested": telemetry.ref_requested,
                "resolved_version": telemetry.resolved_version,
                "client_agent": telemetry.client_agent,
                "http_status": telemetry.http_status,
                "latency_ms": telemetry.latency_ms,
            },
        )

    def get_telemetry_summary(self, community_id: str | None = None) -> dict[str, Any]:
        clauses = ["community_id = @cid"] if community_id else []
        params: list[bigquery.ScalarQueryParameter] = []
        if community_id:
            params.append(bigquery.ScalarQueryParameter("cid", "STRING", community_id))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._query(
            f"SELECT kind, asset_id, COUNT(*) AS requests, AVG(latency_ms) AS avg_latency_ms "
            f"FROM `{self.dataset_ref}.usage_telemetry` {where} "
            "GROUP BY kind, asset_id ORDER BY requests DESC LIMIT 25",
            params,
        )
        total = sum(int(r["requests"]) for r in rows)
        return {"total_requests": total, "top_assets": rows}
