"""agent-sandbox: Testcontainers for agents."""

from agent_sandbox.sandbox import Sandbox
from agent_sandbox.schema import SandboxConfig, Profile
from agent_sandbox.runner import run_agent, AgentRunResult
from agent_sandbox.patch import apply_patch, validate_patch_paths, PatchSecurityError

__all__ = [
    "Sandbox",
    "SandboxConfig",
    "Profile",
    "run_agent",
    "AgentRunResult",
    "apply_patch",
    "validate_patch_paths",
    "PatchSecurityError",
]

__version__ = "0.1.0"
