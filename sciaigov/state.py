"""Application state container wiring config, MetadataStore, GitHubClient, and services."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from fastapi import Request

from sciaigov.cache import TTLMemoryCache
from sciaigov.config import AppConfig
from sciaigov.gitops import (
    GitHubClient,
    LifecycleService,
    PolicyGateEngine,
    WebhookHandler,
)
from sciaigov.store.protocol import MetadataStore


@dataclass
class AppState:
    config: AppConfig
    store: MetadataStore
    github: GitHubClient
    policy_gate: PolicyGateEngine
    lifecycle: LifecycleService
    webhooks: WebhookHandler
    artifact_cache: TTLMemoryCache[str, Any] = field(
        default_factory=lambda: TTLMemoryCache(maxsize=512, ttl=60.0)
    )

    def evict_asset_cache(self, community_slug: str, kind: str, asset_id: str) -> None:
        self.artifact_cache.delete_prefix(f"{community_slug}/{kind}/{asset_id}@")
        self.artifact_cache.delete_prefix(f"index:{community_slug}:")


def get_state(request: Request) -> AppState:
    return request.app.state.sciaigov
