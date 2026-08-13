"""Built-in Browser/Computer driver and page-session routes.

Driver install/uninstall is always an explicit user action against a fixed,
configured package source; sessions expose restricted metadata only and resume
under a fresh run context so stale evidence never authorizes new actions.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query

from core.interaction_drivers import (
    DriverInstallError,
    DriverInstallManager,
    computer_use_status,
)
from core.interaction_sessions import InteractionSessionStore, SessionError
from web.dependencies import AppServices
from web.schemas import (
    DriverInstallRequest,
    InteractionSessionCreateRequest,
    InteractionSessionResumeRequest,
)


def create_interaction_drivers_router(services: AppServices) -> APIRouter:
    settings = services.settings
    memory = settings.bigbox_memory_dir
    profiles_root = memory / "interaction_profiles"
    manager = DriverInstallManager(
        memory / "interaction_drivers.sqlite",
        install_root=memory / "drivers",
        profile_root=profiles_root,
    )
    sessions = InteractionSessionStore(
        memory / "interaction_sessions.sqlite",
        profiles_root=profiles_root,
        drivers=manager,
    )
    package_root = (
        settings.interaction_driver_package_root or memory / "driver_packages"
    ).resolve()
    router = APIRouter()

    def _driver_error(exc: DriverInstallError) -> HTTPException:
        status = 409 if exc.code in {"install_in_progress", "process_termination_failed"} else 422
        return HTTPException(status_code=status, detail=f"{exc.code}: {exc}")

    @router.get("/api/interaction-drivers/plans")
    def list_driver_plans() -> dict[str, Any]:
        comparison = manager.plan_comparison()
        comparison["package_root"] = str(package_root)
        return comparison

    @router.get("/api/interaction-drivers")
    def list_drivers() -> dict[str, Any]:
        items = manager.states()
        return {"items": items, "count": len(items)}

    @router.post("/api/interaction-drivers/{driver_id}/install")
    def install_driver(driver_id: str, payload: DriverInstallRequest) -> dict[str, Any]:
        if not payload.confirm:
            raise HTTPException(
                status_code=400,
                detail="Driver installation requires explicit user confirmation",
            )
        package = Path(payload.package_path).expanduser().resolve()
        if package != package_root and package_root not in package.parents:
            raise HTTPException(
                status_code=403,
                detail="Package must come from the configured driver package source",
            )
        try:
            return manager.install(
                driver_id,
                package_path=package,
                sha256=payload.sha256,
                version=payload.version,
                source=str(package),
            )
        except DriverInstallError as exc:
            raise _driver_error(exc) from exc

    @router.post("/api/interaction-drivers/{driver_id}/uninstall")
    def uninstall_driver(driver_id: str) -> dict[str, Any]:
        try:
            return manager.uninstall(driver_id)
        except DriverInstallError as exc:
            raise _driver_error(exc) from exc

    @router.post("/api/interaction-drivers/{driver_id}/verify")
    def verify_driver(driver_id: str) -> dict[str, Any]:
        try:
            return manager.verify(driver_id)
        except DriverInstallError as exc:
            raise _driver_error(exc) from exc

    @router.get("/api/computer-use/status")
    def computer_use() -> dict[str, Any]:
        return computer_use_status(manager)

    @router.get("/api/interaction-sessions")
    def list_sessions(
        thread_id: str | None = Query(default=None),
        surface: str | None = Query(default=None),
        include_closed: bool = Query(default=False),
    ) -> dict[str, Any]:
        items = sessions.list_sessions(
            thread_id=thread_id, surface=surface, include_closed=include_closed
        )
        return {"items": items, "count": len(items)}

    @router.post("/api/interaction-sessions")
    def create_session(payload: InteractionSessionCreateRequest) -> dict[str, Any]:
        try:
            return sessions.create_session(**payload.model_dump())
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except DriverInstallError as exc:
            raise _driver_error(exc) from exc

    @router.post("/api/interaction-sessions/{session_id}/resume")
    def resume_session(
        session_id: str, payload: InteractionSessionResumeRequest
    ) -> dict[str, Any]:
        try:
            return sessions.resume_session(session_id, origin=payload.origin)
        except SessionError as exc:
            status = 404 if exc.code == "session_not_found" else 409
            raise HTTPException(status_code=status, detail=f"{exc.code}: {exc}") from exc

    @router.post("/api/interaction-sessions/{session_id}/close")
    def close_session(session_id: str) -> dict[str, Any]:
        try:
            return sessions.close_session(session_id)
        except SessionError as exc:
            status = 404 if exc.code == "session_not_found" else 409
            raise HTTPException(status_code=status, detail=f"{exc.code}: {exc}") from exc

    @router.post("/api/interaction-sessions/profiles/{profile_ref}/clear")
    def clear_profile(profile_ref: str) -> dict[str, Any]:
        try:
            return sessions.clear_profile(profile_ref)
        except SessionError as exc:
            status = 404 if exc.code == "profile_not_found" else 409
            raise HTTPException(status_code=status, detail=f"{exc.code}: {exc}") from exc

    return router
