"""Typed configuration loader for SciAIGov (config.yaml + environment / secrets)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field


class GcpConfig(BaseModel):
    project_id: str = "local-sciaigov"
    region: str = "us-central1"
    service_name: str = "sciaigov"
    artifact_registry_repo: str = "sciaigov"
    bigquery_dataset: str = "sciaigov"
    bigquery_location: str = "US"
    runtime_service_account: str = "sa-sciaigov"
    min_instances: int = Field(default=0, ge=0)
    max_instances: int = Field(default=5, ge=1)

    @property
    def runtime_sa_email(self) -> str:
        if "@" in self.runtime_service_account:
            return self.runtime_service_account
        return f"{self.runtime_service_account}@{self.project_id}.iam.gserviceaccount.com"

    @property
    def image_base(self) -> str:
        return (
            f"{self.region}-docker.pkg.dev/{self.project_id}/"
            f"{self.artifact_registry_repo}/{self.service_name}"
        )


class GitHubConfig(BaseModel):
    organization: str = "fdl-sciaigov"
    repo_prefix: str = "sciaigov-"
    default_repo_visibility: Literal["private", "public"] = "private"
    app_id: str = ""
    client_id: str = ""
    installation_id: str = ""
    api_base_url: str = "https://api.github.com"

    def repo_name_for(self, community_slug: str) -> str:
        return f"{self.repo_prefix}{community_slug}"

    def full_repo_for(self, community_slug: str) -> str:
        return f"{self.organization}/{self.repo_name_for(community_slug)}"


class AuthConfig(BaseModel):
    bootstrap_admin_github: str = "admin"
    dev_persona_switcher: bool = False
    session_cookie_name: str = "sciaigov_session"
    session_ttl_seconds: int = 86400 * 7


class ValidationConfig(BaseModel):
    enable_sandbox_cloud_build: bool = False
    max_file_size_bytes: int = 5 * 1024 * 1024
    remote_probe_timeout_seconds: float = 5.0


class PlatformPolicyFloorConfig(BaseModel):
    allow_fast_track_public: bool = True
    min_peer_approvals: dict[str, int] = Field(
        default_factory=lambda: {
            "UNDER_DEVELOPMENT->DRAFT": 0,
            "DRAFT->UNDER_REVIEW": 0,
            "UNDER_REVIEW->COMMUNITY": 1,
            "UNDER_REVIEW->PUBLIC": 2,
            "COMMUNITY->PUBLIC": 2,
            "DEPRECATED->COMMUNITY": 1,
            "DEPRECATED->PUBLIC": 2,
        }
    )


class InitialCommunityConfig(BaseModel):
    slug: str = Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", max_length=64)
    name: str
    description: str = ""
    accent_color: str = "#00D1FF"
    default_review_quorums: dict[str, int] = Field(
        default_factory=lambda: {
            "UNDER_REVIEW->COMMUNITY": 3,
            "UNDER_REVIEW->PUBLIC": 3,
            "COMMUNITY->PUBLIC": 3,
            "DEPRECATED->COMMUNITY": 3,
            "DEPRECATED->PUBLIC": 3,
        }
    )


class AppSecrets(BaseModel):
    """Runtime secrets loaded exclusively from environment variables (mounted via Secret Manager)."""

    github_app_private_key: str = ""
    github_app_client_secret: str = ""
    github_webhook_secret: str = ""
    session_secret: str = "dev-insecure-session-secret-change-in-gcp"


class AppConfig(BaseModel):
    gcp: GcpConfig = Field(default_factory=GcpConfig)
    github: GitHubConfig = Field(default_factory=GitHubConfig)
    auth: AuthConfig = Field(default_factory=AuthConfig)
    validation: ValidationConfig = Field(default_factory=ValidationConfig)
    platform_policy_floor: PlatformPolicyFloorConfig = Field(
        default_factory=PlatformPolicyFloorConfig
    )
    initial_communities: list[InitialCommunityConfig] = Field(
        default_factory=lambda: [
            InitialCommunityConfig(
                slug="helio-physics",
                name="Heliophysics",
                description=(
                    "Solar physics, space weather, CME forecasting, and magnetosphere AI assets."
                ),
                accent_color="#FFB020",
            ),
            InitialCommunityConfig(
                slug="lunar-mission-planning",
                name="Lunar Mission Planning",
                description=(
                    "Lunar PSR mapping, trajectory/traverse planning, and autonomous mission "
                    "AI assets."
                ),
                accent_color="#00D1FF",
            ),
        ]
    )
    mock_mode: bool = False
    public_base_url: str = ""
    secrets: AppSecrets = Field(default_factory=AppSecrets)


def load_config(config_path: str | Path | None = None) -> AppConfig:
    """Load AppConfig from YAML file with environment variable overrides."""
    raw_data: dict = {}
    candidate = config_path or os.getenv("SCIAIGOV_CONFIG")
    if candidate:
        path = Path(candidate)
        if path.exists():
            raw_data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    else:
        for default_name in ("config.yaml", "config.yaml.example"):
            default_path = Path(default_name)
            if default_path.exists():
                raw_data = yaml.safe_load(default_path.read_text(encoding="utf-8")) or {}
                break

    cfg = AppConfig.model_validate(raw_data)

    # Runtime environment overrides
    if os.getenv("SCIAIGOV_MOCK_MODE", "").lower() in {"1", "true", "yes"}:
        cfg.mock_mode = True
    if os.getenv("SCIAIGOV_DEV_PERSONA_SWITCHER", "").lower() in {"1", "true", "yes"}:
        cfg.auth.dev_persona_switcher = True
    if base_url := os.getenv("SCIAIGOV_PUBLIC_BASE_URL"):
        cfg.public_base_url = base_url.rstrip("/")
    if project_id := os.getenv("GCP_PROJECT_ID"):
        cfg.gcp.project_id = project_id
    if dataset := os.getenv("SCIAIGOV_BQ_DATASET"):
        cfg.gcp.bigquery_dataset = dataset

    # Secrets strictly from env (Cloud Run mounts Secret Manager versions as env vars)
    cfg.secrets = AppSecrets(
        github_app_private_key=os.getenv("SCIAIGOV_GITHUB_APP_PRIVATE_KEY", ""),
        github_app_client_secret=os.getenv("SCIAIGOV_GITHUB_APP_CLIENT_SECRET", ""),
        github_webhook_secret=os.getenv("SCIAIGOV_GITHUB_WEBHOOK_SECRET", ""),
        session_secret=os.getenv(
            "SCIAIGOV_SESSION_SECRET",
            "dev-insecure-session-secret-change-in-gcp",
        ),
    )
    return cfg
