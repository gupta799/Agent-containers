"""
sandbox.yaml schema with capability profiles as first-class citizens.

Profiles encode opinionated defaults so users get safe behaviour without
needing to understand every knob.  Raw resource overrides are still possible
via `extends`.

Profile hierarchy (each extends the one above):
  locked  → no network, no writes outside /tmp
  test-only → locked + pypi/npm/crates.io + writable .agent_out/
  dev       → test-only + broader outbound network
  unrestricted → everything allowed (escape hatch, logs a warning)
"""

from __future__ import annotations

from enum import Enum
from pathlib import Path
from typing import Annotated

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator


# ---------------------------------------------------------------------------
# Network policy
# ---------------------------------------------------------------------------


class NetworkPolicy(BaseModel):
    """Allowlist-first network policy.  deny_all overrides allow."""

    deny_all: bool = False
    allow: list[str] = Field(default_factory=list)
    """host:port strings, e.g. 'pypi.org:443'. Wildcards: '*.pypi.org:443'."""


_PROFILE_NETWORK: dict[str, NetworkPolicy] = {
    "locked": NetworkPolicy(deny_all=True),
    "test-only": NetworkPolicy(
        deny_all=False,
        allow=[
            "pypi.org:443",
            "files.pythonhosted.org:443",
            "registry.npmjs.org:443",
            "crates.io:443",
            "static.crates.io:443",
            "index.crates.io:443",
        ],
    ),
    "dev": NetworkPolicy(deny_all=False, allow=["*:443", "*:80"]),
    "unrestricted": NetworkPolicy(deny_all=False, allow=["*:*"]),
}


# ---------------------------------------------------------------------------
# Resource limits
# ---------------------------------------------------------------------------


class ResourceLimits(BaseModel):
    cpu_shares: int = Field(default=512, ge=2, le=262144)
    """Docker CPU shares (relative weight, not cores)."""
    mem_mb: int = Field(default=2048, ge=64)
    pids_limit: int = Field(default=256, ge=8)
    no_new_privileges: bool = True
    read_only_root: bool = True
    """Mount container root FS read-only; writes go through explicit mounts."""


_PROFILE_RESOURCES: dict[str, ResourceLimits] = {
    "locked": ResourceLimits(mem_mb=512, pids_limit=64),
    "test-only": ResourceLimits(mem_mb=2048, pids_limit=256),
    "dev": ResourceLimits(mem_mb=4096, pids_limit=512, read_only_root=False),
    "unrestricted": ResourceLimits(
        mem_mb=8192, pids_limit=2048, no_new_privileges=False, read_only_root=False
    ),
}


# ---------------------------------------------------------------------------
# Workspace policy
# ---------------------------------------------------------------------------


class WorkspacePolicy(BaseModel):
    src: str = "."
    """Host path relative to sandbox.yaml that is the workspace root."""

    writable: list[str] = Field(default_factory=lambda: [".agent_out/", "/tmp"])
    """
    Paths inside the sandbox that the agent may write to.

    Strategy: bind-mount .agent_out/ from host into container (portable,
    Week-1 default).  Paths starting with '/' are absolute inside the
    container; others are relative to the mounted workspace root.

    Week-2: overlayfs — drop the agent compliance requirement, enforce at
    kernel level with fuse-overlayfs (rootless) or kernel overlayfs (root).
    """

    sync_on_exit: bool = True
    """Copy writable mounts back to host workspace on sandbox exit."""


_PROFILE_WORKSPACE: dict[str, WorkspacePolicy] = {
    "locked": WorkspacePolicy(writable=["/tmp"], sync_on_exit=False),
    "test-only": WorkspacePolicy(writable=[".agent_out/", "/tmp"], sync_on_exit=True),
    "dev": WorkspacePolicy(writable=[".agent_out/", "/tmp", "."], sync_on_exit=True),
    "unrestricted": WorkspacePolicy(writable=["*"], sync_on_exit=True),
}


# ---------------------------------------------------------------------------
# Secrets policy
# ---------------------------------------------------------------------------


class SecretsPolicy(BaseModel):
    deny_all: bool = True
    """Strip all env-var secrets before exec. except list names explicit allows."""
    except_: list[str] = Field(default_factory=list, alias="except")

    model_config = {"populate_by_name": True}


# ---------------------------------------------------------------------------
# Tool audit policy
# ---------------------------------------------------------------------------


class ToolAuditPolicy(BaseModel):
    enabled: bool = True
    log_reads: bool = False
    """Log ReadFile invocations (can be high volume; off by default)."""
    log_writes: bool = True
    log_exec: bool = True
    sink: str = "stderr"
    """'stderr' | 'file://<path>'"""


# ---------------------------------------------------------------------------
# Backend config
# ---------------------------------------------------------------------------


class BackendKind(str, Enum):
    docker = "docker"
    gvisor = "gvisor"
    noop = "noop"


class BackendConfig(BaseModel):
    kind: BackendKind = BackendKind.docker
    image: str = "python:3.12-slim"
    """Container image to use."""
    runtime: str | None = None
    """
    OCI runtime override.  Set to 'runsc' to use gVisor (Week-2).
    Leave None for the Docker daemon default.
    """
    pull_policy: str = "if-not-present"
    """'always' | 'if-not-present' | 'never'"""
    extra_flags: list[str] = Field(default_factory=list)
    """Passed verbatim to the backend — escape hatch for advanced users."""


# ---------------------------------------------------------------------------
# Capability profile enum
# ---------------------------------------------------------------------------


class Profile(str, Enum):
    locked = "locked"
    test_only = "test-only"
    dev = "dev"
    unrestricted = "unrestricted"


# ---------------------------------------------------------------------------
# Top-level SandboxConfig
# ---------------------------------------------------------------------------


class NetworkExtends(BaseModel):
    """Partial network override merged on top of a profile."""

    deny_all: bool | None = None
    allow: list[str] = Field(default_factory=list)


class ResourceExtends(BaseModel):
    """Partial resource override merged on top of a profile."""

    cpu_shares: int | None = None
    mem_mb: int | None = None
    pids_limit: int | None = None
    no_new_privileges: bool | None = None
    read_only_root: bool | None = None


class WorkspaceExtends(BaseModel):
    src: str | None = None
    writable: list[str] | None = None
    sync_on_exit: bool | None = None


class ExtendsBlock(BaseModel):
    """Selective overrides applied after the profile is resolved."""

    network: NetworkExtends = Field(default_factory=NetworkExtends)
    resources: ResourceExtends = Field(default_factory=ResourceExtends)
    workspace: WorkspaceExtends = Field(default_factory=WorkspaceExtends)


class SandboxConfig(BaseModel):
    """
    Full resolved configuration for one sandbox run.

    Users write a sandbox.yaml; call SandboxConfig.from_yaml() to load it.
    The resulting object always has concrete values — profiles are expanded
    and overrides are merged before the object is returned.
    """

    profile: Profile = Profile.test_only
    extends: ExtendsBlock = Field(default_factory=ExtendsBlock)

    # Resolved after __init__ — these hold the final merged values.
    network: NetworkPolicy = Field(default_factory=NetworkPolicy)
    resources: ResourceLimits = Field(default_factory=ResourceLimits)
    workspace: WorkspacePolicy = Field(default_factory=WorkspacePolicy)

    secrets: SecretsPolicy = Field(default_factory=SecretsPolicy)
    audit: ToolAuditPolicy = Field(default_factory=ToolAuditPolicy)
    backend: BackendConfig = Field(default_factory=BackendConfig)

    @model_validator(mode="after")
    def _resolve_profile(self) -> "SandboxConfig":
        """Merge profile defaults with extends overrides."""
        p = self.profile.value

        # --- network ---
        base_net = _PROFILE_NETWORK[p].model_copy()
        ext = self.extends.network
        if ext.deny_all is not None:
            base_net.deny_all = ext.deny_all
        if ext.allow:
            # Extend, don't replace — users add rules on top of the profile.
            base_net.allow = list(dict.fromkeys(base_net.allow + ext.allow))
        self.network = base_net

        # --- resources ---
        base_res = _PROFILE_RESOURCES[p].model_copy()
        ext_r = self.extends.resources
        for field in ("cpu_shares", "mem_mb", "pids_limit", "no_new_privileges", "read_only_root"):
            v = getattr(ext_r, field)
            if v is not None:
                setattr(base_res, field, v)
        self.resources = base_res

        # --- workspace ---
        base_ws = _PROFILE_WORKSPACE[p].model_copy()
        ext_w = self.extends.workspace
        if ext_w.src is not None:
            base_ws.src = ext_w.src
        if ext_w.writable is not None:
            base_ws.writable = ext_w.writable
        if ext_w.sync_on_exit is not None:
            base_ws.sync_on_exit = ext_w.sync_on_exit
        self.workspace = base_ws

        if self.profile == Profile.unrestricted:
            import warnings
            warnings.warn(
                "sandbox profile='unrestricted' disables all isolation — "
                "only use for local development, never in CI.",
                stacklevel=2,
            )

        return self

    @field_validator("backend", mode="before")
    @classmethod
    def _coerce_backend(cls, v: object) -> object:
        if isinstance(v, dict) and v.get("kind") == "gvisor" and v.get("runtime") is None:
            v = dict(v)
            v["runtime"] = "runsc"
        return v

    # ------------------------------------------------------------------
    # Loader
    # ------------------------------------------------------------------

    @classmethod
    def from_yaml(cls, path: str | Path) -> "SandboxConfig":
        """Load and validate a sandbox.yaml file."""
        with open(path) as fh:
            raw = yaml.safe_load(fh) or {}
        return cls.model_validate(raw)

    @classmethod
    def from_dict(cls, data: dict) -> "SandboxConfig":
        return cls.model_validate(data)

    def effective_writable_paths(self, workspace_root: Path) -> list[Path]:
        """
        Return absolute host paths the agent is allowed to write.

        '*' (unrestricted) expands to the workspace root itself.
        """
        results: list[Path] = []
        for p in self.workspace.writable:
            if p == "*":
                results.append(workspace_root.resolve())
            elif p.startswith("/"):
                # Absolute path inside container — map to host only if it
                # falls under the workspace mount.
                results.append(workspace_root.resolve() / p.lstrip("/"))
            else:
                results.append((workspace_root / p).resolve())
        return results
