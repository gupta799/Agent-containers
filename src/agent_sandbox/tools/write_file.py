"""Sandboxed WriteFileTool — drop-in replacement for Claude Code's Write tool.

Write paths are validated against the configured writable set before
the write is forwarded to the backend.  Attempts to write outside
writable paths return an error without touching the backend.

Path translation:
  container_path = container_workspace + "/" + relative_path_from_input
"""

from __future__ import annotations

import posixpath
from pathlib import PurePosixPath
from typing import Any, TYPE_CHECKING

from agent_sandbox.tools.base import SandboxedTool, ToolResult

if TYPE_CHECKING:
    from agent_sandbox.audit import AuditLogger
    from agent_sandbox.backends.base import AbstractBackend


class SandboxedWriteFileTool(SandboxedTool):
    """Routes Write tool calls through the sandbox backend with path enforcement."""

    def __init__(
        self,
        backend: "AbstractBackend",
        audit: "AuditLogger",
        *,
        container_workspace: str = "/workspace",
        writable_container_paths: list[str] | None = None,
    ) -> None:
        super().__init__(backend, audit)
        self._workspace = container_workspace.rstrip("/")
        # Normalised writable paths inside the container.
        self._writable: list[str] = [
            self._normalise(p)
            for p in (writable_container_paths or [posixpath.join(self._workspace, ".agent_out")])
        ]

    def _normalise(self, path: str) -> str:
        """Return a normalised container-absolute path."""
        if path.startswith("/"):
            return posixpath.normpath(path)
        return posixpath.normpath(posixpath.join(self._workspace, path))

    def _is_writable(self, container_path: str) -> bool:
        normalised = posixpath.normpath(container_path)
        for writable in self._writable:
            # A path is writable if it IS the writable root or is under it.
            if normalised == writable or normalised.startswith(writable.rstrip("/") + "/"):
                return True
        return False

    @property
    def name(self) -> str:
        return "write_file"

    def tool_definition(self) -> dict[str, Any]:
        return {
            "name": "write_file",
            "description": (
                "Write content to a file in the sandbox. "
                "Only paths under the writable directories are allowed "
                "(typically .agent_out/ and /tmp)."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "path": {
                        "type": "string",
                        "description": (
                            "File path to write. Relative paths are resolved "
                            "from the workspace root."
                        ),
                    },
                    "content": {
                        "type": "string",
                        "description": "UTF-8 content to write.",
                    },
                },
                "required": ["path", "content"],
            },
        }

    async def run(self, tool_input: dict[str, Any]) -> ToolResult:
        raw_path: str = tool_input.get("path", "")
        content: str = tool_input.get("content", "")

        container_path = self._normalise(raw_path)

        if not self._is_writable(container_path):
            msg = (
                f"Write denied: '{raw_path}' is outside writable paths. "
                f"Write to .agent_out/ instead."
            )
            await self._audit.log_write(path=container_path, denied=True, reason=msg)
            return ToolResult(msg, is_error=True)

        await self._audit.log_write(path=container_path, denied=False)

        try:
            await self._backend.write_file(container_path, content)
        except Exception as exc:
            return ToolResult(f"Write failed: {exc}", is_error=True)

        return ToolResult(f"Wrote {len(content)} bytes to {container_path}")
