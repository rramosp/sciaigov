"""Self-diagnosing 3-branch GCP IAM & GitHub pre-flight permission checker.

Protocol:
  Branch A: All required effective permissions present -> proceed.
  Branch B: Missing permissions AND principal holds resourcemanager.projects.setIamPolicy ->
            display exact missing permissions, minimal roles & gcloud commands, ask user
            explicitly for confirmation before applying, then re-verify.
  Branch C: Missing permissions AND principal lacks resourcemanager.projects.setIamPolicy ->
            inform clearly and generate a ready-to-send email message for the user's
            GCP administrator with exact permissions, minimal roles, rationale & gcloud commands.
"""

from __future__ import annotations

import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import httpx

SET_IAM_PERMISSION = "resourcemanager.projects.setIamPolicy"

# Permission -> (minimal standard GCP role, human-readable rationale)
PERMISSION_TO_ROLE: dict[str, tuple[str, str]] = {
    "serviceusage.services.enable": (
        "roles/serviceusage.serviceUsageAdmin",
        "Enable required serverless GCP APIs (Cloud Run, BigQuery, Artifact Registry, Secret Manager)",
    ),
    "serviceusage.services.get": (
        "roles/serviceusage.serviceUsageAdmin",
        "Inspect enabled GCP APIs during deployment",
    ),
    "artifactregistry.repositories.create": (
        "roles/artifactregistry.admin",
        "Create and manage the SciAIGov container image repository in Artifact Registry",
    ),
    "artifactregistry.repositories.uploadArtifacts": (
        "roles/artifactregistry.writer",
        "Push built SciAIGov container images to Artifact Registry",
    ),
    "artifactregistry.repositories.delete": (
        "roles/artifactregistry.admin",
        "Delete the Artifact Registry repository during full --purge-all teardown",
    ),
    "cloudbuild.builds.create": (
        "roles/cloudbuild.builds.editor",
        "Build the unified SciAIGov container image remotely via Cloud Build",
    ),
    "cloudbuild.builds.get": (
        "roles/cloudbuild.builds.editor",
        "Monitor remote container build status",
    ),
    "run.services.create": (
        "roles/run.admin",
        "Deploy the SciAIGov Cloud Run serverless service",
    ),
    "run.services.update": (
        "roles/run.admin",
        "Roll out updated Cloud Run revisions and shift traffic",
    ),
    "run.services.get": (
        "roles/run.admin",
        "Inspect live Cloud Run service URL and revision health",
    ),
    "run.services.delete": (
        "roles/run.admin",
        "Delete the Cloud Run service during undeploy",
    ),
    "run.services.setIamPolicy": (
        "roles/run.admin",
        "Allow public HTTPS access to the portal & PUBLIC agent artifact endpoints",
    ),
    "bigquery.datasets.create": (
        "roles/bigquery.admin",
        "Create the SciAIGov BigQuery dataset, tables, and views",
    ),
    "bigquery.datasets.delete": (
        "roles/bigquery.admin",
        "Delete the SciAIGov BigQuery dataset during --purge-all teardown",
    ),
    "bigquery.tables.create": (
        "roles/bigquery.dataOwner",
        "Apply idempotent BigQuery DDL schema migrations",
    ),
    "bigquery.tables.updateData": (
        "roles/bigquery.dataEditor",
        "Seed initial communities, policies, and migration records in BigQuery",
    ),
    "bigquery.jobs.create": (
        "roles/bigquery.jobUser",
        "Execute BigQuery DDL and administrative SQL queries",
    ),
    "secretmanager.secrets.create": (
        "roles/secretmanager.admin",
        "Create Secret Manager entries for GitHub App & session signing secrets",
    ),
    "secretmanager.versions.add": (
        "roles/secretmanager.admin",
        "Add secret versions in Secret Manager",
    ),
    "secretmanager.secrets.setIamPolicy": (
        "roles/secretmanager.admin",
        "Grant the SciAIGov Cloud Run runtime service account access to secrets",
    ),
    "secretmanager.secrets.delete": (
        "roles/secretmanager.admin",
        "Remove Secret Manager secrets during --purge-all teardown",
    ),
    "iam.serviceAccounts.create": (
        "roles/iam.serviceAccountAdmin",
        "Create the least-privilege runtime service account (sa-sciaigov)",
    ),
    "iam.serviceAccounts.delete": (
        "roles/iam.serviceAccountAdmin",
        "Delete the runtime service account during --purge-all teardown",
    ),
    "iam.serviceAccounts.actAs": (
        "roles/iam.serviceAccountUser",
        "Attach the runtime service account to the Cloud Run service",
    ),
    SET_IAM_PERMISSION: (
        "roles/resourcemanager.projectIamAdmin",
        "Bind BigQuery & Secret Manager roles to the runtime service account",
    ),
}

OPERATION_PERMISSIONS: dict[str, list[str]] = {
    "deploy": [
        "serviceusage.services.enable",
        "serviceusage.services.get",
        "artifactregistry.repositories.create",
        "artifactregistry.repositories.uploadArtifacts",
        "cloudbuild.builds.create",
        "run.services.create",
        "run.services.update",
        "run.services.get",
        "run.services.setIamPolicy",
        "bigquery.datasets.create",
        "bigquery.tables.create",
        "bigquery.tables.updateData",
        "bigquery.jobs.create",
        "secretmanager.secrets.create",
        "secretmanager.versions.add",
        "secretmanager.secrets.setIamPolicy",
        "iam.serviceAccounts.create",
        "iam.serviceAccounts.actAs",
        SET_IAM_PERMISSION,
    ],
    "update": [
        "cloudbuild.builds.create",
        "artifactregistry.repositories.uploadArtifacts",
        "run.services.update",
        "run.services.get",
        "bigquery.tables.create",
        "bigquery.tables.updateData",
        "bigquery.jobs.create",
    ],
    "rollback": [
        "run.services.update",
        "run.services.get",
    ],
    "undeploy": [
        "run.services.get",
        "run.services.delete",
    ],
    "undeploy-purge": [
        "run.services.get",
        "run.services.delete",
        "bigquery.datasets.delete",
        "artifactregistry.repositories.delete",
        "secretmanager.secrets.delete",
        "iam.serviceAccounts.delete",
    ],
}


@dataclass
class PreflightResult:
    ok: bool
    action: str  # passed | granted | declined | email_generated | error
    project_id: str
    principal: str
    operation: str
    missing_permissions: list[str] = field(default_factory=list)
    recommended_roles: list[tuple[str, str]] = field(default_factory=list)
    can_self_grant: bool = False
    admin_email: str = ""
    gcloud_commands: list[str] = field(default_factory=list)


def get_active_gcloud_account() -> str:
    proc = subprocess.run(
        ["gcloud", "config", "get-value", "account"],
        capture_output=True,
        text=True,
        check=False,
    )
    account = proc.stdout.strip()
    if proc.returncode != 0 or not account or account == "(unset)":
        raise RuntimeError(
            "No active gcloud account found. Run 'gcloud auth login' first."
        )
    return account


def _member_spec(account: str) -> str:
    if account.endswith(".gserviceaccount.com"):
        return f"serviceAccount:{account}"
    return f"user:{account}"


def test_gcp_iam_permissions(project_id: str, permissions: list[str]) -> set[str]:
    """Query GCP projects.testIamPermissions using active gcloud credentials."""
    tok_proc = subprocess.run(
        ["gcloud", "auth", "print-access-token"],
        capture_output=True,
        text=True,
        check=False,
    )
    if tok_proc.returncode != 0 or not tok_proc.stdout.strip():
        raise RuntimeError(
            f"Unable to obtain gcloud access token: {tok_proc.stderr.strip()}"
        )
    token = tok_proc.stdout.strip()
    url = f"https://cloudresourcemanager.googleapis.com/v1/projects/{project_id}:testIamPermissions"
    # GCP limits testIamPermissions to 100 permissions per call
    granted: set[str] = set()
    with httpx.Client(timeout=20.0) as client:
        for idx in range(0, len(permissions), 100):
            batch = permissions[idx : idx + 100]
            resp = client.post(
                url,
                headers={"Authorization": f"Bearer {token}"},
                json={"permissions": batch},
            )
            resp.raise_for_status()
            granted.update(resp.json().get("permissions", []))
    return granted


def resolve_minimal_roles(missing_permissions: list[str]) -> list[tuple[str, str]]:
    """Map missing permissions to a deduplicated minimal set of standard GCP roles."""
    by_role: dict[str, str] = {}
    for perm in missing_permissions:
        role, rationale = PERMISSION_TO_ROLE.get(
            perm, ("roles/editor", f"Provides required permission '{perm}'")
        )
        # If admin role already covers writer/dataOwner/dataEditor, collapse redundantly
        by_role.setdefault(role, rationale)

    # Collapse superseded sub-roles when admin role is already required
    if "roles/artifactregistry.admin" in by_role:
        by_role.pop("roles/artifactregistry.writer", None)
    if "roles/bigquery.admin" in by_role:
        by_role.pop("roles/bigquery.dataOwner", None)
        by_role.pop("roles/bigquery.dataEditor", None)
        by_role.pop("roles/bigquery.jobUser", None)

    return sorted(by_role.items(), key=lambda x: x[0])


def build_grant_commands(project_id: str, account: str, roles: list[tuple[str, str]]) -> list[str]:
    member = _member_spec(account)
    return [
        (
            f"gcloud projects add-iam-policy-binding {project_id} "
            f'--member="{member}" --role="{role}"'
        )
        for role, _ in roles
    ]


def format_admin_request_email(
    project_id: str,
    account: str,
    operation: str,
    missing_permissions: list[str],
    roles: list[tuple[str, str]],
) -> str:
    """Generate a ready-to-send email message for the user's GCP administrator."""
    member = _member_spec(account)
    cmds = build_grant_commands(project_id, account, roles)
    perms_block = "\n".join(f"  - {p}" for p in missing_permissions)
    roles_block = "\n".join(f"  - {r}: {why}" for r, why in roles)
    cmds_block = "\n".join(f"  {c}" for c in cmds)

    return (
        "--------------------------------------------------------------------------------\n"
        "SUGGESTED EMAIL TO YOUR GCP ADMINISTRATOR\n"
        "--------------------------------------------------------------------------------\n"
        f'Subject: IAM Access Request for SciAIGov Platform on GCP Project "{project_id}"\n\n'
        "Hi <Admin Name>,\n\n"
        "I am deploying/managing the SciAIGov platform (serverless Cloud Run + BigQuery)\n"
        f'in GCP project "{project_id}" under account "{account}".\n\n'
        "My account is currently missing the following GCP IAM permissions required to\n"
        f'run "{operation}" (and does not have {SET_IAM_PERMISSION} to self-grant them):\n\n'
        f"Missing permissions:\n{perms_block}\n\n"
        f'Could you please grant the following minimal role(s) to {member}\n'
        f'on project "{project_id}"?\n\n'
        f"Requested roles & rationale:\n{roles_block}\n\n"
        "For convenience, here are the exact gcloud commands to grant these roles:\n\n"
        f"{cmds_block}\n\n"
        "Thank you!\n"
        "--------------------------------------------------------------------------------"
    )


def apply_iam_roles_via_gcloud(
    project_id: str, account: str, roles: list[tuple[str, str]]
) -> None:
    member = _member_spec(account)
    for role, _ in roles:
        subprocess.run(
            [
                "gcloud",
                "projects",
                "add-iam-policy-binding",
                project_id,
                f"--member={member}",
                f"--role={role}",
                "--quiet",
            ],
            check=True,
        )


def run_iam_preflight(
    project_id: str,
    operation: str,
    *,
    account: str | None = None,
    auto_grant_iam: bool = False,
    dry_run: bool = False,
    permission_tester: Callable[[str, list[str]], set[str]] = test_gcp_iam_permissions,
    role_granter: Callable[[str, str, list[tuple[str, str]]], None] = apply_iam_roles_via_gcloud,
    confirm_fn: Callable[[str], bool] | None = None,
    printer: Callable[[str], None] = print,
) -> PreflightResult:
    """Execute the 3-branch IAM pre-flight protocol before any GCP operation."""
    principal = account or get_active_gcloud_account()
    required = list(OPERATION_PERMISSIONS.get(operation, OPERATION_PERMISSIONS["deploy"]))
    check_list = sorted(set(required) | {SET_IAM_PERMISSION})

    printer(f"[preflight] Checking IAM permissions for '{principal}' on project '{project_id}' ({operation})...")
    granted = permission_tester(project_id, check_list)
    missing = [p for p in required if p not in granted]

    # Branch A: All required permissions present
    if not missing:
        printer(f"[preflight] OK — All {len(required)} required IAM permissions are granted.")
        return PreflightResult(
            ok=True,
            action="passed",
            project_id=project_id,
            principal=principal,
            operation=operation,
        )

    roles = resolve_minimal_roles(missing)
    cmds = build_grant_commands(project_id, principal, roles)
    can_self_grant = SET_IAM_PERMISSION in granted

    printer(f"[preflight] Missing {len(missing)} permission(s) for '{operation}':")
    for p in missing:
        printer(f"  - {p}")
    printer("[preflight] Minimal standard GCP roles required:")
    for r, why in roles:
        printer(f"  - {r} ({why})")

    # Branch B: Missing permissions, AND user CAN grant IAM roles -> ask confirmation first!
    if can_self_grant:
        printer("\n[preflight] Your account HAS permission to modify project IAM bindings.")
        printer("[preflight] Proposed gcloud commands:")
        for c in cmds:
            printer(f"  {c}")

        if dry_run:
            printer("[preflight] Dry-run enabled — skipping IAM modification.")
            return PreflightResult(
                ok=False,
                action="declined",
                project_id=project_id,
                principal=principal,
                operation=operation,
                missing_permissions=missing,
                recommended_roles=roles,
                can_self_grant=True,
                gcloud_commands=cmds,
            )

        if auto_grant_iam:
            approved = True
        else:
            if confirm_fn is None:
                def _prompt(msg: str) -> bool:
                    ans = input(msg).strip().lower()
                    return ans in {"y", "yes"}
                confirm_fn = _prompt
            approved = confirm_fn(
                f"Grant these {len(roles)} IAM role(s) to '{principal}' on '{project_id}' now? [y/N]: "
            )

        if not approved:
            printer("[preflight] IAM changes declined by user. Run the commands above manually to proceed.")
            return PreflightResult(
                ok=False,
                action="declined",
                project_id=project_id,
                principal=principal,
                operation=operation,
                missing_permissions=missing,
                recommended_roles=roles,
                can_self_grant=True,
                gcloud_commands=cmds,
            )

        printer("[preflight] Applying IAM role bindings...")
        role_granter(project_id, principal, roles)

        # Re-verify propagation (brief retry loop)
        for attempt in range(4):
            post_granted = permission_tester(project_id, required)
            still_missing = [p for p in required if p not in post_granted]
            if not still_missing:
                printer("[preflight] OK — Roles granted and verified.")
                return PreflightResult(
                    ok=True,
                    action="granted",
                    project_id=project_id,
                    principal=principal,
                    operation=operation,
                    recommended_roles=roles,
                    can_self_grant=True,
                    gcloud_commands=cmds,
                )
            if attempt < 3:
                time.sleep(2.0)

        printer("[preflight] Roles applied; IAM propagation may still be in progress. Re-run if next step fails.")
        return PreflightResult(
            ok=True,
            action="granted",
            project_id=project_id,
            principal=principal,
            operation=operation,
            missing_permissions=still_missing,
            recommended_roles=roles,
            can_self_grant=True,
            gcloud_commands=cmds,
        )

    # Branch C: Missing permissions, AND user CANNOT grant IAM roles -> generate Admin Email!
    email_text = format_admin_request_email(project_id, principal, operation, missing, roles)
    printer(
        f"\n[preflight] ERROR: Account '{principal}' lacks '{SET_IAM_PERMISSION}' on project "
        f"'{project_id}' and cannot grant these roles automatically."
    )
    printer("[preflight] Please send the following request to your GCP project administrator:\n")
    printer(email_text)
    return PreflightResult(
        ok=False,
        action="email_generated",
        project_id=project_id,
        principal=principal,
        operation=operation,
        missing_permissions=missing,
        recommended_roles=roles,
        can_self_grant=False,
        admin_email=email_text,
        gcloud_commands=cmds,
    )
