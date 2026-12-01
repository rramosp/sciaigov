"""Unit tests for the 3-branch GCP IAM Pre-Flight Engine & Ops CLI dry-runs."""

from __future__ import annotations

from sciaigov.ops.cli import main as ops_main
from sciaigov.ops.preflight import (
    OPERATION_PERMISSIONS,
    SET_IAM_PERMISSION,
    run_iam_preflight,
)


def test_preflight_branch_a_all_permissions_present() -> None:
    required = set(OPERATION_PERMISSIONS["update"])
    lines: list[str] = []
    res = run_iam_preflight(
        "test-proj",
        "update",
        account="scientist@fdl.ai",
        permission_tester=lambda _proj, perms: set(perms) & required,
        printer=lines.append,
    )
    assert res.ok is True
    assert res.action == "passed"
    assert res.missing_permissions == []


def test_preflight_branch_b_missing_can_self_grant_requires_confirmation() -> None:
    granted_state: set[str] = {SET_IAM_PERMISSION, "run.services.get"}
    granted_calls: list[tuple[str, str, list[tuple[str, str]]]] = []

    def fake_tester(_proj: str, perms: list[str]) -> set[str]:
        return granted_state & set(perms)

    def fake_granter(proj: str, acct: str, roles: list[tuple[str, str]]) -> None:
        granted_calls.append((proj, acct, roles))
        granted_state.update(OPERATION_PERMISSIONS["update"])

    # 1. User declines confirmation -> MUST NOT modify IAM!
    res_declined = run_iam_preflight(
        "test-proj",
        "update",
        account="lead@fdl.ai",
        permission_tester=fake_tester,
        role_granter=fake_granter,
        confirm_fn=lambda _msg: False,
        printer=lambda _m: None,
    )
    assert res_declined.ok is False
    assert res_declined.action == "declined"
    assert res_declined.can_self_grant is True
    assert len(granted_calls) == 0

    # 2. User confirms -> grants minimal roles and verifies!
    res_ok = run_iam_preflight(
        "test-proj",
        "update",
        account="lead@fdl.ai",
        permission_tester=fake_tester,
        role_granter=fake_granter,
        confirm_fn=lambda _msg: True,
        printer=lambda _m: None,
    )
    assert res_ok.ok is True
    assert res_ok.action == "granted"
    assert len(granted_calls) == 1
    role_names = [r for r, _ in granted_calls[0][2]]
    assert "roles/run.admin" in role_names
    assert "roles/cloudbuild.builds.editor" in role_names


def test_preflight_branch_c_cannot_self_grant_generates_admin_email() -> None:
    lines: list[str] = []
    res = run_iam_preflight(
        "fdl-science-sandbox",
        "deploy",
        account="researcher@example.edu",
        permission_tester=lambda _proj, _perms: {"run.services.get"},  # No setIamPolicy!
        printer=lines.append,
    )
    assert res.ok is False
    assert res.action == "email_generated"
    assert res.can_self_grant is False
    assert "Subject: IAM Access Request for SciAIGov Platform" in res.admin_email
    assert "fdl-science-sandbox" in res.admin_email
    assert "user:researcher@example.edu" in res.admin_email
    assert "roles/run.admin" in res.admin_email
    assert "roles/bigquery.admin" in res.admin_email
    assert "gcloud projects add-iam-policy-binding fdl-science-sandbox" in res.admin_email


def test_ops_cli_dry_run_deploy_update_undeploy() -> None:
    assert ops_main(["deploy", "--config", "config.yaml.example", "--dry-run", "--skip-preflight"]) == 0
    assert ops_main(["update", "--config", "config.yaml.example", "--component", "all", "--dry-run", "--skip-preflight"]) == 0
    assert ops_main(["undeploy", "--config", "config.yaml.example", "--purge-all", "--dry-run", "--skip-preflight"]) == 0
    assert ops_main(["rollback", "--config", "config.yaml.example", "--dry-run", "--skip-preflight"]) == 0
