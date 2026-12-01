"""Unit tests for InMemoryMetadataStore, demo seeding, RBAC events, and BQ DDL sanity."""

from __future__ import annotations

from pathlib import Path

from sciaigov.config import load_config
from sciaigov.models import MaturityState, Role, RoleAssignment
from sciaigov.store import InMemoryMetadataStore, seed_demo_data
from sciaigov.store.protocol import new_id


def test_seed_demo_data_provisions_initial_communities_and_quorum_three() -> None:
    cfg = load_config("config.yaml.example")
    store = InMemoryMetadataStore()
    seed_demo_data(store, cfg)

    communities = {c.slug: c for c in store.list_communities()}
    assert "helio-physics" in communities
    assert "lunar-mission-planning" in communities

    for slug in ("helio-physics", "lunar-mission-planning"):
        cid = communities[slug].community_id
        for src, tgt in [
            (MaturityState.UNDER_REVIEW, MaturityState.COMMUNITY),
            (MaturityState.UNDER_REVIEW, MaturityState.PUBLIC),
            (MaturityState.COMMUNITY, MaturityState.PUBLIC),
        ]:
            eff = store.resolve_effective_policy(cid, "mcp_server", src, tgt)
            assert eff.min_peer_approvals == 3


def test_append_only_rbac_grant_and_revoke() -> None:
    cfg = load_config("config.yaml.example")
    store = InMemoryMetadataStore()
    seed_demo_data(store, cfg)

    comm = store.get_community_by_slug("helio-physics")
    assert comm is not None
    assert Role.REVIEWER in store.get_user_roles("usr_rev_bob", comm.community_id)

    store.record_role_event(
        RoleAssignment(
            event_id=new_id("rol"),
            user_id="usr_rev_bob",
            community_id=comm.community_id,
            role=Role.REVIEWER,
            action="REVOKE",
            granted_by="usr_comm_admin",
            reason="Rotation",
        )
    )
    assert Role.REVIEWER not in store.get_user_roles("usr_rev_bob", comm.community_id)


def test_bigquery_initial_migration_sql_contains_all_ten_tables() -> None:
    sql_path = Path("sciaigov/store/migrations/001_initial_schema.sql")
    sql = sql_path.read_text(encoding="utf-8")
    expected_tables = [
        "users",
        "communities",
        "role_assignments_events",
        "policy_rules_versions",
        "api_tokens",
        "review_attestations",
        "catalog_assets",
        "audit_log",
        "usage_telemetry",
        "schema_migrations",
    ]
    for tbl in expected_tables:
        assert f"{{dataset}}.{tbl}" in sql
    for view in [
        "v_users",
        "v_communities",
        "v_active_role_assignments",
        "v_active_policies",
        "v_active_api_tokens",
        "v_catalog_assets",
    ]:
        assert f"{{dataset}}.{view}" in sql
