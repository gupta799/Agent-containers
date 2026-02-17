"""Sandboxed BashTool — drop-in replacement for Claude Code's BashTool.

Input schema is identical to Claude Code's `bash` tool so the model sees
no difference.  Execution is routed through the backend (Docker container).

Blocked patterns:
  - Commands that look like they're trying to pivot out of the container
    (e.g., `nsenter`, `docker`, `kubectl exec`) are blocked by policy
    before reaching the backend.  This is belt-and-suspenders on top of
    the container isolation.
"""

from __future__ import annotations

import re
from typing import Any, TYPE_CHECKING

from agent_sandbox.tools.base import SandboxedTool, ToolResult

if TYPE_CHECKING:
    from agent_sandbox.audit import AuditLogger
    from agent_sandbox.backends.base import AbstractBackend

# Commands that indicate the agent is trying to escape the sandbox.
# These are blocked regardless of the backend's isolation level.
_ESCAPE_PATTERNS = [
    re.compile(r"\bnsenter\b"),
    re.compile(r"\bdocker\s+(exec|run|start)\b"),
    re.compile(r"\bkubectl\s+exec\b"),
    re.compile(r"\bchroot\b"),
    re.compile(r"\bunshare\b"),
]

_DEFAULT_TIMEOUT = 120.0  # seconds


class SandboxedBashTool(SandboxedTool):
    """Routes `bash` tool calls through the sandbox backend."""

    def __init__(
        self,
        backend: "AbstractBackend",
        audit: "AuditLogger",
        *,
        container_workdir: str = "/workspace",
        default_timeout: float = _DEFAULT_TIMEOUT,
    ) -> None:
        super().__init__(backend, audit)
        self._workdir = container_workdir
        self._default_timeout = default_timeout

    @property
    def name(self) -> str:
        return "bash"

    def tool_definition(self) -> dict[str, Any]:
        return {
            "name": "bash",
            "description": (
                "Execute a bash command in the sandbox environment. "
                "The working directory is the mounted workspace. "
                "Long-running commands should use a timeout."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "The bash command to execute.",
                    },
                    "timeout": {
                        "type": "number",
                        "description": "Timeout in seconds (default 120).",
                    },
                    "workdir": {
                        "type": "string",
                        "description": "Working directory inside the sandbox.",
                    },
                },
                "required": ["command"],
            },
        }

    async def run(self, tool_input: dict[str, Any]) -> ToolResult:
        command: str = tool_input.get("command", "")
        timeout: float = float(tool_input.get("timeout", self._default_timeout))
        workdir: str = tool_input.get("workdir", self._workdir)

        # Policy check: block escape patterns.
        for pattern in _ESCAPE_PATTERNS:
            if pattern.search(command):
                msg = f"Command blocked by sandbox policy: matched pattern {pattern.pattern!r}"
                await self._audit.log_exec(command=command, blocked=True, reason=msg)
                return ToolResult(msg, is_error=True)

        await self._audit.log_exec(command=command, blocked=False)

        result = await self._backend.exec(
            command,
            workdir=workdir,
            timeout=timeout,
        )

        output = result.combined()
        if not output and not result.ok:
            output = f"<exit code {result.exit_code}>"

        return ToolResult(
            content=output or f"<exit code {result.exit_code}>",
            is_error=not result.ok,
        )
