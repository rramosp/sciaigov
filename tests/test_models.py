"""Unit tests for core asset envelope, MCP, Skill, and Sandbox models."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from sciaigov.models import (
    AgentSkillDocument,
    AgentSkillFrontmatter,
    AssetEnvelope,
    EntrypointConfig,
    MaturityState,
    MCPServerManifest,
    SandboxProfile,
    parse_skill_markdown,
    render_skill_markdown,
)


def test_asset_envelope_roundtrip_yaml() -> None:
    env = AssetEnvelope(
        kind="mcp_server",
        id="solar-flare-mcp",
        community="helio-physics",
        version="1.2.0",
        maturity=MaturityState.PUBLIC,
        title="Solar Flare Telemetry MCP",
        summary="Query GOES/SDO flare catalogs via MCP.",
        entrypoint=EntrypointConfig(manifest="server.json"),
        tags=["helio-physics", "space-weather"],
    )
    raw = env.to_yaml()
    parsed = AssetEnvelope.from_yaml(raw)
    assert parsed.id == "solar-flare-mcp"
    assert parsed.community == "helio-physics"
    assert parsed.version == "1.2.0"
    assert parsed.maturity == MaturityState.PUBLIC


def test_asset_envelope_rejects_invalid_slug_and_semver() -> None:
    with pytest.raises(ValidationError):
        AssetEnvelope(
            kind="skill",
            id="Bad_Slug!",
            community="helio-physics",
            version="1.0.0",
            title="Bad",
            summary="Bad",
            entrypoint=EntrypointConfig(manifest="SKILL.md"),
        )

    with pytest.raises(ValidationError):
        AssetEnvelope(
            kind="skill",
            id="good-slug",
            community="helio-physics",
            version="v1.0",
            title="Bad semver",
            summary="Bad semver",
            entrypoint=EntrypointConfig(manifest="SKILL.md"),
        )


def test_mcp_server_manifest_validation() -> None:
    manifest = MCPServerManifest.model_validate(
        {
            "name": "ai.fdl.helio-physics/solar-flare-mcp",
            "title": "Solar Flare MCP",
            "description": "Access GOES/SDO flare telemetry.",
            "version": "1.0.0",
            "remotes": [{"type": "streamable-http", "url": "https://mcp.example.org/solar"}],
        }
    )
    assert manifest.name == "ai.fdl.helio-physics/solar-flare-mcp"
    assert len(manifest.remotes) == 1

    with pytest.raises(ValidationError):
        MCPServerManifest.model_validate(
            {
                "name": "not-reverse-dns",
                "description": "Invalid name",
                "version": "1.0.0",
            }
        )


def test_agentskills_markdown_parse_and_render() -> None:
    md = """---
name: cme-arrival-estimator
description: Estimate coronal mass ejection arrival times using drag-based modeling.
license: Apache-2.0
compatibility: Requires python3 and numpy
---

# CME Arrival Estimator

1. Load solar wind speed observations.
2. Run `scripts/drag_model.py`.
"""
    doc = parse_skill_markdown(md)
    assert doc.frontmatter.name == "cme-arrival-estimator"
    assert "coronal mass ejection" in doc.frontmatter.description
    assert "scripts/drag_model.py" in doc.body

    rendered = render_skill_markdown(
        AgentSkillDocument(
            frontmatter=AgentSkillFrontmatter(
                name="cme-arrival-estimator",
                description="Estimate CME arrival times.",
                license="Apache-2.0",
            ),
            body="# Instructions\nFollow steps.",
        )
    )
    reparsed = parse_skill_markdown(rendered)
    assert reparsed.frontmatter.name == "cme-arrival-estimator"


def test_sandbox_profile_yaml_roundtrip() -> None:
    prof = SandboxProfile(
        base_image_digest="sha256:" + "a" * 64,
        architectures=["linux/amd64", "linux/arm64"],
        runtime_user="scientist",
    )
    reparsed = SandboxProfile.from_yaml(prof.to_yaml())
    assert reparsed.runtime_user == "scientist"
    assert reparsed.hpc_compatibility.apptainer_compatible is True
