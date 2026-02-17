"""Base class for all sandboxed tool implementations.

Each tool:
  1. Exposes an Anthropic-compatible tool definition (name, description,
     input_schema) via `tool_definition()`.
  2. Implements `async run(tool_input)` which routes through the backend.
  3. Emits structured audit log entries via the shared AuditLogger.
  4. Enforces write-path policy before forwarding to the backend.

The SDK tool-swap pattern works like this:

    # Instead of passing Claude Code's default tools to the agent loop:
    tools = [bash_tool, write_tool, read_tool, list_tool]

    # You pass the sandboxed equivalents:
    tools = sandbox.tools()   # returns list[SandboxedTool]

    # The agent loop calls tool.tool_definition() to build the API payload,
    # then dispatches tool_use blocks to tool.run(input).

This keeps the swap invisible to the agent — it sees identical schemas.
"""

from __future__ import annotations

import abc
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from agent_sandbox.audit import AuditLogger
    from agent_sandbox.backends.base import AbstractBackend


class ToolResult:
    """
    Mirrors the shape Claude Code uses for tool results.

    ``content`` is always a plain string so we can forward it as a
    tool_result block in the Anthropic messages API without extra
    serialisation logic.
    """

    def __init__(self, content: str, *, is_error: bool = False) -> None:
        self.content = content
        self.is_error = is_error

    def to_api_block(self, tool_use_id: str) -> dict[str, Any]:
        """Serialise to an Anthropic tool_result content block."""
        return {
            "type": "tool_result",
            "tool_use_id": tool_use_id,
            "content": self.content,
            "is_error": self.is_error,
        }


class SandboxedTool(abc.ABC):
    """Base for all sandboxed tool implementations."""

    def __init__(self, backend: "AbstractBackend", audit: "AuditLogger") -> None:
        self._backend = backend
        self._audit = audit

    # ------------------------------------------------------------------
    # Subclasses implement these two methods.
    # ------------------------------------------------------------------

    @property
    @abc.abstractmethod
    def name(self) -> str:
        """Tool name as registered in the Anthropic API schema."""

    @abc.abstractmethod
    def tool_definition(self) -> dict[str, Any]:
        """Return the full Anthropic tool definition dict."""

    @abc.abstractmethod
    async def run(self, tool_input: dict[str, Any]) -> ToolResult:
        """Execute the tool and return a ToolResult."""
