# agent-sandbox

**Testcontainers for agents** — declarative sandboxing for Claude Agent SDK workflows.

Run an agent against your codebase inside an isolated container with a single context manager.  The agent sees identical tool schemas to Claude Code's built-ins; every call is routed through the sandbox backend instead of the host OS.

```python
from pathlib import Path
from agent_sandbox import Sandbox, run_agent

async with Sandbox.from_yaml("sandbox.yaml") as sb:
    result = await run_agent(
        sandbox=sb,
        prompt="Run the test suite and fix any failures. Write results to .agent_out/report.md",
        model="claude-opus-4-6",
    )
    print(result.final_response)
    print(sb.overlay.diff_summary())   # what the agent produced
```

After review, apply the agent's outputs to your workspace:

```python
from agent_sandbox import apply_patch, validate_patch_paths

# Pre-flight: check for path traversal attacks before writing anything.
problems = validate_patch_paths(sb.overlay.agent_out_path, workspace_root=Path("."))
if problems:
    for path, reason in problems:
        print(f"REJECTED: {path} — {reason}")
else:
    result = await apply_patch(sb.overlay.agent_out_path, workspace_root=Path("."))
```

---

## Design

### Mental model

The same relationship that Testcontainers has to databases, `agent-sandbox` has to agents: declarative policy, pluggable backends, lifecycle management.  The agent is a first-class citizen that needs a clean, reproducible, isolated environment — just like a test database.

### Tool-swap integration

Claude Agent SDK tool use works by passing tool definitions to the API and dispatching `tool_use` blocks to handler functions.  `agent-sandbox` replaces the four tools in Claude Code's surface with sandboxed equivalents:

| Claude Code tool | Sandboxed equivalent | Policy enforced |
|---|---|---|
| `bash` | `SandboxedBashTool` | Escape pattern blocking, exec audit |
| `write_file` | `SandboxedWriteFileTool` | Writable-path enforcement, write audit |
| `read_file` | `SandboxedReadFileTool` | Optional read audit |
| `list_files` | `SandboxedListFilesTool` | Scoped to container workspace |

The model receives identical input schemas for all four tools.  The swap is invisible to the model.

### Workspace strategy (Week 1: bind-mount)

```
host                          container
─────────────────────────     ──────────────────────────
/my/project/          ──ro──▶ /workspace/          (read-only)
/my/project/.agent_out ──rw──▶ /workspace/.agent_out (writable)
                        tmpfs▶ /tmp                 (ephemeral)
```

The workspace root is mounted read-only.  The agent can only write to `.agent_out/` and `/tmp`.  Files in `.agent_out/` are immediately visible on the host; `sync_workspace()` is a directory walk, not a copy.

**Week 2 (planned):** Replace the read-only bind mount with kernel `overlayfs`.  The agent cannot write outside the overlay regardless of what it tries.  `sync_workspace()` walks the upperdir and validates before copying.  Use `fuse-overlayfs` for rootless operation.

### Patch apply security

An agent that knows it's sandboxed could embed path traversal in its output:

```
.agent_out/../../.ssh/authorized_keys
.agent_out/evil.txt  → symlink → /etc/passwd  (symlink escape)
```

Both are caught before any file is written:

- **Destination traversal**: `Path.resolve()` then `relative_to(workspace_root)` — raises `PatchSecurityError` if it escapes.
- **Source symlink escape**: each symlink in `agent_out` is resolved and checked to ensure it stays inside `agent_out`.

Run `validate_patch_paths()` for pre-flight checks without touching the filesystem.

---

## Configuration

Drop a `sandbox.yaml` at your project root:

```yaml
profile: test-only          # built-in base (see profiles below)

extends:
  network:
    allow:
      - custom-registry.internal:443
  resources:
    mem_mb: 8192

workspace:
  src: .
  writable:
    - .agent_out/
    - /tmp
  sync_on_exit: true

secrets:
  deny_all: true
  except: []                # e.g. ["GITHUB_TOKEN"]

audit:
  enabled: true
  log_reads: false          # high volume — enable for debugging
  log_writes: true
  log_exec: true
  sink: stderr              # or 'file://.agent_out/audit.jsonl'

backend:
  kind: docker              # 'docker' | 'gvisor' | 'noop'
  image: python:3.12-slim
  pull_policy: if-not-present
```

### Profiles

| Profile | Network | Memory | Writable |
|---|---|---|---|
| `locked` | deny all | 512 MB | `/tmp` only |
| `test-only` | pypi / npm / crates.io | 2 GB | `.agent_out/`, `/tmp` |
| `dev` | `*:443`, `*:80` | 4 GB | `.agent_out/`, `.`, `/tmp` |
| `unrestricted` | everything | 8 GB | `*` (warns) |

`extends` overrides are merged on top; profile defaults for unmentioned fields are preserved.

### gVisor (Week 2)

```yaml
backend:
  kind: gvisor
  image: python:3.12-slim
  # runtime: runsc is set automatically
```

gVisor intercepts all syscalls through a user-space kernel, providing strong isolation against container escapes.  Some native extensions (C extension wheels, certain DB drivers) may fail under gVisor's incomplete syscall surface — use `backend.kind: docker` as the documented escape hatch with a clear note on what isolation you're trading away.

---

## Repo layout

```
src/agent_sandbox/
├── __init__.py          # Public API surface
├── schema.py            # SandboxConfig + profile resolution (Pydantic v2)
├── sandbox.py           # Sandbox class — lifecycle + tool factory
├── runner.py            # run_agent() — full agent loop driver
├── audit.py             # Structured JSONL audit logger
├── overlay.py           # Workspace bind-mount strategy + Week-2 overlayfs plan
├── patch.py             # apply_patch() + validate_patch_paths() with traversal defence
├── tools/
│   ├── base.py          # SandboxedTool + ToolResult
│   ├── bash.py          # SandboxedBashTool
│   ├── write_file.py    # SandboxedWriteFileTool
│   ├── read_file.py     # SandboxedReadFileTool
│   └── list_files.py    # SandboxedListFilesTool
└── backends/
    ├── base.py          # AbstractBackend + ExecResult
    ├── docker.py        # DockerBackend (Week-1 + gVisor runtime)
    └── noop.py          # NoopBackend (for tests)

tests/
├── conftest.py
├── test_schema.py       # Profile resolution, extends merging, YAML loading
├── test_patch.py        # Traversal detection, symlink escape, apply/dry-run
├── test_tools.py        # All four tools via NoopBackend
└── test_sandbox.py      # Lifecycle, tool factory, overlay integration
```

---

## Development

```bash
pip install -e ".[dev]"
PYTHONPATH=src pytest tests/ -v
```
