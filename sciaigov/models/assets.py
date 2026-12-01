"""Asset manifest contracts: asset.yaml, MCP server.json, agentskills.io SKILL.md, sandbox.yaml."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

from sciaigov.models.enums import MaturityState

SLUG_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
SEMVER_RE = re.compile(
    r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)"
    r"(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?"
    r"(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?$"
)
MCP_NAME_RE = re.compile(r"^[a-zA-Z0-9.-]+/[a-zA-Z0-9._-]+$")


class AuthorInfo(BaseModel):
    name: str
    user_id: str | None = None
    github: str | None = None
    orcid: str | None = None


class ScholarlyReferences(BaseModel):
    homepage: str | None = None
    repository: str | None = None
    doi: str | None = None
    citation_bibtex: str | None = None


class DependencyRef(BaseModel):
    kind: str
    community: str
    id: str
    version_constraint: str = "*"


class StorageRef(BaseModel):
    role: str
    uri: str
    sha256: str | None = None
    size_bytes: int | None = None


class LifecycleInfo(BaseModel):
    promoted_from_sha: str | None = None
    promotion_pr: int | None = None
    promotion_pr_url: str | None = None
    deprecated_at: datetime | None = None
    sunset_at: datetime | None = None
    replaced_by: str | None = None
    deprecation_reason: str | None = None
    deprecated_versions: list[str] = Field(default_factory=list)


class EntrypointConfig(BaseModel):
    manifest: str


class AssetEnvelope(BaseModel):
    """Common polymorphic asset.yaml governance envelope."""

    apiVersion: str = "sciaigov.fdl.ai/v1alpha1"
    kind: str
    id: str = Field(max_length=64)
    community: str = Field(max_length=64)
    version: str
    maturity: MaturityState = MaturityState.UNDER_DEVELOPMENT
    title: str = Field(min_length=1, max_length=200)
    summary: str = Field(min_length=1, max_length=1024)
    license: str = "Apache-2.0"
    authors: list[AuthorInfo] = Field(default_factory=list)
    maintainers: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    domain_taxonomy: list[str] = Field(default_factory=list)
    references: ScholarlyReferences = Field(default_factory=ScholarlyReferences)
    dependencies: list[DependencyRef] = Field(default_factory=list)
    storage_refs: list[StorageRef] = Field(default_factory=list)
    lifecycle: LifecycleInfo = Field(default_factory=LifecycleInfo)
    entrypoint: EntrypointConfig

    @field_validator("id", "community")
    @classmethod
    def _validate_slug(cls, value: str) -> str:
        if not SLUG_RE.match(value):
            raise ValueError(
                f"Identifier '{value}' must match lowercase kebab-case [a-z0-9-] "
                "(no leading/trailing/consecutive hyphens)"
            )
        return value

    @field_validator("version")
    @classmethod
    def _validate_semver(cls, value: str) -> str:
        if not SEMVER_RE.match(value):
            raise ValueError(f"Version '{value}' must be valid SemVer 2.0.0 (e.g., 1.2.0)")
        return value

    def to_yaml(self) -> str:
        data = self.model_dump(mode="json")
        return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)

    @classmethod
    def from_yaml(cls, text: str) -> AssetEnvelope:
        parsed = yaml.safe_load(text)
        if not isinstance(parsed, dict):
            raise ValueError("asset.yaml must parse to a YAML mapping")
        return cls.model_validate(parsed)


# ---------------------------------------------------------------------------
# Official MCP Registry server.json contract
# ---------------------------------------------------------------------------


class MCPRepository(BaseModel):
    url: str
    source: str = "github"


class MCPTransport(BaseModel):
    type: Literal["stdio", "streamable-http", "sse"] = "stdio"


class MCPEnvVar(BaseModel):
    name: str
    description: str = ""
    isRequired: bool = False
    isSecret: bool = False


class MCPPackage(BaseModel):
    registryType: Literal["npm", "pypi", "nuget", "oci", "docker", "cargo", "mcpb"]
    identifier: str
    version: str
    runtimeHint: str | None = None
    transport: MCPTransport = Field(default_factory=lambda: MCPTransport(type="stdio"))
    environmentVariables: list[MCPEnvVar] = Field(default_factory=list)


class MCPRemote(BaseModel):
    type: Literal["streamable-http", "sse"] = "streamable-http"
    url: str
    headers: list[MCPEnvVar] = Field(default_factory=list)


class MCPServerManifest(BaseModel):
    """Official MCP Registry server.json schema with SciAIGov _meta extension."""

    model_config = ConfigDict(populate_by_name=True, extra="allow")

    schema_url: str = Field(
        default="https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json",
        alias="$schema",
    )
    name: str
    title: str | None = None
    description: str = Field(min_length=1, max_length=1024)
    version: str
    repository: MCPRepository | None = None
    packages: list[MCPPackage] = Field(default_factory=list)
    remotes: list[MCPRemote] = Field(default_factory=list)
    meta: dict[str, Any] = Field(default_factory=dict, alias="_meta")

    @field_validator("name")
    @classmethod
    def _validate_mcp_name(cls, value: str) -> str:
        if not MCP_NAME_RE.match(value):
            raise ValueError(
                f"MCP server name '{value}' must use reverse-DNS format "
                "(e.g., ai.fdl.helio-physics/solar-flare-mcp)"
            )
        return value

    @field_validator("version")
    @classmethod
    def _validate_version(cls, value: str) -> str:
        if not SEMVER_RE.match(value):
            raise ValueError(f"MCP server version '{value}' must be valid SemVer")
        return value


# ---------------------------------------------------------------------------
# agentskills.io SKILL.md contract
# ---------------------------------------------------------------------------


class AgentSkillFrontmatter(BaseModel):
    """Strict agentskills.io YAML frontmatter contract."""

    model_config = ConfigDict(populate_by_name=True, extra="allow")

    name: str = Field(max_length=64)
    description: str = Field(min_length=1, max_length=1024)
    license: str | None = None
    compatibility: str | None = Field(default=None, max_length=500)
    metadata: dict[str, Any] = Field(default_factory=dict)
    allowed_tools: str | None = Field(default=None, alias="allowed-tools")

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        if not SLUG_RE.match(value):
            raise ValueError(
                f"Skill name '{value}' must match ^[a-z0-9]+(-[a-z0-9]+)*$ (max 64 chars)"
            )
        return value


class AgentSkillDocument(BaseModel):
    frontmatter: AgentSkillFrontmatter
    body: str


FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", re.DOTALL)


def parse_skill_markdown(text: str) -> AgentSkillDocument:
    """Parse an agentskills.io SKILL.md document into validated frontmatter + Markdown body."""
    match = FRONTMATTER_RE.match(text.lstrip("\ufeff"))
    if not match:
        raise ValueError("SKILL.md must begin with a YAML frontmatter block delimited by '---'")
    raw_yaml, body = match.group(1), match.group(2)
    parsed = yaml.safe_load(raw_yaml)
    if not isinstance(parsed, dict):
        raise ValueError("SKILL.md YAML frontmatter must be a key-value mapping")
    return AgentSkillDocument(
        frontmatter=AgentSkillFrontmatter.model_validate(parsed),
        body=body.strip(),
    )


def render_skill_markdown(doc: AgentSkillDocument) -> str:
    """Render an AgentSkillDocument back to canonical SKILL.md text."""
    fm_dict = doc.frontmatter.model_dump(by_alias=True, exclude_none=True)
    fm_yaml = yaml.safe_dump(fm_dict, sort_keys=False, allow_unicode=True).strip()
    return f"---\n{fm_yaml}\n---\n\n{doc.body.strip()}\n"


# ---------------------------------------------------------------------------
# Execution Sandbox (sandbox.yaml) contract
# ---------------------------------------------------------------------------


class SandboxResources(BaseModel):
    cpu_min: int = Field(default=1, ge=1)
    memory_gb_min: float = Field(default=2.0, gt=0)
    gpu_required: bool = False
    gpu_arch: str | None = None
    disk_gb_min: float = Field(default=10.0, gt=0)


class SandboxHPCCompatibility(BaseModel):
    apptainer_compatible: bool = True
    writable_tmp_only: bool = True
    no_privileged_ops: bool = True
    mpi_flavor: str | None = None


class SandboxProfile(BaseModel):
    """Structured execution profile complementing Dockerfile."""

    base_image_digest: str | None = None
    architectures: list[str] = Field(default_factory=lambda: ["linux/amd64"])
    runtime_user: str = "nonroot"
    root_waiver_reason: str | None = None
    resources: SandboxResources = Field(default_factory=SandboxResources)
    hpc_compatibility: SandboxHPCCompatibility = Field(default_factory=SandboxHPCCompatibility)
    network_policy: Literal["isolated", "restricted_egress", "open"] = "restricted_egress"
    prebuilt_image: str | None = None

    def to_yaml(self) -> str:
        return yaml.safe_dump(self.model_dump(mode="json"), sort_keys=False)

    @classmethod
    def from_yaml(cls, text: str) -> SandboxProfile:
        parsed = yaml.safe_load(text)
        if not isinstance(parsed, dict):
            raise ValueError("sandbox.yaml must parse to a YAML mapping")
        return cls.model_validate(parsed)
