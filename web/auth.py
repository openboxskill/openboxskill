"""Process-local bearer authentication for the Bigbox Web Console."""

from __future__ import annotations

import secrets

from fastapi import Request


def generate_session_token() -> str:
    """Generate a high-entropy token valid only for one server process."""
    return secrets.token_urlsafe(32)


def valid_bearer_token(request: Request, expected_token: str) -> bool:
    """Validate one Authorization header using constant-time comparison."""
    authorization = request.headers.get("authorization", "")
    scheme, separator, supplied = authorization.partition(" ")
    if not separator or scheme.casefold() != "bearer" or not supplied:
        return False
    return secrets.compare_digest(supplied, expected_token)


def valid_index_token(request: Request, expected_token: str) -> bool:
    """Validate the one-time token accepted only on the index URL."""
    supplied = request.query_params.get("token")
    return bool(supplied and secrets.compare_digest(supplied, expected_token))
