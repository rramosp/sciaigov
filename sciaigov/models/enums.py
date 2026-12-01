"""Domain enumerations and lifecycle transition constants."""

from __future__ import annotations

from enum import StrEnum


class MaturityState(StrEnum):
    UNDER_DEVELOPMENT = "UNDER_DEVELOPMENT"
    DRAFT = "DRAFT"
    UNDER_REVIEW = "UNDER_REVIEW"
    COMMUNITY = "COMMUNITY"
    PUBLIC = "PUBLIC"
    DEPRECATED = "DEPRECATED"
    RETIRED = "RETIRED"


class AssetKind(StrEnum):
    """Initial v1 asset kinds; storage uses open strings for future kinds."""

    MCP_SERVER = "mcp_server"
    SKILL = "skill"
    SANDBOX = "sandbox"
    # Reserved future asset kinds (provisioned in envelope & store)
    AGENT = "agent"
    AGENT_TEMPLATE = "agent_template"
    EMBEDDING = "embedding"
    DATA_ASSET = "data_asset"
    HOOK = "hook"
    GUARDRAIL = "guardrail"
    WORKFLOW_GATE = "workflow_gate"
    SCIENCE_SPEC = "science_spec"


INITIAL_ASSET_KINDS: frozenset[str] = frozenset(
    {
        AssetKind.MCP_SERVER.value,
        AssetKind.SKILL.value,
        AssetKind.SANDBOX.value,
    }
)


class Role(StrEnum):
    PLATFORM_ADMIN = "PLATFORM_ADMIN"
    COMMUNITY_ADMIN = "COMMUNITY_ADMIN"
    REVIEWER = "REVIEWER"
    AI_ASSET_DEVELOPER = "AI_ASSET_DEVELOPER"
    SCIENCE_USER = "SCIENCE_USER"


class PolicyScope(StrEnum):
    GLOBAL = "GLOBAL"
    COMMUNITY = "COMMUNITY"


class ReviewSource(StrEnum):
    UI = "UI"
    GITHUB = "GITHUB"


class ReviewDecision(StrEnum):
    APPROVE = "APPROVE"
    REQUEST_CHANGES = "REQUEST_CHANGES"
    COMMENT = "COMMENT"


class RevocationMode(StrEnum):
    NONE = "none"
    EOL = "eol"
    HARD_TOMBSTONE = "hard_tombstone"


# Curated long-lived Git branch mapping (exactly two long-lived protected branches)
CURATED_BRANCH_FOR_STATE: dict[MaturityState, str] = {
    MaturityState.COMMUNITY: "community",
    MaturityState.PUBLIC: "public",
}


ALLOWED_TRANSITIONS: dict[MaturityState, frozenset[MaturityState]] = {
    MaturityState.UNDER_DEVELOPMENT: frozenset({MaturityState.DRAFT}),
    MaturityState.DRAFT: frozenset(
        {MaturityState.UNDER_DEVELOPMENT, MaturityState.UNDER_REVIEW}
    ),
    MaturityState.UNDER_REVIEW: frozenset(
        {MaturityState.DRAFT, MaturityState.COMMUNITY, MaturityState.PUBLIC}
    ),
    MaturityState.COMMUNITY: frozenset(
        {
            MaturityState.UNDER_REVIEW,
            MaturityState.PUBLIC,
            MaturityState.DEPRECATED,
            MaturityState.RETIRED,
        }
    ),
    MaturityState.PUBLIC: frozenset(
        {MaturityState.DEPRECATED, MaturityState.RETIRED}
    ),
    MaturityState.DEPRECATED: frozenset(
        {MaturityState.COMMUNITY, MaturityState.PUBLIC, MaturityState.RETIRED}
    ),
    MaturityState.RETIRED: frozenset(),
}


def transition_key(source: MaturityState, target: MaturityState) -> str:
    """Canonical key for per-workflow-step transition policies."""
    return f"{source.value}->{target.value}"
