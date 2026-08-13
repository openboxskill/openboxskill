"""HTTP authentication and runtime-generation lease middleware."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from web.auth import valid_bearer_token, valid_index_token

_RUNTIME_TRANSITION_PATHS = {
    ("PUT", "/api/model-config"),
    ("PUT", "/api/integration-config"),
    ("POST", "/api/green-bottle/apply"),
    ("PUT", "/api/capabilities/permissions"),
}


def runtime_transition_request(request: Request) -> bool:
    """Return true only for endpoints that may replace the active generation."""
    method = request.method.upper()
    path = request.url.path
    if (method, path) in _RUNTIME_TRANSITION_PATHS:
        return True
    if path.startswith("/api/capabilities/skills/") and method == "PUT":
        return True
    if path.startswith("/api/capabilities/plugins/") and method in {"PUT", "DELETE"}:
        return True
    if path.startswith("/api/capabilities/hooks/") and method == "PUT":
        return True
    if path == "/api/capabilities/plugin-publishers" and method == "POST":
        return True
    if path.startswith("/api/capabilities/plugin-publishers/") and method == "DELETE":
        return True
    if path == "/api/capabilities/mcp" and method == "POST":
        return True
    if path.startswith("/api/capabilities/mcp/") and method in {"PUT", "DELETE"}:
        return not path.endswith("/test")
    return False


def install_http_middleware(app: FastAPI, container, green_bottle, auth_token) -> None:
    """Protect runtime readers from hot-rebuild closure and enforce local auth."""

    @app.middleware("http")
    async def guarded_request(request: Request, call_next):
        async def call_with_runtime_lease():
            if (
                not request.url.path.startswith("/api/")
                or runtime_transition_request(request)
            ):
                return await call_next(request)
            lease = await container.acquire_runtime(purpose="request")
            request.state.runtime = lease.runtime
            request.state.runtime_generation = lease.generation
            try:
                return await call_next(request)
            finally:
                await container.release_runtime(lease)

        if request.url.path.startswith("/api/"):
            active = bool(container.diagnostics()["active_execution_leases"])
            if green_bottle.expire_boost(active_runs=active):
                await container.reset(reason="green_bottle_boost_expired")
        if auth_token is None:
            return await call_with_runtime_lease()
        path = request.url.path
        if path == "/":
            supplied = request.query_params.get("token")
            if supplied is not None and not valid_index_token(request, auth_token):
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Missing or invalid local session token"},
                )
            return await call_with_runtime_lease()
        if not path.startswith("/api/") or path == "/api/health":
            return await call_with_runtime_lease()
        if not valid_bearer_token(request, auth_token):
            return JSONResponse(
                status_code=401,
                content={"detail": "Missing or invalid local session token"},
            )
        return await call_with_runtime_lease()
