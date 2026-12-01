"""Integration tests for Option B1 Concurrent GitOps, Policy Gate, SoD, and 3-Layer Reviews."""

from __future__ import annotations

import pytest

from sciaigov.config import load_config
from sciaigov.gitops import (
    LifecycleService,
    MockGitHubClient,
    PolicyGateEngine,
    WebhookHandler,
    seed_mock_github_repos,
)
from sciaigov.gitops.lifecycle import LifecycleError
from sciaigov.models import (
    AssetEnvelope,
    AuthorInfo,
    EntrypointConfig,
    InlineComment,
    MaturityState,
    ReviewDecision,
    RevocationMode,
)
from sciaigov.store import InMemoryMetadataStore, seed_demo_data


async def _setup_env() -> tuple[InMemoryMetadataStore, MockGitHubClient, LifecycleService]:
    cfg = load_config("config.yaml.example")
    store = InMemoryMetadataStore()
    seed_demo_data(store, cfg)
    gh = MockGitHubClient()
    await seed_mock_github_repos(gh, store, cfg)
    gate = PolicyGateEngine(store, gh)
    lifecycle = LifecycleService(store, gh, gate)
    return store, gh, lifecycle


def _make_skill_payload(asset_id: str, version: str, community: str = "helio-physics") -> dict[str, bytes]:
    env = AssetEnvelope(
        kind="skill",
        id=asset_id,
        community=community,
        version=version,
        title=f"Skill {asset_id}",
        summary=f"Scientific skill {asset_id} for domain workflows and validation.",
        license="Apache-2.0",
        authors=[AuthorInfo(name="Alice Patel", user_id="usr_dev_alice", github="alice-dev")],
        maintainers=["usr_dev_alice"],
        entrypoint=EntrypointConfig(manifest="SKILL.md"),
    )
    md = f"""---
name: {asset_id}
description: Scientific procedure for {asset_id}.
license: Apache-2.0
---

# {asset_id}

Execute structured validation and analysis steps.
"""
    return {
        "asset.yaml": env.to_yaml().encode(),
        "SKILL.md": md.encode(),
    }


async def test_concurrent_assets_quorum_three_sod_and_permanent_reviews() -> None:
    store, gh, lifecycle = await _setup_env()
    alice = store.get_user("usr_dev_alice")
    bob = store.get_user("usr_rev_bob")
    carol = store.get_user("usr_rev_carol")  # UI-only scientist (no GitHub ID!)
    dave = store.get_user("usr_rev_dave")
    admin = store.get_user("usr_comm_admin")
    assert alice and bob and carol and dave and admin

    comm = store.get_community_by_slug("helio-physics")
    assert comm is not None

    # 1. Two developers concurrently author two different skills without interfering
    await lifecycle.create_or_update_asset(
        alice, "helio-physics", "skill", "aurora-oval-forecast", "1.0.0",
        _make_skill_payload("aurora-oval-forecast", "1.0.0"),
        target_channel=MaturityState.PUBLIC,
    )
    await lifecycle.create_or_update_asset(
        alice, "helio-physics", "skill", "kp-index-cleaner", "0.1.0",
        _make_skill_payload("kp-index-cleaner", "0.1.0"),
        target_channel=MaturityState.COMMUNITY,
    )
    branches = await gh.list_branches(comm.github_repo_full_name)
    assert "asset/skill/aurora-oval-forecast/v1.0.0" in branches
    assert "asset/skill/kp-index-cleaner/v0.1.0" in branches

    # 2. Submit DRAFT (opens Draft PR) -> Request Review (Ready PR fast-track PUBLIC)
    pr_draft, _ = await lifecycle.submit_draft(
        alice, "helio-physics", "skill", "aurora-oval-forecast", "1.0.0", MaturityState.PUBLIC
    )
    assert pr_draft.draft is True
    pr_ready, ev0 = await lifecycle.request_review(
        alice, "helio-physics", "skill", "aurora-oval-forecast", "1.0.0", MaturityState.PUBLIC
    )
    assert pr_ready.draft is False
    assert pr_ready.number == pr_draft.number  # Same PR preserved!
    assert ev0.required_approvals == 3
    assert ev0.valid_approvals == 0
    assert not ev0.passed

    # 3. Rework loop: Reviewer Bob requests changes -> toggles back to Draft without closing PR
    _, ev_req = await lifecycle.submit_ui_review(
        bob,
        "helio-physics",
        pr_ready.number,
        "skill",
        "aurora-oval-forecast",
        "1.0.0",
        MaturityState.UNDER_REVIEW,
        MaturityState.PUBLIC,
        ReviewDecision.REQUEST_CHANGES,
        comment="Please document uncertainty units.",
        inline_comments=[InlineComment(path="assets/skill/aurora-oval-forecast/SKILL.md", line=8, body="Add nT units.")],
        return_to_draft=True,
    )
    assert not ev_req.passed
    pr_check = await gh.get_pull_request(comm.github_repo_full_name, pr_ready.number)
    assert pr_check and pr_check.draft is True

    # Re-request review after rework
    pr_ready, _ = await lifecycle.request_review(
        alice, "helio-physics", "skill", "aurora-oval-forecast", "1.0.0", MaturityState.PUBLIC
    )

    # 4. Collect 3 independent approvals: Bob (GitHub native), Carol (UI-only!), Dave (UI)
    # Also verify Bob approving BOTH in GitHub and UI still deduplicates to 1 approval!
    await gh.submit_pr_review(
        comm.github_repo_full_name, pr_ready.number, 1004, "bob-reviewer", "APPROVED", "Looks solid now!"
    )
    webhook = WebhookHandler(store, gh, lifecycle.policy_gate)
    wh_res = await webhook.handle_event(
        "pull_request_review",
        {
            "action": "submitted",
            "repository": {"id": comm.github_repo_id},
            "pull_request": {
                "number": pr_ready.number,
                "head": {"ref": pr_ready.head_branch},
            },
            "review": {
                "state": "approved",
                "body": "Looks solid now!",
                "commit_id": pr_ready.head_sha,
                "user": {"id": 1004, "login": "bob-reviewer"},
            },
        },
    )
    assert wh_res["approvals"] == "1/3"

    # Bob also approves via UI -> MUST deduplicate to 1/3!
    _, ev_dedup = await lifecycle.submit_ui_review(
        bob, "helio-physics", pr_ready.number, "skill", "aurora-oval-forecast", "1.0.0",
        MaturityState.UNDER_REVIEW, MaturityState.PUBLIC, ReviewDecision.APPROVE, "Duplicate UI approve"
    )
    assert ev_dedup.valid_approvals == 1

    # Carol (UI-only scientist with NO GitHub account) approves -> 2/3
    _, ev_two = await lifecycle.submit_ui_review(
        carol, "helio-physics", pr_ready.number, "skill", "aurora-oval-forecast", "1.0.0",
        MaturityState.UNDER_REVIEW, MaturityState.PUBLIC, ReviewDecision.APPROVE, "Domain verified."
    )
    assert ev_two.valid_approvals == 2
    assert not ev_two.passed

    # Attempting to merge at 2/3 MUST be blocked by Policy Gate
    with pytest.raises(LifecycleError, match="Policy Gate blocked"):
        await lifecycle.complete_promotion(
            alice, "helio-physics", pr_ready.number, "skill", "aurora-oval-forecast", "1.0.0",
            MaturityState.UNDER_REVIEW, MaturityState.PUBLIC,
        )

    # Dave approves -> 3/3 PASS!
    _, ev_three = await lifecycle.submit_ui_review(
        dave, "helio-physics", pr_ready.number, "skill", "aurora-oval-forecast", "1.0.0",
        MaturityState.UNDER_REVIEW, MaturityState.PUBLIC, ReviewDecision.APPROVE, "Approved."
    )
    assert ev_three.valid_approvals == 3
    assert ev_three.passed

    # 5. Complete promotion: merges into `public`, deletes ephemeral branch, preserves reviews in all 3 layers!
    promoted = await lifecycle.complete_promotion(
        alice, "helio-physics", pr_ready.number, "skill", "aurora-oval-forecast", "1.0.0",
        MaturityState.UNDER_REVIEW, MaturityState.PUBLIC,
    )
    assert promoted.maturity == MaturityState.PUBLIC
    assert promoted.branch_name == "public"
    assert promoted.git_tag == "skill/aurora-oval-forecast/v1.0.0"

    # Ephemeral branch is deleted, while other concurrent asset branch is untouched
    branches_after = await gh.list_branches(comm.github_repo_full_name)
    assert "asset/skill/aurora-oval-forecast/v1.0.0" not in branches_after
    assert "asset/skill/kp-index-cleaner/v0.1.0" in branches_after

    # Verify Layer 1 (GitHub PR archive still exists with reviews!)
    merged_pr = await gh.get_pull_request(comm.github_repo_full_name, pr_ready.number)
    assert merged_pr and merged_pr.merged is True

    # Verify Layer 2 (BigQuery permanent review ledger retains ALL reviews including inline notes!)
    history = store.list_reviews_for_asset(comm.community_id, "skill", "aurora-oval-forecast", "1.0.0")
    assert len(history) >= 4  # Request changes + Bob GH + Bob UI + Carol UI + Dave UI

    # Verify Layer 3 (Annotated Git tag embeds permanent Reviewed-by provenance trailers!)
    tag = await gh.get_tag(comm.github_repo_full_name, "skill/aurora-oval-forecast/v1.0.0")
    assert tag is not None
    assert "Quorum: 3/3" in tag.message
    assert "Dr. Carol Okafor" in tag.message
    assert f"PR-Number: #{pr_ready.number}" in tag.message

    # 6. Deprecate in-place on `public` & then Retire (removal PR + archive tag, reviews STILL preserved!)
    dep = await lifecycle.deprecate_asset(
        admin, "helio-physics", "skill", "aurora-oval-forecast", "1.0.0",
        reason="Superseded by v2 neural oval model", replaced_by="helio-physics/skill/aurora-v2"
    )
    assert dep.maturity == MaturityState.DEPRECATED
    assert dep.branch_name == "public"

    ret = await lifecycle.retire_asset(
        admin, "helio-physics", "skill", "aurora-oval-forecast", "1.0.0",
        reason="End of mission archive", revocation_mode=RevocationMode.EOL
    )
    assert ret.maturity == MaturityState.RETIRED
    assert ret.is_active is False
    # Removed from active `public` branch, preserved via immutable archive tag & BigQuery ledger!
    assert await gh.get_file(comm.github_repo_full_name, "assets/skill/aurora-oval-forecast/SKILL.md", "public") is None
    assert await gh.get_file(comm.github_repo_full_name, "assets/skill/aurora-oval-forecast/SKILL.md", "retired/skill/aurora-oval-forecast/v1.0.0") is not None
    assert len(store.list_reviews_for_asset(comm.community_id, "skill", "aurora-oval-forecast", "1.0.0")) >= 4


async def test_community_to_public_scoped_promotion_isolates_community_assets() -> None:
    store, gh, lifecycle = await _setup_env()
    alice = store.get_user("usr_dev_alice")
    bob = store.get_user("usr_rev_bob")
    carol = store.get_user("usr_rev_carol")
    dave = store.get_user("usr_rev_dave")
    assert alice and bob and carol and dave
    comm = store.get_community_by_slug("helio-physics")
    assert comm is not None

    # cme-arrival-estimator v0.9.0 is seeded on `community` branch; promote it to PUBLIC
    # Ensure a second COMMUNITY-only asset exists on `community` that MUST NOT leak to `public`
    await gh.commit_files(
        comm.github_repo_full_name,
        "community",
        {"assets/skill/private-internal/SKILL.md": b"---\nname: private-internal\ndescription: Internal.\n---\n# Secret\n"},
        "Add unrelated community-only asset",
    )

    pr, ev = await lifecycle.start_promote_community_to_public(
        alice, "helio-physics", "skill", "cme-arrival-estimator", "0.9.0"
    )
    assert pr.base_branch == "public"
    assert ev.required_approvals == 3

    for rev in (bob, carol, dave):
        await lifecycle.submit_ui_review(
            rev, "helio-physics", pr.number, "skill", "cme-arrival-estimator", "0.9.0",
            MaturityState.COMMUNITY, MaturityState.PUBLIC, ReviewDecision.APPROVE, "Verified for public."
        )

    promoted = await lifecycle.complete_promotion(
        alice, "helio-physics", pr.number, "skill", "cme-arrival-estimator", "0.9.0",
        MaturityState.COMMUNITY, MaturityState.PUBLIC,
    )
    assert promoted.maturity == MaturityState.PUBLIC
    assert promoted.branch_name == "public"

    # Unrelated community-only asset did NOT leak into `public`!
    assert await gh.get_file(comm.github_repo_full_name, "assets/skill/private-internal/SKILL.md", "public") is None
    # Superseded exact version v0.9.0 was cleaned up from `community` (exclusive active ownership!)
    assert await gh.get_file(comm.github_repo_full_name, "assets/skill/cme-arrival-estimator/asset.yaml", "community") is None
    assert await gh.get_file(comm.github_repo_full_name, "assets/skill/cme-arrival-estimator/asset.yaml", "public") is not None
