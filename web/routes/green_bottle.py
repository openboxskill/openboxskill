"""Little Green Bottle diagnostics, effects, and medicine records."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request

from core.green_bottle import (
    GreenBottleConfirmationRequired,
    GreenBottleDiagnosisExpired,
    GreenBottleDiagnosisNotFound,
    GreenBottleEffectUnavailable,
    GreenBottleRuntimeBusy,
)
from web.dependencies import AppServices
from web.schemas import GreenBottleApplyRequest, GreenBottleDiagnoseRequest


def create_green_bottle_router(services: AppServices) -> APIRouter:
    router = APIRouter()
    bottle = services.green_bottle
    container = services.container

    def active_run_count() -> int:
        return int(container.diagnostics()["active_execution_leases"])

    @router.post("/api/green-bottle/diagnose")
    def diagnose(
        payload: GreenBottleDiagnoseRequest,
        request: Request,
    ) -> dict[str, Any]:
        """Inspect the current runtime without applying any mutation."""
        return bottle.diagnose(
            request.app.state.container.runtime,
            thread_id=payload.thread_id,
            active_run_count=active_run_count(),
        )

    @router.post("/api/green-bottle/apply")
    async def apply(
        payload: GreenBottleApplyRequest,
        request: Request,
    ) -> dict[str, Any]:
        """Apply one whitelisted effect, requiring confirmation where declared."""
        try:
            result = bottle.apply(
                request.app.state.container.runtime,
                diagnosis_id=payload.diagnosis_id,
                effect=payload.effect,
                confirmed=payload.confirmed,
                active_run_count=active_run_count(),
            )
        except GreenBottleDiagnosisNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (
            GreenBottleConfirmationRequired,
            GreenBottleDiagnosisExpired,
            GreenBottleEffectUnavailable,
            GreenBottleRuntimeBusy,
        ) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

        effect_result = result.get("result")
        if isinstance(effect_result, dict) and effect_result.get("runtime_reset_required"):
            result["runtime_transition"] = await container.reset(
                reason=f"green_bottle_{payload.effect}",
            )
        return result

    @router.get("/api/green-bottle/actions/{action_id}")
    def action(action_id: str, request: Request) -> dict[str, Any]:
        """Return a privacy-safe durable medicine record."""
        result = bottle.get_action(
            request.app.state.container.runtime,
            action_id,
        )
        if result is None:
            raise HTTPException(status_code=404, detail="未找到药效记录")
        return result

    return router
