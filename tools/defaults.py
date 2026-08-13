"""Build the trusted tool set exposed to Bigbox Agents."""

from __future__ import annotations

from pathlib import Path

from langchain_core.tools import BaseTool

from capabilities.manager import CapabilityManager
from capabilities.permission_rules import PermissionRules
from config.settings import Settings
from core.execution.tool_output_store import ToolOutputStore
from core.interaction_drivers import DriverInstallManager
from core.interaction_sessions import InteractionSessionStore
from core.worktrees import WorktreeManager
from tools.api_tool import ExternalAPITool
from tools.codex_tool import CodexTool
from tools.cursor_cloud_tool import CursorCloudTool
from tools.driver_tools import build_driver_tools
from tools.factory_tool import FactoryDroidTool
from tools.file_tool import FileTool
from tools.interaction import InteractionSpec, set_interaction_spec
from tools.kimi_tool import KimiCodeTool
from tools.registry import ToolRegistry
from tools.risk import ToolRisk
from tools.web_tool import read_web_page
from tools.workspace_tool import ProjectCommandTool


def _kimi_risk(arguments: dict[str, object]) -> ToolRisk:
    """Treat anything other than an explicit false value as edit-capable."""
    allow_edits = arguments.get("allow_edits", False)
    explicitly_false = allow_edits is False or allow_edits is None
    if isinstance(allow_edits, str):
        explicitly_false = allow_edits.strip().casefold() in {
            "",
            "0",
            "false",
            "no",
            "off",
        }
    if explicitly_false:
        return ToolRisk(
            "execute",
            "调用本机 Kimi Code 执行只读分析",
            "conditional",
        )
    return ToolRisk(
        "destructive",
        "允许 Kimi Code 修改本地项目",
        "always",
    )


def build_agent_tools(
    settings: Settings,
    *,
    tool_output_store: ToolOutputStore | None = None,
) -> list[BaseTool]:
    """Create tools available under the current local configuration."""
    registry = ToolRegistry()
    web_reader = registry.register_function(
        read_web_page,
        name="read_web_page",
        description=(
            "读取用户提供的公开 http/https 网页并返回正文。"
            "当用户给出外部链接并要求阅读、总结或分析时使用。"
        ),
        risk=ToolRisk("read", "读取公开网页", "never"),
    )
    set_interaction_spec(
        web_reader,
        InteractionSpec("browser", "observe", "read_web_page"),
    )
    if tool_output_store is not None:

        def read_tool_output(
            reference_id: str,
            offset_tokens: int = 0,
            limit_tokens: int = 800,
        ) -> str:
            """Read one bounded page from an opaque long tool-output reference."""
            if limit_tokens > 1_600:
                raise ValueError("limit_tokens cannot exceed 1600")
            return tool_output_store.read(
                reference_id,
                offset_tokens,
                limit_tokens,
            )

        registry.register_function(
            read_tool_output,
            name="read_tool_output",
            description=(
                "按 opaque reference id 分页读取已外置的长工具结果。"
                "reference 必须是 toolout_<uuid>，不是文件路径；默认读取 800 token。"
            ),
            risk=ToolRisk("read", "分页读取本轮长工具结果", "never"),
        )
    if settings.n8n_webhook_url:
        client = ExternalAPITool(
            settings.n8n_webhook_url,
            api_key=settings.n8n_api_key,
        )

        def call_n8n_webhook(instruction: str) -> object:
            """Send an instruction to the configured n8n workflow."""
            return client.post("", {"instruction": instruction})

        registry.register_function(
            call_n8n_webhook,
            name="call_n8n_webhook",
            description=(
                "调用已经在 Bigbox .env 中配置的 n8n Webhook 工作流。"
                "适合自动化、第三方服务编排和跨系统任务。"
            ),
            risk=ToolRisk(
                "execute",
                "触发外部 n8n 自动化工作流",
                "always",
                external_side_effect=True,
            ),
        )
    return registry.all()


def build_workspace_tools(
    settings: Settings,
    *,
    capability_manager: CapabilityManager | None = None,
    additional_roots: list[str | Path] | None = None,
    worktree_manager: WorktreeManager | None = None,
    driver_manager: DriverInstallManager | None = None,
    interaction_sessions: InteractionSessionStore | None = None,
) -> list[BaseTool]:
    """Create file, command, and Codex tools reserved for Work Agent."""
    registry = ToolRegistry()
    permissions = (
        capability_manager
        or CapabilityManager()
    ).snapshot()["permissions"]
    workspace = settings.resolved_agent_workspace
    managed_root_boundary = (
        permissions.get("admin_policy", {}).get("status") == "active"
        and permissions.get("admin_policy", {}).get("roots_restricted", False)
    )
    if managed_root_boundary:
        authorized_roots = [Path(item).resolve() for item in permissions["roots"]]
    elif permissions.get("rules_status") == "invalid_blocked":
        authorized_roots = []
    else:
        authorized_roots = [
            workspace,
            *permissions["roots"],
            *(additional_roots or []),
        ]
    permission_rules = PermissionRules.from_policy(permissions, authorized_roots)
    path_restricted = permission_rules.path_restricted or managed_root_boundary
    files = FileTool(
        workspace,
        allowed_roots=authorized_roots,
        permission_rules=permission_rules,
    )
    registry.register_function(
        files.list_files,
        name="list_workspace_files",
        description="列出已授权目录中的文件。支持绝对路径；不会显示 .env、.git 或运行时会话数据。",
        risk=ToolRisk("read", "列出已授权目录中的文件", "never"),
    )
    registry.register_function(
        files.read_text,
        name="read_workspace_file",
        description="读取已授权目录内的 UTF-8 文本文件，不能读取密钥和运行时状态。",
        risk=ToolRisk("read", "读取已授权目录内的文本文件", "never"),
    )
    registry.register_function(
        files.write_text,
        name="write_workspace_file",
        description=(
            "在已授权目录内创建或修改文本文件。"
            "仅当用户明确要求写入或修改文件时调用；授权不明确时会触发运行时审批。"
        ),
        risk=ToolRisk("write", "创建或修改本地文本文件", "conditional"),
    )
    registry.register_function(
        files.delete_path,
        name="delete_workspace_path",
        description=(
            "删除一个已授权目录中的明确文件或目录。目录递归删除必须传 recursive=true；"
            "不能删除授权根目录、工作区根目录、密钥或运行时状态；该操作会触发用户审批。"
        ),
        risk=ToolRisk("destructive", "删除本地文件或目录", "always"),
    )
    if worktree_manager is not None and not path_restricted:
        registry.register_function(
            worktree_manager.status,
            name="get_managed_worktree_status",
            description="读取 Bigbox 受管 Git worktree 的分支、HEAD、上游和结构化文件状态。",
            risk=ToolRisk("read", "读取受管 worktree Git 状态", "never"),
        )
        registry.register_function(
            worktree_manager.diff,
            name="get_managed_worktree_diff",
            description="读取受管 worktree 的有界未暂存或已暂存 diff；不会修改仓库。",
            risk=ToolRisk("read", "读取受管 worktree Git diff", "never"),
        )
        registry.register_function(
            worktree_manager.stage,
            name="stage_managed_worktree_paths",
            description="只暂存明确列出的受管 worktree 相对路径，不接受全仓库隐式暂存。",
            risk=ToolRisk("write", "暂存明确的 Git 路径", "conditional"),
        )
        registry.register_function(
            worktree_manager.unstage,
            name="unstage_managed_worktree_paths",
            description="取消暂存明确列出的受管 worktree 相对路径，不丢弃文件修改。",
            risk=ToolRisk("write", "取消暂存明确的 Git 路径", "conditional"),
        )
        registry.register_function(
            worktree_manager.commit,
            name="commit_managed_worktree",
            description="把已暂存变更提交到受管 worktree 当前分支；不 amend、不签名。",
            risk=ToolRisk("execute", "创建本地 Git 提交", "always"),
        )
        registry.register_function(
            worktree_manager.push,
            name="push_managed_worktree",
            description="把受管分支非强制推送到明确远端；不会推送其他分支。",
            risk=ToolRisk(
                "execute",
                "推送受管 Git 分支到外部远端",
                "always",
                external_side_effect=True,
            ),
        )
        registry.register_function(
            worktree_manager.create_pull_request,
            name="create_managed_pull_request",
            description="通过已安装并登录的 GitHub CLI 为受管分支创建 Pull Request。",
            risk=ToolRisk(
                "execute",
                "在 GitHub 创建 Pull Request",
                "always",
                external_side_effect=True,
            ),
        )
        registry.register_function(
            worktree_manager.pull_request_status,
            name="get_managed_pull_request",
            description="读取受管分支对应 PR 的评审、检查和可合并状态；不会写入远端。",
            risk=ToolRisk("read", "读取 GitHub Pull Request 状态", "never"),
        )
        registry.register_function(
            worktree_manager.update_pull_request,
            name="update_managed_pull_request",
            description="更新受管分支对应 PR 的标题、说明或目标分支。",
            risk=ToolRisk(
                "execute", "更新 GitHub Pull Request", "always",
                external_side_effect=True,
            ),
        )
        registry.register_function(
            worktree_manager.merge_pull_request,
            name="merge_managed_pull_request",
            description=(
                "仅在 head 未变化、检查通过、评审允许且合并状态干净时，"
                "合并受管分支对应的 Pull Request。"
            ),
            risk=ToolRisk(
                "execute", "合并 GitHub Pull Request", "always",
                external_side_effect=True,
            ),
        )
        registry.register_function(
            worktree_manager.update_pull_request_collaboration,
            name="update_managed_pull_request_collaboration",
            description=(
                "在完整 head 未变化且不是未绑定 fork PR 时，请求或撤销评审人，"
                "并管理标签、里程碑。"
            ),
            risk=ToolRisk(
                "execute", "更新 GitHub Pull Request 协作信息", "always",
                external_side_effect=True,
            ),
        )
        registry.register_function(
            worktree_manager.enqueue_pull_request,
            name="enqueue_managed_pull_request",
            description=(
                "仅在目标分支确实要求 merge queue 时，把 head 未变化的受管 PR 加入队列；"
                "不会回退为普通合并。"
            ),
            risk=ToolRisk(
                "execute", "把 GitHub Pull Request 加入合并队列", "always",
                external_side_effect=True,
            ),
        )
        registry.register_function(
            worktree_manager.dequeue_pull_request,
            name="dequeue_managed_pull_request",
            description=(
                "在完整 head 未变化且 fork head remote 已绑定时，把受管 PR 从 GitHub "
                "merge queue 移除，并复核真实队列状态。"
            ),
            risk=ToolRisk(
                "execute", "把 GitHub Pull Request 移出合并队列", "always",
                external_side_effect=True,
            ),
        )
        registry.register_function(
            worktree_manager.update_pull_request_branch,
            name="update_managed_pull_request_branch",
            description=(
                "锁定完整 PR head 和 fork remote 身份，用 GitHub 官方 mutation 将 base "
                "合并或 rebase 到 head；队列中的 PR 必须先显式出队。"
            ),
            risk=ToolRisk(
                "execute", "更新 GitHub Pull Request head 分支", "always",
                external_side_effect=True,
            ),
        )
        registry.register_function(
            worktree_manager.update_pull_request_review_thread,
            name="update_managed_pull_request_review_thread",
            description=(
                "锁定完整 PR head 和 fork remote 身份，解析或重新打开一个确实属于该 PR "
                "且当前查看者有权限操作的 GitHub review thread，并复核结果。"
            ),
            risk=ToolRisk(
                "execute", "更新 GitHub Pull Request review thread", "always",
                external_side_effect=True,
            ),
        )
        registry.register_function(
            worktree_manager.update_pull_request_file_viewed,
            name="update_managed_pull_request_file_viewed",
            description=(
                "锁定完整 PR head 和 fork remote 身份，标记或取消标记一个确实属于该 PR "
                "diff 的文件查看状态，并复核结果。"
            ),
            risk=ToolRisk(
                "execute", "更新 GitHub Pull Request 文件查看状态", "always",
                external_side_effect=True,
            ),
        )
        registry.register_function(
            worktree_manager.retry_pull_request_merge_group_failed_jobs,
            name="retry_managed_pull_request_merge_group_failed_jobs",
            description=(
                "锁定完整 PR head、当前 merge group OID、GitHub Actions run ID 和"
                "attempt，只重跑当前合并组中已失败的 jobs，并复核 GitHub 接收回执。"
            ),
            risk=ToolRisk(
                "execute", "重跑 GitHub merge group 失败检查", "always",
                external_side_effect=True,
            ),
        )
        registry.register_function(
            worktree_manager.pull_request_batch_status,
            name="get_managed_pull_requests",
            description="批量读取 1-20 个受管 PR，逐项返回状态或明确错误。",
            risk=ToolRisk("read", "批量读取受管 GitHub Pull Request", "never"),
        )
        registry.register_function(
            worktree_manager.batch_update_pull_request_collaboration,
            name="batch_update_managed_pull_request_collaboration",
            description=(
                "对 1-20 个显式选择且分别锁定 head 的受管 PR 批量管理评审人、标签和"
                "里程碑；逐项独立审计并明确部分成功。"
            ),
            risk=ToolRisk(
                "execute", "批量更新 GitHub Pull Request 协作信息", "always",
                external_side_effect=True,
            ),
        )
        registry.register_function(
            worktree_manager.pull_request_stack_plan,
            name="plan_managed_pull_request_stack",
            description=(
                "读取 GitHub 原生 PR stack 并要求每个 entry 精确绑定一个受管 worktree，"
                "输出自底向上的预览，不修改远端。"
            ),
            risk=ToolRisk("read", "预览受管 GitHub Pull Request stack", "never"),
        )
        registry.register_function(
            worktree_manager.refresh_pull_request_stack,
            name="refresh_managed_pull_request_stack",
            description=(
                "对完整绑定且逐项锁定 head 的 GitHub 原生 PR stack 自底向上更新；"
                "任一项失败即阻断所有上层并明确报告部分结果。"
            ),
            risk=ToolRisk(
                "execute", "更新 GitHub Pull Request stack", "always",
                external_side_effect=True,
            ),
        )
    commands_are_bounded = (
        not path_restricted
        or bool(permission_rules.allowed_commands)
    )
    if (
        settings.enable_command_tools
        and permissions["command_mode"] != "off"
        and commands_are_bounded
    ):
        commands = ProjectCommandTool(
            workspace,
            allowed_roots=authorized_roots,
            mode=permissions["command_mode"],
            permission_rules=permission_rules,
        )
        registry.register_function(
            commands.run,
            name="run_project_command",
            description=(
                "在已授权目录运行命令。受控模式支持 Python 项目脚本、"
                "pytest/ruff/compileall 和只读 git；完整模式支持任意程序参数。"
                "仅当用户明确要求执行、测试或验证时调用；完整模式始终需要运行时审批。"
            ),
            risk=(
                ToolRisk("destructive", "以完整权限运行本地命令", "always")
                if permissions["command_mode"] == "full"
                else ToolRisk("execute", "运行受控的本地项目命令", "conditional")
            ),
        )
    if (
        settings.enable_codex_tool
        and not path_restricted
        and CodexTool.is_available()
    ):
        codex = CodexTool(workspace, allowed_roots=authorized_roots)
        registry.register_function(
            codex.execute,
            name="delegate_to_codex",
            description=(
                "把用户明确要求委托的编码、代码审查或项目修改任务交给本机 Codex CLI。"
                "Codex 在 workspace-write 沙箱中运行。操作其他项目时必须通过 "
                "working_directory 传入该项目的绝对路径；授权不明确时会触发运行时审批。"
            ),
            risk=ToolRisk("execute", "委托本机 Codex 执行项目任务", "conditional"),
        )
    if (
        settings.enable_factory_tool
        and not path_restricted
        and FactoryDroidTool.is_available()
    ):
        factory = FactoryDroidTool(
            workspace,
            api_key=settings.factory_api_key,
            model=settings.factory_model,
            autonomy=settings.factory_autonomy,
        )
        registry.register_function(
            factory.execute,
            name="delegate_to_factory_droid",
            description=(
                "把用户明确要求委托的编码、审查或项目修改任务交给本机 Factory Droid CLI。"
                "默认使用 auto low，不会绕过 Factory 权限保护；授权不明确时会触发运行时审批。"
            ),
            risk=ToolRisk(
                "execute",
                "委托本机 Factory Droid 执行项目任务",
                "conditional",
            ),
        )
    if (
        settings.enable_kimi_tool
        and not path_restricted
        and KimiCodeTool.is_available()
    ):
        kimi = KimiCodeTool(
            workspace,
            model=settings.kimi_model,
        )
        registry.register_function(
            kimi.execute,
            name="delegate_to_kimi_code",
            description=(
                "把编码、代码审查或项目任务交给本机 Kimi Code CLI。"
                "默认 allow_edits=false，不开启自动授权；"
                "仅当用户明确要求修改项目时才可传 allow_edits=true，且修改始终需要运行时审批。"
            ),
            risk=_kimi_risk,
        )
    if (
        settings.enable_cursor_cloud_tool
        and settings.cursor_api_key
        and not path_restricted
    ):
        cursor = CursorCloudTool(
            settings.cursor_api_key,
            base_url=settings.cursor_base_url,
            default_model=settings.cursor_model,
        )
        registry.register_function(
            cursor.create_agent,
            name="delegate_to_cursor_cloud",
            description=(
                "在用户明确要求时，为指定 GitHub 仓库创建 Cursor Cloud Agent。"
                "这是始终需要运行时审批的云端写操作；必须提供仓库 URL，默认不自动创建 PR。"
            ),
            risk=ToolRisk(
                "destructive",
                "创建可修改远程仓库的 Cursor Cloud Agent",
                "always",
                external_side_effect=True,
            ),
        )
        registry.register_function(
            cursor.get_usage,
            name="get_cursor_cloud_usage",
            description="查询指定 Cursor Cloud Agent 或 Run 的官方 Token 用量。",
            risk=ToolRisk(
                "read",
                "查询 Cursor Cloud Agent 用量",
                "never",
                external_side_effect=True,
            ),
        )
    if driver_manager is not None:
        # Driver-backed Browser/Computer tools; empty unless the built-in
        # drivers are explicitly installed and their fingerprints verify.
        for tool in build_driver_tools(driver_manager, sessions=interaction_sessions):
            registry.register(tool)
    return registry.all()
