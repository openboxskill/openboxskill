"""Shared deterministic intent signals for routing, grants, and verification."""

from __future__ import annotations

from dataclasses import dataclass

READ_ONLY_MARKERS = (
    "只读",
    "只读取",
    "只分析",
    "不要修改",
    "不要改",
    "无需修改",
    "不修改",
    "不要执行",
    "无需执行",
    "不执行",
    "不要删除",
    "升级风险",
)
WRITE_MARKERS = (
    "修改",
    "再改",
    "改",
    "调整",
    "替换",
    "创建",
    "增加",
    "新增",
    "写入",
    "落盘",
    "更新",
    "配置",
    "接入",
    "修复",
    "实现",
    "保存",
    "升级",
    "改代码",
    "写代码",
    "应用到",
    "暂存",
    "stage",
    "unstage",
)
EXECUTE_MARKERS = (
    "执行", "运行", "测试", "验证", "构建", "安装", "编译",
    "提交", "commit", "推送", "push", "pull request", "创建 pr", "提交 pr",
    "浏览器", "打开网页", "点击", "输入", "截图", "电脑操作", "键盘", "鼠标",
)
DELETE_MARKERS = ("删除", "移除", "清理掉")
EXTERNAL_MARKERS = (
    "n8n", "webhook", "cursor cloud", "云端", "部署", "发布",
    "推送", "push", "pull request", "创建 pr", "提交 pr",
    "浏览器", "打开网页", "点击", "输入", "截图", "电脑操作", "键盘", "鼠标",
)
DELEGATION_MARKERS = {
    "codex": "delegate_to_codex",
    "factory": "delegate_to_factory_droid",
    "droid": "delegate_to_factory_droid",
    "kimi": "delegate_to_kimi_code",
}
MUTABLE_TARGET_MARKERS = (
    "文件",
    "代码",
    "项目",
    "接口",
    "服务",
    "数据库",
    "能力",
    "mcp",
    "配置",
    "设置",
    "prompt",
    "提示词",
    "soul",
    "agent",
    "规则",
    "git",
    "分支",
    "变更",
    "界面",
    "页面",
    "样式",
    "布局",
    "按钮",
    "弹层",
    "前端",
    "ui",
    "我们的对话",
    "各种输出",
    "所有输出",
    "以后输出",
)
CAPABILITY_DIAGNOSTIC_MARKERS = (
    "权限",
    "不能写",
    "无法写",
    "写不了",
    "不能落盘",
    "没有工具",
)
ACTION_MARKERS = tuple(
    dict.fromkeys((*WRITE_MARKERS, *EXECUTE_MARKERS, *DELETE_MARKERS, *EXTERNAL_MARKERS))
)


@dataclass(frozen=True, slots=True)
class ExecutionIntentSignals:
    """One parse result reused across every execution-policy layer."""

    read_only: bool
    write: bool
    execute: bool
    destructive: bool
    external: bool
    delegation_tools: tuple[str, ...]
    capability_diagnostic: bool
    matched_write_marker: str | None
    matched_target: str | None

    @property
    def operational_route(self) -> bool:
        return self.capability_diagnostic or bool(
            self.write and self.matched_write_marker and self.matched_target
        )

    @property
    def requires_action(self) -> bool:
        return self.write or self.execute or self.destructive or self.external


def analyze_execution_intent(request: str) -> ExecutionIntentSignals:
    """Parse explicit user-authored execution intent without model inference."""
    normalized = request.casefold()
    read_only = any(marker in normalized for marker in READ_ONLY_MARKERS)
    write_marker = next((marker for marker in WRITE_MARKERS if marker in normalized), None)
    target = next(
        (marker for marker in MUTABLE_TARGET_MARKERS if marker in normalized),
        None,
    )
    delegations = tuple(
        dict.fromkeys(
            tool_name
            for marker, tool_name in DELEGATION_MARKERS.items()
            if marker in normalized
        )
    )
    explicit_external_action = any(
        marker in normalized
        for marker in (
            "调用",
            "触发",
            "发送",
            "部署",
            "发布",
            "推送",
            "打开网页",
            "点击",
            "输入",
            "截图",
            "电脑操作",
        )
    )
    design_only = any(marker in normalized for marker in ("设计", "方案"))
    external = any(marker in normalized for marker in EXTERNAL_MARKERS)
    if design_only and not (write_marker or explicit_external_action):
        external = False
    return ExecutionIntentSignals(
        read_only=read_only,
        write=bool(write_marker) and not read_only,
        execute=(
            any(marker in normalized for marker in EXECUTE_MARKERS) or bool(delegations)
        )
        and not read_only,
        destructive=any(marker in normalized for marker in DELETE_MARKERS)
        and not read_only,
        external=external and not read_only,
        delegation_tools=delegations,
        capability_diagnostic=any(
            marker in normalized for marker in CAPABILITY_DIAGNOSTIC_MARKERS
        ),
        matched_write_marker=write_marker if not read_only else None,
        matched_target=target if not read_only else None,
    )
