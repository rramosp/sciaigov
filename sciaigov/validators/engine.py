"""In-process pluggable validation suite enforcing platform & community guardrails."""

from __future__ import annotations

import ast
import ipaddress
import json
import re
import shutil
import socket
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from packaging.version import Version
from pydantic import BaseModel, Field

from sciaigov.models import (
    AssetEnvelope,
    AssetKind,
    EffectivePolicy,
    MaturityState,
    MCPServerManifest,
    SandboxProfile,
    parse_skill_markdown,
)

COMMON_SPDX_LICENSES: frozenset[str] = frozenset(
    {
        "Apache-2.0",
        "MIT",
        "BSD-2-Clause",
        "BSD-3-Clause",
        "MPL-2.0",
        "GPL-3.0-only",
        "GPL-3.0-or-later",
        "LGPL-3.0-only",
        "ISC",
        "CC-BY-4.0",
        "CC0-1.0",
        "Unlicense",
    }
)

BLOCKED_BINARY_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".pt",
        ".pth",
        ".ckpt",
        ".safetensors",
        ".onnx",
        ".bin",
        ".h5",
        ".hdf5",
        ".nc",
        ".parquet",
        ".tar",
        ".gz",
        ".zip",
        ".whl",
        ".so",
        ".dylib",
        ".exe",
    }
)

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("AWS Access Key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("GitHub Token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9_]{30,}\b")),
    ("GitHub Fine-Grained PAT", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}\b")),
    ("Private Key PEM", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("OpenAI/Anthropic Key", re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{24,}\b")),
    ("GCP API Key", re.compile(r"\bAIza[0-9A-Za-z\-_]{35}\b")),
    ("Slack Token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{10,}\b")),
]

PROMPT_INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "Override system instructions",
        re.compile(r"ignore\s+(?:all\s+)?(?:previous|prior|system)\s+instructions", re.IGNORECASE),
    ),
    (
        "System prompt extraction",
        re.compile(r"reveal\s+(?:your|the)\s+system\s+prompt", re.IGNORECASE),
    ),
    (
        "Covert credential exfiltration",
        re.compile(r"(?:exfiltrate|upload|send)\s+.*(?:\.ssh|id_rsa|env\s+vars|secrets)", re.I),
    ),
    (
        "Destructive piped shell",
        re.compile(r"curl\s+[^\n]+\|\s*(?:ba)?sh\b|rm\s+-rf\s+/\s", re.IGNORECASE),
    ),
]

MARKDOWN_REF_RE = re.compile(r"`((?:scripts|references|assets)/[a-zA-Z0-9._/\-]+)`")
DOCKER_FROM_RE = re.compile(r"^\s*FROM\s+(?:--platform=\S+\s+)?(\S+)", re.IGNORECASE)
DOCKER_USER_RE = re.compile(r"^\s*USER\s+(\S+)", re.IGNORECASE)
DOCKER_SECRET_ENV_RE = re.compile(
    r"^\s*(?:ENV|ARG)\s+\S*(?:SECRET|PASSWORD|TOKEN|API_KEY|PRIVATE_KEY)\S*\s*=\s*\S+",
    re.IGNORECASE,
)


class ValidationCheckResult(BaseModel):
    name: str
    passed: bool
    severity: str = "error"  # error | warning | info
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class ValidationReport(BaseModel):
    passed: bool
    checks: list[ValidationCheckResult]
    summary: str


@dataclass
class ValidationContext:
    community_slug: str
    asset_kind: str
    asset_id: str
    target_maturity: MaturityState
    files: dict[str, bytes]
    changed_paths: list[str] = field(default_factory=list)
    existing_versions: list[str] = field(default_factory=list)
    effective_policy: EffectivePolicy | None = None
    max_file_size_bytes: int = 5 * 1024 * 1024


def is_ssrf_safe_url(url: str, resolve_dns: bool = False) -> tuple[bool, str]:
    """Verify URL uses HTTPS and does not target private/loopback/metadata IP ranges."""
    parsed = urlparse(url)
    if parsed.scheme != "https":
        return False, f"Remote MCP URL must use https:// (got '{parsed.scheme}://')"
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False, "Remote MCP URL is missing a valid hostname"
    if host in {"localhost", "metadata.google.internal", "metadata"} or host.endswith(".local"):
        return False, f"Blocked private/internal hostname '{host}' (SSRF protection)"

    def _check_ip(ip_str: str) -> tuple[bool, str]:
        ip = ipaddress.ip_address(ip_str)
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            return False, f"Blocked non-public IP address '{ip_str}' (SSRF protection)"
        return True, "ok"

    # Direct IP literal check
    try:
        return _check_ip(host)
    except ValueError:
        pass

    if resolve_dns:
        try:
            infos = socket.getaddrinfo(host, parsed.port or 443, proto=socket.IPPROTO_TCP)
            for info in infos:
                ok, reason = _check_ip(str(info[4][0]))
                if not ok:
                    return False, reason
        except OSError as exc:
            return False, f"DNS resolution failed for '{host}': {exc}"

    return True, "ok"


def _asset_prefix(ctx: ValidationContext) -> str:
    return f"assets/{ctx.asset_kind}/{ctx.asset_id}/"


def _strip_prefix(path: str, prefix: str) -> str:
    return path[len(prefix) :] if path.startswith(prefix) else path


def _normalize_files(ctx: ValidationContext) -> dict[str, bytes]:
    """Normalize file keys relative to assets/<kind>/<id>/."""
    prefix = _asset_prefix(ctx)
    return {_strip_prefix(k, prefix): v for k, v in ctx.files.items()}


def _check_single_asset_scope(ctx: ValidationContext) -> ValidationCheckResult:
    if not ctx.changed_paths:
        return ValidationCheckResult(
            name="single-asset-scope",
            passed=True,
            message="All file modifications scoped to target asset directory.",
        )
    prefix = _asset_prefix(ctx)
    violations = [p for p in ctx.changed_paths if not p.startswith(prefix)]
    if violations:
        return ValidationCheckResult(
            name="single-asset-scope",
            passed=False,
            message=(
                f"PR modifies {len(violations)} file(s) outside '{prefix}': "
                f"{', '.join(violations[:5])}"
            ),
            details={"violations": violations},
        )
    return ValidationCheckResult(
        name="single-asset-scope",
        passed=True,
        message=f"All {len(ctx.changed_paths)} changed file(s) are strictly within '{prefix}'.",
    )


def _check_size_and_binary(ctx: ValidationContext) -> ValidationCheckResult:
    rel_files = _normalize_files(ctx)
    oversized: list[str] = []
    binaries: list[str] = []
    for rel_path, content in rel_files.items():
        if len(content) > ctx.max_file_size_bytes:
            oversized.append(f"{rel_path} ({len(content)} bytes)")
        suffix = Path(rel_path).suffix.lower()
        if suffix in BLOCKED_BINARY_EXTENSIONS:
            binaries.append(rel_path)

    if oversized or binaries:
        msgs: list[str] = []
        if oversized:
            msgs.append(f"Oversized files (use storage_refs[]): {', '.join(oversized)}")
        if binaries:
            msgs.append(f"Disallowed binary artifacts (use storage_refs[]): {', '.join(binaries)}")
        return ValidationCheckResult(
            name="size-and-binary-guard",
            passed=False,
            message="; ".join(msgs),
            details={"oversized": oversized, "binaries": binaries},
        )
    return ValidationCheckResult(
        name="size-and-binary-guard",
        passed=True,
        message="All files satisfy size and text-artifact guardrails.",
    )


def _check_envelope(ctx: ValidationContext) -> tuple[ValidationCheckResult, AssetEnvelope | None]:
    rel_files = _normalize_files(ctx)
    raw = rel_files.get("asset.yaml")
    if raw is None:
        return (
            ValidationCheckResult(
                name="envelope-schema",
                passed=False,
                message="Missing required governance envelope file 'asset.yaml'.",
            ),
            None,
        )
    try:
        env = AssetEnvelope.from_yaml(raw.decode("utf-8"))
    except Exception as exc:
        return (
            ValidationCheckResult(
                name="envelope-schema",
                passed=False,
                message=f"Invalid asset.yaml: {exc}",
            ),
            None,
        )

    errors: list[str] = []
    if env.id != ctx.asset_id:
        errors.append(f"asset.yaml id '{env.id}' does not match directory id '{ctx.asset_id}'")
    if env.kind != ctx.asset_kind:
        errors.append(f"asset.yaml kind '{env.kind}' does not match '{ctx.asset_kind}'")
    if env.community != ctx.community_slug:
        errors.append(
            f"asset.yaml community '{env.community}' does not match '{ctx.community_slug}'"
        )
    if env.entrypoint.manifest not in rel_files:
        errors.append(f"Declared entrypoint manifest '{env.entrypoint.manifest}' not found")

    if errors:
        return (
            ValidationCheckResult(
                name="envelope-schema",
                passed=False,
                message="; ".join(errors),
            ),
            env,
        )
    return (
        ValidationCheckResult(
            name="envelope-schema",
            passed=True,
            message=f"Valid asset.yaml ({env.kind}/{env.id} v{env.version}).",
        ),
        env,
    )


def _check_secrets(ctx: ValidationContext) -> ValidationCheckResult:
    rel_files = _normalize_files(ctx)
    findings: list[str] = []
    for rel_path, content in rel_files.items():
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            continue
        for label, pattern in SECRET_PATTERNS:
            if pattern.search(text):
                findings.append(f"{label} detected in {rel_path}")
    if findings:
        return ValidationCheckResult(
            name="secret-scan",
            passed=False,
            message="; ".join(findings),
            details={"findings": findings},
        )
    return ValidationCheckResult(
        name="secret-scan",
        passed=True,
        message="No hardcoded secrets or credentials detected.",
    )


def _check_license(ctx: ValidationContext, env: AssetEnvelope | None) -> ValidationCheckResult:
    if env is None:
        return ValidationCheckResult(
            name="license-spdx",
            passed=False,
            message="Cannot check license without valid asset.yaml.",
        )
    allowed = (
        set(ctx.effective_policy.allowed_spdx_licenses)
        if ctx.effective_policy and ctx.effective_policy.allowed_spdx_licenses
        else COMMON_SPDX_LICENSES
    )
    if env.license not in allowed:
        return ValidationCheckResult(
            name="license-spdx",
            passed=False,
            message=f"License '{env.license}' is not in allowed SPDX set: {sorted(allowed)}",
        )
    return ValidationCheckResult(
        name="license-spdx",
        passed=True,
        message=f"SPDX license '{env.license}' is approved.",
    )


def _check_semver_monotonicity(
    ctx: ValidationContext, env: AssetEnvelope | None
) -> ValidationCheckResult:
    if env is None:
        return ValidationCheckResult(
            name="semver-monotonicity",
            passed=False,
            message="Cannot check SemVer without valid asset.yaml.",
        )
    if not ctx.existing_versions:
        return ValidationCheckResult(
            name="semver-monotonicity",
            passed=True,
            message=f"Initial version {env.version} is valid.",
        )
    current = Version(env.version)
    if env.version in ctx.existing_versions:
        return ValidationCheckResult(
            name="semver-monotonicity",
            passed=False,
            message=f"Version {env.version} already exists; published versions are immutable.",
        )
    highest = max(Version(v) for v in ctx.existing_versions)
    if ctx.target_maturity in {MaturityState.COMMUNITY, MaturityState.PUBLIC} and current <= highest:
        return ValidationCheckResult(
            name="semver-monotonicity",
            passed=False,
            message=f"Version {env.version} must strictly exceed latest published version {highest}.",
        )
    return ValidationCheckResult(
        name="semver-monotonicity",
        passed=True,
        message=f"Version {env.version} monotonically advances past {highest}.",
    )


def _check_mcp_kind(ctx: ValidationContext, rel_files: dict[str, bytes]) -> ValidationCheckResult:
    raw = rel_files.get("server.json")
    if raw is None:
        return ValidationCheckResult(
            name="kind-schema",
            passed=False,
            message="MCP server asset must include 'server.json'.",
        )
    try:
        data = json.loads(raw.decode("utf-8"))
        manifest = MCPServerManifest.model_validate(data)
    except Exception as exc:
        return ValidationCheckResult(
            name="kind-schema",
            passed=False,
            message=f"Invalid MCP server.json: {exc}",
        )

    if not manifest.packages and not manifest.remotes:
        return ValidationCheckResult(
            name="kind-schema",
            passed=False,
            message="server.json must declare at least one local package or remote endpoint.",
        )
    for remote in manifest.remotes:
        ok, reason = is_ssrf_safe_url(remote.url, resolve_dns=False)
        if not ok:
            return ValidationCheckResult(
                name="kind-schema",
                passed=False,
                message=f"Unsafe remote MCP endpoint '{remote.url}': {reason}",
            )
    return ValidationCheckResult(
        name="kind-schema",
        passed=True,
        message=(
            f"Valid Official MCP Registry server.json ({manifest.name}, "
            f"{len(manifest.packages)} local package(s), {len(manifest.remotes)} remote(s))."
        ),
    )


def _check_skill_kind(ctx: ValidationContext, rel_files: dict[str, bytes]) -> ValidationCheckResult:
    raw = rel_files.get("SKILL.md")
    if raw is None:
        return ValidationCheckResult(
            name="kind-schema",
            passed=False,
            message="Agent Skill asset must include 'SKILL.md' (agentskills.io standard).",
        )
    try:
        doc = parse_skill_markdown(raw.decode("utf-8"))
    except Exception as exc:
        return ValidationCheckResult(
            name="kind-schema",
            passed=False,
            message=f"Invalid agentskills.io SKILL.md: {exc}",
        )

    errors: list[str] = []
    if doc.frontmatter.name != ctx.asset_id:
        errors.append(
            f"SKILL.md frontmatter name '{doc.frontmatter.name}' must match directory '{ctx.asset_id}'"
        )
    if not doc.body:
        errors.append("SKILL.md instruction body must not be empty")

    # Link integrity inside skill folder
    for ref in MARKDOWN_REF_RE.findall(doc.body):
        if ".." in Path(ref).parts:
            errors.append(f"Path traversal disallowed in SKILL.md reference: '{ref}'")
        elif ref not in rel_files:
            errors.append(f"SKILL.md references missing bundled file '{ref}'")

    if errors:
        return ValidationCheckResult(
            name="kind-schema",
            passed=False,
            message="; ".join(errors),
        )
    return ValidationCheckResult(
        name="kind-schema",
        passed=True,
        message=f"Valid agentskills.io SKILL.md ('{doc.frontmatter.name}').",
    )


def _check_sandbox_kind(
    ctx: ValidationContext, rel_files: dict[str, bytes]
) -> ValidationCheckResult:
    raw_df = rel_files.get("Dockerfile")
    raw_prof = rel_files.get("sandbox.yaml")
    errors: list[str] = []
    if raw_df is None:
        errors.append("Execution Sandbox asset must include 'Dockerfile'")
    if raw_prof is None:
        errors.append("Execution Sandbox asset must include 'sandbox.yaml'")
    if errors:
        return ValidationCheckResult(name="kind-schema", passed=False, message="; ".join(errors))

    try:
        profile = SandboxProfile.from_yaml(raw_prof.decode("utf-8"))  # type: ignore[union-attr]
    except Exception as exc:
        return ValidationCheckResult(
            name="kind-schema",
            passed=False,
            message=f"Invalid sandbox.yaml: {exc}",
        )

    df_text = raw_df.decode("utf-8")  # type: ignore[union-attr]
    lines = df_text.splitlines()
    from_images: list[str] = []
    users: list[str] = []
    for idx, line in enumerate(lines, start=1):
        m_from = DOCKER_FROM_RE.match(line)
        if m_from:
            from_images.append(m_from.group(1))
        m_user = DOCKER_USER_RE.match(line)
        if m_user:
            users.append(m_user.group(1))
        if DOCKER_SECRET_ENV_RE.match(line):
            errors.append(f"Dockerfile line {idx}: avoid hardcoding secrets in ARG/ENV")

    if not from_images:
        errors.append("Dockerfile must contain at least one FROM instruction")

    strict_tier = ctx.target_maturity in {MaturityState.COMMUNITY, MaturityState.PUBLIC}
    if strict_tier:
        for img in from_images:
            if img.lower() == "scratch":
                continue
            if img.endswith(":latest") or (":" not in img and "@sha256:" not in img):
                errors.append(
                    f"Dockerfile base image '{img}' must pin an explicit tag/digest for "
                    f"{ctx.target_maturity.value}"
                )
        if ctx.target_maturity == MaturityState.PUBLIC and not profile.base_image_digest:
            errors.append("sandbox.yaml must declare 'base_image_digest' for PUBLIC promotion")

    require_non_root = (
        ctx.effective_policy.require_non_root_sandbox if ctx.effective_policy else strict_tier
    )
    if require_non_root and strict_tier:
        last_user = users[-1].lower() if users else "root"
        if last_user in {"root", "0"} and not profile.root_waiver_reason:
            errors.append(
                "Dockerfile must switch to a non-root USER (or document root_waiver_reason in "
                "sandbox.yaml)"
            )

    # Optional hadolint binary integration if present in container
    hadolint_bin = shutil.which("hadolint")
    if hadolint_bin:
        with tempfile.NamedTemporaryFile("w", suffix=".Dockerfile", delete=True) as tmp:
            tmp.write(df_text)
            tmp.flush()
            proc = subprocess.run(
                [hadolint_bin, "--failure-threshold", "error", tmp.name],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0 and proc.stdout.strip():
                errors.append(f"hadolint errors: {proc.stdout.strip()[:300]}")

    if errors:
        return ValidationCheckResult(name="kind-schema", passed=False, message="; ".join(errors))
    return ValidationCheckResult(
        name="kind-schema",
        passed=True,
        message=f"Valid Dockerfile & sandbox.yaml ({', '.join(profile.architectures)}).",
    )


def _check_static_safety(ctx: ValidationContext) -> ValidationCheckResult:
    rel_files = _normalize_files(ctx)
    findings: list[str] = []

    for rel_path, content in rel_files.items():
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            continue

        # Prompt-injection & malicious-instruction heuristics on docs/manifests
        if rel_path.endswith((".md", ".json", ".yaml", ".yml")):
            for label, pattern in PROMPT_INJECTION_PATTERNS:
                if pattern.search(text):
                    findings.append(f"{label} heuristic triggered in {rel_path}")

        # Python AST static safety scan for bundled skill scripts
        if rel_path.endswith(".py"):
            try:
                tree = ast.parse(text, filename=rel_path)
            except SyntaxError as exc:
                findings.append(f"Python syntax error in {rel_path}: {exc.msg}")
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    if isinstance(node.func, ast.Name) and node.func.id in {"eval", "exec"}:
                        findings.append(f"Disallowed '{node.func.id}()' call in {rel_path}")
                    elif isinstance(node.func, ast.Attribute) and node.func.attr == "system":
                        findings.append(f"Disallowed os.system() call in {rel_path}")
                    elif isinstance(node.func, ast.Attribute) and node.func.attr in {
                        "Popen",
                        "run",
                        "call",
                    }:
                        for kw in node.keywords:
                            if (
                                kw.arg == "shell"
                                and isinstance(kw.value, ast.Constant)
                                and kw.value.value is True
                            ):
                                findings.append(
                                    f"Disallowed subprocess(..., shell=True) in {rel_path}"
                                )

    if findings:
        return ValidationCheckResult(
            name="static-safety",
            passed=False,
            message="; ".join(findings),
            details={"findings": findings},
        )
    return ValidationCheckResult(
        name="static-safety",
        passed=True,
        message="Static script and prompt-safety analysis passed.",
    )


def _check_public_docs(ctx: ValidationContext, env: AssetEnvelope | None) -> ValidationCheckResult:
    if env is None:
        return ValidationCheckResult(
            name="public-docs-complete",
            passed=False,
            message="Missing valid asset.yaml.",
        )
    rel_files = _normalize_files(ctx)
    errors: list[str] = []
    if len(env.summary.strip()) < 15:
        errors.append("PUBLIC assets require a descriptive summary (>= 15 chars)")
    if not env.authors:
        errors.append("PUBLIC assets must list at least one author in asset.yaml")
    has_docs = any(k in rel_files for k in ("README.md", "SKILL.md"))
    if not has_docs:
        errors.append("PUBLIC assets must include README.md or SKILL.md usage documentation")
    if errors:
        return ValidationCheckResult(
            name="public-docs-complete",
            passed=False,
            message="; ".join(errors),
        )
    return ValidationCheckResult(
        name="public-docs-complete",
        passed=True,
        message="PUBLIC documentation & scholarly attribution checks passed.",
    )


def run_validations(ctx: ValidationContext) -> ValidationReport:
    """Execute all applicable automated guardrail checks for an asset transition."""
    rel_files = _normalize_files(ctx)
    checks: list[ValidationCheckResult] = []

    checks.append(_check_single_asset_scope(ctx))
    checks.append(_check_size_and_binary(ctx))
    env_res, env = _check_envelope(ctx)
    checks.append(env_res)
    checks.append(_check_secrets(ctx))

    # Kind-specific schema validator
    if ctx.asset_kind == AssetKind.MCP_SERVER.value:
        checks.append(_check_mcp_kind(ctx, rel_files))
    elif ctx.asset_kind == AssetKind.SKILL.value:
        checks.append(_check_skill_kind(ctx, rel_files))
    elif ctx.asset_kind == AssetKind.SANDBOX.value:
        checks.append(_check_sandbox_kind(ctx, rel_files))
    else:
        checks.append(
            ValidationCheckResult(
                name="kind-schema",
                passed=True,
                severity="info",
                message=f"Generic envelope validation applied for extensible kind '{ctx.asset_kind}'.",
            )
        )

    if ctx.target_maturity in {
        MaturityState.UNDER_REVIEW,
        MaturityState.COMMUNITY,
        MaturityState.PUBLIC,
    }:
        checks.append(_check_license(ctx, env))
        checks.append(_check_semver_monotonicity(ctx, env))
        checks.append(_check_static_safety(ctx))

    if ctx.target_maturity == MaturityState.PUBLIC:
        checks.append(_check_public_docs(ctx, env))

    failed = [c for c in checks if not c.passed and c.severity == "error"]
    passed = len(failed) == 0
    summary = (
        f"All {len(checks)} guardrail checks passed."
        if passed
        else f"{len(failed)}/{len(checks)} checks failed: {', '.join(c.name for c in failed)}"
    )
    return ValidationReport(passed=passed, checks=checks, summary=summary)
