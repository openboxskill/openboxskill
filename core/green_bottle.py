"""User-facing diagnostics and narrowly scoped recovery for the Little Green Bottle.

The feature captures a bounded health snapshot, explains detected runtime
problems, and can apply one explicitly selected repair effect (heal, boost, or
memory). It is not a general orchestration layer and never performs an
unrequested repair.
"""

from __future__ import annotations

import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.error import HTTPError, URLError
from urllib.request import Request as UrlRequest
from urllib.request import urlopen
from uuid import uuid4

from config.settings import Settings
from core.graph import AgentGraph
from core.safety.trust import redact_text

GreenBottleEffect = Literal["heal", "boost", "memory"]


class GreenBottleError(ValueError):
    """Base error for user-visible Green Bottle contract failures."""


class GreenBottleDiagnosisNotFound(GreenBottleError):
    """The requested diagnosis does not exist in this process."""


class GreenBottleDiagnosisExpired(GreenBottleError):
    """The requested diagnosis is too old to apply safely."""


class GreenBottleConfirmationRequired(GreenBottleError):
    """The requested effect requires an explicit user confirmation."""


class GreenBottleEffectUnavailable(GreenBottleError):
    """The requested effect was not offered by the diagnosis."""


class GreenBottleRuntimeBusy(GreenBottleError):
    """A runtime-changing effect cannot be applied during an active task."""


@dataclass(slots=True)
class _Diagnosis:
    diagnosis_id: str
    thread_id: str
    created_at: float
    expires_at: float
    payload: dict[str, Any]


class GreenBottleService:
    """Aggregate runtime health and apply a small, auditable effect whitelist."""

    def __init__(
        self,
        settings: Settings,
        *,
        clock: Callable[[], float] = time.time,
        diagnosis_ttl_seconds: float = 120.0,
        boost_duration_seconds: float = 30 * 60,
        max_diagnoses: int = 64,
        provider_probe: Callable[[str, str, str, float], dict[str, Any]] | None = None,
        provider_probe_timeout_seconds: float = 1.5,
    ) -> None:
        if diagnosis_ttl_seconds <= 0:
            raise ValueError("diagnosis_ttl_seconds must be positive")
        if boost_duration_seconds <= 0:
            raise ValueError("boost_duration_seconds must be positive")
        if max_diagnoses <= 0:
            raise ValueError("max_diagnoses must be positive")
        if provider_probe_timeout_seconds <= 0:
            raise ValueError("provider_probe_timeout_seconds must be positive")
        self.settings = settings
        self.clock = clock
        self.diagnosis_ttl_seconds = diagnosis_ttl_seconds
        self.boost_duration_seconds = boost_duration_seconds
        self.max_diagnoses = max_diagnoses
        self.provider_probe_timeout_seconds = provider_probe_timeout_seconds
        self._provider_probe = provider_probe or self._probe_provider_endpoint
        self._lock = threading.RLock()
        self._diagnoses: dict[str, _Diagnosis] = {}
        self._boost_previous_effort: str | None = None
        self._boost_expires_at: float | None = None
        self._boost_action_id: str | None = None

    def diagnose(
        self,
        runtime: AgentGraph,
        *,
        thread_id: str,
        active_run_count: int = 0,
    ) -> dict[str, Any]:
        """Return a read-only health snapshot and effect candidates."""
        now = self.clock()
        self._purge_diagnoses(now)
        provider = self._provider_check()
        memory = self._memory_check(runtime)
        tasks = self._task_check(runtime, active_run_count)
        disk = self._disk_check()
        preview = self._memory_preview(runtime, thread_id)
        boost = self.boost_status()

        severities = {
            str(item.get("severity", "ok"))
            for item in (provider, memory, tasks, disk)
        }
        health_state = (
            "critical"
            if "critical" in severities
            else "attention"
            if "attention" in severities
            else "healthy"
        )
        visual_state = health_state
        if health_state == "healthy" and boost["active"]:
            visual_state = "boosted"
        elif health_state == "healthy" and preview is not None:
            visual_state = "memory_ready"

        heal_enabled = bool(
            memory["status"] in {"degraded", "unavailable"}
            or memory.get("queue", {}).get("pending", 0)
            or memory.get("queue", {}).get("processing", 0)
            or memory.get("queue", {}).get("failed", 0)
        )
        qwen_ready = provider["provider"] == "qwen" and provider["status"] == "ready"
        boost_enabled = bool(
            qwen_ready
            and not boost["active"]
            and self.settings.qwen_reasoning_effort != "xhigh"
            and active_run_count == 0
        )

        effects: dict[str, dict[str, Any]] = {
            "heal": {
                "enabled": heal_enabled,
                "requires_confirmation": False,
                "automatic": True,
                "label": "回春",
                "summary": (
                    "唤醒记忆侧车并恢复可安全重试的积压任务"
                    if heal_enabled
                    else "诸脉通畅，当前没有需要自动修复的项目"
                ),
            },
            "boost": {
                "enabled": boost_enabled,
                "requires_confirmation": True,
                "automatic": False,
                "label": "聚灵",
                "summary": self._boost_summary(provider, boost, active_run_count),
                "duration_seconds": self.boost_duration_seconds,
                "active": boost["active"],
                "expires_at": boost["expires_at"],
            },
            "memory": {
                "enabled": preview is not None,
                "requires_confirmation": True,
                "automatic": False,
                "label": "炼忆",
                "summary": (
                    "发现一条可炼入知识库的当前会话心得"
                    if preview is not None
                    else "当前会话尚无足够稳定的心得"
                ),
                "preview": preview,
            },
        }
        diagnosis_id = f"diagnosis_{uuid4().hex}"
        expires_at = now + self.diagnosis_ttl_seconds
        payload = {
            "diagnosis_id": diagnosis_id,
            "thread_id": thread_id,
            "created_at": now,
            "expires_at": expires_at,
            "health_state": health_state,
            "visual_state": visual_state,
            "checks": {
                "provider": provider,
                "memory": memory,
                "tasks": tasks,
                "disk": disk,
            },
            "effects": effects,
            "message": self._diagnosis_message(health_state, effects),
            "changed_data": False,
        }
        with self._lock:
            self._diagnoses[diagnosis_id] = _Diagnosis(
                diagnosis_id=diagnosis_id,
                thread_id=thread_id,
                created_at=now,
                expires_at=expires_at,
                payload=payload,
            )
            self._trim_diagnoses()
        return payload

    def apply(
        self,
        runtime: AgentGraph,
        *,
        diagnosis_id: str,
        effect: GreenBottleEffect,
        confirmed: bool,
        active_run_count: int = 0,
    ) -> dict[str, Any]:
        """Apply one offered effect with Action Ledger at-most-once semantics."""
        diagnosis = self._get_diagnosis(diagnosis_id)
        candidate = diagnosis.payload["effects"].get(effect)
        if not candidate or not candidate.get("enabled"):
            raise GreenBottleEffectUnavailable("该药效在本次探查中不可用")
        if candidate.get("requires_confirmation") and not confirmed:
            raise GreenBottleConfirmationRequired("该药效需要明确确认")
        if effect == "boost" and active_run_count:
            raise GreenBottleRuntimeBusy("当前有任务运行，暂不能切换聚灵状态")

        ledger = runtime.action_ledger
        risk_level = "execute" if effect == "boost" else "write"
        arguments = {
            "diagnosis_id": diagnosis_id,
            "effect": effect,
            "thread_id": diagnosis.thread_id,
        }
        record = ledger.prepare(
            run_id=f"green-bottle:{diagnosis.thread_id}",
            tool_call_id=f"{diagnosis_id}:{effect}",
            tool_name=f"green_bottle_{effect}",
            arguments=arguments,
            risk_level=risk_level,
            effect_type="runtime" if effect != "memory" else "write",
            grant={
                "source": "green_bottle",
                "confirmed": bool(confirmed),
                "automatic": effect == "heal",
            },
        )
        action_id = str(record["action_id"])
        if record.get("status") != "prepared":
            return self._public_action(record)

        ledger.set_approval(action_id, "approved" if confirmed or effect == "heal" else "pending")
        if not ledger.start(action_id):
            current = ledger.get(action_id)
            if current is not None:
                return self._public_action(current)
            raise GreenBottleError("药效记录无法启动")

        try:
            result = self._execute_effect(
                runtime,
                diagnosis=diagnosis,
                effect=effect,
                action_id=action_id,
            )
        except Exception as exc:
            ledger.fail(action_id, f"{type(exc).__name__}: {exc}")
            raise
        ledger.succeed(action_id, result)
        current = ledger.get(action_id)
        if current is None:
            return {
                "action_id": action_id,
                "status": "succeeded",
                "effect": effect,
                "result": result,
                "error": None,
            }
        return self._public_action(current)

    def get_action(self, runtime: AgentGraph, action_id: str) -> dict[str, Any] | None:
        """Return a privacy-safe medicine record from the Action Ledger."""
        record = runtime.action_ledger.get(action_id)
        return self._public_action(record) if record is not None else None

    def boost_status(self) -> dict[str, Any]:
        """Return the current temporary boost without mutating it."""
        with self._lock:
            active = bool(
                self._boost_expires_at is not None
                and self.clock() < self._boost_expires_at
            )
            return {
                "active": active,
                "expires_at": self._boost_expires_at if active else None,
                "action_id": self._boost_action_id if active else None,
            }

    def expire_boost(self, *, active_runs: bool) -> bool:
        """Restore the prior Qwen effort once the temporary effect has expired."""
        with self._lock:
            if (
                self._boost_expires_at is None
                or self.clock() < self._boost_expires_at
                or active_runs
            ):
                return False
            previous = self._boost_previous_effort or "medium"
            self.settings.qwen_reasoning_effort = previous  # type: ignore[assignment]
            self._boost_previous_effort = None
            self._boost_expires_at = None
            self._boost_action_id = None
            return True

    def _execute_effect(
        self,
        runtime: AgentGraph,
        *,
        diagnosis: _Diagnosis,
        effect: GreenBottleEffect,
        action_id: str,
    ) -> dict[str, Any]:
        if effect == "heal":
            runtime.memory.start()
            return {
                "resumed_memory": True,
                "summary": "已唤醒记忆侧车，并恢复可安全重试的积压任务。",
                "runtime_reset_required": False,
            }
        if effect == "boost":
            previous = self.settings.qwen_reasoning_effort
            expires_at = self.clock() + self.boost_duration_seconds
            with self._lock:
                self._boost_previous_effort = previous
                self._boost_expires_at = expires_at
                self._boost_action_id = action_id
                self.settings.qwen_reasoning_effort = "xhigh"
            return {
                "reasoning_effort": "xhigh",
                "previous_reasoning_effort": previous,
                "expires_at": expires_at,
                "duration_seconds": self.boost_duration_seconds,
                "summary": "聚灵已生效，Qwen 将在药效期内使用最高推理强度。",
                "runtime_reset_required": True,
            }

        preview = diagnosis.payload["effects"]["memory"].get("preview")
        if not isinstance(preview, dict) or not str(preview.get("content", "")).strip():
            raise GreenBottleEffectUnavailable("没有可写入的炼忆内容")
        timestamp = datetime.fromtimestamp(self.clock(), UTC)
        filename = (
            f"{timestamp.strftime('%Y%m%dT%H%M%S%fZ')}-"
            f"{diagnosis.diagnosis_id[-8:]}-green-bottle.md"
        )
        content = (
            f"# {preview['title']}\n\n"
            f"- 来源：小绿瓶炼忆\n"
            f"- 记录时间：{timestamp.isoformat()}\n"
            f"- 会话：{diagnosis.thread_id}\n\n"
            f"{str(preview['content']).strip()}\n"
        )
        path = runtime.memory.add_knowledge(filename, content)
        return {
            "knowledge_file": path.name,
            "title": preview["title"],
            "summary": "心得已炼入本地知识库。",
            "runtime_reset_required": False,
        }

    def _provider_check(self) -> dict[str, Any]:
        active = self.settings.active_provider
        configured = self.settings.llm_provider
        if active != "local":
            base_url = (
                self.settings.qwen_base_url
                if active == "qwen"
                else "https://api.openai.com/v1"
            )
            api_key = (
                self.settings.qwen_api_key
                if active == "qwen"
                else self.settings.openai_api_key
            )
            try:
                probe = self._provider_probe(
                    active,
                    base_url,
                    str(api_key or ""),
                    self.provider_probe_timeout_seconds,
                )
            except Exception as exc:  # noqa: BLE001 - probe failures are diagnostic data
                probe = {
                    "status": "unavailable",
                    "severity": "critical",
                    "reachable": False,
                    "message": f"{active} 端点探查失败：{type(exc).__name__}",
                }
            return {
                "provider": active,
                "configured_provider": configured,
                **probe,
            }
        if configured == "local":
            return {
                "provider": "local",
                "configured_provider": configured,
                "status": "ready",
                "severity": "ok",
                "message": "本地模式运行正常",
            }
        return {
            "provider": "local",
            "configured_provider": configured,
            "status": "fallback",
            "severity": "attention",
            "message": f"{configured} 未完成配置，当前已降级为本地模式",
        }

    def _probe_provider_endpoint(
        self,
        provider: str,
        base_url: str,
        api_key: str,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        """Make one bounded read-only request to the configured model endpoint."""
        label = "Qwen" if provider == "qwen" else "OpenAI"
        endpoint = f"{base_url.rstrip('/')}/models"
        request = UrlRequest(
            endpoint,
            method="GET",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Accept": "application/json",
                "User-Agent": "Bigbox-Green-Bottle/1.0",
            },
        )
        started = time.monotonic()
        try:
            with urlopen(request, timeout=timeout_seconds) as response:
                status_code = int(getattr(response, "status", 200))
        except HTTPError as exc:
            status_code = int(exc.code)
        except (TimeoutError, URLError, OSError):
            return {
                "status": "unavailable",
                "severity": "critical",
                "reachable": False,
                "latency_ms": int((time.monotonic() - started) * 1000),
                "message": f"{label} 端点无法连接",
            }

        latency_ms = int((time.monotonic() - started) * 1000)
        if status_code in {401, 403}:
            return {
                "status": "authentication_error",
                "severity": "critical",
                "reachable": True,
                "http_status": status_code,
                "latency_ms": latency_ms,
                "message": f"{label} 已响应，但凭证被拒绝",
            }
        if status_code == 429:
            return {
                "status": "rate_limited",
                "severity": "attention",
                "reachable": True,
                "http_status": status_code,
                "latency_ms": latency_ms,
                "message": f"{label} 已响应，但当前受到额度或频率限制",
            }
        if status_code >= 500:
            return {
                "status": "unavailable",
                "severity": "critical",
                "reachable": True,
                "http_status": status_code,
                "latency_ms": latency_ms,
                "message": f"{label} 服务当前异常",
            }
        if status_code >= 400:
            return {
                "status": "reachable",
                "severity": "attention",
                "reachable": True,
                "http_status": status_code,
                "latency_ms": latency_ms,
                "message": f"{label} 网络可达，但健康接口返回 {status_code}",
            }
        return {
            "status": "ready",
            "severity": "ok",
            "reachable": True,
            "http_status": status_code,
            "latency_ms": latency_ms,
            "message": f"{label} 端点连接正常",
        }

    @staticmethod
    def _memory_check(runtime: AgentGraph) -> dict[str, Any]:
        try:
            raw = runtime.memory.diagnostics()
        except Exception as exc:  # noqa: BLE001 - diagnostics must remain available
            return {
                "backend": runtime.memory.backend_name,
                "status": "degraded",
                "severity": "attention",
                "message": f"记忆诊断失败：{type(exc).__name__}",
                "queue": {},
            }
        status = str(raw.get("status", "degraded"))
        severity = (
            "critical"
            if status == "unavailable"
            else "attention"
            if status == "degraded"
            else "ok"
        )
        queue = raw.get("queue") if isinstance(raw.get("queue"), dict) else {}
        if any(int(queue.get(key, 0) or 0) for key in ("pending", "processing", "failed")):
            severity = "attention"
        return {
            **raw,
            "status": status,
            "severity": severity,
            "queue": queue,
            "message": (
                "记忆侧车不可用，普通会话仍可继续"
                if status == "unavailable"
                else "记忆侧车存在待恢复任务"
                if severity == "attention"
                else "记忆服务运行正常"
            ),
        }

    @staticmethod
    def _task_check(runtime: AgentGraph, active_run_count: int) -> dict[str, Any]:
        pending_approvals = len(runtime.approval_broker.pending())
        severity = "attention" if pending_approvals else "ok"
        return {
            "status": "busy" if active_run_count else "ready",
            "severity": severity,
            "active_runs": active_run_count,
            "pending_approvals": pending_approvals,
            "message": (
                f"有 {pending_approvals} 项操作等待确认"
                if pending_approvals
                else f"有 {active_run_count} 个任务正在运行"
                if active_run_count
                else "任务通道空闲"
            ),
        }

    def _disk_check(self) -> dict[str, Any]:
        try:
            usage = shutil.disk_usage(self.settings.bigbox_memory_dir.parent)
        except OSError as exc:
            return {
                "status": "unknown",
                "severity": "attention",
                "free_bytes": None,
                "message": f"无法读取磁盘状态：{type(exc).__name__}",
            }
        free_ratio = usage.free / usage.total if usage.total else 0.0
        critical = usage.free < 256 * 1024 * 1024
        attention = usage.free < 1024 * 1024 * 1024 or free_ratio < 0.05
        return {
            "status": "critical" if critical else "low" if attention else "ready",
            "severity": "critical" if critical else "attention" if attention else "ok",
            "free_bytes": usage.free,
            "free_ratio": round(free_ratio, 4),
            "message": (
                "磁盘空间严重不足"
                if critical
                else "磁盘空间偏低"
                if attention
                else "磁盘空间充足"
            ),
        }

    @staticmethod
    def _memory_preview(runtime: AgentGraph, thread_id: str) -> dict[str, str] | None:
        try:
            session = runtime.context_engine.sessions.load(thread_id)
        except Exception:  # noqa: BLE001 - preview is optional
            return None
        summary = str((session.get("summary") or {}).get("text") or "").strip()
        if len(summary) >= 24:
            safe_summary = redact_text(summary)[:6_000]
            return {
                "title": "当前会话修行心得",
                "content": safe_summary,
                "source": "session_summary",
            }

        messages = [
            item
            for item in session.get("messages", [])
            if item.get("role") in {"user", "assistant"}
            and len(str(item.get("content") or "").strip()) >= 20
        ]
        latest_user = next(
            (
                str(item.get("content") or "").strip()
                for item in reversed(messages)
                if item.get("role") == "user"
            ),
            "",
        )
        latest_assistant = next(
            (
                str(item.get("content") or "").strip()
                for item in reversed(messages)
                if item.get("role") == "assistant"
            ),
            "",
        )
        if not latest_user or not latest_assistant:
            return None
        safe_user = redact_text(latest_user)[:2_500]
        safe_assistant = redact_text(latest_assistant)[:3_500]
        title_source = safe_user.splitlines()[0].strip()
        title = f"{title_source[:32]}{'…' if len(title_source) > 32 else ''}"
        return {
            "title": title or "当前会话心得",
            "content": (
                f"## 用户目标与约束\n\n{safe_user}\n\n"
                f"## 已确认结论\n\n{safe_assistant}"
            ),
            "source": "latest_substantive_turn",
        }

    def _get_diagnosis(self, diagnosis_id: str) -> _Diagnosis:
        now = self.clock()
        with self._lock:
            diagnosis = self._diagnoses.get(diagnosis_id)
            if diagnosis is None:
                raise GreenBottleDiagnosisNotFound("未找到这次探查记录")
            if now >= diagnosis.expires_at:
                self._diagnoses.pop(diagnosis_id, None)
                raise GreenBottleDiagnosisExpired("探查结果已过期，请重新凝露")
            return diagnosis

    def _purge_diagnoses(self, now: float) -> None:
        with self._lock:
            expired = [
                diagnosis_id
                for diagnosis_id, diagnosis in self._diagnoses.items()
                if now >= diagnosis.expires_at
            ]
            for diagnosis_id in expired:
                self._diagnoses.pop(diagnosis_id, None)

    def _trim_diagnoses(self) -> None:
        if len(self._diagnoses) <= self.max_diagnoses:
            return
        ordered = sorted(
            self._diagnoses.values(),
            key=lambda item: item.created_at,
        )
        for diagnosis in ordered[: len(self._diagnoses) - self.max_diagnoses]:
            self._diagnoses.pop(diagnosis.diagnosis_id, None)

    def _boost_summary(
        self,
        provider: dict[str, Any],
        boost: dict[str, Any],
        active_run_count: int,
    ) -> str:
        if boost["active"]:
            return "聚灵正在生效，当前已是最高推理强度"
        if active_run_count:
            return "当前任务正在运行，结束后可开启聚灵"
        if provider["provider"] != "qwen" or provider["status"] != "ready":
            return "聚灵需要可用的 Qwen 配置"
        if self.settings.qwen_reasoning_effort == "xhigh":
            return "当前 Qwen 已使用最高推理强度"
        minutes = max(1, round(self.boost_duration_seconds / 60))
        return f"将 Qwen 临时提升到最高推理强度，持续 {minutes} 分钟"

    @staticmethod
    def _diagnosis_message(
        health_state: str,
        effects: dict[str, dict[str, Any]],
    ) -> str:
        if health_state == "critical":
            return "灵机受阻，发现需要立即处理的异常。"
        if health_state == "attention":
            return "灵机微滞，发现可恢复或需确认的项目。"
        if effects["memory"]["enabled"]:
            return "月华已凝，另有一条心得可炼入知识库。"
        return "月华已凝，诸脉正常。"

    @staticmethod
    def _public_action(record: dict[str, Any]) -> dict[str, Any]:
        tool_name = str(record.get("tool_name") or "")
        effect = tool_name.removeprefix("green_bottle_") or (
            record.get("arguments") or {}
        ).get("effect")
        return {
            "action_id": record.get("action_id"),
            "status": record.get("status"),
            "effect": effect,
            "approval_status": record.get("approval_status"),
            "result": record.get("result"),
            "error": record.get("error"),
            "prepared_at": record.get("prepared_at"),
            "started_at": record.get("started_at"),
            "finished_at": record.get("finished_at"),
        }
