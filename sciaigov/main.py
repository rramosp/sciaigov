"""FastAPI application entrypoint mounting Portal API, MCP v0.1, Artifact Gateway, Webhooks & SPA."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from sciaigov import __version__
from sciaigov.api import auth_router, mcp_router, portal_router
from sciaigov.config import AppConfig, load_config
from sciaigov.gateway import router as gateway_router
from sciaigov.gitops import (
    GitHubClient,
    LifecycleService,
    MockGitHubClient,
    PolicyGateEngine,
    RealGitHubAppClient,
    WebhookHandler,
    seed_mock_github_repos,
    verify_github_signature,
)
from sciaigov.state import AppState
from sciaigov.store import BigQueryMetadataStore, InMemoryMetadataStore, seed_demo_data
from sciaigov.store.protocol import MetadataStore

logger = logging.getLogger("sciaigov")


def build_runtime_state(
    config: AppConfig,
    store: MetadataStore | None = None,
    github: GitHubClient | None = None,
) -> AppState:
    if store is None:
        if config.mock_mode:
            mem = InMemoryMetadataStore()
            seed_demo_data(mem, config)
            store = mem
        else:
            store = BigQueryMetadataStore(
                project_id=config.gcp.project_id,
                dataset_id=config.gcp.bigquery_dataset,
                location=config.gcp.bigquery_location,
            )

    if github is None:
        if config.mock_mode:
            github = MockGitHubClient()
        else:
            github = RealGitHubAppClient(
                app_id=config.github.app_id,
                installation_id=config.github.installation_id,
                private_key_pem=config.secrets.github_app_private_key,
                api_base_url=config.github.api_base_url,
            )

    gate = PolicyGateEngine(
        store=store,
        github=github,
        max_file_size_bytes=config.validation.max_file_size_bytes,
    )
    lifecycle = LifecycleService(store=store, github=github, policy_gate=gate)

    app_state = AppState(
        config=config,
        store=store,
        github=github,
        policy_gate=gate,
        lifecycle=lifecycle,
        webhooks=WebhookHandler(store=store, github=github, policy_gate=gate),
    )
    app_state.webhooks.on_cache_evict = app_state.evict_asset_cache
    return app_state


def create_app(
    config: AppConfig | None = None,
    store: MetadataStore | None = None,
    github: GitHubClient | None = None,
    web_dist_dir: Path | None = None,
) -> FastAPI:
    cfg = config or load_config()
    needs_mock_seed = cfg.mock_mode and store is None and github is None
    runtime_state = build_runtime_state(cfg, store=store, github=github)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if needs_mock_seed and isinstance(runtime_state.github, MockGitHubClient) and isinstance(
            runtime_state.store, InMemoryMetadataStore
        ):
            await seed_mock_github_repos(runtime_state.github, runtime_state.store, cfg)
        yield

    app = FastAPI(
        title="SciAIGov — Scientific AI Asset Governance Portal",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.sciaigov = runtime_state

    @app.middleware("http")
    async def correlation_id_middleware(request: Request, call_next: Any) -> Any:
        corr_id = request.headers.get("x-correlation-id") or uuid.uuid4().hex[:16]
        response = await call_next(request)
        response.headers["X-Correlation-ID"] = corr_id
        return response

    # Health & Readiness Probes
    @app.get("/healthz", tags=["System"])
    async def healthz() -> dict[str, Any]:
        return {"status": "ok", "version": __version__, "mock_mode": cfg.mock_mode}

    @app.get("/readyz", tags=["System"])
    async def readyz() -> JSONResponse:
        bq_ok = await asyncio.to_thread(runtime_state.store.ping)
        gh_ok = cfg.mock_mode or bool(
            cfg.github.app_id and cfg.secrets.github_app_private_key
        )
        ready = bq_ok and gh_ok
        return JSONResponse(
            status_code=200 if ready else 503,
            content={
                "ready": ready,
                "store_ok": bq_ok,
                "github_configured": gh_ok,
                "version": __version__,
            },
        )

    # GitHub Webhook Endpoint (HMAC-SHA256 verified)
    @app.post("/webhooks/github", tags=["Webhooks"])
    async def github_webhook(request: Request) -> dict[str, Any]:
        raw_body = await request.body()
        sig = request.headers.get("x-hub-signature-256", "")
        if not verify_github_signature(raw_body, sig, cfg.secrets.github_webhook_secret):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid GitHub webhook signature",
            )
        event_type = request.headers.get("x-github-event", "ping")
        if event_type == "ping":
            return {"status": "pong"}
        payload = json.loads(raw_body.decode("utf-8"))
        return await runtime_state.webhooks.handle_event(event_type, payload)

    # Mount domain routers
    app.include_router(auth_router)
    app.include_router(mcp_router)
    app.include_router(portal_router)
    app.include_router(gateway_router)

    # Serve FDL.ai SPA static assets when present (single-origin Cloud Run)
    # Assets live under /_app so they never collide with /assets/{community}/...
    repo_root = Path(__file__).resolve().parent.parent
    dist_path = web_dist_dir or (
        repo_root / "web" / "dist"
        if (repo_root / "web" / "dist" / "index.html").exists()
        else repo_root / "web"
    )
    if dist_path.exists() and (dist_path / "index.html").exists():
        app_assets_dir = dist_path / "_app"
        if app_assets_dir.exists():
            app.mount("/_app", StaticFiles(directory=str(app_assets_dir)), name="spa-assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        async def serve_spa(full_path: str) -> FileResponse:
            if full_path.startswith(("api/", "assets/", "webhooks/")):
                raise HTTPException(status_code=404, detail="Not found")
            candidate = (dist_path / full_path).resolve()
            if full_path and candidate.is_file() and dist_path.resolve() in candidate.parents:
                return FileResponse(str(candidate))
            return FileResponse(str(dist_path / "index.html"))

    return app


app = create_app()
