"""Unit tests for monotonic two-tier policy resolution."""

from __future__ import annotations

from sciaigov.models import (
    MaturityState,
    PolicyRule,
    PolicyScope,
    merge_strictest_policy,
)


def test_community_cannot_weaken_platform_floor() -> None:
    floor = PolicyRule(
        policy_version_id="pol_floor",
        scope=PolicyScope.GLOBAL,
        asset_kind="*",
        source_maturity=MaturityState.UNDER_REVIEW,
        target_maturity=MaturityState.PUBLIC,
        min_peer_approvals=2,
        allow_fast_track_public=True,
        enforce_sod=True,
        require_non_root_sandbox=True,
        block_critical_cves=True,
        required_checks=["envelope-schema", "secret-scan"],
        allowed_spdx_licenses=["Apache-2.0", "MIT", "BSD-3-Clause"],
    )
    weak_community = PolicyRule(
        policy_version_id="pol_comm",
        scope=PolicyScope.COMMUNITY,
        community_id="comm_helio_physics",
        asset_kind="*",
        source_maturity=MaturityState.UNDER_REVIEW,
        target_maturity=MaturityState.PUBLIC,
        min_peer_approvals=0,  # Attempt to weaken below floor=2
        allow_fast_track_public=False,  # Stricter: disables fast-track
        enforce_sod=False,  # Attempt to weaken SoD
        require_non_root_sandbox=False,  # Attempt to weaken non-root
        block_critical_cves=False,
        required_checks=["domain-check"],
        allowed_spdx_licenses=["Apache-2.0", "GPL-3.0"],
    )

    eff = merge_strictest_policy("comm_helio_physics", "mcp_server", floor, weak_community)
    assert eff.min_peer_approvals == 2  # Floor wins
    assert eff.platform_floor_min_peer_approvals == 2
    assert eff.enforce_sod is True  # Cannot disable
    assert eff.require_non_root_sandbox is True
    assert eff.block_critical_cves is True
    assert eff.allow_fast_track_public is False  # Community CAN be stricter
    assert set(eff.required_checks) == {"envelope-schema", "secret-scan", "domain-check"}
    assert eff.allowed_spdx_licenses == ["Apache-2.0"]  # Intersection


def test_community_can_strengthen_quorum_to_three() -> None:
    floor = PolicyRule(
        policy_version_id="pol_floor",
        scope=PolicyScope.GLOBAL,
        source_maturity=MaturityState.UNDER_REVIEW,
        target_maturity=MaturityState.COMMUNITY,
        min_peer_approvals=1,
    )
    community = PolicyRule(
        policy_version_id="pol_comm",
        scope=PolicyScope.COMMUNITY,
        community_id="comm_lunar",
        source_maturity=MaturityState.UNDER_REVIEW,
        target_maturity=MaturityState.COMMUNITY,
        min_peer_approvals=3,
    )
    eff = merge_strictest_policy("comm_lunar", "skill", floor, community)
    assert eff.min_peer_approvals == 3
    assert eff.platform_floor_min_peer_approvals == 1
