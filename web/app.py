"""FastAPI application assembly for the local Bigbox console."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from attachments.store import AttachmentStore
from capabilities.manager import CapabilityManager
from capabilities.org_remote import build_org_remote_transport
from config.settings import Settings, get_settings
from context.message_queue import MessageQueue
from core.automation_wake import WindowsAutomationWake
from core.green_bottle import GreenBottleService
from core.guidance_sync import GuidanceSyncService
from core.model_runtime import ModelCapabilityMonitor
from core.project_guidance import ProjectGuidanceLoader
from core.project_identities import ProjectIdentityStore
from core.project_profiles import ProjectProfileStore
from core.projects import ProjectCatalog
from web import routes
from web.auth import generate_session_token
from web.dependencies import AppServices
from web.middleware import install_http_middleware
from web.runtime import RunRegistry, RuntimeContainer

STATIC_DIR = Path(__file__).parent / "static"
def create_app(
    settings: Settings | None = None,
    env_path: str | Path = ".env",
    capability_manager: CapabilityManager | None = None,
    *,
    auth_token: str | None = None,
    background_workers: bool = True,
) -> FastAPI:
    settings = settings or get_settings()
    capability_manager = capability_manager or CapabilityManager(
        runtime_workspace=settings.resolved_agent_workspace,
        admin_policy_path=settings.managed_permission_policy_path,
        managed_hook_config_paths=(
            [settings.managed_hook_config_path]
            if settings.managed_hook_config_path is not None else None
        ),
        org_audit_transport=build_org_remote_transport(settings),
    )
    run_registry, message_queue = RunRegistry(), MessageQueue()
    project_profiles = ProjectProfileStore(settings.bigbox_memory_dir / "project_profiles.sqlite")
    guidance_loader = ProjectGuidanceLoader()
    model_monitor = ModelCapabilityMonitor(settings.bigbox_memory_dir / "model_probes.sqlite")
    project_identities = ProjectIdentityStore(settings.bigbox_memory_dir / "project_identities.sqlite")
    capability_manager.org_host_id = capability_manager.org_host_id or project_identities.host_id()
    guidance_sync = GuidanceSyncService(
        settings.bigbox_memory_dir / "guidance_sync.sqlite",
        identities=project_identities, profiles=project_profiles,
    )
    automation_wake = WindowsAutomationWake(settings.resolved_agent_workspace)
    container = RuntimeContainer(
        settings,
        run_registry,
        capability_manager=capability_manager,
        message_queue=message_queue,
        project_profiles=project_profiles,
        guidance_loader=guidance_loader,
        automation_wake=automation_wake,
    )
    green_bottle = GreenBottleService(settings)
    services = AppServices(
        settings=settings,
        env_path=Path(env_path),
        container=container,
        attachment_store=AttachmentStore(settings.bigbox_memory_dir / "uploads"),
        capability_manager=capability_manager,
        project_catalog=ProjectCatalog(
            [
                *capability_manager.snapshot()["permissions"]["roots"],
                settings.resolved_managed_worktree_root,
            ],
            settings.resolved_agent_workspace, identity_store=project_identities,
        ),
        run_registry=run_registry,
        green_bottle=green_bottle,
        message_queue=message_queue,
        project_profiles=project_profiles,
        guidance_loader=guidance_loader,
        guidance_sync=guidance_sync,
        model_monitor=model_monitor,
        automation_wake=automation_wake,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.container = container
        await container.start(background_workers=background_workers)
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
    app.state.message_queue = message_queue
    app.state.automation_wake = services.automation_wake
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    install_http_middleware(app, container, green_bottle, auth_token)

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    app.include_router(routes.create_assets_router(services))
    app.include_router(routes.create_hooks_router(services))
    app.include_router(routes.create_project_guidance_router(services))
    app.include_router(routes.create_project_bindings_router(services))
    app.include_router(routes.create_guidance_sync_router(services))
    app.include_router(routes.create_automations_router(services))
    app.include_router(routes.create_config_router(services))
    app.include_router(routes.create_green_bottle_router(services))
    app.include_router(routes.create_interactions_router(services))
    app.include_router(routes.create_interaction_drivers_router(services))
    app.include_router(routes.create_goals_router(services))
    app.include_router(routes.create_chat_router(services))
    app.include_router(routes.create_message_actions_router(services))
    app.include_router(routes.create_memory_router(services))
    app.include_router(routes.create_run_control_router(services))
    app.include_router(routes.create_sessions_router(services))
    app.include_router(routes.create_subagents_router(services))
    app.include_router(routes.create_worktrees_router(services))
    app.include_router(routes.create_worktree_conflicts_router(services))
    app.include_router(routes.create_task_permissions_router(services))
    app.include_router(routes.create_usage_router(services))
    app.include_router(routes.create_mobile_router(services))
    app.include_router(routes.create_org_policy_router(services))
    return app
_global_settings = get_settings()
_global_auth_token = generate_session_token() if _global_settings.web_auth_enabled else None
app = create_app(_global_settings, auth_token=_global_auth_token)
app.state.local_auth_token = _global_auth_token
