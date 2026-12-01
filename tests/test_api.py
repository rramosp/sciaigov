"""HTTP integration tests for Portal API, RBAC, Per-Step Policies, Auth/PATs & Official MCP v0.1."""

from __future__ import annotations

import hashlib
import hmac
import json

from fastapi.testclient import TestClient

from sciaigov.config import load_config
from sciaigov.main import create_app


def _make_mock_client() -> TestClient:
    cfg = load_config("config.yaml.example")
    cfg.mock_mode = True
    cfg.auth.dev_persona_switcher = True
    cfg.secrets.github_webhook_secret = "test-webhook-secret"
    app = create_app(config=cfg)
    return TestClient(app)


def test_health_ready_and_initial_communities() -> None:
    with _make_mock_client() as client:
        r_h = client.get("/healthz")
        assert r_h.status_code == 200
        assert r_h.json()["status"] == "ok"

        r_r = client.get("/readyz")
        assert r_r.status_code == 200
        assert r_r.json()["ready"] is True

        r_c = client.get("/api/v1/communities")
        assert r_c.status_code == 200
        slugs = {c["slug"] for c in r_c.json()}
        assert {"helio-physics", "lunar-mission-planning"}.issubset(slugs)


def test_official_mcp_registry_v01_endpoints() -> None:
    with _make_mock_client() as client:
        resp = client.get("/api/mcp/v0.1/servers")
        assert resp.status_code == 200
        data = resp.json()
        names = {s["name"] for s in data["servers"]}
        assert "ai.fdl.helio-physics/solar-flare-mcp" in names
        assert "ai.fdl.lunar-mission-planning/lola-dem-mcp" in names

        # Version lookup with URL-encoded slash
        v_resp = client.get(
            "/api/mcp/v0.1/servers/ai.fdl.helio-physics%2Fsolar-flare-mcp/versions/latest"
        )
        assert v_resp.status_code == 200
        assert v_resp.json()["version"] == "1.0.0"
        assert v_resp.json()["_meta"]["ai.fdl.sciaigov"]["community"] == "helio-physics"


def test_rbac_and_configurable_per_step_quorums() -> None:
    with _make_mock_client() as client:
        # Science user CANNOT modify community policies
        r_denied = client.put(
            "/api/v1/communities/helio-physics/policies",
            headers={"X-SciAIGov-Persona": "usr_sci_eve"},
            json={
                "source_maturity": "UNDER_REVIEW",
                "target_maturity": "COMMUNITY",
                "min_peer_approvals": 2,
            },
        )
        assert r_denied.status_code == 403

        # Community Admin CANNOT weaken below Platform Floor (floor=2 for PUBLIC)
        r_floor = client.put(
            "/api/v1/communities/helio-physics/policies",
            headers={"X-SciAIGov-Persona": "usr_comm_admin"},
            json={
                "source_maturity": "UNDER_REVIEW",
                "target_maturity": "PUBLIC",
                "min_peer_approvals": 1,
            },
        )
        assert r_floor.status_code == 422

        # Community Admin CAN adjust UNDER_REVIEW -> COMMUNITY from 3 down to 2 (floor is 1)
        r_ok = client.put(
            "/api/v1/communities/helio-physics/policies",
            headers={"X-SciAIGov-Persona": "usr_comm_admin"},
            json={
                "source_maturity": "UNDER_REVIEW",
                "target_maturity": "COMMUNITY",
                "min_peer_approvals": 2,
            },
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["min_peer_approvals"] == 2
        assert r_ok.json()["platform_floor_min_peer_approvals"] == 1


def test_webhook_hmac_verification_and_pat_auth() -> None:
    with _make_mock_client() as client:
        payload = json.dumps({"zen": "Keep it scientific"}).encode()
        bad = client.post(
            "/webhooks/github",
            content=payload,
            headers={"X-GitHub-Event": "ping", "X-Hub-Signature-256": "sha256=wrong"},
        )
        assert bad.status_code == 401

        sig = "sha256=" + hmac.new(b"test-webhook-secret", payload, hashlib.sha256).hexdigest()
        good = client.post(
            "/webhooks/github",
            content=payload,
            headers={"X-GitHub-Event": "ping", "X-Hub-Signature-256": sig},
        )
        assert good.status_code == 200
        assert good.json()["status"] == "pong"

        # Create PAT as Science User Eve and authenticate agent request to COMMUNITY asset
        tok_resp = client.post(
            "/api/auth/tokens",
            headers={"X-SciAIGov-Persona": "usr_sci_eve"},
            json={"name": "agent-ci", "community_slug": "helio-physics"},
        )
        assert tok_resp.status_code == 201
        raw_pat = tok_resp.json()["token"]
        assert raw_pat.startswith("sciaigov_")

        # Anonymous request to COMMUNITY-only skill must be 401
        r_anon = client.get(
            "/assets/helio-physics/skill/cme-arrival-estimator@community/SKILL.md",
            headers={"X-SciAIGov-Anonymous": "true"},
        )
        assert r_anon.status_code == 401

        # Authenticated via Bearer PAT succeeds!
        r_pat = client.get(
            "/assets/helio-physics/skill/cme-arrival-estimator@community/SKILL.md",
            headers={"Authorization": f"Bearer {raw_pat}"},
        )
        assert r_pat.status_code == 200
        assert "cme-arrival-estimator" in r_pat.text
        assert r_pat.headers["cache-control"] == "private, no-store"
