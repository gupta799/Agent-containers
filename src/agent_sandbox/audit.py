"""Structured audit logger for all tool invocations.

Every tool call (exec, write, read, list) is logged as a JSONL entry so
operators have a complete, forensic-quality record of what the agent did
inside the sandbox.

Sinks:
  - 'stderr'           → structured logs via structlog to stderr
  - 'file://<path>'    → append JSONL to the given host path

The audit log is the source of truth for post-run review and diff approval.
"""

from __future__ import annotations

import datetime
import json
import sys
from pathlib import Path
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from agent_sandbox.schema import ToolAuditPolicy


def _now_iso() -> str:
    return datetime.datetime.now(tz=datetime.timezone.utc).isoformat()


class AuditLogger:
    def __init__(self, policy: "ToolAuditPolicy", run_id: str = "") -> None:
        self._policy = policy
        self._run_id = run_id
        self._file: Any = None

        if policy.enabled and policy.sink.startswith("file://"):
            path = Path(policy.sink.removeprefix("file://"))
            path.parent.mkdir(parents=True, exist_ok=True)
            self._file = open(path, "a", encoding="utf-8")  # noqa: SIM115

    def _emit(self, entry: dict[str, Any]) -> None:
        if not self._policy.enabled:
            return
        entry["ts"] = _now_iso()
        if self._run_id:
            entry["run_id"] = self._run_id
        line = json.dumps(entry)
        if self._file:
            self._file.write(line + "\n")
            self._file.flush()
        else:
            print(line, file=sys.stderr)

    async def log_exec(
        self,
        *,
        command: str,
        blocked: bool,
        reason: str = "",
    ) -> None:
        if not self._policy.log_exec:
            return
        entry: dict[str, Any] = {
            "event": "exec",
            "command": command,
            "blocked": blocked,
        }
        if reason:
            entry["reason"] = reason
        self._emit(entry)

    async def log_write(
        self,
        *,
        path: str,
        denied: bool,
        reason: str = "",
    ) -> None:
        if not self._policy.log_writes:
            return
        entry: dict[str, Any] = {
            "event": "write",
            "path": path,
            "denied": denied,
        }
        if reason:
            entry["reason"] = reason
        self._emit(entry)

    async def log_read(self, *, path: str) -> None:
        if not self._policy.log_reads:
            return
        self._emit({"event": "read", "path": path})

    async def log_list(self, *, path: str, pattern: str) -> None:
        # List operations are not individually audited by default — only
        # enable if you need to trace glob expansions.
        self._emit({"event": "list", "path": path, "pattern": pattern})

    async def log_patch_apply(
        self,
        *,
        file_path: str,
        accepted: bool,
        reason: str = "",
    ) -> None:
        entry: dict[str, Any] = {
            "event": "patch_apply",
            "path": file_path,
            "accepted": accepted,
        }
        if reason:
            entry["reason"] = reason
        self._emit(entry)

    def close(self) -> None:
        if self._file:
            self._file.close()
            self._file = None
