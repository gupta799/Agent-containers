"""Integration tests for the Sandbox class using the NoopBackend."""

from __future__ import annotations

import pytest
from pathlib import Path

from agent_sandbox.sandbox import Sandbox
from agent_sandbox.schema import SandboxConfig, BackendKind
from agent_sandbox.tools import (
    SandboxedBashTool,
    SandboxedWriteFileTool,
    SandboxedReadFileTool,
    SandboxedListFilesTool,
)


@pytest.fixture
def noop_config() -> SandboxConfig:
    return SandboxConfig.from_dict({
        "profile": "test-only",
        "backend": {"kind": "noop"},
    })


class TestSandboxLifecycle:
    @pytest.mark.asyncio
    async def test_context_manager_starts_and_stops(
        self, noop_config: SandboxConfig, workspace: Path
    ) -> None:
        sandbox = Sandbox.from_config(noop_config, workspace)
        async with sandbox as sb:
            assert sb.backend.started  # type: ignore[attr-defined]
        assert not sandbox.backend.started  # type: ignore[attr-defined]

    @pytest.mark.asyncio
    async def test_stop_called_on_exception(
        self, noop_config: SandboxConfig, workspace: Path
    ) -> None:
        sandbox = Sandbox.from_config(noop_config, workspace)
        with pytest.raises(ValueError, match="test error"):
            async with sandbox:
                raise ValueError("test error")
        # Backend should still be stopped.
        assert not sandbox.backend.started  # type: ignore[attr-defined]


class TestSandboxTools:
    def test_tools_returns_all_four(
        self, noop_config: SandboxConfig, workspace: Path
    ) -> None:
        sandbox = Sandbox.from_config(noop_config, workspace)
        tools = sandbox.tools()
        assert len(tools) == 4
        names = {t.name for t in tools}
        assert names == {"bash", "write_file", "read_file", "list_files"}

    def test_tool_definitions_valid_schema(
        self, noop_config: SandboxConfig, workspace: Path
    ) -> None:
        sandbox = Sandbox.from_config(noop_config, workspace)
        for defn in sandbox.tool_definitions():
            assert "name" in defn
            assert "description" in defn
            assert "input_schema" in defn
            assert defn["input_schema"]["type"] == "object"

    def test_correct_tool_types(
        self, noop_config: SandboxConfig, workspace: Path
    ) -> None:
        sandbox = Sandbox.from_config(noop_config, workspace)
        tools = sandbox.tools()
        types = {type(t) for t in tools}
        assert SandboxedBashTool in types
        assert SandboxedWriteFileTool in types
        assert SandboxedReadFileTool in types
        assert SandboxedListFilesTool in types


class TestOverlayIntegration:
    def test_prepare_creates_agent_out(
        self, noop_config: SandboxConfig, workspace: Path
    ) -> None:
        sandbox = Sandbox.from_config(noop_config, workspace)
        sandbox.overlay.prepare()
        assert (workspace / ".agent_out").exists()

    def test_sync_workspace_finds_output_files(
        self, noop_config: SandboxConfig, workspace: Path
    ) -> None:
        sandbox = Sandbox.from_config(noop_config, workspace)
        sandbox.overlay.prepare()
        # Simulate agent writing output.
        (workspace / ".agent_out" / "result.txt").write_text("ok")
        files = sandbox.overlay.sync_workspace()
        assert any(f.name == "result.txt" for f in files)

    def test_diff_summary_shows_files(
        self, noop_config: SandboxConfig, workspace: Path
    ) -> None:
        sandbox = Sandbox.from_config(noop_config, workspace)
        sandbox.overlay.prepare()
        (workspace / ".agent_out" / "patch.diff").write_text("--- a\n+++ b\n")
        summary = sandbox.overlay.diff_summary()
        assert "patch.diff" in summary
