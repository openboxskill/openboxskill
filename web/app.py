"""FastAPI application assembly for the local Bigbox console."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from attachments.store import AttachmentStore
from capabilities.manager import CapabilityManager
from config.settings import Settings, get_settings
from core.green_bottle import GreenBottleService
from core.projects import ProjectCatalog
from web.auth import generate_session_token, valid_bearer_token, valid_index_token
from web.dependencies import AppServices
from web.routes import (
    create_assets_router,
    create_chat_router,
    create_config_router,
    create_green_bottle_router,
    create_mobile_router,
)
from web.runtime import RunRegistry, RuntimeContainer

STATIC_DIR = Path(__file__).parent / "static"


def create_app(
    settings: Settings | None = None,
    env_path: str | Path = ".env",
    capability_manager: CapabilityManager | None = None,
    *,
    auth_token: str | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    capability_manager = capability_manager or CapabilityManager(
        runtime_workspace=settings.resolved_agent_workspace
    )
    run_registry = RunRegistry()
    container = RuntimeContainer(
        settings,
        run_registry,
        capability_manager=capability_manager,
    )
    green_bottle = GreenBottleService(settings)
    services = AppServices(
        settings=settings,
        env_path=Path(env_path),
        container=container,
        attachment_store=AttachmentStore(settings.bigbox_memory_dir / "uploads"),
        capability_manager=capability_manager,
        project_catalog=ProjectCatalog(
            capability_manager.snapshot()["permissions"]["roots"], settings.resolved_agent_workspace
        ),
        run_registry=run_registry,
        green_bottle=green_bottle,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.container = container
        await container.start()
        try:
            yield
        finally:
            await container.shutdown()

    app = FastAPI(
        title="Bigbox AI Console",
        version=settings.app_version,
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.active_runs = services.run_registry.runs
    app.state.active_runs_lock = services.run_registry.lock
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.middleware("http")
    async def require_local_session_token(request: Request, call_next):
        if request.url.path.startswith("/api/"):
            has_active_runs = bool(container.diagnostics()["active_leases"])
            if green_bottle.expire_boost(active_runs=has_active_runs):
                await container.reset(reason="green_bottle_boost_expired")
        if auth_token is None:
            return await call_next(request)
        path = request.url.path
        if path == "/":
            supplied = request.query_params.get("token")
            if supplied is not None and not valid_index_token(request, auth_token):
                return JSONResponse(
                    status_code=401, content={"detail": "Missing or invalid local session token"}
                )
            return await call_next(request)
        if not path.startswith("/api/") or path == "/api/health":
            return await call_next(request)
        if not valid_bearer_token(request, auth_token):
            return JSONResponse(
                status_code=401, content={"detail": "Missing or invalid local session token"}
            )
        return await call_next(request)

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    app.include_router(create_assets_router(services))
    app.include_router(create_config_router(services))
    app.include_router(create_green_bottle_router(services))
    app.include_router(create_chat_router(services))
    app.include_router(create_mobile_router(services))
    return app


_global_settings = get_settings()
_global_auth_token = generate_session_token() if _global_settings.web_auth_enabled else None
app = create_app(_global_settings, auth_token=_global_auth_token)
