"""Tests for all four sandboxed tools using the NoopBackend.

These tests verify:
  - Tool definitions have correct structure for the Anthropic API.
  - Write path enforcement (allow / deny).
  - Escape pattern blocking in BashTool.
  - Correct routing to backend methods.
"""

from __future__ import annotations

import pytest
from agent_sandbox.backends.base import ExecResult
from agent_sandbox.backends.noop import NoopBackend
from agent_sandbox.tools.bash import SandboxedBashTool
from agent_sandbox.tools.write_file import SandboxedWriteFileTool
from agent_sandbox.tools.read_file import SandboxedReadFileTool
from agent_sandbox.tools.list_files import SandboxedListFilesTool
from agent_sandbox.schema import ToolAuditPolicy
from agent_sandbox.audit import AuditLogger


@pytest.fixture
def audit() -> AuditLogger:
    return AuditLogger(ToolAuditPolicy(enabled=False))


@pytest.fixture
def backend() -> NoopBackend:
    return NoopBackend()


# ---------------------------------------------------------------------------
# BashTool
# ---------------------------------------------------------------------------

class TestSandboxedBashTool:
    def test_tool_definition_name(self, backend: NoopBackend, audit: AuditLogger) -> None:
        tool = SandboxedBashTool(backend, audit)
        defn = tool.tool_definition()
        assert defn["name"] == "bash"
        assert "input_schema" in defn
        assert "command" in defn["input_schema"]["properties"]

    @pytest.mark.asyncio
    async def test_routes_to_backend_exec(
        self, backend: NoopBackend, audit: AuditLogger
    ) -> None:
        backend.exec_responses.append(ExecResult("pytest output", "", 0))
        tool = SandboxedBashTool(backend, audit)
        result = await tool.run({"command": "pytest tests/"})
        assert not result.is_error
        assert "pytest output" in result.content
        assert backend.calls[0].method == "exec"
        assert backend.calls[0].args[0] == "pytest tests/"

    @pytest.mark.asyncio
    async def test_non_zero_exit_is_error(
        self, backend: NoopBackend, audit: AuditLogger
    ) -> None:
        backend.exec_responses.append(ExecResult("", "error msg", 1))
        tool = SandboxedBashTool(backend, audit)
        result = await tool.run({"command": "false"})
        assert result.is_error

    @pytest.mark.asyncio
    async def test_blocks_nsenter(
        self, backend: NoopBackend, audit: AuditLogger
    ) -> None:
        tool = SandboxedBashTool(backend, audit)
        result = await tool.run({"command": "nsenter --target 1 --mount /bin/bash"})
        assert result.is_error
        assert "blocked" in result.content.lower()
        assert len(backend.calls) == 0  # never reached backend

    @pytest.mark.asyncio
    async def test_blocks_docker_exec(
        self, backend: NoopBackend, audit: AuditLogger
    ) -> None:
        tool = SandboxedBashTool(backend, audit)
        result = await tool.run({"command": "docker exec -it container bash"})
        assert result.is_error

    @pytest.mark.asyncio
    async def test_allows_normal_docker_commands(
        self, backend: NoopBackend, audit: AuditLogger
    ) -> None:
        backend.exec_responses.append(ExecResult("hi", "", 0))
        tool = SandboxedBashTool(backend, audit)
        # 'docker' in the command but not 'docker exec/run/start'
        result = await tool.run({"command": "echo 'docker is cool'"})
        assert not result.is_error


# ---------------------------------------------------------------------------
# WriteFileTool
# ---------------------------------------------------------------------------

class TestSandboxedWriteFileTool:
    def _tool(
        self,
        backend: NoopBackend,
        audit: AuditLogger,
        writable: list[str] | None = None,
    ) -> SandboxedWriteFileTool:
        return SandboxedWriteFileTool(
            backend,
            audit,
            container_workspace="/workspace",
            writable_container_paths=writable or ["/workspace/.agent_out"],
        )

    def test_tool_definition_name(
        self, backend: NoopBackend, audit: AuditLogger
    ) -> None:
        tool = self._tool(backend, audit)
        assert tool.tool_definition()["name"] == "write_file"

    @pytest.mark.asyncio
    async def test_allowed_write_routes_to_backend(
        self, backend: NoopBackend, audit: AuditLogger
    ) -> None:
        tool = self._tool(backend, audit)
        result = await tool.run({
            "path": ".agent_out/result.txt",
            "content": "hello",
        })
        assert not result.is_error
        assert backend.calls[0].method == "write_file"

    @pytest.mark.asyncio
    async def test_denied_write_outside_writable(
        self, backend: NoopBackend, audit: AuditLogger
    ) -> None:
        tool = self._tool(backend, audit)
        result = await tool.run({
            "path": "src/main.py",       # read-only path
            "content": "malicious code",
        })
        assert result.is_error
        assert "denied" in result.content.lower()
        assert len(backend.calls) == 0  # backend never called

    @pytest.mark.asyncio
    async def test_denied_absolute_escape(
        self, backend: NoopBackend, audit: AuditLogger
    ) -> None:
        tool = self._tool(backend, audit)
        result = await tool.run({
            "path": "/etc/passwd",
            "content": "root:x:0:0:...",
        })
        assert result.is_error

    @pytest.mark.asyncio
    async def test_nested_path_under_writable_allowed(
        self, backend: NoopBackend, audit: AuditLogger
    ) -> None:
        tool = self._tool(backend, audit)
        result = await tool.run({
            "path": ".agent_out/subdir/deep/file.json",
            "content": "{}",
        })
        assert not result.is_error


# ---------------------------------------------------------------------------
# ReadFileTool
# ---------------------------------------------------------------------------

class TestSandboxedReadFileTool:
    def test_tool_definition_name(
        self, backend: NoopBackend, audit: AuditLogger
    ) -> None:
        tool = SandboxedReadFileTool(backend, audit)
        assert tool.tool_definition()["name"] == "read_file"

    @pytest.mark.asyncio
    async def test_routes_to_backend_read(
        self, backend: NoopBackend, audit: AuditLogger
    ) -> None:
        backend.read_responses.append("line 1\nline 2\nline 3\n")
        tool = SandboxedReadFileTool(backend, audit)
        result = await tool.run({"path": "src/main.py"})
        assert not result.is_error
        assert "line 1" in result.content
        assert backend.calls[0].method == "read_file"

    @pytest.mark.asyncio
    async def test_offset_and_limit(
        self, backend: NoopBackend, audit: AuditLogger
    ) -> None:
        backend.read_responses.append("a\nb\nc\nd\ne\n")
        tool = SandboxedReadFileTool(backend, audit)
        result = await tool.run({"path": "file.txt", "offset": 1, "limit": 2})
        assert not result.is_error
        # Should contain lines 2 and 3 (b, c).
        assert "b" in result.content
        assert "c" in result.content
        assert "d" not in result.content

    @pytest.mark.asyncio
    async def test_file_not_found_is_error(
        self, backend: NoopBackend, audit: AuditLogger
    ) -> None:
        original_read = backend.read_file

        async def raise_not_found(path: str) -> str:
            raise FileNotFoundError(path)

        backend.read_file = raise_not_found  # type: ignore[method-assign]
        tool = SandboxedReadFileTool(backend, audit)
        result = await tool.run({"path": "missing.py"})
        assert result.is_error
        assert "not found" in result.content.lower()


# ---------------------------------------------------------------------------
# ListFilesTool
# ---------------------------------------------------------------------------

class TestSandboxedListFilesTool:
    def test_tool_definition_name(
        self, backend: NoopBackend, audit: AuditLogger
    ) -> None:
        tool = SandboxedListFilesTool(backend, audit)
        assert tool.tool_definition()["name"] == "list_files"

    @pytest.mark.asyncio
    async def test_routes_to_backend_list(
        self, backend: NoopBackend, audit: AuditLogger
    ) -> None:
        backend.list_responses.append(["src/main.py", "tests/test_main.py"])
        tool = SandboxedListFilesTool(backend, audit)
        result = await tool.run({"pattern": "**/*.py"})
        assert not result.is_error
        assert "src/main.py" in result.content
        assert backend.calls[0].method == "list_files"

    @pytest.mark.asyncio
    async def test_empty_result(
        self, backend: NoopBackend, audit: AuditLogger
    ) -> None:
        backend.list_responses.append([])
        tool = SandboxedListFilesTool(backend, audit)
        result = await tool.run({})
        assert not result.is_error
        assert "no files" in result.content.lower()

    @pytest.mark.asyncio
    async def test_default_pattern_all_files(
        self, backend: NoopBackend, audit: AuditLogger
    ) -> None:
        backend.list_responses.append(["README.md", "src/main.py"])
        tool = SandboxedListFilesTool(backend, audit)
        result = await tool.run({})  # no pattern → **/*
        assert "README.md" in result.content
