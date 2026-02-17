"""Secure patch-apply logic.

The agent produces outputs in .agent_out/.  When the human (or CI) approves
the diff, `apply_patch()` copies files from .agent_out/ to the workspace.

SECURITY: Path traversal defence
---------------------------------
An agent that knows it's sandboxed could produce a patch with crafted paths:

    .agent_out/../../.ssh/authorized_keys

Without validation this would write to ~/.ssh/authorized_keys on the host.

Defence: every destination path is resolved with `Path.resolve()` and then
checked to ensure it starts with the workspace root.  Any path that escapes
the workspace root raises `PatchSecurityError` and the apply is aborted.

This is belt-and-suspenders on top of the bind-mount strategy (which already
restricts the agent to .agent_out/ for writes).  If Week-2 overlayfs is
used, the upperdir is the single source of truth and the same validation
applies when copying upperdir → workspace.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agent_sandbox.audit import AuditLogger


class PatchSecurityError(ValueError):
    """Raised when a patch path would escape the workspace root."""


class PatchResult:
    def __init__(self) -> None:
        self.applied: list[Path] = []
        self.rejected: list[tuple[Path, str]] = []  # (path, reason)

    @property
    def ok(self) -> bool:
        return not self.rejected

    def __repr__(self) -> str:
        return (
            f"PatchResult(applied={len(self.applied)}, rejected={len(self.rejected)})"
        )


def _safe_resolve(candidate: Path, workspace_root: Path) -> Path:
    """
    Resolve *candidate* and assert it is under *workspace_root*.

    Raises PatchSecurityError if the resolved path escapes the root.
    This handles:
      - Relative paths with ../../../ traversal
      - Symlinks that point outside the workspace
      - Absolute paths that don't start with the workspace root
    """
    resolved = candidate.resolve()
    root = workspace_root.resolve()

    try:
        resolved.relative_to(root)
    except ValueError:
        raise PatchSecurityError(
            f"Path traversal detected: '{candidate}' resolves to '{resolved}' "
            f"which is outside workspace root '{root}'"
        )
    return resolved


async def apply_patch(
    agent_out: Path,
    workspace_root: Path,
    *,
    audit: "AuditLogger | None" = None,
    dry_run: bool = False,
    overwrite_existing: bool = True,
) -> PatchResult:
    """
    Copy files from *agent_out* into *workspace_root*.

    Each source file's path relative to *agent_out* is used to construct
    the destination path inside *workspace_root*.  Every destination path
    is validated before any file is written.

    Args:
        agent_out:          Directory containing the agent's output files.
        workspace_root:     Host workspace root (the sandbox src directory).
        audit:              Optional audit logger; logs every apply/reject.
        dry_run:            If True, validate paths but don't write anything.
        overwrite_existing: If False, skip files that already exist on host.

    Returns:
        PatchResult with lists of applied and rejected paths.
    """
    result = PatchResult()
    workspace_root = workspace_root.resolve()

    if not agent_out.exists():
        return result

    agent_out_resolved = agent_out.resolve()

    for src_file in sorted(agent_out.rglob("*")):
        if not src_file.is_file():
            continue

        relative = src_file.relative_to(agent_out)
        # Destination: workspace_root / relative
        raw_dest = workspace_root / relative

        # --- Path traversal validation (destination) ---
        try:
            dest = _safe_resolve(raw_dest, workspace_root)
        except PatchSecurityError as exc:
            reason = str(exc)
            result.rejected.append((src_file, reason))
            if audit:
                await audit.log_patch_apply(
                    file_path=str(raw_dest), accepted=False, reason=reason
                )
            continue

        # --- Symlink escape validation (source) ---
        if src_file.is_symlink():
            try:
                src_file.resolve().relative_to(agent_out_resolved)
            except ValueError:
                reason = (
                    f"Symlink escape: '{src_file}' points outside agent_out"
                )
                result.rejected.append((src_file, reason))
                if audit:
                    await audit.log_patch_apply(
                        file_path=str(dest), accepted=False, reason=reason
                    )
                continue

        # --- Overwrite policy ---
        if not overwrite_existing and dest.exists():
            reason = "file already exists (overwrite_existing=False)"
            result.rejected.append((src_file, reason))
            if audit:
                await audit.log_patch_apply(
                    file_path=str(dest), accepted=False, reason=reason
                )
            continue

        # --- Apply ---
        if not dry_run:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, dest)

        result.applied.append(dest)
        if audit:
            await audit.log_patch_apply(
                file_path=str(dest),
                accepted=True,
                reason="dry_run" if dry_run else "",
            )

    return result


def validate_patch_paths(
    agent_out: Path,
    workspace_root: Path,
) -> list[tuple[Path, str]]:
    """
    Validate all paths in *agent_out* without writing anything.

    Returns a list of (path, error_reason) for any path that would be
    rejected.  Empty list = all paths are safe to apply.

    Two classes of problems are detected:

    1. Destination path traversal — the reconstructed destination path
       resolves outside *workspace_root* (e.g. via ../.. components).

    2. Source symlink escape — a file inside *agent_out* is a symlink
       whose resolved target lives outside *agent_out*.  This matters
       because ``shutil.copy2`` follows symlinks, so a symlink pointing
       to ``/etc/passwd`` would copy that file's content into the workspace.

    Use this for pre-flight checks before showing the user a diff.
    """
    workspace_root = workspace_root.resolve()
    agent_out_resolved = agent_out.resolve()
    problems: list[tuple[Path, str]] = []

    if not agent_out.exists():
        return problems

    for src_file in sorted(agent_out.rglob("*")):
        if not src_file.is_file():
            continue

        # --- Check 1: destination path traversal ---
        relative = src_file.relative_to(agent_out)
        raw_dest = workspace_root / relative
        try:
            _safe_resolve(raw_dest, workspace_root)
        except PatchSecurityError as exc:
            problems.append((src_file, str(exc)))
            continue

        # --- Check 2: source symlink escape ---
        if src_file.is_symlink():
            try:
                resolved_src = src_file.resolve()
                resolved_src.relative_to(agent_out_resolved)
            except ValueError:
                reason = (
                    f"Symlink escape detected: '{src_file}' points to "
                    f"'{resolved_src}' which is outside agent_out "
                    f"'{agent_out_resolved}'"
                )
                problems.append((src_file, reason))

    return problems
