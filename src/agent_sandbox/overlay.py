"""Workspace overlay strategy.

Week-1 default: bind-mount strategy
------------------------------------
The agent's writable paths (.agent_out/, /tmp) are bind-mounted from the
host into the container.  Writes appear directly on the host inside those
directories.  `sync_workspace()` is therefore a no-op for bind-mounted
paths — the data is already on the host.

The workspace root is mounted read-only.  The agent *cannot* write to the
source tree directly; it must write to .agent_out/ and the human (or CI)
applies the resulting patch/diff.

Week-2 plan: overlayfs
-----------------------
Replace the read-only bind mount with an overlayfs mount:

    lowerdir = /host/workspace        (read-only source)
    upperdir = /tmp/sandbox-upper-<id>  (all writes captured here)
    workdir  = /tmp/sandbox-work-<id>
    merged   = /workspace              (what the container sees)

After the agent finishes, `sync_workspace()` walks the upperdir, validates
each path against the workspace root (no path traversal), and copies to
host.  This gives kernel-enforced write containment with no agent
compliance requirement.

Rootless option: fuse-overlayfs (no root needed, slower than kernel overlayfs).
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agent_sandbox.schema import SandboxConfig


class WorkspaceOverlay:
    """
    Manages the workspace mount strategy for one sandbox run.

    Usage::

        overlay = WorkspaceOverlay(config, host_workspace)
        await overlay.prepare()        # create .agent_out/, etc.
        # ... run sandbox ...
        await overlay.sync_workspace() # copy outputs back (noop for bind-mount)
    """

    def __init__(self, config: "SandboxConfig", host_workspace: Path) -> None:
        self._config = config
        self._host_workspace = host_workspace.resolve()

    @property
    def agent_out_path(self) -> Path:
        """Absolute host path for .agent_out/ output directory."""
        return self._host_workspace / ".agent_out"

    def prepare(self) -> None:
        """
        Create writable directories on the host before starting the container.

        For the bind-mount strategy (Week-1), this just ensures the host-side
        directories exist so Docker can bind-mount them.
        """
        ws = self._config.workspace
        for writable in ws.writable:
            if writable in ("*", "/tmp"):
                continue
            if writable.startswith("/"):
                # Absolute container path — map under workspace root on host.
                host_path = self._host_workspace / writable.lstrip("/")
            else:
                host_path = self._host_workspace / writable.rstrip("/")
            host_path.mkdir(parents=True, exist_ok=True)

    def sync_workspace(self) -> list[Path]:
        """
        Return the list of files written by the agent (in .agent_out/).

        For the bind-mount strategy this is just a directory walk — no copy
        needed because the files are already on the host.

        For the future overlayfs strategy this would copy the upperdir to
        the workspace after path validation.
        """
        if not self.agent_out_path.exists():
            return []
        return [
            p for p in self.agent_out_path.rglob("*")
            if p.is_file()
        ]

    def diff_summary(self) -> str:
        """Return a human-readable summary of changes in .agent_out/."""
        files = self.sync_workspace()
        if not files:
            return "(no output files)"
        lines = [f"  {p.relative_to(self._host_workspace)}" for p in sorted(files)]
        return "\n".join(lines)

    def cleanup(self) -> None:
        """Remove .agent_out/ if empty (optional, call after apply_patch)."""
        if self.agent_out_path.exists() and not any(self.agent_out_path.iterdir()):
            self.agent_out_path.rmdir()
