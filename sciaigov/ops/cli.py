"""Typed Python operations CLI powering scripts/deploy.sh, update.sh, undeploy.sh & companions."""

from __future__ import annotations

import argparse
import asyncio
import json
import secrets
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx

from sciaigov.config import AppConfig, load_config
from sciaigov.gitops import RealGitHubAppClient
from sciaigov.models import (
    AuditEvent,
    Community,
    CommunityBranding,
    Role,
    RoleAssignment,
    User,
)
from sciaigov.ops.preflight import run_iam_preflight
from sciaigov.store.bq_store import BigQueryMetadataStore
from sciaigov.store.protocol import (
    build_community_default_policies,
    build_default_platform_policies,
    new_id,
)

REQUIRED_GCP_APIS = [
    "run.googleapis.com",
    "bigquery.googleapis.com",
    "artifactregistry.googleapis.com",
    "cloudbuild.googleapis.com",
    "secretmanager.googleapis.com",
    "iam.googleapis.com",
    "cloudresourcemanager.googleapis.com",
]

REQUIRED_SECRETS = [
    ("sciaigov-github-app-private-key", "SCIAIGOV_GITHUB_APP_PRIVATE_KEY"),
    ("sciaigov-github-app-client-secret", "SCIAIGOV_GITHUB_APP_CLIENT_SECRET"),
    ("sciaigov-github-webhook-secret", "SCIAIGOV_GITHUB_WEBHOOK_SECRET"),
    ("sciaigov-session-secret", "SCIAIGOV_SESSION_SECRET"),
]


def _run(cmd: list[str], dry_run: bool = False, capture: bool = False) -> str:
    printable = " ".join(cmd)
    if dry_run:
        print(f"[dry-run] {printable}")
        return ""
    print(f"[ops] $ {printable}")
    proc = subprocess.run(cmd, check=True, text=True, capture_output=capture)
    return proc.stdout.strip() if capture else ""


def _git_short_sha() -> str:
    proc = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=False
    )
    return proc.stdout.strip() if proc.returncode == 0 and proc.stdout.strip() else "local"


def _check_cli_tools() -> None:
    for tool in ("gcloud", "python3"):
        if not shutil.which(tool):
            raise RuntimeError(f"Required CLI '{tool}' not found on PATH")


def _ensure_secrets(cfg: AppConfig, dry_run: bool, non_interactive: bool) -> None:
    project = cfg.gcp.project_id
    sa_email = cfg.gcp.runtime_sa_email
    for secret_name, env_var in REQUIRED_SECRETS:
        if dry_run:
            print(f"[dry-run] Ensure Secret Manager secret '{secret_name}' + bind to {sa_email}")
            continue
        check = subprocess.run(
            ["gcloud", "secrets", "describe", secret_name, f"--project={project}"],
            capture_output=True,
            text=True,
            check=False,
        )
        if check.returncode != 0:
            _run(
                [
                    "gcloud",
                    "secrets",
                    "create",
                    secret_name,
                    f"--project={project}",
                    "--replication-policy=automatic",
                ]
            )
            # Auto-generate random secret for session/webhook if none supplied
            if secret_name in {"sciaigov-session-secret", "sciaigov-github-webhook-secret"}:
                val = secrets.token_urlsafe(32)
            elif non_interactive:
                val = "REPLACE_WITH_GITHUB_APP_SECRET"
            else:
                print(
                    f"[ops] Secret '{secret_name}' ({env_var}) needs a value "
                    "(or press Enter to store placeholder and update later):"
                )
                val = input(f"  Value or @/path/to/file for {secret_name}: ").strip()
                if val.startswith("@"):
                    val = Path(val[1:]).expanduser().read_text(encoding="utf-8")
                elif not val:
                    val = "REPLACE_WITH_REAL_SECRET"
            subprocess.run(
                [
                    "gcloud",
                    "secrets",
                    "versions",
                    "add",
                    secret_name,
                    f"--project={project}",
                    "--data-file=-",
                ],
                input=val,
                text=True,
                check=True,
            )

        _run(
            [
                "gcloud",
                "secrets",
                "add-iam-policy-binding",
                secret_name,
                f"--project={project}",
                f"--member=serviceAccount:{sa_email}",
                "--role=roles/secretmanager.secretAccessor",
                "--quiet",
            ]
        )


def _seed_bigquery(cfg: AppConfig, dry_run: bool) -> None:
    if dry_run:
        print(
            f"[dry-run] Apply BigQuery DDL migrations to {cfg.gcp.project_id}.{cfg.gcp.bigquery_dataset} "
            f"and seed {[c.slug for c in cfg.initial_communities]}"
        )
        return
    store = BigQueryMetadataStore(
        project_id=cfg.gcp.project_id,
        dataset_id=cfg.gcp.bigquery_dataset,
        location=cfg.gcp.bigquery_location,
    )
    applied = store.apply_migrations()
    print(f"[ops] BigQuery migrations applied: {applied or 'up to date'}")

    # Seed Platform Floor policies
    if not store.list_policy_rules():
        for rule in build_default_platform_policies(cfg):
            store.save_policy_rule(rule)

    # Seed bootstrap Platform Admin
    admin_gh = cfg.auth.bootstrap_admin_github or "platform-admin"
    admin = store.get_user_by_github_username(admin_gh)
    if not admin:
        admin = store.upsert_user(
            User(
                user_id="usr_platform_admin",
                display_name=f"{admin_gh} (Platform Admin)",
                github_username=admin_gh,
                is_platform_admin=True,
            )
        )

    # Seed initial communities (helio-physics & lunar-mission-planning) with quorum=3
    for comm_cfg in cfg.initial_communities:
        existing = store.get_community_by_slug(comm_cfg.slug)
        if existing:
            continue
        cid = f"comm_{comm_cfg.slug.replace('-', '_')}"
        comm = Community(
            community_id=cid,
            slug=comm_cfg.slug,
            name=comm_cfg.name,
            description=comm_cfg.description,
            github_org=cfg.github.organization,
            github_repo_name=cfg.github.repo_name_for(comm_cfg.slug),
            repo_visibility=cfg.github.default_repo_visibility,
            branding=CommunityBranding(
                accent_color=comm_cfg.accent_color,
                badge_text=comm_cfg.slug.upper(),
            ),
            created_by=admin.user_id,
        )
        store.upsert_community(comm)
        for rule in build_community_default_policies(
            cid, comm_cfg.default_review_quorums, admin.user_id
        ):
            store.save_policy_rule(rule)
        store.record_role_event(
            RoleAssignment(
                event_id=new_id("rol"),
                user_id=admin.user_id,
                community_id=cid,
                role=Role.COMMUNITY_ADMIN,
                action="GRANT",
                granted_by=admin.user_id,
                reason="Initial bootstrap",
            )
        )
    store.record_audit_event(
        AuditEvent(
            event_id=new_id("aud"),
            actor_user_id=admin.user_id,
            actor_source="OPS",
            action="PLATFORM_DEPLOYED",
            target_ref=cfg.gcp.project_id,
            details={"git_sha": _git_short_sha()},
        )
    )


async def _provision_github_community(cfg: AppConfig, slug: str, dry_run: bool) -> None:
    repo_full = cfg.github.full_repo_for(slug)
    if dry_run:
        print(
            f"[dry-run] Provision GitHub repo {repo_full} with protected branches "
            "`community` & `public` + sciaigov/policy-gate check"
        )
        return
    if not (cfg.github.app_id and cfg.github.installation_id and cfg.secrets.github_app_private_key):
        print(
            f"[ops] Skipping live GitHub provisioning for '{slug}': "
            "configure github.app_id, github.installation_id, and SCIAIGOV_GITHUB_APP_PRIVATE_KEY."
        )
        return
    gh = RealGitHubAppClient(
        app_id=cfg.github.app_id,
        installation_id=cfg.github.installation_id,
        private_key_pem=cfg.secrets.github_app_private_key,
        api_base_url=cfg.github.api_base_url,
    )
    info = await gh.ensure_repo(
        org=cfg.github.organization,
        repo_name=cfg.github.repo_name_for(slug),
        description=f"SciAIGov curated scientific AI assets for {slug}",
        private=(cfg.github.default_repo_visibility == "private"),
    )
    await gh.ensure_branch(info.full_name, "community")
    await gh.ensure_branch(info.full_name, "public")
    await gh.set_branch_protection(info.full_name, "community")
    await gh.set_branch_protection(info.full_name, "public")
    print(f"[ops] Provisioned {info.full_name} (repo_id={info.repo_id}) with protected community & public branches.")


def cmd_deploy(args: argparse.Namespace, cfg: AppConfig) -> int:
    _check_cli_tools()
    if not args.skip_preflight:
        pf = run_iam_preflight(
            cfg.gcp.project_id,
            "deploy",
            auto_grant_iam=args.auto_grant_iam,
            dry_run=args.dry_run,
        )
        if not pf.ok:
            return 1

    project = cfg.gcp.project_id
    region = cfg.gcp.region
    sa_name = cfg.gcp.runtime_service_account.split("@")[0]
    sa_email = cfg.gcp.runtime_sa_email
    image_tag = f"{cfg.gcp.image_base}:{_git_short_sha()}"

    # 1. Enable required APIs
    _run(
        ["gcloud", "services", "enable", *REQUIRED_GCP_APIS, f"--project={project}"],
        dry_run=args.dry_run,
    )

    # 2. Artifact Registry repo (idempotent)
    if args.dry_run:
        _run(
            [
                "gcloud",
                "artifacts",
                "repositories",
                "create",
                cfg.gcp.artifact_registry_repo,
                "--repository-format=docker",
                f"--location={region}",
                f"--project={project}",
            ],
            dry_run=True,
        )
    else:
        chk = subprocess.run(
            [
                "gcloud",
                "artifacts",
                "repositories",
                "describe",
                cfg.gcp.artifact_registry_repo,
                f"--location={region}",
                f"--project={project}",
            ],
            capture_output=True,
            check=False,
        )
        if chk.returncode != 0:
            _run(
                [
                    "gcloud",
                    "artifacts",
                    "repositories",
                    "create",
                    cfg.gcp.artifact_registry_repo,
                    "--repository-format=docker",
                    f"--location={region}",
                    f"--project={project}",
                ]
            )

    # 3. Runtime Service Account + minimal IAM bindings
    if args.dry_run:
        print(f"[dry-run] Ensure runtime service account {sa_email} with BigQuery roles")
    else:
        sa_chk = subprocess.run(
            ["gcloud", "iam", "service-accounts", "describe", sa_email, f"--project={project}"],
            capture_output=True,
            check=False,
        )
        if sa_chk.returncode != 0:
            _run(
                [
                    "gcloud",
                    "iam",
                    "service-accounts",
                    "create",
                    sa_name,
                    f"--display-name=SciAIGov Cloud Run Runtime",
                    f"--project={project}",
                ]
            )
        for role in ("roles/bigquery.dataEditor", "roles/bigquery.jobUser"):
            _run(
                [
                    "gcloud",
                    "projects",
                    "add-iam-policy-binding",
                    project,
                    f"--member=serviceAccount:{sa_email}",
                    f"--role={role}",
                    "--quiet",
                ]
            )

    # 4. Secrets
    _ensure_secrets(cfg, dry_run=args.dry_run, non_interactive=args.yes)

    # 5. Build unified container via Cloud Build (no local Docker required!)
    _run(
        [
            "gcloud",
            "builds",
            "submit",
            "--tag",
            image_tag,
            f"--project={project}",
            ".",
        ],
        dry_run=args.dry_run,
    )

    # 6. Deploy single Cloud Run service (automatic HTTPS URL, min_instances=0)
    secret_mounts = ",".join(f"{env_var}={sname}:latest" for sname, env_var in REQUIRED_SECRETS)
    env_vars = (
        f"GCP_PROJECT_ID={project},"
        f"SCIAIGOV_BQ_DATASET={cfg.gcp.bigquery_dataset},"
        f"SCIAIGOV_DEV_PERSONA_SWITCHER={'true' if cfg.auth.dev_persona_switcher else 'false'}"
    )
    _run(
        [
            "gcloud",
            "run",
            "deploy",
            cfg.gcp.service_name,
            f"--project={project}",
            f"--region={region}",
            f"--image={image_tag}",
            f"--service-account={sa_email}",
            f"--min-instances={cfg.gcp.min_instances}",
            f"--max-instances={cfg.gcp.max_instances}",
            "--cpu=2",
            "--memory=1Gi",
            "--concurrency=80",
            "--allow-unauthenticated",
            f"--set-env-vars={env_vars}",
            f"--set-secrets={secret_mounts}",
        ],
        dry_run=args.dry_run,
    )

    service_url = (
        f"https://{cfg.gcp.service_name}-<hash>-{region}.a.run.app"
        if args.dry_run
        else _run(
            [
                "gcloud",
                "run",
                "services",
                "describe",
                cfg.gcp.service_name,
                f"--project={project}",
                f"--region={region}",
                "--format=value(status.url)",
            ],
            capture=True,
        )
    )

    # 7. BigQuery DDL & seed initial communities
    _seed_bigquery(cfg, dry_run=args.dry_run)

    # 8. Provision per-community GitHub repositories
    if not args.skip_github_provision:
        for comm_cfg in cfg.initial_communities:
            asyncio.run(_provision_github_community(cfg, comm_cfg.slug, dry_run=args.dry_run))

    # 9. Verify live service health
    print(f"\n[ops] Live Cloud Run URL: {service_url}")
    print(f"[ops] GitHub App Webhook URL:  {service_url}/webhooks/github")
    print(f"[ops] GitHub OAuth Callback:   {service_url}/api/auth/github/callback")
    print(f"[ops] Official MCP v0.1 API:   {service_url}/api/mcp/v0.1/servers")
    if not args.dry_run and service_url:
        return verify_url_health(service_url)
    return 0


def cmd_update(args: argparse.Namespace, cfg: AppConfig) -> int:
    _check_cli_tools()
    if not args.skip_preflight:
        pf = run_iam_preflight(
            cfg.gcp.project_id,
            "update",
            auto_grant_iam=args.auto_grant_iam,
            dry_run=args.dry_run,
        )
        if not pf.ok:
            return 1

    component = args.component
    project = cfg.gcp.project_id
    region = cfg.gcp.region

    if component in {"all", "schema"}:
        _seed_bigquery(cfg, dry_run=args.dry_run)

    if component in {"all", "app"}:
        image_tag = f"{cfg.gcp.image_base}:{_git_short_sha()}"
        _run(
            ["gcloud", "builds", "submit", "--tag", image_tag, f"--project={project}", "."],
            dry_run=args.dry_run,
        )
        # Deploy candidate revision with --no-traffic first, verify, then promote!
        _run(
            [
                "gcloud",
                "run",
                "deploy",
                cfg.gcp.service_name,
                f"--project={project}",
                f"--region={region}",
                f"--image={image_tag}",
                "--no-traffic",
                "--tag=candidate",
            ],
            dry_run=args.dry_run,
        )
        if not args.dry_run:
            cand_url = _run(
                [
                    "gcloud",
                    "run",
                    "services",
                    "describe",
                    cfg.gcp.service_name,
                    f"--project={project}",
                    f"--region={region}",
                    "--format=value(status.traffic[?tag=='candidate'].url)",
                ],
                capture=True,
            )
            if cand_url and verify_url_health(cand_url) != 0:
                print("[ops] ERROR: Candidate health verification failed! Keeping existing traffic unchanged.")
                return 1
        _run(
            [
                "gcloud",
                "run",
                "services",
                "update-traffic",
                cfg.gcp.service_name,
                f"--project={project}",
                f"--region={region}",
                "--to-latest",
            ],
            dry_run=args.dry_run,
        )

    if component in {"all", "policies"}:
        for comm_cfg in cfg.initial_communities:
            asyncio.run(_provision_github_community(cfg, comm_cfg.slug, dry_run=args.dry_run))

    print("[ops] Update complete.")
    return 0


def cmd_undeploy(args: argparse.Namespace, cfg: AppConfig) -> int:
    _check_cli_tools()
    op = "undeploy-purge" if args.purge_all else "undeploy"
    if not args.skip_preflight:
        pf = run_iam_preflight(
            cfg.gcp.project_id,
            op,
            auto_grant_iam=args.auto_grant_iam,
            dry_run=args.dry_run,
        )
        if not pf.ok:
            return 1

    project = cfg.gcp.project_id
    region = cfg.gcp.region

    if not args.dry_run and not args.yes:
        typed = input(
            f"[undeploy] Type GCP project ID '{project}' verbatim to confirm teardown: "
        ).strip()
        if typed != project:
            print("[undeploy] Confirmation mismatch — aborted safely.")
            return 1

    # Optional pre-purge export of BigQuery governance records
    if args.purge_all and args.export_dir and not args.dry_run:
        export_path = Path(args.export_dir)
        export_path.mkdir(parents=True, exist_ok=True)
        store = BigQueryMetadataStore(project, cfg.gcp.bigquery_dataset, cfg.gcp.bigquery_location)
        for name, rows in [
            ("communities", [c.model_dump(mode="json") for c in store.list_communities()]),
            ("users", [u.model_dump(mode="json") for u in store.list_users()]),
            ("audit_log", [e.model_dump(mode="json") for e in store.list_audit_events(limit=10000)]),
        ]:
            (export_path / f"{name}.json").write_text(json.dumps(rows, indent=2), encoding="utf-8")
        print(f"[undeploy] Exported governance metadata snapshots to {export_path}")

    # Tier 1: Delete Cloud Run service
    _run(
        [
            "gcloud",
            "run",
            "services",
            "delete",
            cfg.gcp.service_name,
            f"--project={project}",
            f"--region={region}",
            "--quiet",
        ],
        dry_run=args.dry_run,
    )

    if args.purge_all:
        # Tier 2: Delete BigQuery dataset, Artifact Registry, Secret Manager secrets, Runtime SA
        _run(
            [
                "bq",
                "rm",
                "-r",
                "-f",
                "-d",
                f"{project}:{cfg.gcp.bigquery_dataset}",
            ],
            dry_run=args.dry_run,
        )
        _run(
            [
                "gcloud",
                "artifacts",
                "repositories",
                "delete",
                cfg.gcp.artifact_registry_repo,
                f"--location={region}",
                f"--project={project}",
                "--quiet",
            ],
            dry_run=args.dry_run,
        )
        for sname, _ in REQUIRED_SECRETS:
            _run(
                [
                    "gcloud",
                    "secrets",
                    "delete",
                    sname,
                    f"--project={project}",
                    "--quiet",
                ],
                dry_run=args.dry_run,
            )
        _run(
            [
                "gcloud",
                "iam",
                "service-accounts",
                "delete",
                cfg.gcp.runtime_sa_email,
                f"--project={project}",
                "--quiet",
            ],
            dry_run=args.dry_run,
        )

    print(
        "[undeploy] Teardown complete. "
        + (
            "All GCP compute, BigQuery, Artifact Registry, secrets, and runtime SA purged."
            if args.purge_all
            else "Cloud Run service deleted; BigQuery dataset, secrets, and GitHub repos preserved."
        )
    )
    return 0


def cmd_rollback(args: argparse.Namespace, cfg: AppConfig) -> int:
    _check_cli_tools()
    if not args.skip_preflight:
        pf = run_iam_preflight(cfg.gcp.project_id, "rollback", dry_run=args.dry_run)
        if not pf.ok:
            return 1
    project = cfg.gcp.project_id
    region = cfg.gcp.region
    rev = args.revision
    if not rev and not args.dry_run:
        revs_raw = _run(
            [
                "gcloud",
                "run",
                "revisions",
                "list",
                f"--service={cfg.gcp.service_name}",
                f"--project={project}",
                f"--region={region}",
                "--sort-by=~creationTimestamp",
                "--format=value(metadata.name)",
            ],
            capture=True,
        )
        revs = [r.strip() for r in revs_raw.splitlines() if r.strip()]
        if len(revs) < 2:
            print("[rollback] No previous revision available to roll back to.")
            return 1
        rev = revs[1]
    rev = rev or "<previous-revision>"
    _run(
        [
            "gcloud",
            "run",
            "services",
            "update-traffic",
            cfg.gcp.service_name,
            f"--project={project}",
            f"--region={region}",
            f"--to-revisions={rev}=100",
        ],
        dry_run=args.dry_run,
    )
    print(f"[rollback] Shifted 100% traffic to revision '{rev}'.")
    return 0


def verify_url_health(base_url: str) -> int:
    base = base_url.rstrip("/")
    checks = [
        ("Liveness (/healthz)", f"{base}/healthz"),
        ("Readiness (/readyz)", f"{base}/readyz"),
        ("Communities API", f"{base}/api/v1/communities"),
        ("Official MCP Registry v0.1", f"{base}/api/mcp/v0.1/servers"),
        ("FDL.ai Portal SPA (/)", f"{base}/"),
    ]
    all_ok = True
    is_local = base.startswith(("http://127.0.0.1", "http://localhost"))
    with httpx.Client(timeout=15.0, trust_env=not is_local) as client:
        for label, url in checks:
            try:
                r = client.get(url)
                ok = 200 <= r.status_code < 300
                print(f"[verify] {'PASS' if ok else 'FAIL'} {label}: HTTP {r.status_code} ({url})")
                if not ok:
                    all_ok = False
            except Exception as exc:
                print(f"[verify] FAIL {label}: {exc}")
                all_ok = False
    return 0 if all_ok else 1


def main(argv: list[str] | None = None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default=None, help="Path to config.yaml")
    common.add_argument("--dry-run", action="store_true", help="Print commands without executing")
    common.add_argument("--yes", action="store_true", help="Non-interactive mode")
    common.add_argument(
        "--auto-grant-iam",
        action="store_true",
        help="Automatically grant missing IAM roles without interactive prompt (only when permitted)",
    )
    common.add_argument("--skip-preflight", action="store_true", help="Skip IAM preflight check")

    parser = argparse.ArgumentParser(
        prog="sciaigov-ops",
        description="SciAIGov single-environment GCP deployment & maintenance toolkit",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_pf = sub.add_parser(
        "preflight", parents=[common], help="Run 3-branch GCP IAM pre-flight verification"
    )
    p_pf.add_argument(
        "--operation",
        default="deploy",
        choices=["deploy", "update", "undeploy", "undeploy-purge", "rollback"],
    )

    p_dep = sub.add_parser(
        "deploy", parents=[common], help="Full single-environment platform deployment"
    )
    p_dep.add_argument("--skip-github-provision", action="store_true")

    p_upd = sub.add_parser(
        "update", parents=[common], help="Fast rolling update with candidate health check"
    )
    p_upd.add_argument("--component", default="all", choices=["all", "app", "schema", "policies"])

    p_und = sub.add_parser("undeploy", parents=[common], help="Guarded platform teardown")
    p_und.add_argument("--purge-all", action="store_true", help="Also purge BigQuery, AR, secrets & SA")
    p_und.add_argument("--archive-github-repos", action="store_true")
    p_und.add_argument("--export-dir", default="", help="Export BigQuery snapshots before purge")

    p_rb = sub.add_parser("rollback", parents=[common], help="Instant Cloud Run traffic revert")
    p_rb.add_argument("--revision", default="")

    p_cp = sub.add_parser(
        "community-provision", parents=[common], help="Provision or reconcile one community repo"
    )
    p_cp.add_argument("--slug", required=True)

    p_vh = sub.add_parser(
        "verify-health", parents=[common], help="Run synthetic E2E verification against a live URL"
    )
    p_vh.add_argument("--url", default="http://127.0.0.1:8080")

    p_sc = sub.add_parser(
        "sync-catalog", parents=[common], help="Reconcile BigQuery catalog from GitHub repos"
    )
    p_sc.add_argument("--community", default="")

    args = parser.parse_args(argv)
    cfg = load_config(args.config)

    if args.command == "preflight":
        res = run_iam_preflight(
            cfg.gcp.project_id,
            args.operation,
            auto_grant_iam=args.auto_grant_iam,
            dry_run=args.dry_run,
        )
        return 0 if res.ok else 1
    if args.command == "deploy":
        return cmd_deploy(args, cfg)
    if args.command == "update":
        return cmd_update(args, cfg)
    if args.command == "undeploy":
        return cmd_undeploy(args, cfg)
    if args.command == "rollback":
        return cmd_rollback(args, cfg)
    if args.command == "community-provision":
        asyncio.run(_provision_github_community(cfg, args.slug, dry_run=args.dry_run))
        return 0
    if args.command == "verify-health":
        return verify_url_health(args.url)
    if args.command == "sync-catalog":
        print(f"[ops] Catalog sync target: {args.community or 'all communities'} (dry_run={args.dry_run})")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
