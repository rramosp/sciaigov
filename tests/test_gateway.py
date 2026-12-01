"""Integration tests for Agent-First Artifact Delivery Gateway & RFC 8594 headers."""

from __future__ import annotations

import io
import tarfile

from fastapi.testclient import TestClient

from sciaigov.config import load_config
from sciaigov.main import create_app


def _make_mock_client() -> TestClient:
    cfg = load_config("config.yaml.example")
    cfg.mock_mode = True
    cfg.auth.dev_persona_switcher = True
    return TestClient(create_app(config=cfg))


def test_public_mcp_and_skill_gateway_consumption() -> None:
    with _make_mock_client() as client:
        # 1. Anonymous agent fetches PUBLIC MCP server.json + client config
        r_srv = client.get(
            "/assets/helio-physics/mcp_server/solar-flare-mcp@public/server.json",
            headers={"X-SciAIGov-Anonymous": "true"},
        )
        assert r_srv.status_code == 200
        assert r_srv.json()["name"] == "ai.fdl.helio-physics/solar-flare-mcp"
        assert r_srv.headers["x-sciaigov-maturity"] == "PUBLIC"
        assert r_srv.headers["x-sciaigov-version"] == "1.0.0"

        r_cfg = client.get(
            "/assets/lunar-mission-planning/mcp_server/lola-dem-mcp@v1.0.0/client-config?client=claude",
            headers={"X-SciAIGov-Anonymous": "true"},
        )
        assert r_cfg.status_code == 200
        assert "mcpServers" in r_cfg.json()
        assert "immutable" in r_cfg.headers["cache-control"]

        # 2. Progressive-disclosure agentskills.io index (PUBLIC only for anonymous)
        r_idx = client.get(
            "/assets/lunar-mission-planning/skill/index.json?maturity=public",
            headers={"X-SciAIGov-Anonymous": "true"},
        )
        assert r_idx.status_code == 200
        skills = r_idx.json()["skills"]
        assert len(skills) == 1
        assert skills[0]["name"] == "lunar-psr-traverse-planner"

        # 3. Skill bundle.tar.gz & manifest.json
        r_tar = client.get(
            "/assets/lunar-mission-planning/skill/lunar-psr-traverse-planner@v1.1.0/bundle.tar.gz",
            headers={"X-SciAIGov-Anonymous": "true"},
        )
        assert r_tar.status_code == 200
        with tarfile.open(fileobj=io.BytesIO(r_tar.content), mode="r:gz") as tf:
            names = tf.getnames()
            assert "lunar-psr-traverse-planner/SKILL.md" in names
            assert "lunar-psr-traverse-planner/asset.yaml" in names

        # 4. @community channel transparently resolves PUBLIC assets too!
        r_comm = client.get(
            "/assets/lunar-mission-planning/skill/lunar-psr-traverse-planner@community/SKILL.md",
            headers={"X-SciAIGov-Persona": "usr_sci_eve"},
        )
        assert r_comm.status_code == 200
        assert "lunar-psr-traverse-planner" in r_comm.text


def test_deprecation_headers_and_hard_tombstone_410() -> None:
    with _make_mock_client() as client:
        # Deprecate solar-flare-mcp v1.0.0 as Community Admin
        r_dep = client.post(
            "/api/v1/communities/helio-physics/assets/mcp_server/solar-flare-mcp/deprecate",
            headers={"X-SciAIGov-Persona": "usr_comm_admin"},
            json={
                "version": "1.0.0",
                "reason": "Migrate to v2 telemetry API",
                "replaced_by": "helio-physics/mcp_server/solar-flare-mcp-v2",
            },
        )
        assert r_dep.status_code == 200

        r_get = client.get(
            "/assets/helio-physics/mcp_server/solar-flare-mcp@public/server.json",
            headers={"X-SciAIGov-Anonymous": "true"},
        )
        assert r_get.status_code == 200
        assert r_get.headers["deprecation"] == "true"
        assert "successor-version" in r_get.headers["link"]

        # Emergency hard-tombstone retirement -> 410 Gone even on pinned version!
        r_ret = client.post(
            "/api/v1/communities/helio-physics/assets/mcp_server/solar-flare-mcp/retire",
            headers={"X-SciAIGov-Persona": "usr_comm_admin"},
            json={
                "version": "1.0.0",
                "reason": "Critical upstream CVE",
                "revocation_mode": "hard_tombstone",
            },
        )
        assert r_ret.status_code == 200

        r_gone = client.get(
            "/assets/helio-physics/mcp_server/solar-flare-mcp@v1.0.0/server.json",
            headers={"X-SciAIGov-Anonymous": "true"},
        )
        assert r_gone.status_code == 410

        # Permanent review history STILL remains accessible after retirement!
        r_revs = client.get(
            "/api/v1/communities/helio-physics/assets/mcp_server/solar-flare-mcp/reviews"
        )
        assert r_revs.status_code == 200
        assert len(r_revs.json()) == 3
