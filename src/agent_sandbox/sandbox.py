"""Main Sandbox class — the primary user-facing API.

Usage (context manager)::

    async with Sandbox.from_yaml("sandbox.yaml") as sb:
        tools = sb.tools()          # list[SandboxedTool] for the agent runner
        result = await sb.exec("pytest tests/")
        outputs = sb.overlay.sync_workspace()

    # Outside the context: patch can be applied after human review.
    patch_result = await apply_patch(
        sb.overlay.agent_out_path,
        workspace_root=Path("."),
        audit=sb.audit,
    )

The ``runner`` module builds on top of Sandbox to drive the full agent loop.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any, TYPE_CHECKING

from agent_sandbox.schema import SandboxConfig, BackendKind
from agent_sandbox.audit import AuditLogger
from agent_sandbox.overlay import WorkspaceOverlay
from agent_sandbox.tools import (
    SandboxedBashTool,
    SandboxedWriteFileTool,
    SandboxedReadFileTool,
    SandboxedListFilesTool,
    SandboxedTool,
)

if TYPE_CHECKING:
    from agent_sandbox.backends.base import AbstractBackend, ExecResult

CONTAINER_WORKSPACE = "/workspace"


class Sandbox:
    """
    Lifecycle manager and tool factory for one agent sandbox run.

    Instantiate with Sandbox.from_yaml() or Sandbox(config, workspace).
    Use as an async context manager — backend is started on entry and
    stopped (container removed) on exit regardless of exceptions.
    """

    def __init__(
        self,
        config: SandboxConfig,
        workspace: Path,
        *,
        run_id: str | None = None,
    ) -> None:
        self.config = config
        self.workspace = workspace.resolve()
        self.run_id = run_id or str(uuid.uuid4())[:8]

        self.audit = AuditLogger(config.audit, run_id=self.run_id)
        self.overlay = WorkspaceOverlay(config, self.workspace)
        self._backend: AbstractBackend = self._build_backend()

    # ------------------------------------------------------------------
    # Construction helpers
    # ------------------------------------------------------------------

    @classmethod
    def from_yaml(
        cls,
        path: str | Path = "sandbox.yaml",
        *,
        workspace: Path | None = None,
        run_id: str | None = None,
    ) -> "Sandbox":
        """Load configuration from sandbox.yaml and create a Sandbox."""
        config_path = Path(path).resolve()
        config = SandboxConfig.from_yaml(config_path)
        ws = workspace or (config_path.parent / config.workspace.src).resolve()
        return cls(config, ws, run_id=run_id)

    @classmethod
    def from_config(
        cls,
        config: SandboxConfig,
        workspace: Path,
        *,
        run_id: str | None = None,
    ) -> "Sandbox":
        return cls(config, workspace, run_id=run_id)

    def _build_backend(self) -> "AbstractBackend":
        kind = self.config.backend.kind
        if kind == BackendKind.docker:
            from agent_sandbox.backends.docker import DockerBackend
            return DockerBackend(
                self.config,
                self.workspace,
                container_workspace=CONTAINER_WORKSPACE,
            )
        elif kind == BackendKind.gvisor:
            # gVisor is the same DockerBackend with runtime='runsc'.
            # The schema validator sets backend.runtime automatically.
            from agent_sandbox.backends.docker import DockerBackend
            return DockerBackend(
                self.config,
                self.workspace,
                container_workspace=CONTAINER_WORKSPACE,
            )
        elif kind == BackendKind.noop:
            from agent_sandbox.backends.noop import NoopBackend
            return NoopBackend()
        else:
            raise ValueError(f"Unknown backend kind: {kind}")

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        self.overlay.prepare()
        await self._backend.start()

    async def stop(self) -> None:
        await self._backend.stop()
        self.audit.close()

    async def __aenter__(self) -> "Sandbox":
        await self.start()
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.stop()

    # ------------------------------------------------------------------
    # Tool factory — the SDK tool-swap
    # ------------------------------------------------------------------

    def tools(self) -> list[SandboxedTool]:
        """
        Return all four sandboxed tools for injection into the agent loop.

        The returned list has identical tool schemas to Claude Code's
        built-in tools, so the model sees no difference.  Pass this list
        as the ``tools`` argument to the Anthropic client.
        """
        ws_config = self.config.workspace
        audit_reads = self.config.audit.log_reads

        # Compute writable container paths from config.
        writable_container: list[str] = []
        for p in ws_config.writable:
            if p == "*":
                writable_container.append(CONTAINER_WORKSPACE)
            elif p.startswith("/"):
                writable_container.append(p)
            else:
                import posixpath
                writable_container.append(
                    posixpath.join(CONTAINER_WORKSPACE, p.rstrip("/"))
                )

        return [
            SandboxedBashTool(
                self._backend,
                self.audit,
                container_workdir=CONTAINER_WORKSPACE,
            ),
            SandboxedWriteFileTool(
                self._backend,
                self.audit,
                container_workspace=CONTAINER_WORKSPACE,
                writable_container_paths=writable_container,
            ),
            SandboxedReadFileTool(
                self._backend,
                self.audit,
                container_workspace=CONTAINER_WORKSPACE,
                audit_reads=audit_reads,
            ),
            SandboxedListFilesTool(
                self._backend,
                self.audit,
                container_workspace=CONTAINER_WORKSPACE,
            ),
        ]

    def tool_definitions(self) -> list[dict[str, Any]]:
        """Return Anthropic API tool definition dicts for all four tools."""
        return [t.tool_definition() for t in self.tools()]

    # ------------------------------------------------------------------
    # Convenience pass-throughs
    # ------------------------------------------------------------------

    async def exec(
        self,
        command: str,
        *,
        timeout: float | None = None,
    ) -> "ExecResult":
        """Run a shell command in the sandbox (bypasses tool audit)."""
        return await self._backend.exec(command, timeout=timeout)

    @property
    def backend(self) -> "AbstractBackend":
        return self._backend
