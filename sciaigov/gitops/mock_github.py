"""Full-fidelity stateful in-memory MockGitHubClient for local --mock mode & unit tests."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sciaigov.config import AppConfig
from sciaigov.gitops.github_client import (
    FileDiff,
    GitCheckRun,
    GitPullRequest,
    GitRepoInfo,
    GitReview,
    GitTag,
)
from sciaigov.models import (
    AssetEnvelope,
    AuthorInfo,
    CatalogAsset,
    EntrypointConfig,
    LifecycleInfo,
    MaturityState,
    ScholarlyReferences,
)
from sciaigov.store.memory_store import InMemoryMetadataStore


@dataclass
class _MockCommit:
    sha: str
    tree: dict[str, bytes]
    message: str
    parent: str | None = None


@dataclass
class _MockRepo:
    info: GitRepoInfo
    commits: dict[str, _MockCommit] = field(default_factory=dict)
    branches: dict[str, str] = field(default_factory=dict)  # branch_name -> commit_sha
    protected_branches: dict[str, str] = field(default_factory=dict)
    tags: dict[str, GitTag] = field(default_factory=dict)
    prs: dict[int, GitPullRequest] = field(default_factory=dict)
    pr_reviews: dict[int, list[GitReview]] = field(default_factory=dict)
    pr_comments: dict[int, list[str]] = field(default_factory=dict)
    check_runs: dict[str, list[GitCheckRun]] = field(default_factory=dict)  # head_sha -> checks
    next_pr_num: int = 1
    next_review_id: int = 100


class MockGitHubClient:
    """In-memory multi-repo GitHub simulator implementing Option B1 & permanent PR archives."""

    def __init__(self) -> None:
        self._repos: dict[str, _MockRepo] = {}
        self._next_repo_id = 50001

    def _make_sha(self, seed: str) -> str:
        return hashlib.sha1(seed.encode("utf-8")).hexdigest()

    def _get_repo(self, repo_full_name: str) -> _MockRepo:
        repo = self._repos.get(repo_full_name)
        if not repo:
            raise KeyError(f"Mock repository '{repo_full_name}' not found")
        return repo

    def _resolve_tree(self, repo: _MockRepo, ref: str) -> dict[str, bytes] | None:
        if ref in repo.branches:
            return repo.commits[repo.branches[ref]].tree
        if ref in repo.tags:
            return repo.commits[repo.tags[ref].sha].tree
        if ref in repo.commits:
            return repo.commits[ref].tree
        return None

    async def ensure_repo(
        self, org: str, repo_name: str, description: str, private: bool = True
    ) -> GitRepoInfo:
        full_name = f"{org}/{repo_name}"
        if full_name in self._repos:
            return self._repos[full_name].info
        repo_id = self._next_repo_id
        self._next_repo_id += 1
        info = GitRepoInfo(
            repo_id=repo_id,
            full_name=full_name,
            default_branch="public",
            private=private,
            html_url=f"https://github.com/{full_name}",
        )
        init_tree = {"README.md": f"# {repo_name}\n\n{description}\n".encode()}
        init_sha = self._make_sha(f"{full_name}:init:{datetime.now(UTC).isoformat()}")
        repo = _MockRepo(info=info)
        repo.commits[init_sha] = _MockCommit(sha=init_sha, tree=init_tree, message="Initial commit")
        repo.branches["public"] = init_sha
        repo.branches["community"] = init_sha
        self._repos[full_name] = repo
        return info

    async def ensure_branch(
        self, repo_full_name: str, branch_name: str, from_branch: str | None = None
    ) -> str:
        repo = self._get_repo(repo_full_name)
        if branch_name in repo.branches:
            return repo.branches[branch_name]
        base = from_branch or "community"
        if base not in repo.branches:
            base = next(iter(repo.branches))
        sha = repo.branches[base]
        repo.branches[branch_name] = sha
        return sha

    async def set_branch_protection(
        self, repo_full_name: str, branch_name: str, required_check: str = "sciaigov/policy-gate"
    ) -> None:
        repo = self._get_repo(repo_full_name)
        repo.protected_branches[branch_name] = required_check

    async def list_branches(self, repo_full_name: str) -> list[str]:
        return sorted(self._get_repo(repo_full_name).branches.keys())

    async def get_branch_sha(self, repo_full_name: str, branch_name: str) -> str | None:
        return self._get_repo(repo_full_name).branches.get(branch_name)

    async def get_file(self, repo_full_name: str, path: str, ref: str) -> bytes | None:
        repo = self._get_repo(repo_full_name)
        tree = self._resolve_tree(repo, ref)
        return tree.get(path) if tree is not None else None

    async def list_directory_files(
        self, repo_full_name: str, prefix: str, ref: str
    ) -> dict[str, bytes]:
        repo = self._get_repo(repo_full_name)
        tree = self._resolve_tree(repo, ref)
        if tree is None:
            return {}
        norm = prefix.rstrip("/") + "/" if prefix else ""
        return {k: v for k, v in tree.items() if not norm or k.startswith(norm)}

    async def commit_files(
        self,
        repo_full_name: str,
        branch_name: str,
        files: dict[str, bytes],
        message: str,
        delete_paths: list[str] | None = None,
    ) -> str:
        repo = self._get_repo(repo_full_name)
        parent_sha = repo.branches.get(branch_name)
        if not parent_sha:
            raise KeyError(f"Branch '{branch_name}' not found in {repo_full_name}")
        new_tree = dict(repo.commits[parent_sha].tree)
        new_tree.update(files)
        for dp in delete_paths or []:
            new_tree.pop(dp, None)
        sha = self._make_sha(
            f"{repo_full_name}:{branch_name}:{parent_sha}:{message}:{len(repo.commits)}"
        )
        repo.commits[sha] = _MockCommit(sha=sha, tree=new_tree, message=message, parent=parent_sha)
        repo.branches[branch_name] = sha
        # Update any open PR whose head_branch matches
        for pr in repo.prs.values():
            if pr.state == "open" and pr.head_branch == branch_name:
                pr.head_sha = sha
                pr.updated_at = datetime.now(UTC)
        return sha

    async def create_pull_request(
        self,
        repo_full_name: str,
        title: str,
        body: str,
        head_branch: str,
        base_branch: str,
        draft: bool = True,
        labels: list[str] | None = None,
        author_github_id: int | None = None,
        author_username: str = "",
    ) -> GitPullRequest:
        repo = self._get_repo(repo_full_name)
        head_sha = repo.branches.get(head_branch)
        if not head_sha:
            raise KeyError(f"Head branch '{head_branch}' does not exist")
        num = repo.next_pr_num
        repo.next_pr_num += 1
        pr = GitPullRequest(
            number=num,
            node_id=f"PR_mock_{repo.info.repo_id}_{num}",
            title=title,
            body=body,
            state="open",
            merged=False,
            draft=draft,
            head_branch=head_branch,
            head_sha=head_sha,
            base_branch=base_branch,
            author_github_id=author_github_id,
            author_username=author_username,
            html_url=f"https://github.com/{repo_full_name}/pull/{num}",
            labels=list(labels or []),
        )
        repo.prs[num] = pr
        repo.pr_reviews.setdefault(num, [])
        repo.pr_comments.setdefault(num, [])
        return pr.model_copy(deep=True)

    async def get_pull_request(self, repo_full_name: str, pr_number: int) -> GitPullRequest | None:
        pr = self._get_repo(repo_full_name).prs.get(pr_number)
        return pr.model_copy(deep=True) if pr else None

    async def list_pull_requests(
        self, repo_full_name: str, state: str = "open"
    ) -> list[GitPullRequest]:
        repo = self._get_repo(repo_full_name)
        out = [
            p.model_copy(deep=True)
            for p in repo.prs.values()
            if state == "all" or p.state == state
        ]
        return sorted(out, key=lambda x: x.number, reverse=True)

    async def mark_pr_ready_for_review(
        self, repo_full_name: str, pr_number: int
    ) -> GitPullRequest:
        pr = self._get_repo(repo_full_name).prs[pr_number]
        pr.draft = False
        pr.updated_at = datetime.now(UTC)
        return pr.model_copy(deep=True)

    async def convert_pr_to_draft(self, repo_full_name: str, pr_number: int) -> GitPullRequest:
        pr = self._get_repo(repo_full_name).prs[pr_number]
        pr.draft = True
        pr.updated_at = datetime.now(UTC)
        return pr.model_copy(deep=True)

    async def set_pr_labels(
        self, repo_full_name: str, pr_number: int, labels: list[str]
    ) -> None:
        self._get_repo(repo_full_name).prs[pr_number].labels = list(labels)

    async def get_pr_changed_files(self, repo_full_name: str, pr_number: int) -> list[str]:
        diffs = await self.get_pr_diff(repo_full_name, pr_number)
        return [d.path for d in diffs]

    async def get_pr_diff(self, repo_full_name: str, pr_number: int) -> list[FileDiff]:
        repo = self._get_repo(repo_full_name)
        pr = repo.prs[pr_number]
        base_tree = repo.commits[repo.branches[pr.base_branch]].tree
        head_tree = repo.commits[pr.head_sha].tree
        all_paths = sorted(set(base_tree.keys()) | set(head_tree.keys()))
        diffs: list[FileDiff] = []
        for path in all_paths:
            b = base_tree.get(path)
            h = head_tree.get(path)
            if b == h:
                continue
            status = "added" if b is None else ("removed" if h is None else "modified")
            diffs.append(
                FileDiff(
                    path=path,
                    status=status,
                    before=b.decode("utf-8", errors="replace") if b else "",
                    after=h.decode("utf-8", errors="replace") if h else "",
                )
            )
        return diffs

    async def list_pr_reviews(self, repo_full_name: str, pr_number: int) -> list[GitReview]:
        return [r.model_copy(deep=True) for r in self._get_repo(repo_full_name).pr_reviews.get(pr_number, [])]

    async def submit_pr_review(
        self,
        repo_full_name: str,
        pr_number: int,
        github_user_id: int,
        username: str,
        state: str,
        body: str,
    ) -> GitReview:
        repo = self._get_repo(repo_full_name)
        pr = repo.prs[pr_number]
        rid = repo.next_review_id
        repo.next_review_id += 1
        review = GitReview(
            review_id=rid,
            github_user_id=github_user_id,
            username=username,
            state=state,
            body=body,
            commit_id=pr.head_sha,
        )
        repo.pr_reviews.setdefault(pr_number, []).append(review)
        return review.model_copy(deep=True)

    async def post_pr_comment(self, repo_full_name: str, pr_number: int, body: str) -> None:
        self._get_repo(repo_full_name).pr_comments.setdefault(pr_number, []).append(body)

    async def merge_pull_request(
        self,
        repo_full_name: str,
        pr_number: int,
        commit_title: str,
        commit_message: str,
    ) -> str:
        repo = self._get_repo(repo_full_name)
        pr = repo.prs[pr_number]
        if pr.state != "open":
            raise ValueError(f"PR #{pr_number} is already {pr.state}")
        base_sha = repo.branches[pr.base_branch]
        base_tree = dict(repo.commits[base_sha].tree)
        head_tree = repo.commits[pr.head_sha].tree

        # Apply exact file diff from head into base (preserving unrelated files on base)
        diffs = await self.get_pr_diff(repo_full_name, pr_number)
        for d in diffs:
            if d.status == "removed":
                base_tree.pop(d.path, None)
            else:
                base_tree[d.path] = head_tree[d.path]

        full_msg = f"{commit_title}\n\n{commit_message}".strip()
        merge_sha = self._make_sha(f"{repo_full_name}:merge:{pr_number}:{pr.head_sha}:{len(repo.commits)}")
        repo.commits[merge_sha] = _MockCommit(
            sha=merge_sha, tree=base_tree, message=full_msg, parent=base_sha
        )
        repo.branches[pr.base_branch] = merge_sha
        pr.state = "closed"
        pr.merged = True
        pr.updated_at = datetime.now(UTC)
        return merge_sha

    async def delete_branch(self, repo_full_name: str, branch_name: str) -> None:
        repo = self._get_repo(repo_full_name)
        if branch_name in {"community", "public"}:
            raise ValueError(f"Cannot delete protected curated branch '{branch_name}'")
        # Deleting the ephemeral branch NEVER removes repo.prs or repo.pr_reviews!
        repo.branches.pop(branch_name, None)

    async def create_or_update_check_run(
        self, repo_full_name: str, check: GitCheckRun
    ) -> None:
        repo = self._get_repo(repo_full_name)
        checks = repo.check_runs.setdefault(check.head_sha, [])
        checks[:] = [c for c in checks if c.name != check.name]
        checks.append(check.model_copy(deep=True))

    async def create_annotated_tag(
        self, repo_full_name: str, tag_name: str, target_sha: str, message: str
    ) -> GitTag:
        repo = self._get_repo(repo_full_name)
        tag = GitTag(name=tag_name, sha=target_sha, message=message)
        repo.tags[tag_name] = tag
        return tag.model_copy(deep=True)

    async def list_tags(self, repo_full_name: str) -> list[GitTag]:
        return [t.model_copy(deep=True) for t in self._get_repo(repo_full_name).tags.values()]

    async def get_tag(self, repo_full_name: str, tag_name: str) -> GitTag | None:
        tag = self._get_repo(repo_full_name).tags.get(tag_name)
        return tag.model_copy(deep=True) if tag else None

    def get_check_runs(self, repo_full_name: str, head_sha: str) -> list[GitCheckRun]:
        return [c.model_copy(deep=True) for c in self._get_repo(repo_full_name).check_runs.get(head_sha, [])]


async def seed_mock_github_repos(
    gh: MockGitHubClient, store: InMemoryMetadataStore, config: AppConfig
) -> None:
    """Populate mock per-community repos & catalog with realistic helio-physics & lunar assets."""
    for comm in store.list_communities():
        info = await gh.ensure_repo(
            org=comm.github_org,
            repo_name=comm.github_repo_name,
            description=comm.description,
            private=(comm.repo_visibility == "private"),
        )
        comm.github_repo_id = info.repo_id
        store.upsert_community(comm)
        await gh.set_branch_protection(info.full_name, "community")
        await gh.set_branch_protection(info.full_name, "public")

    helio = store.get_community_by_slug("helio-physics")
    lunar = store.get_community_by_slug("lunar-mission-planning")

    if helio:
        repo = helio.github_repo_full_name
        # 1. PUBLIC MCP Server in helio-physics
        mcp_env = AssetEnvelope(
            kind="mcp_server",
            id="solar-flare-mcp",
            community="helio-physics",
            version="1.0.0",
            maturity=MaturityState.PUBLIC,
            title="Solar Flare Telemetry MCP Server",
            summary="Real-time GOES X-ray flux and SDO/AIA flare catalog tools over Streamable HTTP MCP.",
            license="Apache-2.0",
            authors=[
                AuthorInfo(
                    name="Alice Patel",
                    user_id="usr_dev_alice",
                    github="alice-dev",
                    orcid="0000-0001-0000-0003",
                )
            ],
            maintainers=["usr_dev_alice"],
            tags=["helio-physics", "goes", "sdo", "space-weather"],
            domain_taxonomy=["nasa.heliophysics.solar-flares"],
            references=ScholarlyReferences(
                homepage="https://fdl.ai",
                doi="10.5281/zenodo.9001001",
                citation_bibtex="@software{patel2026solarflare, title={Solar Flare MCP}, year={2026}}",
            ),
            lifecycle=LifecycleInfo(
                promotion_pr=1,
                promotion_pr_url=f"https://github.com/{repo}/pull/1",
            ),
            entrypoint=EntrypointConfig(manifest="server.json"),
        )
        server_json = {
            "$schema": "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json",
            "name": "ai.fdl.helio-physics/solar-flare-mcp",
            "title": "Solar Flare Telemetry MCP Server",
            "description": "Query real-time GOES XRS flux curves and NOAA/SWPC solar flare events.",
            "version": "1.0.0",
            "remotes": [
                {
                    "type": "streamable-http",
                    "url": "https://mcp.heliophysics.example.org/solar-flare/v1",
                }
            ],
            "_meta": {
                "ai.fdl.sciaigov": {
                    "community": "helio-physics",
                    "maturity": "PUBLIC",
                    "deploymentMode": "external_remote",
                }
            },
        }
        sha = await gh.commit_files(
            repo,
            "public",
            {
                "assets/mcp_server/solar-flare-mcp/asset.yaml": mcp_env.to_yaml().encode(),
                "assets/mcp_server/solar-flare-mcp/server.json": json.dumps(
                    server_json, indent=2
                ).encode(),
                "assets/mcp_server/solar-flare-mcp/README.md": (
                    "# Solar Flare Telemetry MCP Server\n\nProvides `list_flares`, `get_goes_flux`, "
                    "and `classify_active_region` tools for heliophysics research agents.\n"
                ).encode(),
            },
            "Promote solar-flare-mcp v1.0.0 to PUBLIC (#1)",
        )
        tag = await gh.create_annotated_tag(
            repo,
            "mcp_server/solar-flare-mcp/v1.0.0",
            sha,
            (
                "Release mcp_server/solar-flare-mcp v1.0.0 (PUBLIC)\n"
                "PR-Number: #1\nQuorum: 3/3\nPolicy-Gate: PASS\n"
                "Reviewed-by: Dr. Bob Kowalski <0000-0001-0000-0004> [usr_rev_bob]\n"
                "Reviewed-by: Dr. Carol Okafor <0000-0001-0000-0005> [usr_rev_carol]\n"
                "Reviewed-by: Dr. Dave Morales <0000-0001-0000-0006> [usr_rev_dave]"
            ),
        )
        store.upsert_catalog_asset(
            CatalogAsset(
                community_id=helio.community_id,
                community_slug=helio.slug,
                kind="mcp_server",
                asset_id="solar-flare-mcp",
                maturity=MaturityState.PUBLIC,
                version="1.0.0",
                branch_name="public",
                commit_sha=sha,
                git_tag=tag.name,
                pr_number=1,
                pr_url=f"https://github.com/{repo}/pull/1",
                title=mcp_env.title,
                summary=mcp_env.summary,
                license=mcp_env.license,
                tags=mcp_env.tags,
                authors=[a.model_dump() for a in mcp_env.authors],
                manifest=server_json,
            )
        )

        # 2. COMMUNITY Agent Skill (agentskills.io) in helio-physics
        skill_env = AssetEnvelope(
            kind="skill",
            id="cme-arrival-estimator",
            community="helio-physics",
            version="0.9.0",
            maturity=MaturityState.COMMUNITY,
            title="CME Drag-Based Arrival Time Estimator",
            summary="Structured agentskills.io procedure for estimating Earth-directed CME arrival windows.",
            license="Apache-2.0",
            authors=[AuthorInfo(name="Alice Patel", user_id="usr_dev_alice", github="alice-dev")],
            maintainers=["usr_dev_alice"],
            tags=["cme", "space-weather", "drag-model"],
            entrypoint=EntrypointConfig(manifest="SKILL.md"),
        )
        skill_md = """---
name: cme-arrival-estimator
description: Estimate Earth-directed coronal mass ejection (CME) arrival times and uncertainty bounds using the Drag-Based Model (DBM). Use when forecasting geomagnetic storm onset from SOHO/LASCO or STEREO coronagraph observations.
license: Apache-2.0
compatibility: Requires Python 3.11+
metadata:
  community: helio-physics
  version: "0.9.0"
---

# CME Arrival Estimator

1. Extract initial radial speed `v0` (km/s) at `r0 = 20 R_sun` and ambient solar wind speed `w`.
2. Execute `scripts/dbm_calc.py` with drag parameter `gamma` (typically `0.2e-7` to `2.0e-7 km^-1`).
3. Report median transit time in hours plus ±1σ uncertainty bounds.
"""
        dbm_script = (
            '"""Simple Drag-Based Model (DBM) helper for CME arrival time."""\n'
            "def transit_hours(v0_kms: float, w_kms: float = 400.0) -> float:\n"
            "    dist_km = 1.496e8 - 20 * 695700.0\n"
            "    v_avg = 0.5 * (v0_kms + w_kms)\n"
            "    return round(dist_km / (v_avg * 3600.0), 2)\n"
        )
        sha_sk = await gh.commit_files(
            repo,
            "community",
            {
                "assets/skill/cme-arrival-estimator/asset.yaml": skill_env.to_yaml().encode(),
                "assets/skill/cme-arrival-estimator/SKILL.md": skill_md.encode(),
                "assets/skill/cme-arrival-estimator/scripts/dbm_calc.py": dbm_script.encode(),
            },
            "Promote cme-arrival-estimator v0.9.0 to COMMUNITY",
        )
        tag_sk = await gh.create_annotated_tag(
            repo, "skill/cme-arrival-estimator/v0.9.0", sha_sk, "Release cme-arrival-estimator v0.9.0"
        )
        store.upsert_catalog_asset(
            CatalogAsset(
                community_id=helio.community_id,
                community_slug=helio.slug,
                kind="skill",
                asset_id="cme-arrival-estimator",
                maturity=MaturityState.COMMUNITY,
                version="0.9.0",
                branch_name="community",
                commit_sha=sha_sk,
                git_tag=tag_sk.name,
                title=skill_env.title,
                summary=skill_env.summary,
                license=skill_env.license,
                tags=skill_env.tags,
                authors=[a.model_dump() for a in skill_env.authors],
                manifest={"name": "cme-arrival-estimator", "description": skill_env.summary},
            )
        )

        # 3. In-flight UNDER_REVIEW PR in helio-physics (ready for live quorum testing!)
        sbx_env = AssetEnvelope(
            kind="sandbox",
            id="sunpy-gpu-env",
            community="helio-physics",
            version="1.0.0",
            maturity=MaturityState.UNDER_REVIEW,
            title="SunPy + PyTorch Solar Imaging Sandbox",
            summary="Pinned, non-root scientific container with SunPy, Astropy, and GPU ML tooling.",
            license="Apache-2.0",
            authors=[AuthorInfo(name="Alice Patel", user_id="usr_dev_alice", github="alice-dev")],
            maintainers=["usr_dev_alice"],
            tags=["sunpy", "astropy", "cuda", "sandbox"],
            entrypoint=EntrypointConfig(manifest="Dockerfile"),
        )
        sbx_yaml = (
            "base_image_digest: sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef\n"
            "architectures:\n  - linux/amd64\n"
            "runtime_user: scientist\n"
            "resources:\n  cpu_min: 4\n  memory_gb_min: 16\n  gpu_required: true\n  gpu_arch: nvidia-l4\n"
            "hpc_compatibility:\n  apptainer_compatible: true\n  writable_tmp_only: true\n"
            "network_policy: restricted_egress\n"
        )
        sbx_df = (
            "FROM python:3.12-slim@sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef\n"
            "RUN useradd -m -u 10001 scientist\n"
            "WORKDIR /workspace\n"
            "RUN pip install --no-cache-dir sunpy==6.0.4 astropy==6.1.4\n"
            "USER scientist\n"
            'CMD ["python3"]\n'
        )
        branch = "asset/sandbox/sunpy-gpu-env/v1.0.0"
        await gh.ensure_branch(repo, branch, from_branch="public")
        sha_sbx = await gh.commit_files(
            repo,
            branch,
            {
                "assets/sandbox/sunpy-gpu-env/asset.yaml": sbx_env.to_yaml().encode(),
                "assets/sandbox/sunpy-gpu-env/sandbox.yaml": sbx_yaml.encode(),
                "assets/sandbox/sunpy-gpu-env/Dockerfile": sbx_df.encode(),
                "assets/sandbox/sunpy-gpu-env/README.md": (
                    "# SunPy GPU Sandbox\n\nReproducible non-root SunPy environment.\n"
                ).encode(),
            },
            "Add sunpy-gpu-env v1.0.0 for fast-track PUBLIC review",
        )
        pr_sbx = await gh.create_pull_request(
            repo,
            title="[UNDER_REVIEW -> PUBLIC] sandbox/sunpy-gpu-env v1.0.0",
            body="Fast-track promotion candidate for `sunpy-gpu-env` v1.0.0.\n\nSciAIGov-Transition: UNDER_REVIEW->PUBLIC",
            head_branch=branch,
            base_branch="public",
            draft=False,
            labels=["status:under-review", "kind:sandbox", "target:public"],
            author_github_id=1003,
            author_username="alice-dev",
        )
        store.upsert_catalog_asset(
            CatalogAsset(
                community_id=helio.community_id,
                community_slug=helio.slug,
                kind="sandbox",
                asset_id="sunpy-gpu-env",
                maturity=MaturityState.UNDER_REVIEW,
                version="1.0.0",
                branch_name=branch,
                commit_sha=sha_sbx,
                pr_number=pr_sbx.number,
                pr_url=pr_sbx.html_url,
                title=sbx_env.title,
                summary=sbx_env.summary,
                license=sbx_env.license,
                tags=sbx_env.tags,
                authors=[a.model_dump() for a in sbx_env.authors],
                manifest={"runtime_user": "scientist", "gpu_required": True},
            )
        )

    if lunar:
        repo_l = lunar.github_repo_full_name
        # 4. PUBLIC Skill in lunar-mission-planning
        l_skill_env = AssetEnvelope(
            kind="skill",
            id="lunar-psr-traverse-planner",
            community="lunar-mission-planning",
            version="1.1.0",
            maturity=MaturityState.PUBLIC,
            title="Lunar PSR Safe Traverse Planner Skill",
            summary="Guide AI agents through slope, illumination, and thermal constraints for south-pole traverses.",
            license="Apache-2.0",
            authors=[AuthorInfo(name="Alice Patel", user_id="usr_dev_alice", github="alice-dev")],
            maintainers=["usr_dev_alice"],
            tags=["lunar", "psr", "rover", "traverse"],
            domain_taxonomy=["nasa.artemis.lunar-surface-ops"],
            entrypoint=EntrypointConfig(manifest="SKILL.md"),
        )
        l_skill_md = """---
name: lunar-psr-traverse-planner
description: Plan safe lunar rover traverses across Permanently Shadowed Regions (PSRs) near the lunar south pole using LOLA DEM slopes and solar illumination constraints. Use when evaluating Artemis landing sites or rover path planning.
license: Apache-2.0
compatibility: Requires Python 3.12+
---

# Lunar PSR Safe Traverse Planner

1. Enforce maximum rover slope constraint (`<= 15 deg`) from LOLA 5 m/px DEM grids.
2. Check Earth direct-to-Earth visibility and thermal survival duration inside PSRs.
3. Return GeoJSON waypoints with cumulative battery Wh estimates.
"""
        sha_l = await gh.commit_files(
            repo_l,
            "public",
            {
                "assets/skill/lunar-psr-traverse-planner/asset.yaml": l_skill_env.to_yaml().encode(),
                "assets/skill/lunar-psr-traverse-planner/SKILL.md": l_skill_md.encode(),
            },
            "Promote lunar-psr-traverse-planner v1.1.0 to PUBLIC",
        )
        tag_l = await gh.create_annotated_tag(
            repo_l,
            "skill/lunar-psr-traverse-planner/v1.1.0",
            sha_l,
            "Release skill/lunar-psr-traverse-planner v1.1.0 (PUBLIC)\nQuorum: 3/3\nPolicy-Gate: PASS",
        )
        store.upsert_catalog_asset(
            CatalogAsset(
                community_id=lunar.community_id,
                community_slug=lunar.slug,
                kind="skill",
                asset_id="lunar-psr-traverse-planner",
                maturity=MaturityState.PUBLIC,
                version="1.1.0",
                branch_name="public",
                commit_sha=sha_l,
                git_tag=tag_l.name,
                title=l_skill_env.title,
                summary=l_skill_env.summary,
                license=l_skill_env.license,
                tags=l_skill_env.tags,
                authors=[a.model_dump() for a in l_skill_env.authors],
                manifest={"name": "lunar-psr-traverse-planner", "description": l_skill_env.summary},
            )
        )

        # 5. PUBLIC Local MCP Server in lunar-mission-planning
        l_mcp_env = AssetEnvelope(
            kind="mcp_server",
            id="lola-dem-mcp",
            community="lunar-mission-planning",
            version="1.0.0",
            maturity=MaturityState.PUBLIC,
            title="LOLA Lunar Elevation Local MCP Server",
            summary="Local stdio Python MCP server querying Lunar Orbiter Laser Altimeter (LOLA) elevation tiles.",
            license="MIT",
            authors=[AuthorInfo(name="Alice Patel", user_id="usr_dev_alice", github="alice-dev")],
            maintainers=["usr_dev_alice"],
            tags=["lunar", "lola", "dem", "mcp-local"],
            entrypoint=EntrypointConfig(manifest="server.json"),
        )
        l_server_json = {
            "$schema": "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json",
            "name": "ai.fdl.lunar-mission-planning/lola-dem-mcp",
            "title": "LOLA Lunar Elevation MCP Server",
            "description": "Compute slope, elevation, and roughness profiles from LOLA lunar south-pole DEMs.",
            "version": "1.0.0",
            "packages": [
                {
                    "registryType": "pypi",
                    "identifier": "fdl-lola-dem-mcp",
                    "version": "1.0.0",
                    "runtimeHint": "uvx",
                    "transport": {"type": "stdio"},
                    "environmentVariables": [
                        {
                            "name": "LOLA_DATA_DIR",
                            "description": "Local path to LOLA GeoTIFF elevation tiles",
                            "isRequired": True,
                            "isSecret": False,
                        }
                    ],
                }
            ],
            "_meta": {
                "ai.fdl.sciaigov": {
                    "community": "lunar-mission-planning",
                    "maturity": "PUBLIC",
                    "deploymentMode": "local_package",
                }
            },
        }
        sha_lm = await gh.commit_files(
            repo_l,
            "public",
            {
                "assets/mcp_server/lola-dem-mcp/asset.yaml": l_mcp_env.to_yaml().encode(),
                "assets/mcp_server/lola-dem-mcp/server.json": json.dumps(
                    l_server_json, indent=2
                ).encode(),
                "assets/mcp_server/lola-dem-mcp/README.md": (
                    "# LOLA DEM MCP Server\n\nRun locally with `uvx fdl-lola-dem-mcp`.\n"
                ).encode(),
            },
            "Promote lola-dem-mcp v1.0.0 to PUBLIC",
        )
        tag_lm = await gh.create_annotated_tag(
            repo_l, "mcp_server/lola-dem-mcp/v1.0.0", sha_lm, "Release lola-dem-mcp v1.0.0"
        )
        store.upsert_catalog_asset(
            CatalogAsset(
                community_id=lunar.community_id,
                community_slug=lunar.slug,
                kind="mcp_server",
                asset_id="lola-dem-mcp",
                maturity=MaturityState.PUBLIC,
                version="1.0.0",
                branch_name="public",
                commit_sha=sha_lm,
                git_tag=tag_lm.name,
                title=l_mcp_env.title,
                summary=l_mcp_env.summary,
                license=l_mcp_env.license,
                tags=l_mcp_env.tags,
                authors=[a.model_dump() for a in l_mcp_env.authors],
                manifest=l_server_json,
            )
        )
