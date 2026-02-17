"""Abstract backend interface.

A backend is responsible for:
  1. Starting/stopping the container lifecycle (async context manager).
  2. Executing shell commands inside the container.
  3. Reading / writing / listing files inside the container.

All file paths passed to the backend are *absolute paths inside the
container*.  Path translation (host ↔ container) is handled by the
Sandbox class before calling the backend.
"""

from __future__ import annotations

import abc
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class ExecResult:
    stdout: str
    stderr: str
    exit_code: int

    @property
    def ok(self) -> bool:
        return self.exit_code == 0

    def combined(self) -> str:
        parts = []
        if self.stdout:
            parts.append(self.stdout)
        if self.stderr:
            parts.append(self.stderr)
        return "\n".join(parts)


class BackendError(RuntimeError):
    """Raised when the backend cannot fulfil a request."""


class AbstractBackend(abc.ABC):
    """Lifecycle + execution interface every backend must implement."""

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    @abc.abstractmethod
    async def start(self) -> None:
        """Start the container (or equivalent isolation unit)."""

    @abc.abstractmethod
    async def stop(self) -> None:
        """Stop and remove the container, releasing resources."""

    async def __aenter__(self) -> "AbstractBackend":
        await self.start()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.stop()

    # ------------------------------------------------------------------
    # Execution
    # ------------------------------------------------------------------

    @abc.abstractmethod
    async def exec(
        self,
        command: str,
        *,
        workdir: str | None = None,
        env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> ExecResult:
        """
        Run *command* inside the container via ``/bin/sh -c``.

        Args:
            command:  Shell command string.
            workdir:  Working directory **inside** the container.
            env:      Additional environment variables to inject.
            timeout:  Wall-clock timeout in seconds; None → no limit.
        """

    # ------------------------------------------------------------------
    # File operations
    # ------------------------------------------------------------------

    @abc.abstractmethod
    async def read_file(self, container_path: str) -> str:
        """Return the UTF-8 content of a file inside the container."""

    @abc.abstractmethod
    async def write_file(self, container_path: str, content: str) -> None:
        """Write *content* (UTF-8) to a file inside the container.

        Intermediate directories are created automatically.
        """

    @abc.abstractmethod
    async def list_files(
        self,
        container_path: str,
        *,
        pattern: str = "**/*",
    ) -> list[str]:
        """
        Return a list of file paths matching *pattern* under *container_path*.

        Paths are returned as strings relative to *container_path*.
        """
