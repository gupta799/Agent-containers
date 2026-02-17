"""Tests for sandbox.yaml schema and profile resolution."""

from __future__ import annotations

import pytest
from pathlib import Path

from agent_sandbox.schema import SandboxConfig, Profile, NetworkPolicy


class TestProfileDefaults:
    def test_test_only_allows_pypi(self) -> None:
        cfg = SandboxConfig.from_dict({"profile": "test-only"})
        assert not cfg.network.deny_all
        assert any("pypi.org" in r for r in cfg.network.allow)

    def test_locked_denies_all_network(self) -> None:
        cfg = SandboxConfig.from_dict({"profile": "locked"})
        assert cfg.network.deny_all

    def test_locked_low_memory(self) -> None:
        cfg = SandboxConfig.from_dict({"profile": "locked"})
        assert cfg.resources.mem_mb <= 512

    def test_test_only_writable_paths(self) -> None:
        cfg = SandboxConfig.from_dict({"profile": "test-only"})
        assert ".agent_out/" in cfg.workspace.writable

    def test_dev_larger_memory(self) -> None:
        cfg = SandboxConfig.from_dict({"profile": "dev"})
        assert cfg.resources.mem_mb >= 4096

    def test_unrestricted_warns(self) -> None:
        with pytest.warns(UserWarning, match="unrestricted"):
            cfg = SandboxConfig.from_dict({"profile": "unrestricted"})
        assert cfg.network.deny_all is False


class TestExtendsOverrides:
    def test_extends_network_adds_rules(self) -> None:
        cfg = SandboxConfig.from_dict({
            "profile": "test-only",
            "extends": {
                "network": {"allow": ["custom-registry.internal:443"]}
            }
        })
        # Profile rules preserved, custom rule added.
        assert any("pypi.org" in r for r in cfg.network.allow)
        assert "custom-registry.internal:443" in cfg.network.allow

    def test_extends_resources_override(self) -> None:
        cfg = SandboxConfig.from_dict({
            "profile": "test-only",
            "extends": {"resources": {"mem_mb": 8192}}
        })
        assert cfg.resources.mem_mb == 8192
        # Unchanged fields come from profile.
        assert cfg.resources.pids_limit == 256

    def test_extends_workspace_writable(self) -> None:
        cfg = SandboxConfig.from_dict({
            "profile": "test-only",
            "extends": {
                "workspace": {"writable": [".agent_out/", "/tmp", "dist/"]}
            }
        })
        assert "dist/" in cfg.workspace.writable

    def test_deny_all_override(self) -> None:
        cfg = SandboxConfig.from_dict({
            "profile": "dev",
            "extends": {"network": {"deny_all": True}}
        })
        assert cfg.network.deny_all


class TestEffectiveWritablePaths:
    def test_relative_path(self, tmp_path: Path) -> None:
        cfg = SandboxConfig.from_dict({"profile": "test-only"})
        paths = cfg.effective_writable_paths(tmp_path)
        assert any(p.name == ".agent_out" for p in paths)

    def test_star_expands_to_root(self, tmp_path: Path) -> None:
        with pytest.warns(UserWarning):
            cfg = SandboxConfig.from_dict({"profile": "unrestricted"})
        paths = cfg.effective_writable_paths(tmp_path)
        assert tmp_path.resolve() in paths


class TestFromYaml:
    def test_load_example_yaml(self) -> None:
        example = Path(__file__).parent.parent / "examples" / "sandbox.yaml"
        # The example has duplicate workspace keys (top-level + extends);
        # yaml.safe_load takes the last one.  Just verify it loads.
        cfg = SandboxConfig.from_yaml(example)
        assert cfg.profile == Profile.test_only

    def test_minimal_yaml(self, tmp_path: Path) -> None:
        yaml_file = tmp_path / "sandbox.yaml"
        yaml_file.write_text("profile: locked\n")
        cfg = SandboxConfig.from_yaml(yaml_file)
        assert cfg.profile == Profile.locked
        assert cfg.network.deny_all


class TestBackendConfig:
    def test_gvisor_sets_runtime(self) -> None:
        cfg = SandboxConfig.from_dict({
            "profile": "test-only",
            "backend": {"kind": "gvisor"}
        })
        assert cfg.backend.runtime == "runsc"

    def test_docker_no_runtime(self) -> None:
        cfg = SandboxConfig.from_dict({"profile": "test-only"})
        assert cfg.backend.runtime is None
