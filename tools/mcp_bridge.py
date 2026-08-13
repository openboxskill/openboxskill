"""Gated MCP client bridge with one owned async runtime and bounded lifecycle."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
import sys
from collections import Counter
from collections.abc import Awaitable, Callable
from concurrent.futures import TimeoutError as FutureTimeoutError
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import BaseModel, Field, create_model

from core.safety.approval import redact_sensitive_text
from tools.interaction import infer_interaction_spec, set_interaction_spec
from tools.risk import ToolRisk, set_tool_risk

MAX_TOOL_NAME = 64
MAX_TOOLS_PER_SERVER = 200
_SLUG_PATTERN = re.compile(r"[^a-z0-9_]+")
_PRIMITIVES: dict[str, type[Any]] = {
    "string": str,
    "integer": int,
    "number": float,
    "boolean": bool,
}


@dataclass(slots=True)
class MCPConnection:
    """One initialized MCP session and its transport cleanup callback."""

    server: dict[str, Any]
    session: Any
    close: Callable[[], Awaitable[None]]
    tools: list[Any]


@dataclass(frozen=True, slots=True)
class MCPToolRoute:
    """Stable local name mapped to one remote server tool."""

    local_name: str
    server_id: str
    remote_name: str
    description: str
    input_schema: dict[str, Any]
    fallback_payload: bool


SessionFactory = Callable[
    [dict[str, Any]],
    Awaitable[tuple[Any, Callable[[], Awaitable[None]]]],
]


class MCPBridge:
    """Connect configured MCP servers and expose fail-closed LangChain tools."""

    def __init__(
        self,
        servers: list[dict[str, Any]],
        *,
        connect_timeout_seconds: float = 10.0,
        call_timeout_seconds: float = 30.0,
        require_approval: bool = True,
        session_factory: SessionFactory | None = None,
    ) -> None:
        self.servers = [
            dict(server)
            for server in servers
            if bool(server.get("enabled", True))
        ]
        self.connect_timeout_seconds = connect_timeout_seconds
        self.call_timeout_seconds = call_timeout_seconds
        self.require_approval = require_approval
        self._session_factory = session_factory
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: Thread | None = None
        self._ready = Event()
        self._lock = Lock()
        self._connections: dict[str, MCPConnection] = {}
        self._routes: dict[str, MCPToolRoute] = {}
        self._status: dict[str, dict[str, Any]] = {}
        self._reconnecting: set[str] = set()
        self._closed = False
        self._errlog = None

    def start(self) -> list[BaseTool]:
        """Start one background loop, connect servers concurrently, build tools."""
        if not self.servers:
            return []
        with self._lock:
            if self._closed:
                return []
            if self._loop is None:
                self._thread = Thread(
                    target=self._run_loop,
                    name="bigbox-mcp-runtime",
                    daemon=True,
                )
                self._thread.start()
        if not self._ready.wait(timeout=5):
            raise RuntimeError("MCP runtime loop did not start")
        future = asyncio.run_coroutine_threadsafe(
            self._connect_all(),
            self._require_loop(),
        )
        overall_timeout = max(
            5.0,
            self.connect_timeout_seconds * max(len(self.servers), 1) + 2,
        )
        try:
            future.result(timeout=overall_timeout)
        except FutureTimeoutError:
            future.cancel()
        self._build_routes()
        return [self._make_tool(route) for route in self._routes.values()]

    def call_tool(
        self,
        local_name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        """Call through the owned loop and return a structured safe result."""
        route = self._routes.get(local_name)
        if route is None:
            return self._failure("UnknownMCPTool")
        loop = self._loop
        if loop is None or self._closed:
            return self._failure("MCPBridgeClosed")
        future = asyncio.run_coroutine_threadsafe(
            self._call_remote(route, arguments),
            loop,
        )
        try:
            return future.result(timeout=self.call_timeout_seconds + 1)
        except FutureTimeoutError:
            future.cancel()
            return self._failure("MCPToolTimeout")
        except Exception as exc:  # noqa: BLE001 - thread boundary
            return self._failure(type(exc).__name__)

    def diagnostics(self) -> dict[str, Any]:
        """Return only non-secret connection state."""
        interaction_counts = Counter(
            spec.surface
            for route in self._routes.values()
            if (spec := infer_interaction_spec(route.remote_name)) is not None
        )
        return {
            "backend": "mcp",
            "status": "ready" if self._connections else "unavailable",
            "servers": [
                {
                    "id": server.get("id"),
                    "name": server.get("name"),
                    **self._status.get(
                        str(server.get("id")),
                        {"status": "pending", "tools": 0},
                    ),
                }
                for server in self.servers
            ],
            "tools": len(self._routes),
            "interactions": dict(interaction_counts),
        }

    def close(self) -> bool:
        """Idempotently close sessions, transports, subprocesses, and loop."""
        with self._lock:
            if self._closed:
                return True
            self._closed = True
            loop = self._loop
            thread = self._thread
        if loop is None:
            return True
        future = asyncio.run_coroutine_threadsafe(self._close_all(), loop)
        try:
            future.result(timeout=max(self.connect_timeout_seconds, 5.0))
        except Exception:  # noqa: BLE001 - shutdown best effort
            future.cancel()
        loop.call_soon_threadsafe(loop.stop)
        if thread is not None:
            thread.join(timeout=5)
        if self._errlog is not None:
            self._errlog.close()
            self._errlog = None
        return thread is None or not thread.is_alive()

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._errlog = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
        self._ready.set()
        loop.run_forever()
        pending = asyncio.all_tasks(loop)
        for task in pending:
            task.cancel()
        if pending:
            loop.run_until_complete(
                asyncio.gather(*pending, return_exceptions=True)
            )
        loop.close()

    async def _connect_all(self) -> None:
        await asyncio.gather(
            *(self._connect_server(server) for server in self.servers),
            return_exceptions=True,
        )

    async def _connect_server(self, server: dict[str, Any]) -> None:
        server_id = str(server.get("id") or "")
        if not server_id:
            return
        owner: asyncio.Task[None] | None = None
        try:
            async with asyncio.timeout(self.connect_timeout_seconds):
                ready = asyncio.get_running_loop().create_future()
                stop = asyncio.Event()
                owner = asyncio.create_task(
                    self._own_server(server, stop, ready),
                    name=f"bigbox-mcp-{server_id}",
                )
                session, tools = await ready

            async def close_owned() -> None:
                stop.set()
                if owner is not None:
                    await owner

            connection = MCPConnection(
                server=server,
                session=session,
                close=close_owned,
                tools=tools,
            )
            old = self._connections.pop(server_id, None)
            if old is not None:
                await old.close()
            self._connections[server_id] = connection
            self._status[server_id] = {
                "status": "ready",
                "tools": len(connection.tools),
            }
        except Exception as exc:  # noqa: BLE001 - isolate one server
            self._status[server_id] = {
                "status": "unavailable",
                "tools": 0,
                "error_type": type(exc).__name__,
            }
            if owner is not None and not owner.done():
                owner.cancel()
                await asyncio.gather(owner, return_exceptions=True)

    async def _own_server(
        self,
        server: dict[str, Any],
        stop: asyncio.Event,
        ready: asyncio.Future[tuple[Any, list[Any]]],
    ) -> None:
        close: Callable[[], Awaitable[None]] | None = None
        try:
            if self._session_factory is not None:
                session, close = await self._session_factory(server)
            else:
                session, close = await self._open_server(server)
            await session.initialize()
            tools = await self._list_tools(session)
            ready.set_result((session, tools))
            await stop.wait()
        except BaseException as exc:
            if not ready.done():
                ready.set_exception(exc)
            elif not isinstance(exc, asyncio.CancelledError):
                raise
        finally:
            if close is not None:
                await close()

    @staticmethod
    async def _list_tools(session: Any) -> list[Any]:
        tools = []
        cursor: str | None = None
        seen_cursors = set()
        while len(tools) < MAX_TOOLS_PER_SERVER:
            listed = (
                await session.list_tools()
                if cursor is None
                else await session.list_tools(cursor=cursor)
            )
            tools.extend(
                list(listed.tools)[: MAX_TOOLS_PER_SERVER - len(tools)]
            )
            next_cursor = getattr(listed, "nextCursor", None)
            if not next_cursor:
                break
            cursor = str(next_cursor)
            if cursor in seen_cursors:
                raise RuntimeError("MCP list_tools repeated a cursor")
            seen_cursors.add(cursor)
        return tools

    async def _open_server(
        self,
        server: dict[str, Any],
    ) -> tuple[Any, Callable[[], Awaitable[None]]]:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.sse import sse_client
        from mcp.client.stdio import stdio_client
        from mcp.client.streamable_http import streamable_http_client

        stack = AsyncExitStack()
        try:
            transport = str(server.get("transport", "stdio"))
            if transport == "stdio":
                command = self._resolve_executable(str(server.get("command") or ""))
                parameters = StdioServerParameters(
                    command=command,
                    args=[str(item) for item in server.get("args", [])],
                    env={
                        str(key): str(value)
                        for key, value in dict(
                            server.get("environment") or {}
                        ).items()
                    },
                    cwd=str(server.get("cwd")) if server.get("cwd") else None,
                )
                streams = await stack.enter_async_context(
                    stdio_client(parameters, errlog=self._errlog or sys.stderr)
                )
                read, write = streams
            elif transport == "http":
                streams = await stack.enter_async_context(
                    streamable_http_client(str(server.get("url") or ""))
                )
                read, write, _ = streams
            elif transport == "sse":
                streams = await stack.enter_async_context(
                    sse_client(
                        str(server.get("url") or ""),
                        timeout=self.connect_timeout_seconds,
                    )
                )
                read, write = streams
            else:
                raise ValueError("Unsupported MCP transport")
            session = await stack.enter_async_context(ClientSession(read, write))
            return session, stack.aclose
        except Exception:
            await stack.aclose()
            raise

    async def _call_remote(
        self,
        route: MCPToolRoute,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        connection = self._connections.get(route.server_id)
        if connection is None:
            return self._failure("MCPServerUnavailable")
        try:
            async with asyncio.timeout(self.call_timeout_seconds):
                result = await connection.session.call_tool(
                    route.remote_name,
                    arguments=arguments,
                )
        except TimeoutError:
            self._schedule_reconnect(route.server_id)
            return self._failure("MCPToolTimeout")
        except Exception as exc:  # noqa: BLE001 - isolate remote failure
            self._schedule_reconnect(route.server_id)
            return self._failure(type(exc).__name__)
        if bool(getattr(result, "isError", False)):
            return self._failure(
                "MCPToolError",
                content=self._safe_content(getattr(result, "content", [])),
            )
        return {
            "ok": True,
            "is_error": False,
            "content": self._safe_content(getattr(result, "content", [])),
            "structured_content": self._safe_structured(
                getattr(result, "structuredContent", None)
            ),
        }

    def _schedule_reconnect(self, server_id: str) -> None:
        if server_id in self._reconnecting or self._closed:
            return
        self._reconnecting.add(server_id)
        asyncio.create_task(self._reconnect(server_id))

    async def _reconnect(self, server_id: str) -> None:
        try:
            connection = self._connections.pop(server_id, None)
            if connection is not None:
                await connection.close()
            server = next(
                (
                    item
                    for item in self.servers
                    if str(item.get("id")) == server_id
                ),
                None,
            )
            if server is None:
                return
            for delay in (0.25, 0.5, 1.0):
                if self._closed:
                    return
                await asyncio.sleep(delay)
                await self._connect_server(server)
                if server_id in self._connections:
                    return
        finally:
            self._reconnecting.discard(server_id)

    async def _close_all(self) -> None:
        connections = list(self._connections.values())
        self._connections.clear()
        if connections:
            await asyncio.gather(
                *(connection.close() for connection in connections),
                return_exceptions=True,
            )
        self._routes.clear()

    def _build_routes(self) -> None:
        routes: dict[str, MCPToolRoute] = {}
        discovered = []
        for server_id in sorted(self._connections):
            connection = self._connections[server_id]
            server_slug = self._slug(
                str(connection.server.get("name") or server_id)
            )
            for remote_tool in sorted(
                connection.tools,
                key=lambda item: str(item.name),
            ):
                remote_name = str(remote_tool.name)
                seed = f"mcp__{server_slug}__{self._slug(remote_name)}"
                discovered.append(
                    (
                        seed,
                        server_id,
                        remote_name,
                        remote_tool,
                    )
                )
        collisions = Counter(seed[:MAX_TOOL_NAME] for seed, *_ in discovered)
        for seed, server_id, remote_name, remote_tool in discovered:
            identity = f"{server_id}:{remote_name}"
            truncated = seed[:MAX_TOOL_NAME]
            local_name = (
                self._hashed_name(seed, identity)
                if collisions[truncated] > 1
                else truncated
            )
            if local_name in routes:
                local_name = self._hashed_name(seed, identity)
            schema = self._schema_dict(remote_tool)
            _, fallback = self._schema_model(local_name, schema)
            routes[local_name] = MCPToolRoute(
                local_name=local_name,
                server_id=server_id,
                remote_name=remote_name,
                    description=str(
                        getattr(remote_tool, "description", None)
                        or f"MCP tool {remote_name}"
                    )[:1_000],
                input_schema=schema,
                fallback_payload=fallback,
            )
        self._routes = routes

    def _make_tool(self, route: MCPToolRoute) -> BaseTool:
        args_schema, fallback_payload = self._schema_model(
            route.local_name,
            route.input_schema,
        )

        def invoke_remote(**kwargs: Any) -> dict[str, Any]:
            arguments = (
                dict(kwargs.get("payload") or {})
                if fallback_payload
                else kwargs
            )
            result = self.call_tool(route.local_name, arguments)
            if result["is_error"]:
                raise RuntimeError(
                    f"MCP tool failed: {result['error_type']}"
                )
            return result

        tool = StructuredTool.from_function(
            func=invoke_remote,
            name=route.local_name,
            description=(
                f"{route.description}。来自已配置 MCP server；"
                "服务端注解不代表本地信任。"
            ),
            args_schema=args_schema,
            infer_schema=False,
        )
        server = next(
            item
            for item in self.servers
            if str(item.get("id")) == route.server_id
        )
        read_only = route.remote_name in set(
            server.get("read_only_tools") or []
        )
        allow_without_approval = read_only and not self.require_approval
        tool = set_tool_risk(
            tool,
            ToolRisk(
                "read" if allow_without_approval else "execute",
                f"调用 MCP 工具 {route.remote_name}",
                "never" if allow_without_approval else "always",
                external_side_effect=True,
            ),
        )
        interaction = infer_interaction_spec(route.remote_name)
        return set_interaction_spec(tool, interaction) if interaction else tool

    @classmethod
    def _schema_model(
        cls,
        local_name: str,
        schema: dict[str, Any],
    ) -> tuple[type[BaseModel], bool]:
        if schema.get("type", "object") != "object":
            return cls._payload_model(local_name), True
        properties = schema.get("properties")
        if not isinstance(properties, dict):
            return cls._payload_model(local_name), True
        required = set(schema.get("required") or [])
        fields: dict[str, tuple[Any, Any]] = {}
        for name, raw in properties.items():
            if (
                not isinstance(name, str)
                or not name.isidentifier()
                or name.startswith("_")
                or not isinstance(raw, dict)
            ):
                return cls._payload_model(local_name), True
            field_type = cls._json_type(raw)
            if field_type is None:
                return cls._payload_model(local_name), True
            description = str(raw.get("description") or "")
            if name in required:
                fields[name] = (field_type, Field(..., description=description))
            else:
                fields[name] = (
                    field_type | None,
                    Field(default=raw.get("default"), description=description),
                )
        model = create_model(
            f"MCPArgs_{hashlib.sha1(local_name.encode()).hexdigest()[:10]}",
            **fields,
        )
        return model, False

    @staticmethod
    def _payload_model(local_name: str) -> type[BaseModel]:
        return create_model(
            f"MCPPayload_{hashlib.sha1(local_name.encode()).hexdigest()[:10]}",
            payload=(
                dict[str, Any],
                Field(
                    ...,
                    description="Raw JSON object for an unsupported MCP schema",
                ),
            ),
        )

    @staticmethod
    def _json_type(schema: dict[str, Any]) -> Any | None:
        kind = schema.get("type")
        if kind in _PRIMITIVES:
            return _PRIMITIVES[str(kind)]
        if kind == "array":
            items = schema.get("items")
            if not isinstance(items, dict):
                return None
            item_type = _PRIMITIVES.get(str(items.get("type")))
            return list[item_type] if item_type is not None else None
        return None

    @staticmethod
    def _schema_dict(tool: Any) -> dict[str, Any]:
        schema = getattr(tool, "inputSchema", None)
        return dict(schema) if isinstance(schema, dict) else {}

    @staticmethod
    def _safe_content(content: Any) -> list[dict[str, Any]]:
        safe = []
        for item in list(content or []):
            if getattr(item, "type", "") == "text":
                safe.append(
                    {
                        "type": "text",
                        "text": redact_sensitive_text(
                            str(getattr(item, "text", ""))
                        ),
                    }
                )
            else:
                safe.append({"type": str(getattr(item, "type", "unknown"))})
        return safe

    @classmethod
    def _safe_structured(cls, value: Any) -> Any:
        if isinstance(value, str):
            return redact_sensitive_text(value)
        if isinstance(value, list):
            return [cls._safe_structured(item) for item in value]
        if isinstance(value, dict):
            return {
                str(key): cls._safe_structured(item)
                for key, item in value.items()
            }
        if value is None or isinstance(value, (bool, int, float)):
            return value
        return str(type(value).__name__)

    @staticmethod
    def _failure(
        error_type: str,
        *,
        content: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        return {
            "ok": False,
            "is_error": True,
            "error_type": error_type,
            "content": content or [],
        }

    @staticmethod
    def _resolve_executable(command: str) -> str:
        candidate = Path(command)
        resolved = (
            str(candidate.resolve())
            if candidate.is_file()
            else shutil.which(command)
        )
        if not resolved:
            raise FileNotFoundError("Configured MCP executable was not found")
        return resolved

    @staticmethod
    def _slug(value: str) -> str:
        slug = _SLUG_PATTERN.sub(
            "_",
            value.strip().casefold().replace("-", "_"),
        ).strip("_")
        return slug or "server"

    @staticmethod
    def _hashed_name(seed: str, identity: str) -> str:
        suffix = "_" + hashlib.sha1(identity.encode()).hexdigest()[:8]
        return seed[: MAX_TOOL_NAME - len(suffix)] + suffix

    def _require_loop(self) -> asyncio.AbstractEventLoop:
        if self._loop is None:
            raise RuntimeError("MCP runtime loop is unavailable")
        return self._loop
