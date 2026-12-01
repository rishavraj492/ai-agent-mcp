"""MCP client for the Docs + Gmail server, with the delivery safety guards.

Guards that hold no matter what the config says:
- A tool on `delivery.denied_tools`, or any tool whose name contains "send", is never
  called (EC-GML-01). The server's gmail_send_email can never be reached from here.
- Only tools named in config/mcp.yaml can be called, and they must exist on the
  server (checked with list_tools before the first write) (EC-DOC-02).
- Tool results are parsed into ok / error code; OUTCOME_UNKNOWN is surfaced, never
  retried.
"""

from __future__ import annotations

import os
import re
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from pulse.config import McpConfig

ERROR_CODES = (
    "INVALID_INPUT", "AUTH_REQUIRED", "AUTH_REVOKED", "PERMISSION_DENIED", "NOT_FOUND",
    "RATE_LIMITED", "UNSUPPORTED_DOCUMENT", "REVISION_CONFLICT", "UPSTREAM_UNAVAILABLE",
    "UPSTREAM_ERROR", "OUTCOME_UNKNOWN", "INTERNAL_ERROR",
)
_CODE_RE = re.compile(r"\b(" + "|".join(ERROR_CODES) + r")\b")


class McpError(RuntimeError):
    """The MCP server can't be reached or is not set up as expected."""


class ToolRefused(McpError):
    """The client refused to call a tool (denied, unmapped or missing)."""


def _first_leaf(e: BaseException) -> BaseException:
    """The SDK's task groups wrap errors in ExceptionGroups; find the real one."""
    while isinstance(e, BaseExceptionGroup) and e.exceptions:
        e = e.exceptions[0]
    return e


@dataclass
class ToolOutcome:
    tool: str
    ok: bool
    data: dict[str, Any] = field(default_factory=dict)
    code: str | None = None      # server error code, e.g. OUTCOME_UNKNOWN
    message: str = ""

    @property
    def uncertain(self) -> bool:
        return self.code == "OUTCOME_UNKNOWN"


# A factory returning an async context manager that yields a connected MCP client
# with list_tools() / call_tool(). Production uses the mcp SDK; tests inject a fake.
Connector = Callable[[], AbstractAsyncContextManager[Any]]


def is_denied(tool: str, denied: list[str]) -> bool:
    return tool in denied or "send" in tool.lower()


def sdk_connector(cfg: McpConfig) -> Connector:
    """Connect with the official mcp SDK over Streamable HTTP (bearer token) or stdio."""
    from mcp.client.client import Client

    server = cfg.server

    @asynccontextmanager
    async def connect() -> AsyncIterator[Any]:
        if server.transport == "http":
            import httpx2
            from mcp.client.streamable_http import streamable_http_client

            token = (os.getenv(server.token_env) or "").strip()
            if not token:
                # Same name as the server's variable is accepted too (first token if a list).
                token = (os.getenv("MCP_AUTH_TOKENS") or "").split(",")[0].strip()
            if not token:
                raise McpError(f"{server.token_env} is not set — add the MCP server's bearer "
                               "token to .env")
            http = httpx2.AsyncClient(
                headers={"Authorization": f"Bearer {token}"}, timeout=server.timeout_seconds
            )
            async with http:
                transport = streamable_http_client(server.url, http_client=http)
                async with Client(transport, read_timeout_seconds=server.timeout_seconds) as c:
                    yield c
        else:
            from mcp.client.stdio import StdioServerParameters

            params = StdioServerParameters(command=server.command, args=server.args,
                                           env={**os.environ, **server.env})
            async with Client(params, read_timeout_seconds=server.timeout_seconds) as c:
                yield c

    return connect


def _parse_result(tool: str, result: Any) -> ToolOutcome:
    text = " ".join(getattr(c, "text", "") or "" for c in (getattr(result, "content", None) or []))
    data = getattr(result, "structuredContent", None) or getattr(result, "structured_content",
                                                                  None) or {}
    if getattr(result, "isError", False) or getattr(result, "is_error", False):
        m = _CODE_RE.search(text)
        return ToolOutcome(tool, False, {}, m.group(1) if m else "INTERNAL_ERROR", text[:300])
    return ToolOutcome(tool, True, dict(data), None, text[:300])


class McpGateway:
    """One connected session: check the tools once, then call mapped operations."""

    def __init__(self, cfg: McpConfig, denied_tools: list[str], connector: Connector | None = None):
        self.cfg = cfg
        self.denied = denied_tools
        self.connector = connector or sdk_connector(cfg)
        self.calls: list[dict[str, Any]] = []  # tool name + status only, never content
        self._client: Any = None
        self._available: set[str] = set()

    def tool_for(self, op: str) -> str:
        tool = self.cfg.tools.get(op)
        if not tool:
            raise ToolRefused(f"no tool mapped for '{op}' in config/mcp.yaml")
        if is_denied(tool, self.denied):
            raise ToolRefused(f"refusing to use '{tool}' for '{op}': sending email is not allowed")
        return tool

    def validate_mapping(self) -> None:
        """Every mapped tool is allowed and exists on the server (EC-GML-01, EC-DOC-02)."""
        for op in self.cfg.tools:
            tool = self.tool_for(op)
            if tool not in self._available:
                raise ToolRefused(f"tool '{tool}' (for '{op}') is not offered by the server; "
                                  f"available: {sorted(self._available)}")

    @asynccontextmanager
    async def session(self) -> AsyncIterator[McpGateway]:
        try:
            async with self.connector() as client:
                self._client = client
                listed = await client.list_tools()
                self._available = {t.name for t in getattr(listed, "tools", listed)}
                self.validate_mapping()
                yield self
        except (ToolRefused, McpError):
            raise
        except Exception as e:  # noqa: BLE001 - surface transport/auth failures clearly
            inner = _first_leaf(e)
            if isinstance(inner, (ToolRefused, McpError)):
                raise inner from None  # our own error, wrapped by the SDK's task group
            hint = ""
            if self.cfg.server.transport == "http":
                hint = (f" — check {self.cfg.server.url_env}, that {self.cfg.server.token_env} "
                        "matches one of the server's MCP_AUTH_TOKENS on Vercel, and that the "
                        "Google variables are set there (HTTP 503 = not configured, "
                        "401 = wrong token)")
            raise McpError(
                f"could not use the MCP server: {type(inner).__name__}: {inner}{hint}"
            ) from e
        finally:
            self._client = None

    async def call(self, op: str, arguments: dict[str, Any]) -> ToolOutcome:
        tool = self.tool_for(op)  # re-checked on every call
        if self._client is None:
            raise McpError("not connected")
        try:
            result = await self._client.call_tool(tool, arguments)
        except Exception as e:  # noqa: BLE001 - transport died mid-call: outcome unknown
            outcome = ToolOutcome(tool, False, {}, "OUTCOME_UNKNOWN",
                                  f"{type(e).__name__} during call")
        else:
            outcome = _parse_result(tool, result)
        self.calls.append({"op": op, "tool": tool, "ok": outcome.ok, "code": outcome.code})
        return outcome

    @property
    def available_tools(self) -> list[str]:
        return sorted(self._available)
