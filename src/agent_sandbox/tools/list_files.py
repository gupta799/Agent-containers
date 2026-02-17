"""Sandboxed ListFilesTool — drop-in replacement for Claude Code's Glob/LS tools.

List operations are scoped to paths inside the container workspace.
The tool name matches Claude Code's glob tool name so the swap is
transparent to the model.
"""

from __future__ import annotations

import fnmatch
import posixpath
from typing import Any, TYPE_CHECKING

from agent_sandbox.tools.base import SandboxedTool, ToolResult

if TYPE_CHECKING:
    from agent_sandbox.audit import AuditLogger
    from agent_sandbox.backends.base import AbstractBackend


class SandboxedListFilesTool(SandboxedTool):
    """Routes Glob/list_files tool calls through the sandbox backend."""

    def __init__(
        self,
        backend: "AbstractBackend",
        audit: "AuditLogger",
        *,
        container_workspace: str = "/workspace",
    ) -> None:
        super().__init__(backend, audit)
        self._workspace = container_workspace.rstrip("/")

    @property
    def name(self) -> str:
        return "list_files"

    def tool_definition(self) -> dict[str, Any]:
        return {
            "name": "list_files",
            "description": (
                "List files in the sandbox workspace matching a glob pattern. "
                "Returns paths relative to the workspace root."
            ),
            "input_schema": {
                "type": "object",
                "properties": {
                    "pattern": {
                        "type": "string",
                        "description": (
                            "Glob pattern to match files, e.g. '**/*.py' or 'src/**/*.ts'. "
                            "Defaults to '**/*' (all files)."
                        ),
                    },
                    "path": {
                        "type": "string",
                        "description": (
                            "Directory to search in. Defaults to workspace root."
                        ),
                    },
                },
                "required": [],
            },
        }

    def _resolve(self, raw_path: str) -> str:
        if raw_path.startswith("/"):
            return posixpath.normpath(raw_path)
        return posixpath.normpath(posixpath.join(self._workspace, raw_path))

    async def run(self, tool_input: dict[str, Any]) -> ToolResult:
        pattern: str = tool_input.get("pattern", "**/*")
        raw_path: str = tool_input.get("path", "")
        search_root = self._resolve(raw_path) if raw_path else self._workspace

        try:
            all_paths = await self._backend.list_files(search_root, pattern=pattern)
        except Exception as exc:
            return ToolResult(f"list_files failed: {exc}", is_error=True)

        # Apply glob filter client-side (backend returns all files; we filter
        # here so we don't need to depend on shell glob semantics inside the
        # container).
        matched = [
            p for p in all_paths
            if fnmatch.fnmatch(p, pattern) or pattern == "**/*"
        ]

        if not matched:
            return ToolResult("<no files matched>")

        return ToolResult("\n".join(sorted(matched)))
