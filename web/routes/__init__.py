"""Web API router factories."""

from .assets import create_assets_router
from .automations import create_automations_router
from .chat import create_chat_router
from .config import create_config_router
from .goals import create_goals_router
from .green_bottle import create_green_bottle_router
from .guidance_sync import create_guidance_sync_router
from .hooks import create_hooks_router
from .interaction_drivers import create_interaction_drivers_router
from .interactions import create_interactions_router
from .memory import create_memory_router
from .message_actions import create_message_actions_router
from .mobile import create_mobile_router
from .org_policy import create_org_policy_router
from .project_bindings import create_project_bindings_router
from .project_guidance import create_project_guidance_router
from .run_control import create_run_control_router
from .sessions import create_sessions_router
from .subagents import create_subagents_router
from .task_permissions import create_task_permissions_router
from .usage import create_usage_router
from .worktree_conflicts import create_worktree_conflicts_router
from .worktrees import create_worktrees_router

__all__ = [
    "create_assets_router",
    "create_automations_router",
    "create_chat_router",
    "create_config_router",
    "create_goals_router",
    "create_green_bottle_router",
    "create_guidance_sync_router",
    "create_hooks_router",
    "create_interaction_drivers_router",
    "create_interactions_router",
    "create_memory_router",
    "create_message_actions_router",
    "create_mobile_router",
    "create_org_policy_router",
    "create_project_bindings_router",
    "create_project_guidance_router",
    "create_run_control_router",
    "create_sessions_router",
    "create_subagents_router",
    "create_task_permissions_router",
    "create_usage_router",
    "create_worktree_conflicts_router",
    "create_worktrees_router",
]
