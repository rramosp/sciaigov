"""GitHubClient protocol and live GitHub App REST/GraphQL client."""

from __future__ import annotations

import base64
import time
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

import httpx
import jwt
from pydantic import BaseModel, Field


class GitRepoInfo(BaseModel):
    repo_id: int
    full_name: str
    default_branch: str = "public"
    private: bool = True
    html_url: str = ""


class GitPullRequest(BaseModel):
    number: int
    node_id: str = ""
    title: str
    body: str = ""
    state: str = "open"  # open | closed
    merged: bool = False
    draft: bool = False
    head_branch: str
    head_sha: str
    base_branch: str
    author_github_id: int | None = None
    author_username: str = ""
    html_url: str = ""
    labels: list[str] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class GitReview(BaseModel):
    review_id: int
    github_user_id: int
    username: str
    state: str  # APPROVED | CHANGES_REQUESTED | COMMENTED
    body: str = ""
    commit_id: str = ""
    submitted_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class GitCheckRun(BaseModel):
    name: str
    head_sha: str
    status: str = "completed"
    conclusion: str = "success"  # success | failure | neutral
    title: str = ""
    summary: str = ""


class GitTag(BaseModel):
    name: str
    sha: str
    message: str = ""


class FileDiff(BaseModel):
    path: str
    status: str  # added | modified | removed
    before: str = ""
    after: str = ""


@runtime_checkable
class GitHubClient(Protocol):
    async def ensure_repo(
        self, org: str, repo_name: str, description: str, private: bool = True
    ) -> GitRepoInfo: ...

    async def ensure_branch(
        self, repo_full_name: str, branch_name: str, from_branch: str | None = None
    ) -> str: ...

    async def set_branch_protection(
        self, repo_full_name: str, branch_name: str, required_check: str = "sciaigov/policy-gate"
    ) -> None: ...

    async def list_branches(self, repo_full_name: str) -> list[str]: ...

    async def get_branch_sha(self, repo_full_name: str, branch_name: str) -> str | None: ...

    async def get_file(
        self, repo_full_name: str, path: str, ref: str
    ) -> bytes | None: ...

    async def list_directory_files(
        self, repo_full_name: str, prefix: str, ref: str
    ) -> dict[str, bytes]: ...

    async def commit_files(
        self,
        repo_full_name: str,
        branch_name: str,
        files: dict[str, bytes],
        message: str,
        delete_paths: list[str] | None = None,
    ) -> str: ...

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
    ) -> GitPullRequest: ...

    async def get_pull_request(self, repo_full_name: str, pr_number: int) -> GitPullRequest | None: ...

    async def list_pull_requests(
        self, repo_full_name: str, state: str = "open"
    ) -> list[GitPullRequest]: ...

    async def mark_pr_ready_for_review(
        self, repo_full_name: str, pr_number: int
    ) -> GitPullRequest: ...

    async def convert_pr_to_draft(
        self, repo_full_name: str, pr_number: int
    ) -> GitPullRequest: ...

    async def set_pr_labels(
        self, repo_full_name: str, pr_number: int, labels: list[str]
    ) -> None: ...

    async def get_pr_changed_files(self, repo_full_name: str, pr_number: int) -> list[str]: ...

    async def get_pr_diff(self, repo_full_name: str, pr_number: int) -> list[FileDiff]: ...

    async def list_pr_reviews(self, repo_full_name: str, pr_number: int) -> list[GitReview]: ...

    async def submit_pr_review(
        self,
        repo_full_name: str,
        pr_number: int,
        github_user_id: int,
        username: str,
        state: str,
        body: str,
    ) -> GitReview: ...

    async def post_pr_comment(
        self, repo_full_name: str, pr_number: int, body: str
    ) -> None: ...

    async def merge_pull_request(
        self,
        repo_full_name: str,
        pr_number: int,
        commit_title: str,
        commit_message: str,
    ) -> str: ...

    async def delete_branch(self, repo_full_name: str, branch_name: str) -> None: ...

    async def create_or_update_check_run(
        self, repo_full_name: str, check: GitCheckRun
    ) -> None: ...

    async def create_annotated_tag(
        self, repo_full_name: str, tag_name: str, target_sha: str, message: str
    ) -> GitTag: ...

    async def list_tags(self, repo_full_name: str) -> list[GitTag]: ...

    async def get_tag(self, repo_full_name: str, tag_name: str) -> GitTag | None: ...


class RealGitHubAppClient:
    """Async GitHub App client using RS256 App JWTs -> installation tokens over httpx."""

    def __init__(
        self,
        app_id: str,
        installation_id: str,
        private_key_pem: str,
        api_base_url: str = "https://api.github.com",
    ) -> None:
        self.app_id = app_id
        self.installation_id = installation_id
        self.private_key_pem = private_key_pem
        self.api_base_url = api_base_url.rstrip("/")
        self._token: str | None = None
        self._token_expires_at: float = 0.0

    def _mint_app_jwt(self) -> str:
        now = int(time.time())
        payload = {"iat": now - 60, "exp": now + 540, "iss": self.app_id}
        return jwt.encode(payload, self.private_key_pem, algorithm="RS256")

    async def _get_token(self) -> str:
        if self._token and time.time() < self._token_expires_at - 60:
            return self._token
        app_jwt = self._mint_app_jwt()
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                f"{self.api_base_url}/app/installations/{self.installation_id}/access_tokens",
                headers={
                    "Authorization": f"Bearer {app_jwt}",
                    "Accept": "application/vnd.github+json",
                },
            )
            resp.raise_for_status()
            data = resp.json()
            self._token = data["token"]
            self._token_expires_at = time.time() + 3000
            return self._token

    async def _request(
        self,
        method: str,
        path: str,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> httpx.Response:
        token = await self._get_token()
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.request(
                method,
                f"{self.api_base_url}{path}",
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
                json=json_body,
                params=params,
            )
            return resp

    async def _graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        token = await self._get_token()
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                f"{self.api_base_url}/graphql",
                headers={"Authorization": f"Bearer {token}"},
                json={"query": query, "variables": variables},
            )
            resp.raise_for_status()
            return resp.json()

    async def ensure_repo(
        self, org: str, repo_name: str, description: str, private: bool = True
    ) -> GitRepoInfo:
        resp = await self._request("GET", f"/repos/{org}/{repo_name}")
        if resp.status_code == 404:
            # Try org creation first; fall back to user repo if personal testing account
            resp = await self._request(
                "POST",
                f"/orgs/{org}/repos",
                json_body={
                    "name": repo_name,
                    "description": description,
                    "private": private,
                    "auto_init": True,
                    "delete_branch_on_merge": True,
                },
            )
            if resp.status_code == 404:
                resp = await self._request(
                    "POST",
                    "/user/repos",
                    json_body={
                        "name": repo_name,
                        "description": description,
                        "private": private,
                        "auto_init": True,
                        "delete_branch_on_merge": True,
                    },
                )
        resp.raise_for_status()
        d = resp.json()
        return GitRepoInfo(
            repo_id=d["id"],
            full_name=d["full_name"],
            default_branch=d.get("default_branch", "main"),
            private=bool(d.get("private", private)),
            html_url=d.get("html_url", ""),
        )

    async def get_branch_sha(self, repo_full_name: str, branch_name: str) -> str | None:
        resp = await self._request("GET", f"/repos/{repo_full_name}/git/ref/heads/{branch_name}")
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return resp.json()["object"]["sha"]

    async def ensure_branch(
        self, repo_full_name: str, branch_name: str, from_branch: str | None = None
    ) -> str:
        existing = await self.get_branch_sha(repo_full_name, branch_name)
        if existing:
            return existing
        base = from_branch
        if not base:
            r = await self._request("GET", f"/repos/{repo_full_name}")
            r.raise_for_status()
            base = r.json().get("default_branch", "main")
        base_sha = await self.get_branch_sha(repo_full_name, base)
        if not base_sha:
            raise ValueError(f"Base branch '{base}' not found in {repo_full_name}")
        resp = await self._request(
            "POST",
            f"/repos/{repo_full_name}/git/refs",
            json_body={"ref": f"refs/heads/{branch_name}", "sha": base_sha},
        )
        resp.raise_for_status()
        return resp.json()["object"]["sha"]

    async def set_branch_protection(
        self, repo_full_name: str, branch_name: str, required_check: str = "sciaigov/policy-gate"
    ) -> None:
        resp = await self._request(
            "PUT",
            f"/repos/{repo_full_name}/branches/{branch_name}/protection",
            json_body={
                "required_status_checks": {"strict": True, "contexts": [required_check]},
                "enforce_admins": False,
                "required_pull_request_reviews": {
                    "dismiss_stale_reviews": True,
                    "required_approving_review_count": 0,  # Enforced dynamically by sciaigov/policy-gate
                },
                "restrictions": None,
            },
        )
        resp.raise_for_status()

    async def list_branches(self, repo_full_name: str) -> list[str]:
        resp = await self._request(
            "GET", f"/repos/{repo_full_name}/branches", params={"per_page": 100}
        )
        resp.raise_for_status()
        return [b["name"] for b in resp.json()]

    async def get_file(self, repo_full_name: str, path: str, ref: str) -> bytes | None:
        resp = await self._request(
            "GET", f"/repos/{repo_full_name}/contents/{path}", params={"ref": ref}
        )
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        d = resp.json()
        if isinstance(d, dict) and d.get("encoding") == "base64":
            return base64.b64decode(d["content"])
        return None

    async def list_directory_files(
        self, repo_full_name: str, prefix: str, ref: str
    ) -> dict[str, bytes]:
        # Resolve ref to commit tree recursively
        ref_resp = await self._request(
            "GET", f"/repos/{repo_full_name}/git/trees/{ref}", params={"recursive": "1"}
        )
        if ref_resp.status_code == 404:
            return {}
        ref_resp.raise_for_status()
        norm_prefix = prefix.rstrip("/") + "/" if prefix else ""
        files: dict[str, bytes] = {}
        for item in ref_resp.json().get("tree", []):
            if item.get("type") != "blob":
                continue
            p = item["path"]
            if norm_prefix and not p.startswith(norm_prefix):
                continue
            blob = await self._request("GET", f"/repos/{repo_full_name}/git/blobs/{item['sha']}")
            blob.raise_for_status()
            files[p] = base64.b64decode(blob.json()["content"])
        return files

    async def commit_files(
        self,
        repo_full_name: str,
        branch_name: str,
        files: dict[str, bytes],
        message: str,
        delete_paths: list[str] | None = None,
    ) -> str:
        head_sha = await self.get_branch_sha(repo_full_name, branch_name)
        if not head_sha:
            raise ValueError(f"Branch '{branch_name}' does not exist in {repo_full_name}")
        commit_resp = await self._request(
            "GET", f"/repos/{repo_full_name}/git/commits/{head_sha}"
        )
        commit_resp.raise_for_status()
        base_tree = commit_resp.json()["tree"]["sha"]

        tree_entries: list[dict[str, Any]] = []
        for path, content in files.items():
            blob_resp = await self._request(
                "POST",
                f"/repos/{repo_full_name}/git/blobs",
                json_body={
                    "content": base64.b64encode(content).decode("ascii"),
                    "encoding": "base64",
                },
            )
            blob_resp.raise_for_status()
            tree_entries.append(
                {
                    "path": path,
                    "mode": "100644",
                    "type": "blob",
                    "sha": blob_resp.json()["sha"],
                }
            )
        for del_path in delete_paths or []:
            tree_entries.append(
                {"path": del_path, "mode": "100644", "type": "blob", "sha": None}
            )

        tree_resp = await self._request(
            "POST",
            f"/repos/{repo_full_name}/git/trees",
            json_body={"base_tree": base_tree, "tree": tree_entries},
        )
        tree_resp.raise_for_status()

        new_commit = await self._request(
            "POST",
            f"/repos/{repo_full_name}/git/commits",
            json_body={
                "message": message,
                "tree": tree_resp.json()["sha"],
                "parents": [head_sha],
            },
        )
        new_commit.raise_for_status()
        new_sha = new_commit.json()["sha"]

        upd = await self._request(
            "PATCH",
            f"/repos/{repo_full_name}/git/refs/heads/{branch_name}",
            json_body={"sha": new_sha, "force": False},
        )
        upd.raise_for_status()
        return new_sha

    @staticmethod
    def _parse_pr(d: dict[str, Any]) -> GitPullRequest:
        return GitPullRequest(
            number=d["number"],
            node_id=d.get("node_id", ""),
            title=d["title"],
            body=d.get("body") or "",
            state=d["state"],
            merged=bool(d.get("merged", False)),
            draft=bool(d.get("draft", False)),
            head_branch=d["head"]["ref"],
            head_sha=d["head"]["sha"],
            base_branch=d["base"]["ref"],
            author_github_id=d["user"]["id"] if d.get("user") else None,
            author_username=d["user"]["login"] if d.get("user") else "",
            html_url=d.get("html_url", ""),
            labels=[lb["name"] for lb in d.get("labels", [])],
        )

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
        resp = await self._request(
            "POST",
            f"/repos/{repo_full_name}/pulls",
            json_body={
                "title": title,
                "body": body,
                "head": head_branch,
                "base": base_branch,
                "draft": draft,
            },
        )
        resp.raise_for_status()
        pr = self._parse_pr(resp.json())
        if labels:
            await self.set_pr_labels(repo_full_name, pr.number, labels)
            pr.labels = list(labels)
        return pr

    async def get_pull_request(self, repo_full_name: str, pr_number: int) -> GitPullRequest | None:
        resp = await self._request("GET", f"/repos/{repo_full_name}/pulls/{pr_number}")
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        return self._parse_pr(resp.json())

    async def list_pull_requests(
        self, repo_full_name: str, state: str = "open"
    ) -> list[GitPullRequest]:
        resp = await self._request(
            "GET",
            f"/repos/{repo_full_name}/pulls",
            params={"state": state, "per_page": 100},
        )
        resp.raise_for_status()
        return [self._parse_pr(d) for d in resp.json()]

    async def mark_pr_ready_for_review(
        self, repo_full_name: str, pr_number: int
    ) -> GitPullRequest:
        pr = await self.get_pull_request(repo_full_name, pr_number)
        if not pr:
            raise ValueError(f"PR #{pr_number} not found")
        if pr.draft and pr.node_id:
            await self._graphql(
                "mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id}) "
                "{ pullRequest { isDraft } } }",
                {"id": pr.node_id},
            )
            pr.draft = False
        return pr

    async def convert_pr_to_draft(self, repo_full_name: str, pr_number: int) -> GitPullRequest:
        pr = await self.get_pull_request(repo_full_name, pr_number)
        if not pr:
            raise ValueError(f"PR #{pr_number} not found")
        if not pr.draft and pr.node_id:
            await self._graphql(
                "mutation($id: ID!) { convertPullRequestToDraft(input: {pullRequestId: $id}) "
                "{ pullRequest { isDraft } } }",
                {"id": pr.node_id},
            )
            pr.draft = True
        return pr

    async def set_pr_labels(
        self, repo_full_name: str, pr_number: int, labels: list[str]
    ) -> None:
        await self._request(
            "PUT",
            f"/repos/{repo_full_name}/issues/{pr_number}/labels",
            json_body={"labels": labels},
        )

    async def get_pr_changed_files(self, repo_full_name: str, pr_number: int) -> list[str]:
        resp = await self._request(
            "GET", f"/repos/{repo_full_name}/pulls/{pr_number}/files", params={"per_page": 100}
        )
        resp.raise_for_status()
        return [f["filename"] for f in resp.json()]

    async def get_pr_diff(self, repo_full_name: str, pr_number: int) -> list[FileDiff]:
        pr = await self.get_pull_request(repo_full_name, pr_number)
        if not pr:
            return []
        resp = await self._request(
            "GET", f"/repos/{repo_full_name}/pulls/{pr_number}/files", params={"per_page": 100}
        )
        resp.raise_for_status()
        diffs: list[FileDiff] = []
        for f in resp.json():
            path = f["filename"]
            before_b = await self.get_file(repo_full_name, path, pr.base_branch)
            after_b = await self.get_file(repo_full_name, path, pr.head_sha)
            diffs.append(
                FileDiff(
                    path=path,
                    status=f["status"],
                    before=before_b.decode("utf-8", errors="replace") if before_b else "",
                    after=after_b.decode("utf-8", errors="replace") if after_b else "",
                )
            )
        return diffs

    async def list_pr_reviews(self, repo_full_name: str, pr_number: int) -> list[GitReview]:
        resp = await self._request(
            "GET", f"/repos/{repo_full_name}/pulls/{pr_number}/reviews", params={"per_page": 100}
        )
        resp.raise_for_status()
        return [
            GitReview(
                review_id=r["id"],
                github_user_id=r["user"]["id"],
                username=r["user"]["login"],
                state=r["state"],
                body=r.get("body") or "",
                commit_id=r.get("commit_id") or "",
            )
            for r in resp.json()
            if r.get("user")
        ]

    async def submit_pr_review(
        self,
        repo_full_name: str,
        pr_number: int,
        github_user_id: int,
        username: str,
        state: str,
        body: str,
    ) -> GitReview:
        # GitHub App submits comment/review attestation on behalf of UI users
        await self.post_pr_comment(repo_full_name, pr_number, body)
        return GitReview(
            review_id=int(time.time()),
            github_user_id=github_user_id,
            username=username,
            state=state,
            body=body,
        )

    async def post_pr_comment(self, repo_full_name: str, pr_number: int, body: str) -> None:
        resp = await self._request(
            "POST",
            f"/repos/{repo_full_name}/issues/{pr_number}/comments",
            json_body={"body": body},
        )
        resp.raise_for_status()

    async def merge_pull_request(
        self,
        repo_full_name: str,
        pr_number: int,
        commit_title: str,
        commit_message: str,
    ) -> str:
        resp = await self._request(
            "PUT",
            f"/repos/{repo_full_name}/pulls/{pr_number}/merge",
            json_body={
                "commit_title": commit_title,
                "commit_message": commit_message,
                "merge_method": "squash",
            },
        )
        resp.raise_for_status()
        return resp.json()["sha"]

    async def delete_branch(self, repo_full_name: str, branch_name: str) -> None:
        resp = await self._request(
            "DELETE", f"/repos/{repo_full_name}/git/refs/heads/{branch_name}"
        )
        if resp.status_code not in {200, 204, 404, 422}:
            resp.raise_for_status()

    async def create_or_update_check_run(
        self, repo_full_name: str, check: GitCheckRun
    ) -> None:
        resp = await self._request(
            "POST",
            f"/repos/{repo_full_name}/check-runs",
            json_body={
                "name": check.name,
                "head_sha": check.head_sha,
                "status": check.status,
                "conclusion": check.conclusion,
                "output": {"title": check.title, "summary": check.summary},
            },
        )
        resp.raise_for_status()

    async def create_annotated_tag(
        self, repo_full_name: str, tag_name: str, target_sha: str, message: str
    ) -> GitTag:
        tag_obj = await self._request(
            "POST",
            f"/repos/{repo_full_name}/git/tags",
            json_body={
                "tag": tag_name,
                "message": message,
                "object": target_sha,
                "type": "commit",
                "tagger": {
                    "name": "SciAIGov Bot",
                    "email": "sciaigov@fdl.ai",
                    "date": datetime.now(UTC).isoformat(),
                },
            },
        )
        tag_obj.raise_for_status()
        tag_sha = tag_obj.json()["sha"]
        ref_resp = await self._request(
            "POST",
            f"/repos/{repo_full_name}/git/refs",
            json_body={"ref": f"refs/tags/{tag_name}", "sha": tag_sha},
        )
        if ref_resp.status_code not in {200, 201, 422}:
            ref_resp.raise_for_status()
        return GitTag(name=tag_name, sha=target_sha, message=message)

    async def list_tags(self, repo_full_name: str) -> list[GitTag]:
        resp = await self._request(
            "GET", f"/repos/{repo_full_name}/tags", params={"per_page": 100}
        )
        resp.raise_for_status()
        return [GitTag(name=t["name"], sha=t["commit"]["sha"]) for t in resp.json()]

    async def get_tag(self, repo_full_name: str, tag_name: str) -> GitTag | None:
        resp = await self._request("GET", f"/repos/{repo_full_name}/git/ref/tags/{tag_name}")
        if resp.status_code == 404:
            return None
        resp.raise_for_status()
        obj = resp.json()["object"]
        if obj["type"] == "tag":
            t = await self._request("GET", f"/repos/{repo_full_name}/git/tags/{obj['sha']}")
            t.raise_for_status()
            td = t.json()
            return GitTag(name=tag_name, sha=td["object"]["sha"], message=td.get("message", ""))
        return GitTag(name=tag_name, sha=obj["sha"])
