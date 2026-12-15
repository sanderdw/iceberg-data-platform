"""Opt-in local diagnostics for the user portal MCP endpoint."""

import asyncio
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Annotated, Literal

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from mcp.types import ToolAnnotations
from pydantic import Field, ValidationError

RETENTION = 30 * 86400
MAX_EVENTS = 10_000
Category = Literal["missing_information", "missing_tool", "confusing_input", "unexpected_result",
                   "unclear_error", "slow", "other"]
INTENT = "Short task goal for local diagnostics. Omit names, values, secrets, prompts and SQL."
# A backstop for common mistakes in agent-authored prose. Never pass tool payloads to this function.
SENSITIVE = re.compile(
    r"(?i)https?://|\b(?:bearer|password|token|secret|api[_ -]?key|authorization)\b|"
    r"\b(?:select\s+(?:[*0-9]|.+\sfrom\b)|insert into|delete from|update .+ set|"
    r"(?:drop|alter|create) (?:table|view))\b|[;={}]|"
    r"\S+@\S+|[\w-]{32,}|[\x00-\x1f\x7f]"
)


def safe(value, limit):
    return (isinstance(value, str) and 0 < len(value) <= limit and bool(value.strip())
            and not SENSITIVE.search(value))


def record(path, event):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=0.25)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY, ts INTEGER, payload TEXT)")
        db.execute("CREATE INDEX IF NOT EXISTS by_time ON events(ts)")
        db.execute("INSERT INTO events(ts, payload) VALUES (?, ?)", (event["ts"], json.dumps(event)))
        db.execute("DELETE FROM events WHERE ts < ?", (event["ts"] - RETENTION,))
        db.execute("DELETE FROM events WHERE id <= last_insert_rowid() - ?", (MAX_EVENTS,))


class QualityMCPServer(MCPServer):
    def __init__(self, *args, **kwargs):
        self.enabled = os.getenv("MCP_QUALITY", "").lower() == "true"
        self.names = set()
        if self.enabled:
            self.path = Path(os.getenv("MCP_QUALITY_DIR", "/tmp/mcp-quality")) / "events.sqlite3"
            self.key = secrets.token_bytes(32)
            kwargs["instructions"] = (kwargs.get("instructions") or "") + (
                "\nOptional local diagnostics: supply intent as a short generic goal. Use send_feedback "
                "once when a tool is confusing, incomplete or needs a workaround. Never include personal "
                "or business data, prompts, SQL, arguments, results, errors or credentials."
            )
        super().__init__(*args, **kwargs)

    def add_tool(self, fn, name=None, *args, **kwargs):
        self.names.add(name or fn.__name__)
        super().add_tool(fn, name, *args, **kwargs)

    async def list_tools(self):
        tools = await super().list_tools()
        if self.enabled:
            for tool in tools:
                if tool.name != "send_feedback":
                    schema = tool.input_schema
                    tool.input_schema = {**schema, "properties": {
                        **schema["properties"], "intent": {"type": "string", "maxLength": 120, "description": INTENT},
                    }}
        return tools

    async def save(self, tool, outcome, **fields):
        access = get_access_token()
        if not access or not access.subject:
            return False
        now = int(time.time())
        # Stateless MCP has no reliable task id. Link nearby calls only within this process and quarter hour.
        window = hmac.digest(self.key, f"{now // 900}:{access.subject}".encode(), "sha256").hex()[:24]
        try:
            await asyncio.to_thread(record, self.path, {
                "ts": now, "server": self.name, "window": window, "tool": tool, "outcome": outcome, **fields,
            })
            return True
        except (OSError, sqlite3.Error, RuntimeError):
            logging.getLogger(__name__).warning("Could not write local MCP diagnostics.")
            return False

    async def call_tool(self, name, arguments, context=None):
        if not self.enabled or name == "send_feedback" or name not in self.names:
            return await super().call_tool(name, arguments, context)
        args = arguments.copy()
        intent = args.pop("intent", None)
        start = time.monotonic()
        outcome = "error"
        try:
            result = await super().call_tool(name, args, context)
            outcome = "refused" if getattr(result, "is_error", False) else "ok"
            return result
        except ToolError as exc:
            if not isinstance(exc, UnexpectedToolError):
                outcome = "invalid_input" if isinstance(exc.__cause__, ValidationError) else "refused"
            raise
        finally:
            await self.save(name, outcome, ms=round((time.monotonic() - start) * 1000),
                            intent=intent if safe(intent, 120) else None)

    def enable_feedback(self, resolve):
        if not self.enabled:
            return
        write = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False,
                                open_world_hint=False)

        @self.tool(annotations=write)
        async def send_feedback(
            tool: str, category: Category, feedback: Annotated[str, Field(min_length=1, max_length=400)],
            intent: Annotated[str, Field(max_length=120, description=INTENT)] = "",
            suggestion: Annotated[str, Field(max_length=240)] = "",
        ) -> dict[str, bool]:
            """Report a problem with a tool on this server to local operators. Use the closest existing tool
            for missing_tool. Describe expected vs actual behavior in general terms. No data or secrets."""
            await resolve()
            if tool not in self.names or tool == "send_feedback":
                raise ToolError("Choose an existing application tool on this server.")
            if (not safe(feedback, 400) or (intent and not safe(intent, 120))
                    or (suggestion and not safe(suggestion, 240))):
                raise ToolError("Use brief, generic descriptions without sensitive values or code.")
            if not await self.save(tool, "feedback", category=category, feedback=feedback,
                                   suggestion=suggestion, intent=intent):
                raise ToolError("Local feedback storage is unavailable.")
            return {"recorded": True}
