"""Shared fixtures for agent-sandbox tests."""

from __future__ import annotations

import pytest
from pathlib import Path

from agent_sandbox.schema import SandboxConfig
from agent_sandbox.audit import AuditLogger
from agent_sandbox.backends.noop import NoopBackend


@pytest.fixture
def noop_backend() -> NoopBackend:
    return NoopBackend()


@pytest.fixture
def test_only_config() -> SandboxConfig:
    return SandboxConfig.from_dict({"profile": "test-only"})


@pytest.fixture
def locked_config() -> SandboxConfig:
    return SandboxConfig.from_dict({"profile": "locked"})


@pytest.fixture
def silent_audit(test_only_config: SandboxConfig) -> AuditLogger:
    """An audit logger with everything disabled — no stderr noise in tests."""
    from agent_sandbox.schema import ToolAuditPolicy
    policy = ToolAuditPolicy(enabled=False)
    return AuditLogger(policy)


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """A temporary workspace directory pre-populated with some files."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("print('hello')\n")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_main.py").write_text("def test_noop(): pass\n")
    (tmp_path / ".agent_out").mkdir()
    return tmp_path
