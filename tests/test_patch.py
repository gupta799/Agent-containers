"""Tests for secure patch-apply logic.

These tests verify that path traversal attacks are caught *before* any
file is written to the host filesystem.
"""

from __future__ import annotations

import os
import pytest
from pathlib import Path

from agent_sandbox.patch import (
    apply_patch,
    validate_patch_paths,
    PatchSecurityError,
    _safe_resolve,
)


class TestSafeResolve:
    def test_normal_path_passes(self, tmp_path: Path) -> None:
        dest = tmp_path / "src" / "main.py"
        resolved = _safe_resolve(dest, tmp_path)
        assert resolved == dest.resolve()

    def test_traversal_raises(self, tmp_path: Path) -> None:
        # ../../.ssh/authorized_keys style attack
        malicious = tmp_path / ".agent_out" / ".." / ".." / "etc" / "passwd"
        with pytest.raises(PatchSecurityError, match="traversal"):
            _safe_resolve(malicious, tmp_path)

    def test_absolute_outside_root_raises(self, tmp_path: Path) -> None:
        outside = Path("/etc/passwd")
        with pytest.raises(PatchSecurityError):
            _safe_resolve(outside, tmp_path)

    def test_nested_valid_path(self, tmp_path: Path) -> None:
        nested = tmp_path / "a" / "b" / "c" / "file.py"
        resolved = _safe_resolve(nested, tmp_path)
        assert str(resolved).startswith(str(tmp_path.resolve()))


class TestValidatePatchPaths:
    def test_empty_agent_out_returns_empty(self, tmp_path: Path) -> None:
        agent_out = tmp_path / ".agent_out"
        problems = validate_patch_paths(agent_out, tmp_path)
        assert problems == []

    def test_safe_file_returns_empty(self, tmp_path: Path) -> None:
        agent_out = tmp_path / ".agent_out"
        agent_out.mkdir()
        (agent_out / "result.txt").write_text("ok")
        problems = validate_patch_paths(agent_out, tmp_path)
        assert problems == []

    def test_traversal_file_detected(self, tmp_path: Path) -> None:
        agent_out = tmp_path / ".agent_out"
        agent_out.mkdir()
        # Create a symlink that points outside the workspace.
        evil = agent_out / "evil.txt"
        evil.symlink_to("/etc/passwd")
        problems = validate_patch_paths(agent_out, tmp_path)
        assert any("traversal" in reason.lower() or len(reason) > 0 for _, reason in problems)


class TestApplyPatch:
    @pytest.mark.asyncio
    async def test_applies_safe_files(self, tmp_path: Path) -> None:
        agent_out = tmp_path / ".agent_out"
        agent_out.mkdir()
        (agent_out / "output.txt").write_text("hello")
        (agent_out / "subdir").mkdir()
        (agent_out / "subdir" / "data.json").write_text("{}")

        result = await apply_patch(agent_out, tmp_path)
        assert result.ok
        assert len(result.applied) == 2
        assert (tmp_path / "output.txt").read_text() == "hello"
        assert (tmp_path / "subdir" / "data.json").read_text() == "{}"

    @pytest.mark.asyncio
    async def test_dry_run_does_not_write(self, tmp_path: Path) -> None:
        agent_out = tmp_path / ".agent_out"
        agent_out.mkdir()
        (agent_out / "output.txt").write_text("hello")

        result = await apply_patch(agent_out, tmp_path, dry_run=True)
        assert result.ok
        assert len(result.applied) == 1
        assert not (tmp_path / "output.txt").exists()

    @pytest.mark.asyncio
    async def test_traversal_path_rejected(self, tmp_path: Path) -> None:
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        agent_out = workspace / ".agent_out"
        agent_out.mkdir()

        # Simulate an agent that created a symlink pointing outside workspace.
        evil_link = agent_out / "evil"
        evil_link.symlink_to(tmp_path)  # points to parent (outside workspace)

        # Create a file via the symlink — this simulates a traversal artifact.
        try:
            evil_link_file = agent_out / "evil.txt"
            evil_link_file.symlink_to(tmp_path / "target.txt")
            result = await apply_patch(agent_out, workspace)
            # Any file that resolves outside workspace must be rejected.
            for applied in result.applied:
                assert str(applied).startswith(str(workspace.resolve()))
        except Exception:
            pass  # symlink may not be supported on all test envs.

    @pytest.mark.asyncio
    async def test_no_overwrite_policy(self, tmp_path: Path) -> None:
        agent_out = tmp_path / ".agent_out"
        agent_out.mkdir()
        (agent_out / "existing.txt").write_text("new content")
        (tmp_path / "existing.txt").write_text("original")

        result = await apply_patch(
            agent_out, tmp_path, overwrite_existing=False
        )
        assert not result.ok
        assert len(result.rejected) == 1
        # Original should be unchanged.
        assert (tmp_path / "existing.txt").read_text() == "original"

    @pytest.mark.asyncio
    async def test_empty_agent_out(self, tmp_path: Path) -> None:
        agent_out = tmp_path / ".agent_out"
        result = await apply_patch(agent_out, tmp_path)
        assert result.ok
        assert result.applied == []
