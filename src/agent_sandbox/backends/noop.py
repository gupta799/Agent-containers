"""No-op backend for unit testing.

Records all calls so tests can assert on them without needing Docker.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from agent_sandbox.backends.base import AbstractBackend, ExecResult


@dataclass
class RecordedCall:
    method: str
    args: tuple
    kwargs: dict


class NoopBackend(AbstractBackend):
    """
    Fake backend that returns configurable responses.

    Usage in tests::

        backend = NoopBackend()
        backend.exec_responses.append(ExecResult("hello", "", 0))
        result = await backend.exec("echo hello")
        assert backend.calls[0].method == "exec"
    """

    def __init__(self) -> None:
        self.calls: list[RecordedCall] = []
        self.exec_responses: list[ExecResult] = []
        self.read_responses: list[str] = []
        self.list_responses: list[list[str]] = []
        self.started = False

    def _record(self, method: str, *args: object, **kwargs: object) -> None:
        self.calls.append(RecordedCall(method=method, args=args, kwargs=kwargs))

    async def start(self) -> None:
        self._record("start")
        self.started = True

    async def stop(self) -> None:
        self._record("stop")
        self.started = False

    async def exec(
        self,
        command: str,
        *,
        workdir: str | None = None,
        env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> ExecResult:
        self._record("exec", command, workdir=workdir, env=env, timeout=timeout)
        if self.exec_responses:
            return self.exec_responses.pop(0)
        return ExecResult(stdout="", stderr="", exit_code=0)

    async def read_file(self, container_path: str) -> str:
        self._record("read_file", container_path)
        if self.read_responses:
            return self.read_responses.pop(0)
        return ""

    async def write_file(self, container_path: str, content: str) -> None:
        self._record("write_file", container_path, content)

    async def list_files(
        self,
        container_path: str,
        *,
        pattern: str = "**/*",
    ) -> list[str]:
        self._record("list_files", container_path, pattern=pattern)
        if self.list_responses:
            return self.list_responses.pop(0)
        return []
