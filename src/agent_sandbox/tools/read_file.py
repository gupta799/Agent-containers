"""Sandboxed ReadFileTool — drop-in replacement for Claude Code's Read tool.

Read operations are allowed for any path inside the container workspace.
If audit.log_reads is enabled, every read is logged (can be high-volume).

Why audit reads?
  An agent that is exfiltrating secrets will read files before transmitting
  them.  Read auditing gives you forensic visibility even when the write
  (e.g., via curl) is blocked at the network layer.
"""

from __future__ import annotations

from typing import Any, TYPE_CHECKING

from agent_sandbox.tools.base import SandboxedTool, ToolResult

if TYPE_CHECKING:
    from agent_sandbox.audit import AuditLogger
    from agent_sandbox.backends.base import AbstractBackend


class SandboxedReadFileTool(SandboxedTool):
    """Routes Read tool calls through the sandbox backend."""

    def __init__(
        self,
        backend: "AbstractBackend",
        audit: "AuditLogger",
        *,
        container_workspace: str = "/workspace",
        audit_reads: bool = False,
    ) -> None:
        super().__init__(backend, audit)
        self._workspace = container_workspace.rstrip("/")
        self._audit_reads = audit_reads

    @property
    def name(self) -> str:
        return "read_file"

    def tool_definition(self) -> dict[str, Any]:
        return {
            "name": "read_file",
            "description": "Read the contents of a file in the sandbox.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": (
                            "File path to read. Relative paths are resolved "
                            "from the workspace root."
                        ),
                    },
                    "offset": {
                        "type": "integer",
                        "description": "Line offset to start reading from (0-indexed).",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maximum number of lines to return.",
                    },
                },
                "required": ["path"],
            },
        }

    def _resolve(self, raw_path: str) -> str:
        import posixpath
        if raw_path.startswith("/"):
            return posixpath.normpath(raw_path)
        return posixpath.normpath(posixpath.join(self._workspace, raw_path))

    async def run(self, tool_input: dict[str, Any]) -> ToolResult:
        raw_path: str = tool_input.get("path", "")
        offset: int = int(tool_input.get("offset", 0))
        limit: int | None = tool_input.get("limit")

        container_path = self._resolve(raw_path)

        if self._audit_reads:
            await self._audit.log_read(path=container_path)

        try:
            content = await self._backend.read_file(container_path)
        except FileNotFoundError:
            return ToolResult(f"File not found: {container_path}", is_error=True)
        except IsADirectoryError:
            return ToolResult(f"Path is a directory: {container_path}", is_error=True)
        except Exception as exc:
            return ToolResult(f"Read failed: {exc}", is_error=True)

        lines = content.splitlines(keepends=True)
        if offset:
            lines = lines[offset:]
        if limit is not None:
            lines = lines[:limit]

        # Return with cat -n style line numbers (1-indexed from offset).
        numbered = "".join(
            f"{offset + i + 1:>6}\t{line}"
            for i, line in enumerate(lines)
        )
        return ToolResult(numbered or "<empty file>")
