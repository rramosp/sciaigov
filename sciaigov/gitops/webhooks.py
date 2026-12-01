"""GitHub Webhook verification and event processor (PRs, native reviews, Policy Gate)."""

from __future__ import annotations

import hashlib
import hmac
import re
from typing import Any

from sciaigov.gitops.github_client import GitHubClient
from sciaigov.gitops.policy_gate import PolicyGateEngine, infer_pr_transition
from sciaigov.models import (
    AuditEvent,
    InlineComment,
    ReviewAttestation,
    ReviewDecision,
    ReviewSource,
)
from sciaigov.store.protocol import MetadataStore, new_id

BRANCH_ASSET_RE = re.compile(r"^(?:asset|promote)/([^/]+)/([^/]+)/v(.+)$")


def verify_github_signature(payload: bytes, signature_header: str, secret: str) -> bool:
    """Verify GitHub X-Hub-Signature-256 HMAC header in constant time."""
    if not secret:
        return True  # Local/mock mode without webhook secret
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header)


def parse_asset_coords_from_branch(branch_name: str) -> tuple[str, str, str] | None:
    match = BRANCH_ASSET_RE.match(branch_name)
    if not match:
        return None
    return match.group(1), match.group(2), match.group(3)


class WebhookHandler:
    """Processes incoming GitHub webhook deliveries synchronously within GitHub's 10s budget."""

    def __init__(
        self,
        store: MetadataStore,
        github: GitHubClient,
        policy_gate: PolicyGateEngine,
        on_cache_evict: Any = None,
    ) -> None:
        self.store = store
        self.github = github
        self.policy_gate = policy_gate
        self.on_cache_evict = on_cache_evict

    async def handle_event(self, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        repo_data = payload.get("repository") or {}
        repo_id = repo_data.get("id")
        if repo_id is None:
            return {"status": "ignored", "reason": "missing repository.id"}

        comm = self.store.get_community_by_repo_id(int(repo_id))
        if not comm:
            return {"status": "ignored", "reason": f"unknown repository id {repo_id}"}

        if event_type == "pull_request":
            return await self._handle_pull_request(comm, payload)
        if event_type == "pull_request_review":
            return await self._handle_pull_request_review(comm, payload)
        if event_type == "pull_request_review_comment":
            return await self._handle_review_comment(comm, payload)
        return {"status": "ignored", "event": event_type}

    async def _handle_pull_request(self, comm: Any, payload: dict[str, Any]) -> dict[str, Any]:
        action = payload.get("action", "")
        pr_data = payload.get("pull_request") or {}
        pr_number = pr_data.get("number")
        head_branch = (pr_data.get("head") or {}).get("ref", "")
        coords = parse_asset_coords_from_branch(head_branch)
        if not pr_number or not coords:
            return {"status": "ignored", "reason": "non-asset PR"}

        asset_kind, asset_id, version = coords
        pr = await self.github.get_pull_request(comm.github_repo_full_name, int(pr_number))
        if not pr:
            return {"status": "ignored", "reason": "PR not found"}

        if action in {"opened", "synchronize", "reopened", "ready_for_review", "converted_to_draft"}:
            ev = await self.policy_gate.evaluate_pr(comm, pr, asset_kind, asset_id)
            return {
                "status": "evaluated",
                "pr_number": pr.number,
                "passed": ev.passed,
                "approvals": f"{ev.valid_approvals}/{ev.required_approvals}",
            }
        if action == "closed" and pr_data.get("merged"):
            if self.on_cache_evict:
                self.on_cache_evict(comm.slug, asset_kind, asset_id)
            self.store.record_audit_event(
                AuditEvent(
                    event_id=new_id("aud"),
                    actor_user_id="github-webhook",
                    actor_source="GITHUB",
                    action="PR_MERGED_WEBHOOK",
                    community_id=comm.community_id,
                    target_ref=f"{comm.slug}/{asset_kind}/{asset_id}@{version}",
                    details={"pr_number": pr.number, "base": pr.base_branch},
                )
            )
            return {"status": "merged_synced", "pr_number": pr.number}
        return {"status": "ignored", "action": action}

    async def _handle_pull_request_review(
        self, comm: Any, payload: dict[str, Any]
    ) -> dict[str, Any]:
        if payload.get("action") != "submitted":
            return {"status": "ignored"}
        pr_data = payload.get("pull_request") or {}
        rev_data = payload.get("review") or {}
        head_branch = (pr_data.get("head") or {}).get("ref", "")
        coords = parse_asset_coords_from_branch(head_branch)
        pr_number = pr_data.get("number")
        if not pr_number or not coords:
            return {"status": "ignored"}

        asset_kind, asset_id, version = coords
        pr = await self.github.get_pull_request(comm.github_repo_full_name, int(pr_number))
        if not pr:
            return {"status": "ignored"}

        gh_user = rev_data.get("user") or {}
        gh_uid = gh_user.get("id")
        platform_user = self.store.get_user_by_github_id(int(gh_uid)) if gh_uid else None

        state_map = {
            "approved": ReviewDecision.APPROVE,
            "changes_requested": ReviewDecision.REQUEST_CHANGES,
            "commented": ReviewDecision.COMMENT,
        }
        decision = state_map.get(str(rev_data.get("state", "")).lower(), ReviewDecision.COMMENT)
        src, tgt = infer_pr_transition(pr)

        # Permanently archive GitHub-native review into BigQuery review_attestations
        self.store.add_review_attestation(
            ReviewAttestation(
                attestation_id=new_id("rev"),
                pr_number=pr.number,
                pr_url=pr.html_url,
                github_repo_id=comm.github_repo_id,
                head_sha=rev_data.get("commit_id") or pr.head_sha,
                community_id=comm.community_id,
                asset_kind=asset_kind,
                asset_id=asset_id,
                version=version,
                source_maturity=src,
                target_maturity=tgt,
                reviewer_user_id=platform_user.user_id if platform_user else f"gh_{gh_uid}",
                reviewer_display_name=(
                    platform_user.display_name
                    if platform_user
                    else str(gh_user.get("login", "github-user"))
                ),
                reviewer_github_id=int(gh_uid) if gh_uid else None,
                reviewer_orcid=platform_user.orcid if platform_user else None,
                source=ReviewSource.GITHUB,
                decision=decision,
                comment=rev_data.get("body") or "",
            )
        )

        ev = await self.policy_gate.evaluate_pr(comm, pr, asset_kind, asset_id)
        return {
            "status": "review_recorded",
            "pr_number": pr.number,
            "passed": ev.passed,
            "approvals": f"{ev.valid_approvals}/{ev.required_approvals}",
        }

    async def _handle_review_comment(self, comm: Any, payload: dict[str, Any]) -> dict[str, Any]:
        if payload.get("action") != "created":
            return {"status": "ignored"}
        pr_data = payload.get("pull_request") or {}
        comment_data = payload.get("comment") or {}
        head_branch = (pr_data.get("head") or {}).get("ref", "")
        coords = parse_asset_coords_from_branch(head_branch)
        pr_number = pr_data.get("number")
        if not pr_number or not coords:
            return {"status": "ignored"}

        asset_kind, asset_id, version = coords
        pr = await self.github.get_pull_request(comm.github_repo_full_name, int(pr_number))
        if not pr:
            return {"status": "ignored"}

        gh_user = comment_data.get("user") or {}
        gh_uid = gh_user.get("id")
        platform_user = self.store.get_user_by_github_id(int(gh_uid)) if gh_uid else None
        src, tgt = infer_pr_transition(pr)

        self.store.add_review_attestation(
            ReviewAttestation(
                attestation_id=new_id("rev"),
                pr_number=pr.number,
                pr_url=pr.html_url,
                github_repo_id=comm.github_repo_id,
                head_sha=comment_data.get("commit_id") or pr.head_sha,
                community_id=comm.community_id,
                asset_kind=asset_kind,
                asset_id=asset_id,
                version=version,
                source_maturity=src,
                target_maturity=tgt,
                reviewer_user_id=platform_user.user_id if platform_user else f"gh_{gh_uid}",
                reviewer_display_name=(
                    platform_user.display_name
                    if platform_user
                    else str(gh_user.get("login", "github-user"))
                ),
                reviewer_github_id=int(gh_uid) if gh_uid else None,
                reviewer_orcid=platform_user.orcid if platform_user else None,
                source=ReviewSource.GITHUB,
                decision=ReviewDecision.COMMENT,
                inline_comments=[
                    InlineComment(
                        path=comment_data.get("path") or "",
                        line=comment_data.get("line"),
                        body=comment_data.get("body") or "",
                    )
                ],
            )
        )
        return {"status": "inline_comment_archived", "pr_number": pr.number}
