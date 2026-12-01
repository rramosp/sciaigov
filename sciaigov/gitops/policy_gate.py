"""Policy Gate engine: aggregates GitHub + UI reviews, SoD, and automated validations."""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field

from sciaigov.gitops.github_client import GitCheckRun, GitHubClient, GitPullRequest
from sciaigov.models import (
    Community,
    EffectivePolicy,
    MaturityState,
    ReviewAttestation,
    ReviewDecision,
    ReviewSource,
    Role,
)
from sciaigov.store.protocol import MetadataStore
from sciaigov.validators import ValidationContext, ValidationReport, run_validations

ACTOR_TRAILER_RE = re.compile(r"SciAIGov-Actor:\s*(\S+)")
TRANSITION_TRAILER_RE = re.compile(r"SciAIGov-Transition:\s*([A-Z_]+)->([A-Z_]+)")


class ReviewerVote(BaseModel):
    user_id: str
    display_name: str
    orcid: str | None = None
    source: ReviewSource
    decision: ReviewDecision
    counted_toward_quorum: bool = True
    exclusion_reason: str | None = None


class PolicyGateEvaluation(BaseModel):
    passed: bool
    source_maturity: MaturityState
    target_maturity: MaturityState
    required_approvals: int
    valid_approvals: int
    reviewer_votes: list[ReviewerVote] = Field(default_factory=list)
    blocking_reasons: list[str] = Field(default_factory=list)
    validation_report: ValidationReport
    effective_policy: EffectivePolicy


def parse_pr_actor_user_id(pr: GitPullRequest, store: MetadataStore) -> str | None:
    """Resolve the canonical platform user_id of a PR's author."""
    match = ACTOR_TRAILER_RE.search(pr.body or "")
    if match:
        return match.group(1)
    if pr.author_github_id is not None:
        user = store.get_user_by_github_id(pr.author_github_id)
        if user:
            return user.user_id
    if pr.author_username:
        user = store.get_user_by_github_username(pr.author_username)
        if user:
            return user.user_id
    return None


def infer_pr_transition(pr: GitPullRequest) -> tuple[MaturityState, MaturityState]:
    """Authoritatively infer (source_maturity, target_maturity) from PR state & branches.

    Uses live GitHub PR metadata (draft flag, base_branch, head_branch) rather than
    trusting user-editable PR body trailers to prevent quorum bypass.
    """
    target = MaturityState.PUBLIC if pr.base_branch == "public" else MaturityState.COMMUNITY
    if pr.draft:
        return MaturityState.UNDER_DEVELOPMENT, MaturityState.DRAFT
    if pr.head_branch.startswith("promote/"):
        return MaturityState.COMMUNITY, target
    if pr.head_branch.startswith("deprecate/"):
        return target, MaturityState.DEPRECATED
    if pr.head_branch.startswith("retire/"):
        return target, MaturityState.RETIRED
    return MaturityState.UNDER_REVIEW, target


class PolicyGateEngine:
    """Evaluates monotonic guardrails + deduplicated GitHub/UI peer-review quorum + SoD."""

    def __init__(
        self,
        store: MetadataStore,
        github: GitHubClient,
        max_file_size_bytes: int = 5 * 1024 * 1024,
    ) -> None:
        self.store = store
        self.github = github
        self.max_file_size_bytes = max_file_size_bytes

    async def evaluate_pr(
        self,
        community: Community,
        pr: GitPullRequest,
        asset_kind: str,
        asset_id: str,
        source_maturity: MaturityState | None = None,
        target_maturity: MaturityState | None = None,
        emit_check_run: bool = True,
    ) -> PolicyGateEvaluation:
        inferred_src, inferred_tgt = infer_pr_transition(pr)
        src = source_maturity or inferred_src
        tgt = target_maturity or inferred_tgt

        effective_policy = self.store.resolve_effective_policy(
            community_id=community.community_id,
            asset_kind=asset_kind,
            source=src,
            target=tgt,
        )

        # 1. Fetch files & changed paths from PR head
        prefix = f"assets/{asset_kind}/{asset_id}/"
        files = await self.github.list_directory_files(
            community.github_repo_full_name, prefix, pr.head_sha
        )
        changed_paths = await self.github.get_pr_changed_files(
            community.github_repo_full_name, pr.number
        )

        # Existing published versions for SemVer monotonicity check (exclude current PR version if same)
        published = [
            a.version
            for a in self.store.list_asset_versions(community.slug, asset_kind, asset_id)
            if a.maturity in {MaturityState.COMMUNITY, MaturityState.PUBLIC, MaturityState.DEPRECATED}
            and not (src == MaturityState.COMMUNITY and tgt == MaturityState.PUBLIC and a.maturity == MaturityState.COMMUNITY)
        ]

        val_ctx = ValidationContext(
            community_slug=community.slug,
            asset_kind=asset_kind,
            asset_id=asset_id,
            target_maturity=tgt,
            files=files,
            changed_paths=changed_paths,
            existing_versions=published,
            effective_policy=effective_policy,
            max_file_size_bytes=self.max_file_size_bytes,
        )
        val_report = run_validations(val_ctx)

        blocking_reasons: list[str] = []
        if not val_report.passed:
            for check in val_report.checks:
                if not check.passed and check.severity == "error":
                    blocking_reasons.append(f"[{check.name}] {check.message}")

        # Check fast-track permission
        if (
            src == MaturityState.UNDER_REVIEW
            and tgt == MaturityState.PUBLIC
            and not effective_policy.allow_fast_track_public
        ):
            blocking_reasons.append(
                "Fast-track UNDER_REVIEW -> PUBLIC is disabled by policy; promote to COMMUNITY first."
            )

        # 2. Aggregate GitHub native reviews + BigQuery UI review attestations (deduplicated by user_id)
        author_user_id = parse_pr_actor_user_id(pr, self.store)
        latest_by_user: dict[str, tuple[Any, ReviewerVote]] = {}

        # 2a. GitHub PR reviews
        gh_reviews = await self.github.list_pr_reviews(community.github_repo_full_name, pr.number)
        for gr in gh_reviews:
            if gr.commit_id and gr.commit_id != pr.head_sha:
                continue
            if gr.state not in {"APPROVED", "CHANGES_REQUESTED"}:
                continue
            decision = (
                ReviewDecision.APPROVE
                if gr.state == "APPROVED"
                else ReviewDecision.REQUEST_CHANGES
            )
            user = self.store.get_user_by_github_id(gr.github_user_id)
            if user is None:
                continue
            vote = self._build_vote(
                user_id=user.user_id,
                display_name=user.display_name,
                orcid=user.orcid,
                community_id=community.community_id,
                source=ReviewSource.GITHUB,
                decision=decision,
                author_user_id=author_user_id,
                enforce_sod=effective_policy.enforce_sod,
            )
            prev = latest_by_user.get(user.user_id)
            if prev is None or gr.submitted_at >= prev[0]:
                latest_by_user[user.user_id] = (gr.submitted_at, vote)

        # 2b. BigQuery UI & synced review attestations
        bq_reviews: list[ReviewAttestation] = self.store.list_reviews_for_pr(
            community.community_id, pr.number, head_sha=pr.head_sha
        )
        for att in bq_reviews:
            if att.decision == ReviewDecision.COMMENT:
                continue
            user = self.store.get_user(att.reviewer_user_id)
            disp = user.display_name if user else (att.reviewer_display_name or att.reviewer_user_id)
            orcid = user.orcid if user else att.reviewer_orcid
            vote = self._build_vote(
                user_id=att.reviewer_user_id,
                display_name=disp,
                orcid=orcid,
                community_id=community.community_id,
                source=att.source,
                decision=att.decision,
                author_user_id=author_user_id,
                enforce_sod=effective_policy.enforce_sod,
            )
            prev = latest_by_user.get(att.reviewer_user_id)
            if prev is None or att.created_at >= prev[0]:
                latest_by_user[att.reviewer_user_id] = (att.created_at, vote)

        votes = [v for _, v in latest_by_user.values()]
        valid_approvals = [
            v for v in votes if v.counted_toward_quorum and v.decision == ReviewDecision.APPROVE
        ]
        blocking_changes = [
            v
            for v in votes
            if v.counted_toward_quorum and v.decision == ReviewDecision.REQUEST_CHANGES
        ]

        if blocking_changes:
            names = ", ".join(v.display_name for v in blocking_changes)
            blocking_reasons.append(f"Changes requested by reviewer(s): {names}")

        if len(valid_approvals) < effective_policy.min_peer_approvals:
            blocking_reasons.append(
                f"Peer-review quorum not met: {len(valid_approvals)}/"
                f"{effective_policy.min_peer_approvals} valid reviewer approval(s) for "
                f"{src.value}->{tgt.value}."
            )

        passed = len(blocking_reasons) == 0
        evaluation = PolicyGateEvaluation(
            passed=passed,
            source_maturity=src,
            target_maturity=tgt,
            required_approvals=effective_policy.min_peer_approvals,
            valid_approvals=len(valid_approvals),
            reviewer_votes=votes,
            blocking_reasons=blocking_reasons,
            validation_report=val_report,
            effective_policy=effective_policy,
        )

        if emit_check_run:
            summary_lines = [
                f"**Transition:** `{src.value} -> {tgt.value}`",
                f"**Peer Review Quorum:** `{len(valid_approvals)} / {effective_policy.min_peer_approvals}`",
                f"**Automated Checks:** {val_report.summary}",
            ]
            if blocking_reasons:
                summary_lines.append("\n**Blocking Reasons:**")
                summary_lines.extend(f"- {r}" for r in blocking_reasons)
            await self.github.create_or_update_check_run(
                community.github_repo_full_name,
                GitCheckRun(
                    name="sciaigov/policy-gate",
                    head_sha=pr.head_sha,
                    status="completed",
                    conclusion="success" if passed else "failure",
                    title=(
                        "Policy Gate Passed"
                        if passed
                        else f"Policy Gate Blocked ({len(blocking_reasons)} issue(s))"
                    ),
                    summary="\n".join(summary_lines),
                ),
            )

        return evaluation

    def _build_vote(
        self,
        user_id: str,
        display_name: str,
        orcid: str | None,
        community_id: str,
        source: ReviewSource,
        decision: ReviewDecision,
        author_user_id: str | None,
        enforce_sod: bool,
    ) -> ReviewerVote:
        roles = self.store.get_user_roles(user_id, community_id)
        if not (roles & {Role.REVIEWER, Role.COMMUNITY_ADMIN}):
            return ReviewerVote(
                user_id=user_id,
                display_name=display_name,
                orcid=orcid,
                source=source,
                decision=decision,
                counted_toward_quorum=False,
                exclusion_reason="User does not hold REVIEWER or COMMUNITY_ADMIN role in community",
            )
        if enforce_sod and author_user_id and user_id == author_user_id:
            return ReviewerVote(
                user_id=user_id,
                display_name=display_name,
                orcid=orcid,
                source=source,
                decision=decision,
                counted_toward_quorum=False,
                exclusion_reason="Separation of Duties: PR author cannot approve own promotion",
            )
        return ReviewerVote(
            user_id=user_id,
            display_name=display_name,
            orcid=orcid,
            source=source,
            decision=decision,
            counted_toward_quorum=True,
        )
