"""Web API router factories."""

from .assets import create_assets_router
from .chat import create_chat_router
from .config import create_config_router
from .green_bottle import create_green_bottle_router
from .mobile import create_mobile_router

__all__ = [
    "create_assets_router",
    "create_chat_router",
    "create_config_router",
    "create_green_bottle_router",
    "create_mobile_router",
]
