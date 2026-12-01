"""Option B1 Concurrent GitOps Lifecycle Service with 3-Layer Permanent Review Preservation."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from sciaigov.gitops.github_client import GitHubClient, GitPullRequest
from sciaigov.gitops.policy_gate import PolicyGateEngine, PolicyGateEvaluation
from sciaigov.models import (
    AssetEnvelope,
    AuditEvent,
    CatalogAsset,
    Community,
    InlineComment,
    MaturityState,
    ReviewAttestation,
    ReviewDecision,
    ReviewSource,
    RevocationMode,
    Role,
    User,
)
from sciaigov.store.protocol import MetadataStore, new_id


def asset_branch_name(kind: str, asset_id: str, version: str) -> str:
    return f"asset/{kind}/{asset_id}/v{version}"


def promote_branch_name(kind: str, asset_id: str, version: str) -> str:
    return f"promote/{kind}/{asset_id}/v{version}"


def release_tag_name(kind: str, asset_id: str, version: str) -> str:
    return f"{kind}/{asset_id}/v{version}"


def deprecation_tag_name(kind: str, asset_id: str, version: str) -> str:
    return f"{kind}/{asset_id}/v{version}-deprecated"


def retirement_tag_name(kind: str, asset_id: str, version: str) -> str:
    return f"retired/{kind}/{asset_id}/v{version}"


class LifecycleError(ValueError):
    """Domain error raised when a lifecycle action violates workflow or guardrail rules."""


class LifecycleService:
    """Orchestrates concurrent per-asset GitOps transitions across community GitHub repos."""

    def __init__(
        self,
        store: MetadataStore,
        github: GitHubClient,
        policy_gate: PolicyGateEngine,
    ) -> None:
        self.store = store
        self.github = github
        self.policy_gate = policy_gate

    def _require_community(self, slug: str) -> Community:
        comm = self.store.get_community_by_slug(slug)
        if not comm:
            raise LifecycleError(f"Community '{slug}' not found")
        return comm

    def _extract_manifest_summary(self, kind: str, files: dict[str, bytes]) -> dict[str, Any]:
        for path, raw in files.items():
            if kind == "mcp_server" and path.endswith("server.json"):
                try:
                    return json.loads(raw.decode("utf-8"))
                except Exception:
                    return {}
            if kind == "skill" and path.endswith("SKILL.md"):
                return {"entrypoint": "SKILL.md", "size_bytes": len(raw)}
            if kind == "sandbox" and path.endswith("sandbox.yaml"):
                return {"entrypoint": "Dockerfile", "has_profile": True}
        return {}

    async def create_or_update_asset(
        self,
        actor: User,
        community_slug: str,
        asset_kind: str,
        asset_id: str,
        version: str,
        files: dict[str, bytes],
        target_channel: MaturityState = MaturityState.COMMUNITY,
        commit_message: str | None = None,
    ) -> CatalogAsset:
        """Create or update an asset on its isolated ephemeral branch (UNDER_DEVELOPMENT)."""
        comm = self._require_community(community_slug)
        base_branch = "public" if target_channel == MaturityState.PUBLIC else "community"
        branch = asset_branch_name(asset_kind, asset_id, version)
        prefix = f"assets/{asset_kind}/{asset_id}/"

        # Normalize paths to live strictly inside assets/<kind>/<id>/
        scoped_files: dict[str, bytes] = {}
        for rel, content in files.items():
            clean_rel = rel.lstrip("/")
            if clean_rel.startswith(prefix):
                scoped_files[clean_rel] = content
            else:
                scoped_files[f"{prefix}{clean_rel}"] = content

        env_key = f"{prefix}asset.yaml"
        if env_key not in scoped_files:
            raise LifecycleError("Asset payload must include 'asset.yaml'")
        envelope = AssetEnvelope.from_yaml(scoped_files[env_key].decode("utf-8"))
        if envelope.id != asset_id or envelope.kind != asset_kind or envelope.community != comm.slug:
            raise LifecycleError(
                "asset.yaml id/kind/community must match target asset coordinates"
            )
        if envelope.version != version:
            envelope.version = version
        if envelope.maturity not in {
            MaturityState.UNDER_DEVELOPMENT,
            MaturityState.DRAFT,
            MaturityState.UNDER_REVIEW,
        }:
            envelope.maturity = MaturityState.UNDER_DEVELOPMENT
        scoped_files[env_key] = envelope.to_yaml().encode("utf-8")

        await self.github.ensure_branch(comm.github_repo_full_name, branch, from_branch=base_branch)
        msg = (
            commit_message
            or f"Update {asset_kind}/{asset_id} v{version}\n\nSciAIGov-Actor: {actor.user_id}"
        )
        sha = await self.github.commit_files(comm.github_repo_full_name, branch, scoped_files, msg)

        existing = self.store.get_catalog_asset(comm.slug, asset_kind, asset_id, version=version)
        entry = CatalogAsset(
            community_id=comm.community_id,
            community_slug=comm.slug,
            kind=asset_kind,
            asset_id=asset_id,
            maturity=envelope.maturity,
            version=version,
            branch_name=branch,
            commit_sha=sha,
            pr_number=existing.pr_number if existing else None,
            pr_url=existing.pr_url if existing else None,
            title=envelope.title,
            summary=envelope.summary,
            license=envelope.license,
            tags=envelope.tags,
            authors=[a.model_dump() for a in envelope.authors],
            dependencies=[d.model_dump() for d in envelope.dependencies],
            manifest=self._extract_manifest_summary(asset_kind, scoped_files),
            is_active=True,
        )
        self.store.upsert_catalog_asset(entry)
        self.store.record_audit_event(
            AuditEvent(
                event_id=new_id("aud"),
                actor_user_id=actor.user_id,
                actor_source="UI",
                action="ASSET_COMMITTED",
                community_id=comm.community_id,
                target_ref=f"{comm.slug}/{asset_kind}/{asset_id}@{version}",
                details={"branch": branch, "sha": sha, "maturity": envelope.maturity.value},
            )
        )
        return entry

    async def submit_draft(
        self,
        actor: User,
        community_slug: str,
        asset_kind: str,
        asset_id: str,
        version: str,
        target_maturity: MaturityState = MaturityState.COMMUNITY,
    ) -> tuple[GitPullRequest, PolicyGateEvaluation]:
        """Transition UNDER_DEVELOPMENT -> DRAFT by opening a GitHub Draft PR."""
        if target_maturity not in {MaturityState.COMMUNITY, MaturityState.PUBLIC}:
            raise LifecycleError("Draft PR target must be COMMUNITY or PUBLIC")
        comm = self._require_community(community_slug)
        branch = asset_branch_name(asset_kind, asset_id, version)
        base_branch = "public" if target_maturity == MaturityState.PUBLIC else "community"

        prefix = f"assets/{asset_kind}/{asset_id}/"
        raw_env = await self.github.get_file(comm.github_repo_full_name, f"{prefix}asset.yaml", branch)
        if not raw_env:
            raise LifecycleError(f"Branch '{branch}' or asset.yaml not found")
        envelope = AssetEnvelope.from_yaml(raw_env.decode("utf-8"))
        envelope.maturity = MaturityState.DRAFT
        sha = await self.github.commit_files(
            comm.github_repo_full_name,
            branch,
            {f"{prefix}asset.yaml": envelope.to_yaml().encode("utf-8")},
            (
                f"Submit {asset_kind}/{asset_id} v{version} as DRAFT\n\n"
                f"SciAIGov-Transition: UNDER_DEVELOPMENT->DRAFT\n"
                f"SciAIGov-Actor: {actor.user_id}"
            ),
        )

        # Reuse existing open PR if present; otherwise open Draft PR
        open_prs = await self.github.list_pull_requests(comm.github_repo_full_name, state="open")
        pr = next((p for p in open_prs if p.head_branch == branch), None)
        if pr is None:
            pr = await self.github.create_pull_request(
                comm.github_repo_full_name,
                title=f"[DRAFT -> {target_maturity.value}] {asset_kind}/{asset_id} v{version}",
                body=(
                    f"Draft submission for `{asset_kind}/{asset_id}` `v{version}`.\n\n"
                    f"SciAIGov-Transition: UNDER_DEVELOPMENT->DRAFT\n"
                    f"SciAIGov-Actor: {actor.user_id}"
                ),
                head_branch=branch,
                base_branch=base_branch,
                draft=True,
                labels=["status:draft", f"kind:{asset_kind}", f"target:{base_branch}"],
                author_github_id=actor.github_user_id,
                author_username=actor.github_username or actor.user_id,
            )
        else:
            pr = await self.github.convert_pr_to_draft(comm.github_repo_full_name, pr.number)
            await self.github.set_pr_labels(
                comm.github_repo_full_name,
                pr.number,
                ["status:draft", f"kind:{asset_kind}", f"target:{base_branch}"],
            )

        evaluation = await self.policy_gate.evaluate_pr(
            comm,
            pr,
            asset_kind,
            asset_id,
            source_maturity=MaturityState.UNDER_DEVELOPMENT,
            target_maturity=MaturityState.DRAFT,
        )

        entry = self.store.get_catalog_asset(comm.slug, asset_kind, asset_id, version=version)
        if entry:
            entry.maturity = MaturityState.DRAFT
            entry.commit_sha = sha
            entry.pr_number = pr.number
            entry.pr_url = pr.html_url
            self.store.upsert_catalog_asset(entry)

        self.store.record_audit_event(
            AuditEvent(
                event_id=new_id("aud"),
                actor_user_id=actor.user_id,
                actor_source="UI",
                action="DRAFT_SUBMITTED",
                community_id=comm.community_id,
                target_ref=f"{comm.slug}/{asset_kind}/{asset_id}@{version}",
                details={"pr_number": pr.number, "target": target_maturity.value},
            )
        )
        return pr, evaluation

    async def request_review(
        self,
        actor: User,
        community_slug: str,
        asset_kind: str,
        asset_id: str,
        version: str,
        target_maturity: MaturityState = MaturityState.COMMUNITY,
    ) -> tuple[GitPullRequest, PolicyGateEvaluation]:
        """Transition DRAFT -> UNDER_REVIEW by converting Draft PR -> Ready for Review."""
        if target_maturity not in {MaturityState.COMMUNITY, MaturityState.PUBLIC}:
            raise LifecycleError("Review target must be COMMUNITY or PUBLIC")
        comm = self._require_community(community_slug)
        branch = asset_branch_name(asset_kind, asset_id, version)
        base_branch = "public" if target_maturity == MaturityState.PUBLIC else "community"

        prefix = f"assets/{asset_kind}/{asset_id}/"
        raw_env = await self.github.get_file(comm.github_repo_full_name, f"{prefix}asset.yaml", branch)
        if not raw_env:
            raise LifecycleError(f"Asset branch '{branch}' not found")
        envelope = AssetEnvelope.from_yaml(raw_env.decode("utf-8"))
        envelope.maturity = MaturityState.UNDER_REVIEW
        sha = await self.github.commit_files(
            comm.github_repo_full_name,
            branch,
            {f"{prefix}asset.yaml": envelope.to_yaml().encode("utf-8")},
            (
                f"Request peer review for {asset_kind}/{asset_id} v{version} -> "
                f"{target_maturity.value}\n\n"
                f"SciAIGov-Transition: UNDER_REVIEW->{target_maturity.value}\n"
                f"SciAIGov-Actor: {actor.user_id}"
            ),
        )

        open_prs = await self.github.list_pull_requests(comm.github_repo_full_name, state="open")
        pr = next((p for p in open_prs if p.head_branch == branch), None)

        # If target switched (e.g. originally branched off community, now fast-tracking to public),
        # re-root cleanly off public so unrelated COMMUNITY-only assets never leak!
        if pr is not None and pr.base_branch != base_branch:
            asset_files = await self.github.list_directory_files(
                comm.github_repo_full_name, prefix, branch
            )
            new_branch = promote_branch_name(asset_kind, asset_id, version)
            await self.github.ensure_branch(
                comm.github_repo_full_name, new_branch, from_branch=base_branch
            )
            sha = await self.github.commit_files(
                comm.github_repo_full_name,
                new_branch,
                asset_files,
                (
                    f"Re-root {asset_kind}/{asset_id} v{version} for {target_maturity.value}\n\n"
                    f"SciAIGov-Transition: UNDER_REVIEW->{target_maturity.value}\n"
                    f"SciAIGov-Actor: {actor.user_id}"
                ),
            )
            branch = new_branch
            pr = None

        if pr is None:
            pr = await self.github.create_pull_request(
                comm.github_repo_full_name,
                title=f"[UNDER_REVIEW -> {target_maturity.value}] {asset_kind}/{asset_id} v{version}",
                body=(
                    f"Peer review requested for `{asset_kind}/{asset_id}` `v{version}` -> "
                    f"**{target_maturity.value}**.\n\n"
                    f"SciAIGov-Transition: UNDER_REVIEW->{target_maturity.value}\n"
                    f"SciAIGov-Actor: {actor.user_id}"
                ),
                head_branch=branch,
                base_branch=base_branch,
                draft=False,
                labels=["status:under-review", f"kind:{asset_kind}", f"target:{base_branch}"],
                author_github_id=actor.github_user_id,
                author_username=actor.github_username or actor.user_id,
            )
        else:
            pr = await self.github.mark_pr_ready_for_review(comm.github_repo_full_name, pr.number)
            await self.github.set_pr_labels(
                comm.github_repo_full_name,
                pr.number,
                ["status:under-review", f"kind:{asset_kind}", f"target:{base_branch}"],
            )

        evaluation = await self.policy_gate.evaluate_pr(
            comm,
            pr,
            asset_kind,
            asset_id,
            source_maturity=MaturityState.UNDER_REVIEW,
            target_maturity=target_maturity,
        )

        entry = self.store.get_catalog_asset(comm.slug, asset_kind, asset_id, version=version)
        if entry:
            entry.maturity = MaturityState.UNDER_REVIEW
            entry.branch_name = branch
            entry.commit_sha = sha
            entry.pr_number = pr.number
            entry.pr_url = pr.html_url
            self.store.upsert_catalog_asset(entry)

        self.store.record_audit_event(
            AuditEvent(
                event_id=new_id("aud"),
                actor_user_id=actor.user_id,
                actor_source="UI",
                action="REVIEW_REQUESTED",
                community_id=comm.community_id,
                target_ref=f"{comm.slug}/{asset_kind}/{asset_id}@{version}",
                details={"pr_number": pr.number, "target": target_maturity.value},
            )
        )
        return pr, evaluation

    async def start_promote_community_to_public(
        self,
        actor: User,
        community_slug: str,
        asset_kind: str,
        asset_id: str,
        version: str,
    ) -> tuple[GitPullRequest, PolicyGateEvaluation]:
        """Open a scoped single-asset promotion PR from COMMUNITY -> PUBLIC rooted off `public`."""
        comm = self._require_community(community_slug)
        prefix = f"assets/{asset_kind}/{asset_id}/"
        files = await self.github.list_directory_files(
            comm.github_repo_full_name, prefix, "community"
        )
        if not files or f"{prefix}asset.yaml" not in files:
            raise LifecycleError(f"Asset '{asset_kind}/{asset_id}' not found on 'community' branch")

        envelope = AssetEnvelope.from_yaml(files[f"{prefix}asset.yaml"].decode("utf-8"))
        if envelope.version != version:
            raise LifecycleError(
                f"Community branch holds version {envelope.version}, requested {version}"
            )
        comm_sha = await self.github.get_branch_sha(comm.github_repo_full_name, "community")
        envelope.lifecycle.promoted_from_sha = comm_sha
        envelope.maturity = MaturityState.UNDER_REVIEW
        files[f"{prefix}asset.yaml"] = envelope.to_yaml().encode("utf-8")

        branch = promote_branch_name(asset_kind, asset_id, version)
        await self.github.ensure_branch(comm.github_repo_full_name, branch, from_branch="public")
        await self.github.commit_files(
            comm.github_repo_full_name,
            branch,
            files,
            (
                f"Promote {asset_kind}/{asset_id} v{version} from COMMUNITY -> PUBLIC\n\n"
                f"SciAIGov-Transition: COMMUNITY->PUBLIC\n"
                f"SciAIGov-Source-SHA: {comm_sha}\n"
                f"SciAIGov-Actor: {actor.user_id}"
            ),
        )
        pr = await self.github.create_pull_request(
            comm.github_repo_full_name,
            title=f"[COMMUNITY -> PUBLIC] {asset_kind}/{asset_id} v{version}",
            body=(
                f"Scoped single-asset promotion of `{asset_kind}/{asset_id}` `v{version}` "
                f"from `community` (`{comm_sha}`) to `public`.\n\n"
                f"SciAIGov-Transition: COMMUNITY->PUBLIC\n"
                f"SciAIGov-Source-SHA: {comm_sha}\n"
                f"SciAIGov-Actor: {actor.user_id}"
            ),
            head_branch=branch,
            base_branch="public",
            draft=False,
            labels=["status:under-review", "promotion:community-to-public", f"kind:{asset_kind}"],
            author_github_id=actor.github_user_id,
            author_username=actor.github_username or actor.user_id,
        )
        evaluation = await self.policy_gate.evaluate_pr(
            comm,
            pr,
            asset_kind,
            asset_id,
            source_maturity=MaturityState.COMMUNITY,
            target_maturity=MaturityState.PUBLIC,
        )
        self.store.record_audit_event(
            AuditEvent(
                event_id=new_id("aud"),
                actor_user_id=actor.user_id,
                actor_source="UI",
                action="COMMUNITY_TO_PUBLIC_PR_OPENED",
                community_id=comm.community_id,
                target_ref=f"{comm.slug}/{asset_kind}/{asset_id}@{version}",
                details={"pr_number": pr.number},
            )
        )
        return pr, evaluation

    async def submit_ui_review(
        self,
        reviewer: User,
        community_slug: str,
        pr_number: int,
        asset_kind: str,
        asset_id: str,
        version: str,
        source_maturity: MaturityState,
        target_maturity: MaturityState,
        decision: ReviewDecision,
        comment: str = "",
        checklist: dict[str, bool] | None = None,
        inline_comments: list[InlineComment] | None = None,
        return_to_draft: bool = False,
    ) -> tuple[ReviewAttestation, PolicyGateEvaluation]:
        """Record a permanent UI review attestation (works for non-GitHub scientists too!)."""
        comm = self._require_community(community_slug)
        roles = self.store.get_user_roles(reviewer.user_id, comm.community_id)
        if not (roles & {Role.REVIEWER, Role.COMMUNITY_ADMIN}):
            raise LifecycleError(
                f"User '{reviewer.display_name}' lacks REVIEWER or COMMUNITY_ADMIN role in '{comm.slug}'"
            )

        pr = await self.github.get_pull_request(comm.github_repo_full_name, pr_number)
        if not pr or pr.state != "open":
            raise LifecycleError(f"Open PR #{pr_number} not found in {comm.github_repo_full_name}")

        attestation = ReviewAttestation(
            attestation_id=new_id("rev"),
            pr_number=pr.number,
            pr_url=pr.html_url,
            github_repo_id=comm.github_repo_id,
            head_sha=pr.head_sha,
            community_id=comm.community_id,
            asset_kind=asset_kind,
            asset_id=asset_id,
            version=version,
            source_maturity=source_maturity,
            target_maturity=target_maturity,
            reviewer_user_id=reviewer.user_id,
            reviewer_display_name=reviewer.display_name,
            reviewer_github_id=reviewer.github_user_id,
            reviewer_orcid=reviewer.orcid,
            source=ReviewSource.UI,
            decision=decision,
            checklist=checklist or {},
            comment=comment,
            inline_comments=inline_comments or [],
        )
        # Layer 2: Immutable BigQuery review ledger
        self.store.add_review_attestation(attestation)

        # Layer 1: Permanent provenance comment on the GitHub PR
        sig = hashlib.sha256(
            f"{attestation.attestation_id}:{reviewer.user_id}:{pr.head_sha}:{decision.value}".encode()
        ).hexdigest()[:16]
        pr_comment_lines = [
            f"### SciAIGov Peer Review Attestation (`{decision.value}`)",
            f"- **Reviewer:** {reviewer.display_name} (`{reviewer.user_id}`)"
            + (f" · ORCID `{reviewer.orcid}`" if reviewer.orcid else ""),
            f"- **Commit Reviewed:** `{pr.head_sha[:12]}`",
            f"- **Attestation Digest:** `{sig}`",
        ]
        if comment:
            pr_comment_lines.append(f"\n{comment}")
        if inline_comments:
            pr_comment_lines.append("\n**Inline Notes:**")
            for ic in inline_comments:
                loc = f"`{ic.path}:{ic.line}`" if ic.line else f"`{ic.path}`"
                pr_comment_lines.append(f"- {loc}: {ic.body}")
        await self.github.post_pr_comment(
            comm.github_repo_full_name, pr.number, "\n".join(pr_comment_lines)
        )

        # Rework loop: toggle PR back to Draft while preserving 100% of review threads
        if decision == ReviewDecision.REQUEST_CHANGES and return_to_draft:
            await self.github.convert_pr_to_draft(comm.github_repo_full_name, pr.number)
            await self.github.set_pr_labels(
                comm.github_repo_full_name,
                pr.number,
                ["status:draft", "changes-requested", f"kind:{asset_kind}"],
            )
            entry = self.store.get_catalog_asset(comm.slug, asset_kind, asset_id, version=version)
            if entry:
                entry.maturity = MaturityState.DRAFT
                self.store.upsert_catalog_asset(entry)

        evaluation = await self.policy_gate.evaluate_pr(
            comm,
            pr,
            asset_kind,
            asset_id,
            source_maturity=source_maturity,
            target_maturity=target_maturity,
        )
        self.store.record_audit_event(
            AuditEvent(
                event_id=new_id("aud"),
                actor_user_id=reviewer.user_id,
                actor_source="UI",
                action="REVIEW_SUBMITTED",
                community_id=comm.community_id,
                target_ref=f"{comm.slug}/{asset_kind}/{asset_id}@{version}",
                details={
                    "pr_number": pr.number,
                    "decision": decision.value,
                    "valid_approvals": evaluation.valid_approvals,
                    "required_approvals": evaluation.required_approvals,
                },
            )
        )
        return attestation, evaluation

    async def complete_promotion(
        self,
        actor: User,
        community_slug: str,
        pr_number: int,
        asset_kind: str,
        asset_id: str,
        version: str,
        source_maturity: MaturityState,
        target_maturity: MaturityState,
    ) -> CatalogAsset:
        """Merge a Policy-Gate-passing PR into `community` or `public` with 3-layer review tags."""
        if target_maturity not in {MaturityState.COMMUNITY, MaturityState.PUBLIC}:
            raise LifecycleError("Promotion merge target must be COMMUNITY or PUBLIC")
        comm = self._require_community(community_slug)
        pr = await self.github.get_pull_request(comm.github_repo_full_name, pr_number)
        if not pr or pr.state != "open":
            raise LifecycleError(f"Open PR #{pr_number} not found")

        evaluation = await self.policy_gate.evaluate_pr(
            comm,
            pr,
            asset_kind,
            asset_id,
            source_maturity=source_maturity,
            target_maturity=target_maturity,
        )
        if not evaluation.passed:
            raise LifecycleError(
                f"Policy Gate blocked promotion: {'; '.join(evaluation.blocking_reasons)}"
            )

        # Stamp final maturity & permanent PR provenance in asset.yaml on head branch before merge
        prefix = f"assets/{asset_kind}/{asset_id}/"
        raw_env = await self.github.get_file(
            comm.github_repo_full_name, f"{prefix}asset.yaml", pr.head_branch
        )
        if not raw_env:
            raise LifecycleError("asset.yaml missing on PR branch")
        envelope = AssetEnvelope.from_yaml(raw_env.decode("utf-8"))
        envelope.maturity = target_maturity
        envelope.lifecycle.promotion_pr = pr.number
        envelope.lifecycle.promotion_pr_url = pr.html_url
        await self.github.commit_files(
            comm.github_repo_full_name,
            pr.head_branch,
            {f"{prefix}asset.yaml": envelope.to_yaml().encode("utf-8")},
            f"Stamp {target_maturity.value} metadata for {asset_kind}/{asset_id} v{version}",
        )

        # Build Layer 3 In-Git Portable Provenance trailers
        approvers = [
            v
            for v in evaluation.reviewer_votes
            if v.counted_toward_quorum and v.decision == ReviewDecision.APPROVE
        ]
        trailer_lines = [
            f"SciAIGov-Transition: {source_maturity.value}->{target_maturity.value}",
            f"PR-Number: #{pr.number}",
            f"PR-URL: {pr.html_url}",
            f"Quorum: {evaluation.valid_approvals}/{evaluation.required_approvals}",
            "Policy-Gate: PASS",
        ]
        for rev in approvers:
            orcid_part = f" <{rev.orcid}>" if rev.orcid else ""
            trailer_lines.append(
                f"Reviewed-by: {rev.display_name}{orcid_part} [{rev.user_id}] ({rev.source.value})"
            )
        trailers = "\n".join(trailer_lines)

        merge_sha = await self.github.merge_pull_request(
            comm.github_repo_full_name,
            pr.number,
            commit_title=f"Promote {asset_kind}/{asset_id} v{version} to {target_maturity.value} (#{pr.number})",
            commit_message=trailers,
        )

        # Delete ephemeral head branch (GitHub retains closed/merged PR & all reviews permanently!)
        await self.github.delete_branch(comm.github_repo_full_name, pr.head_branch)

        # Create immutable annotated release tag carrying Layer 3 review provenance
        tag_name = release_tag_name(asset_kind, asset_id, version)
        await self.github.create_annotated_tag(
            comm.github_repo_full_name,
            tag_name=tag_name,
            target_sha=merge_sha,
            message=f"Release {asset_kind}/{asset_id} v{version} ({target_maturity.value})\n\n{trailers}",
        )

        # Exclusive active branch ownership: if graduated COMMUNITY -> PUBLIC, remove exact version from community
        if source_maturity == MaturityState.COMMUNITY and target_maturity == MaturityState.PUBLIC:
            comm_env_raw = await self.github.get_file(
                comm.github_repo_full_name, f"{prefix}asset.yaml", "community"
            )
            if comm_env_raw:
                comm_env = AssetEnvelope.from_yaml(comm_env_raw.decode("utf-8"))
                if comm_env.version == version:
                    comm_files = await self.github.list_directory_files(
                        comm.github_repo_full_name, prefix, "community"
                    )
                    if comm_files:
                        await self.github.commit_files(
                            comm.github_repo_full_name,
                            "community",
                            files={},
                            delete_paths=list(comm_files.keys()),
                            message=(
                                f"Remove {asset_kind}/{asset_id} v{version} from community "
                                f"after graduation to PUBLIC (#{pr.number})"
                            ),
                        )

        merged_files = await self.github.list_directory_files(
            comm.github_repo_full_name, prefix, pr.base_branch
        )
        entry = CatalogAsset(
            community_id=comm.community_id,
            community_slug=comm.slug,
            kind=asset_kind,
            asset_id=asset_id,
            maturity=target_maturity,
            version=version,
            branch_name=pr.base_branch,
            commit_sha=merge_sha,
            git_tag=tag_name,
            pr_number=pr.number,
            pr_url=pr.html_url,
            title=envelope.title,
            summary=envelope.summary,
            license=envelope.license,
            tags=envelope.tags,
            authors=[a.model_dump() for a in envelope.authors],
            dependencies=[d.model_dump() for d in envelope.dependencies],
            manifest=self._extract_manifest_summary(asset_kind, merged_files),
            is_active=True,
        )
        self.store.upsert_catalog_asset(entry)
        self.store.record_audit_event(
            AuditEvent(
                event_id=new_id("aud"),
                actor_user_id=actor.user_id,
                actor_source="UI",
                action="ASSET_PROMOTED",
                community_id=comm.community_id,
                target_ref=f"{comm.slug}/{asset_kind}/{asset_id}@{version}",
                details={
                    "from": source_maturity.value,
                    "to": target_maturity.value,
                    "pr_number": pr.number,
                    "merge_sha": merge_sha,
                    "git_tag": tag_name,
                    "quorum": f"{evaluation.valid_approvals}/{evaluation.required_approvals}",
                },
            )
        )
        return entry

    async def deprecate_asset(
        self,
        actor: User,
        community_slug: str,
        asset_kind: str,
        asset_id: str,
        version: str,
        reason: str,
        sunset_at: datetime | None = None,
        replaced_by: str | None = None,
    ) -> CatalogAsset:
        """In-place deprecation PR on the asset's current branch (`community` or `public`)."""
        if not reason.strip():
            raise LifecycleError("Deprecation requires a non-empty reason")
        comm = self._require_community(community_slug)
        entry = self.store.get_catalog_asset(comm.slug, asset_kind, asset_id, version=version)
        if not entry or entry.maturity not in {MaturityState.COMMUNITY, MaturityState.PUBLIC}:
            raise LifecycleError("Only active COMMUNITY or PUBLIC assets can be deprecated")

        target_branch = entry.branch_name
        prefix = f"assets/{asset_kind}/{asset_id}/"
        raw_env = await self.github.get_file(
            comm.github_repo_full_name, f"{prefix}asset.yaml", target_branch
        )
        if not raw_env:
            raise LifecycleError(f"asset.yaml not found on '{target_branch}'")
        envelope = AssetEnvelope.from_yaml(raw_env.decode("utf-8"))
        envelope.maturity = MaturityState.DEPRECATED
        envelope.lifecycle.deprecated_at = datetime.now(UTC)
        envelope.lifecycle.sunset_at = sunset_at
        envelope.lifecycle.replaced_by = replaced_by
        envelope.lifecycle.deprecation_reason = reason

        dep_branch = f"deprecate/{asset_kind}/{asset_id}/v{version}"
        await self.github.ensure_branch(
            comm.github_repo_full_name, dep_branch, from_branch=target_branch
        )
        await self.github.commit_files(
            comm.github_repo_full_name,
            dep_branch,
            {f"{prefix}asset.yaml": envelope.to_yaml().encode("utf-8")},
            f"Deprecate {asset_kind}/{asset_id} v{version}\n\nSciAIGov-Actor: {actor.user_id}",
        )
        pr = await self.github.create_pull_request(
            comm.github_repo_full_name,
            title=f"[DEPRECATE] {asset_kind}/{asset_id} v{version}",
            body=(
                f"Deprecation notice: {reason}\n\n"
                f"SciAIGov-Transition: {entry.maturity.value}->DEPRECATED\n"
                f"SciAIGov-Actor: {actor.user_id}"
            ),
            head_branch=dep_branch,
            base_branch=target_branch,
            draft=False,
            labels=["status:deprecated", f"kind:{asset_kind}"],
            author_github_id=actor.github_user_id,
            author_username=actor.github_username or actor.user_id,
        )
        merge_sha = await self.github.merge_pull_request(
            comm.github_repo_full_name,
            pr.number,
            commit_title=f"Deprecate {asset_kind}/{asset_id} v{version} (#{pr.number})",
            commit_message=f"Reason: {reason}\nSciAIGov-Actor: {actor.user_id}",
        )
        await self.github.delete_branch(comm.github_repo_full_name, dep_branch)

        tag_name = deprecation_tag_name(asset_kind, asset_id, version)
        await self.github.create_annotated_tag(
            comm.github_repo_full_name,
            tag_name=tag_name,
            target_sha=merge_sha,
            message=f"Deprecated {asset_kind}/{asset_id} v{version}\nReason: {reason}",
        )

        entry.maturity = MaturityState.DEPRECATED
        entry.commit_sha = merge_sha
        entry.manifest = {
            **entry.manifest,
            "deprecation_reason": reason,
            "sunset_at": sunset_at.isoformat() if sunset_at else None,
            "replaced_by": replaced_by,
        }
        self.store.upsert_catalog_asset(entry)
        self.store.record_audit_event(
            AuditEvent(
                event_id=new_id("aud"),
                actor_user_id=actor.user_id,
                actor_source="UI",
                action="ASSET_DEPRECATED",
                community_id=comm.community_id,
                target_ref=f"{comm.slug}/{asset_kind}/{asset_id}@{version}",
                details={"reason": reason, "replaced_by": replaced_by, "pr_number": pr.number},
            )
        )
        return entry

    async def retire_asset(
        self,
        actor: User,
        community_slug: str,
        asset_kind: str,
        asset_id: str,
        version: str,
        reason: str,
        revocation_mode: RevocationMode = RevocationMode.EOL,
    ) -> CatalogAsset:
        """Retire or emergency-revoke an asset: remove from active branch + archive tag + BQ tombstone."""
        if not reason.strip():
            raise LifecycleError("Retirement requires a non-empty reason")
        comm = self._require_community(community_slug)
        entry = self.store.get_catalog_asset(comm.slug, asset_kind, asset_id, version=version)
        if not entry or entry.maturity == MaturityState.RETIRED:
            raise LifecycleError("Active or deprecated asset version not found for retirement")

        target_branch = entry.branch_name
        prefix = f"assets/{asset_kind}/{asset_id}/"
        last_active_sha = await self.github.get_branch_sha(comm.github_repo_full_name, target_branch)

        # Create immutable archive tag BEFORE deletion so full tree remains recoverable in Git
        archive_tag = retirement_tag_name(asset_kind, asset_id, version)
        if last_active_sha:
            await self.github.create_annotated_tag(
                comm.github_repo_full_name,
                tag_name=archive_tag,
                target_sha=last_active_sha,
                message=(
                    f"Retired {asset_kind}/{asset_id} v{version}\n"
                    f"Revocation-Mode: {revocation_mode.value}\n"
                    f"Reason: {reason}\nSciAIGov-Actor: {actor.user_id}"
                ),
            )

        active_files = await self.github.list_directory_files(
            comm.github_repo_full_name, prefix, target_branch
        )
        merge_sha = last_active_sha or entry.commit_sha
        pr_num: int | None = None
        if active_files:
            ret_branch = f"retire/{asset_kind}/{asset_id}/v{version}"
            await self.github.ensure_branch(
                comm.github_repo_full_name, ret_branch, from_branch=target_branch
            )
            await self.github.commit_files(
                comm.github_repo_full_name,
                ret_branch,
                files={},
                delete_paths=list(active_files.keys()),
                message=(
                    f"Retire {asset_kind}/{asset_id} v{version} ({revocation_mode.value})\n\n"
                    f"SciAIGov-Transition: {entry.maturity.value}->RETIRED\n"
                    f"SciAIGov-Actor: {actor.user_id}"
                ),
            )
            pr = await self.github.create_pull_request(
                comm.github_repo_full_name,
                title=f"[RETIRE] {asset_kind}/{asset_id} v{version}",
                body=(
                    f"Retirement ({revocation_mode.value}): {reason}\n\n"
                    f"SciAIGov-Transition: {entry.maturity.value}->RETIRED\n"
                    f"SciAIGov-Actor: {actor.user_id}"
                ),
                head_branch=ret_branch,
                base_branch=target_branch,
                draft=False,
                labels=["status:retired", f"kind:{asset_kind}"],
                author_github_id=actor.github_user_id,
                author_username=actor.github_username or actor.user_id,
            )
            pr_num = pr.number
            merge_sha = await self.github.merge_pull_request(
                comm.github_repo_full_name,
                pr.number,
                commit_title=f"Retire {asset_kind}/{asset_id} v{version} (#{pr.number})",
                commit_message=f"Mode: {revocation_mode.value}\nReason: {reason}",
            )
            await self.github.delete_branch(comm.github_repo_full_name, ret_branch)

        entry.maturity = MaturityState.RETIRED
        entry.revocation_mode = revocation_mode
        entry.is_active = False
        entry.git_tag = archive_tag
        entry.commit_sha = merge_sha
        entry.manifest = {**entry.manifest, "retirement_reason": reason}
        self.store.upsert_catalog_asset(entry)
        self.store.record_audit_event(
            AuditEvent(
                event_id=new_id("aud"),
                actor_user_id=actor.user_id,
                actor_source="UI",
                action="ASSET_RETIRED",
                community_id=comm.community_id,
                target_ref=f"{comm.slug}/{asset_kind}/{asset_id}@{version}",
                details={
                    "reason": reason,
                    "revocation_mode": revocation_mode.value,
                    "archive_tag": archive_tag,
                    "pr_number": pr_num,
                },
            )
        )
        return entry
