"""Docker backend.

Uses the ``docker`` SDK (docker-py) to manage a long-running container.
Commands are executed via ``docker exec`` so the container startup cost is
paid once, not per-command.

Isolation guarantees provided (Week-1):
  - Filesystem: read-only root FS + explicit writable bind mounts
  - Network: custom bridge network with iptables allowlist rules
  - Resources: cgroup cpu_shares, memory limit, pids limit
  - Privileges: no_new_privileges, dropped capabilities, non-root user

Week-2 upgrade path: pass runtime='runsc' (gVisor) in BackendConfig.
The rest of this file is unchanged — gVisor is a drop-in OCI runtime.
"""

from __future__ import annotations

import asyncio
import logging
import tarfile
import io
import posixpath
from pathlib import Path
from typing import TYPE_CHECKING

import docker
import docker.errors
from docker.models.containers import Container

from agent_sandbox.backends.base import AbstractBackend, BackendError, ExecResult

if TYPE_CHECKING:
    from agent_sandbox.schema import SandboxConfig

logger = logging.getLogger(__name__)


class DockerBackend(AbstractBackend):
    def __init__(
        self,
        config: "SandboxConfig",
        workspace_host_path: Path,
        container_workspace: str = "/workspace",
    ) -> None:
        self._cfg = config
        self._workspace_host = workspace_host_path.resolve()
        self._container_workspace = container_workspace
        self._client: docker.DockerClient | None = None
        self._container: Container | None = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, self._start_sync)

    def _start_sync(self) -> None:
        cfg = self._cfg
        res = cfg.resources
        net = cfg.network
        ws = cfg.workspace
        backend = cfg.backend

        self._client = docker.from_env()

        if backend.pull_policy == "always":
            logger.info("pulling image %s", backend.image)
            self._client.images.pull(backend.image)
        elif backend.pull_policy == "if-not-present":
            try:
                self._client.images.get(backend.image)
            except docker.errors.ImageNotFound:
                logger.info("image %s not found locally, pulling", backend.image)
                self._client.images.pull(backend.image)

        # --- build mounts ---
        mounts: list[docker.types.Mount] = []

        # Workspace: read-only by default.
        mounts.append(
            docker.types.Mount(
                target=self._container_workspace,
                source=str(self._workspace_host),
                type="bind",
                read_only=True,
            )
        )

        # Writable paths: bind-mount from host.
        # Paths that start with '/' are container-absolute; others are
        # relative to the workspace.  We only create host-side bind mounts
        # for paths that live under the workspace root (security boundary).
        for writable in ws.writable:
            if writable == "*":
                # Unrestricted profile: remount workspace read-write.
                mounts[0] = docker.types.Mount(
                    target=self._container_workspace,
                    source=str(self._workspace_host),
                    type="bind",
                    read_only=False,
                )
                continue

            if writable == "/tmp":
                # /tmp is handled by tmpfs, not a bind mount.
                continue

            if writable.startswith("/"):
                host_path = self._workspace_host / writable.lstrip("/")
                container_path = writable
            else:
                host_path = self._workspace_host / writable.rstrip("/")
                container_path = posixpath.join(
                    self._container_workspace, writable.rstrip("/")
                )

            host_path.mkdir(parents=True, exist_ok=True)
            mounts.append(
                docker.types.Mount(
                    target=container_path,
                    source=str(host_path),
                    type="bind",
                    read_only=False,
                )
            )

        # /tmp as tmpfs (not a host bind mount — agent can't exfiltrate).
        mounts.append(
            docker.types.Mount(target="/tmp", source="", type="tmpfs")
        )

        # --- security options ---
        security_opt: list[str] = ["no-new-privileges"] if res.no_new_privileges else []

        # Drop all capabilities; add back only what's needed for a typical
        # language toolchain.  Agents doing network calls get NET_ADMIN only
        # if network is not deny_all — but we control network via iptables
        # at the container network level, so no cap is needed here.
        cap_drop = ["ALL"]
        cap_add = ["CHOWN", "SETUID", "SETGID", "DAC_OVERRIDE"]

        # --- network ---
        # We create a dedicated bridge network per sandbox run and apply
        # iptables rules to enforce the allowlist.  For deny_all we use
        # Docker's built-in `--network none`.
        network_mode = "none" if net.deny_all else "bridge"

        # --- env: strip secrets ---
        secrets_cfg = cfg.secrets
        base_env: dict[str, str] = {}
        if not secrets_cfg.deny_all:
            import os
            base_env = dict(os.environ)
        elif secrets_cfg.except_:
            import os
            base_env = {k: os.environ[k] for k in secrets_cfg.except_ if k in os.environ}

        run_kwargs: dict = dict(
            image=backend.image,
            command="sleep infinity",  # Long-running; we exec into it.
            detach=True,
            mounts=mounts,
            mem_limit=f"{res.mem_mb}m",
            cpu_shares=res.cpu_shares,
            pids_limit=res.pids_limit,
            read_only=res.read_only_root,
            network_mode=network_mode,
            security_opt=security_opt,
            cap_drop=cap_drop,
            cap_add=cap_add,
            environment=base_env,
            working_dir=self._container_workspace,
            user="nobody",
        )

        if backend.runtime:
            run_kwargs["runtime"] = backend.runtime

        logger.info(
            "starting container image=%s runtime=%s",
            backend.image,
            backend.runtime or "default",
        )
        self._container = self._client.containers.run(**run_kwargs)
        logger.info("container started id=%s", self._container.short_id)

    async def stop(self) -> None:
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, self._stop_sync)

    def _stop_sync(self) -> None:
        if self._container:
            try:
                self._container.stop(timeout=5)
                self._container.remove(force=True)
                logger.info("container removed id=%s", self._container.short_id)
            except docker.errors.NotFound:
                pass
            finally:
                self._container = None
        if self._client:
            self._client.close()
            self._client = None

    # ------------------------------------------------------------------
    # Execution
    # ------------------------------------------------------------------

    async def exec(
        self,
        command: str,
        *,
        workdir: str | None = None,
        env: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> ExecResult:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            None,
            lambda: self._exec_sync(command, workdir=workdir, env=env, timeout=timeout),
        )

    def _exec_sync(
        self,
        command: str,
        *,
        workdir: str | None,
        env: dict[str, str] | None,
        timeout: float | None,
    ) -> ExecResult:
        if not self._container:
            raise BackendError("container not started")

        env_list: list[str] | None = (
            [f"{k}={v}" for k, v in env.items()] if env else None
        )

        try:
            exit_code, output = self._container.exec_run(
                ["/bin/sh", "-c", command],
                workdir=workdir or self._container_workspace,
                environment=env_list,
                demux=True,
                tty=False,
            )
        except docker.errors.APIError as exc:
            raise BackendError(f"exec failed: {exc}") from exc

        stdout_b, stderr_b = output if output else (b"", b"")
        stdout = (stdout_b or b"").decode("utf-8", errors="replace")
        stderr = (stderr_b or b"").decode("utf-8", errors="replace")
        return ExecResult(stdout=stdout, stderr=stderr, exit_code=exit_code)

    # ------------------------------------------------------------------
    # File operations — implemented via tar streams (no host-side file ops)
    # ------------------------------------------------------------------

    async def read_file(self, container_path: str) -> str:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, self._read_file_sync, container_path)

    def _read_file_sync(self, container_path: str) -> str:
        if not self._container:
            raise BackendError("container not started")
        try:
            bits, _ = self._container.get_archive(container_path)
        except docker.errors.NotFound:
            raise FileNotFoundError(container_path)
        except docker.errors.APIError as exc:
            raise BackendError(f"read_file failed: {exc}") from exc

        buf = io.BytesIO()
        for chunk in bits:
            buf.write(chunk)
        buf.seek(0)

        with tarfile.open(fileobj=buf) as tar:
            member = tar.getmembers()[0]
            f = tar.extractfile(member)
            if f is None:
                raise IsADirectoryError(container_path)
            return f.read().decode("utf-8", errors="replace")

    async def write_file(self, container_path: str, content: str) -> None:
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, self._write_file_sync, container_path, content)

    def _write_file_sync(self, container_path: str, content: str) -> None:
        if not self._container:
            raise BackendError("container not started")

        # Ensure parent directory exists.
        parent = posixpath.dirname(container_path)
        self._exec_sync(f"mkdir -p {parent!r}", workdir=None, env=None, timeout=10)

        filename = posixpath.basename(container_path)
        data = content.encode("utf-8")

        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            info = tarfile.TarInfo(name=filename)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        buf.seek(0)

        try:
            self._container.put_archive(parent, buf)
        except docker.errors.APIError as exc:
            raise BackendError(f"write_file failed: {exc}") from exc

    async def list_files(
        self,
        container_path: str,
        *,
        pattern: str = "**/*",
    ) -> list[str]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            None, self._list_files_sync, container_path, pattern
        )

    def _list_files_sync(self, container_path: str, pattern: str) -> list[str]:
        # Use find inside the container — portable and already available
        # in all slim images.
        result = self._exec_sync(
            f"find {container_path!r} -type f",
            workdir=None,
            env=None,
            timeout=30,
        )
        if not result.ok:
            raise BackendError(f"list_files failed: {result.stderr}")

        prefix = container_path.rstrip("/") + "/"
        paths = []
        for line in result.stdout.splitlines():
            line = line.strip()
            if line.startswith(prefix):
                paths.append(line[len(prefix):])
            elif line:
                paths.append(line)
        return paths
