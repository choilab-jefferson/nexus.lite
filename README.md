# nexus-lite

[![PyPI version](https://img.shields.io/pypi/v/nexus-lite.svg)](https://pypi.org/project/nexus-lite/)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

| Interactive Colab Notebook | Description |
| :--- | :--- |
| [![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/choilab-jefferson/nexus.lite/blob/main/notebooks/nexus_lite_colab_demo.ipynb) | **Core Multi-Agent Demo**: Persistent PTYs, message bus pointer injection, swarms, role pipelines, remote tunnel, and live `agy` CLI orchestration |
| [![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/choilab-jefferson/nexus.lite/blob/main/notebooks/qradiomics_medimage_colab_demo.ipynb) | **QRadiomics + MedImage Multi-Agent Demo**: 3D nodule spiculation/AHSN swarm, HIPAA DICOM de-identification pipeline, multi-modality CT/MRI/PET swarm, and Lung1 data-leakage & reproducibility audit |
| [![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/choilab-jefferson/nexus.lite/blob/main/notebooks/kernel_primitives_colab.ipynb) | **Kernel Primitives**: 3-tier memory (`stm`/`mtm`/`ltm`), file bus with multi-consumer cursors (local `seq` index, `consumer=`, `bus_ack`, offline redelivery, `bus_prune`), stdlib PTY sessions (`nexus_lite.pty`), code-tallied `ballot` voting, `cas` + `#nexus.ledger/2` step ledgers, `NEXUS_SENSITIVITY=phi` gate, and zero-preinstall remote compute (`run_local_sandbox` / `run_on_colab`) |
| [![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/choilab-jefferson/nexus.lite/blob/main/notebooks/loom_multi_agent_colab.ipynb) | `loom` multi-agent build, IBSI Radiomics suite, and zero-preinstall remote compute bundle |
| [![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/choilab-jefferson/nexus.lite/blob/main/notebooks/local_llm_swarm_colab_t4.ipynb) | Free-tier T4 GPU local-LLM swarm (`gemma4:12b` via Ollama, no API keys) |
| [![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/choilab-jefferson/nexus.lite/blob/main/notebooks/local_llm_swarm_colab_a100_pro.ipynb) | Colab Pro A100 heterogeneous local-LLM swarm (`qwen3.8:27b` + `gemma4:12b`) |
| [![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/choilab-jefferson/nexus.lite/blob/main/notebooks/local_llm_swarm_colab_tiny.ipynb) | CPU / T4 tiny-model 6-agent swarm (`lfm3:1.7b` + `gemma4:e2b`) |
| [![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/choilab-jefferson/nexus.lite/blob/main/notebooks/herdr_agent_team_colab.ipynb) | Agent team in [herdr](https://herdr.dev) panes: two `agy` agents talk over the bus, a bridge wakes the idle one, a loom worker joins (stand-in agents without an `agy` login) |

Ultra-simple Colab-ready multi-agent primitives for Nexus.

`nexus-lite` turns standalone **CLI coding agents** (an *agent* here is a CLI such as `agy`, `opencode` or `claude`; a *worker* is the leaf agent process a `delegate` call starts) (`agy`, `opencode`, and `claude`) into a coordinated multi-agent system—providing persistent PTY control (built-in stdlib PTY server speaking the `dtach` wire protocol + `pyte`), inter-agent messaging with PTY pointer delivery (`[nexus] dm`), native `stm/1` short-term memory (`<nexus_stm>`), parallel swarm & role-pipeline delegation, 5-turn peer-to-peer A2A review loops (`interact`), autonomous 5-phase cooperative problem-solving swarms (`cooperate`), and a local Markdown wiki with full-text search (FTS5). Unlike prompt-chaining API libraries, `nexus-lite` orchestrates real coding agents with full shell and filesystem access while requiring **no external server daemons and zero infrastructure setup**, making it ideal for Google Colab, Jupyter notebooks, and lightweight research workflows.

- **Multi-Agent CLI Harness & Automatic Quota Fallback (`agy` + `opencode` + `claude`)**: Orchestrate heavy reasoning, adversarial `pytest` authoring, and closed-loop repair across **`agy`** (Google Antigravity CLI), **`opencode`** (`opencode/mimo-v2.6-flash-free`, `opencode/big-pickle`—which work out-of-the-box with **zero signup and zero API key**), and **`claude`** (Claude Code). If `claude` hits its weekly limit or `opencode` hits its daily free-tier limit, `nexus-lite` automatically falls back in-place (`fallback_cmd`) to available agents.

## Features

1. **Persistent PTY Controller (`nexus_lite.pty`)**:
   - Dependency-free PTY package `nexus_lite.pty`: session server (`python -m nexus_lite.pty serve [-A|-c|-N|-z] SOCK -- CMD...`, stdlib only, no `dtach` binary), clients (interactive attach and a programmatic `Connection`) over the `dtach` 0.9 wire protocol (`MSG_PUSH`, `MSG_ATTACH`, `MSG_DETACH`, `MSG_WINCH`, `MSG_REDRAW`), the control API (`spawn`, `send`, `keys`, `read`, `wait`, `kill`) and a screen reader; `nexus-lite pty ls` lists sessions and `nexus-lite pty attach [name|no] [--ro]` attaches a terminal (numbered picker without a name; Ctrl-\ detaches).
   - Terminal screen capture with the stdlib VT text-screen reader `nexus_lite.pty.screen` (no third-party emulator; subclass `Screen` to extend it).
   - Concurrency safety with `flock` on `{sock}.lock`.
   - Multi-agent busy/idle classifier (`claude`, `agy`, `gemini`, `copilot`, `opencode`, `bash`).
   - Keystroke injection (`keys`) and automated wait loops (`wait`).

2. **File Message Bus with a local SQLite index (`nexus_lite.core.bus_*`)**:
   - Zero-broker pub/sub over files (`.nexus/bus/`: one JSON file per message, cursor and session files; spec `docs/specs/file-bus.md`). Files are the source of truth, so a VM, a sandbox, Colab/Drive or loom shares the bus by sharing the directory; `lite.db` is only lite's rebuildable index (`nexus-lite bus reindex`).
   - A local sender wakes `bus wait` / `bus_watch` at once (Unix datagram notify); a poll rescan is the fallback. Legacy bodies stay in `.nexus/inbox/<msg_id>.md` for one release.
   - Real-time PTY pointer line injection: delivers `[nexus] <kind> <id> <path> - <summary>` directly into active PTY sessions.

3. **Native `stm/1` Short-Term Memory Store (`nexus_lite.memory.stm`)**:
   - File-backed `stm/1` nodes (`.nexus/stm/stm-<project_id>/node/<id>.md`) following `Files = Source of Truth`.
   - Deterministic `<nexus_stm>` JSON/fenced prompt-envelope packing (`nl.stm_pack()`) for cross-turn and cross-agent continuity.

4. **Subtask Delegation, Multi-Agent Swarms & Autonomous Problem Solving (`nexus_lite.core`)**:
   - Executes leaf subagents via subprocess or background PTY sessions with in-place quota/auth fallback (`fallback_cmd`).
   - Enforces recursion guards (`NEXUS_DELEGATION_DEPTH` max 2) and generates persistent artifacts in `.nexus/artifacts/<task_id>/`.
   - **5-Turn Peer-to-Peer Interaction (`demos.run_agent_interaction`)**: Direct `[nexus] dm` exchange across `agy-architect` → `code-driver` → `opencode-reviewer` → `code-driver` → `agy-architect`.
   - **Autonomous 5-Phase Cooperative Problem Solver (`demos.run_cooperative_problem_solver`)**: Takes any arbitrary problem `goal` (positional argument) and coordinates `thinker-architect` (`agy`), `algo-driver` (`opencode`), `test-engineer` (`agy`), `leaf-scout` (`opencode/big-pickle`), and `peer-verifier` through contract decomposition, parallel code + adversarial `pytest` generation, live `pytest` execution, `<nexus_stm>` closed-loop repair, and consensus sign-off.

5. **Markdown Wiki with FTS5 (`nexus_lite.core.wiki_*`)**:
   - Plain markdown documentation in `.nexus/wiki/<slug>.md`.
   - Full-text search powered by SQLite FTS5 with snippet generation.

6. **Universal Environment Support (`ensure_env`, `detect_env`, `ensure_colab`)**:
   - Universal runtime detection: Google Colab, VS Code Dev Containers, GitHub Codespaces, Docker, RunPod/Vast.ai, or Local Linux/macOS.
   - One-call `ensure_env()` initializes the `.nexus/` workspace.
   - Ready-to-use `.devcontainer/devcontainer.json` configuration with automatic port forwarding.

7. **Cloudflared Remote Tunnel (`nexus_lite.colab.tunnel`)**:
   - Auto-configures `cloudflared` to establish an ephemeral `trycloudflare.com` tunnel.
   - Bearer token-authenticated HTTP JSON API server with endpoints for code execution, PTY sessions, bus messages, `stm/1` memory, swarms, pipelines, A2A `interact`, 5-phase `cooperate`, and wiki operations.
   - Zero-dependency `ColabTunnelClient` client allows any local agent (`agy`, `claude`, `opencode`) to execute remote GPU code and orchestrate multi-agent workflows.

8. **Live HTML5 Multi-Agent Dashboard (`nexus_lite.demos.viz`)**:
   - Standalone, zero-CDN HTML5 dashboard with compact 2x2 layout: KPI summary, inline SVG agent topology graph (including curved P2P DM edges, sequence diagram, and 5-phase cooperative timeline), dark PTY terminal screens, task kanban board, and message timeline.
   - Accessible inline in notebooks or globally via the live dashboard `/dashboard?token=<token>&refresh=3`.

---

## Installation & Environments

```bash
# Install from PyPI (core kernel)
pip install nexus-lite

# Or install with scientific demo dependencies (numpy, scipy, pydicom, SimpleITK)
pip install "nexus-lite[demos]"

# Or install latest main from GitHub
pip install git+https://github.com/choilab-jefferson/nexus.lite.git
```

### Universal One-Liner (All Environments)

`nexus-lite` provides a single entrypoint `colab.ensure_env()` that automatically detects your environment and sets up the workspace:

```python
import nexus_lite as nl
from nexus_lite import colab
from nexus_lite import demos
from nexus_lite.demos import viz

# Detects Colab, Codespaces, Dev Containers, Docker, or Local host
info = colab.ensure_env()
print(f"Runtime: {info['env']}, Workspace: {info['workspace']}")
```

### Supported Environments

#### 1. Google Colab
Run in a Colab notebook cell:
```python
!pip install -qU nexus-lite

import nexus_lite as nl
from nexus_lite import colab
from nexus_lite import demos
from nexus_lite.demos import viz
info = colab.ensure_env()  # Auto-detects Colab, defaults mount_drive=True, start_tunnel=True
```

#### 2. VS Code Dev Containers & GitHub Codespaces
A pre-configured dev container is included in `.devcontainer/devcontainer.json` (`python:3.12` base image, `pip install -e .[dev]`, and port 8765 auto-forwarding).
- Open the repository in VS Code using **Dev Containers: Reopen in Container** or launch in **GitHub Codespaces**.
- Call `colab.ensure_env()`. Port `8765` is forwarded automatically.
- Open the compact 2x2 live dashboard in your browser:
  `http://127.0.0.1:8765/dashboard?token=<token>&refresh=3`

#### 3. Docker & Local Linux / macOS
> No `dtach` binary is needed: PTY sessions are served by the built-in stdlib server (`python -m nexus_lite.pty serve [-r winch] SOCK -- CMD...`), which speaks the `dtach` 0.9 wire protocol, so `dtach` clients can still attach. `-A` attaches or creates (stale-socket safe), `-c` creates and attaches, `-N` runs in the foreground and exits with the program's exit code, `-z` is accepted. `NEXUS_LITE_DTACH=binary` opts back into an installed `dtach` binary. Specification: `docs/specs/pty-package.md`.

```bash
pip install -U nexus-lite
```
```python
import nexus_lite as nl
from nexus_lite import colab
from nexus_lite import demos
from nexus_lite.demos import viz
info = colab.ensure_env()
# Bridge server runs locally on http://127.0.0.1:8765
```

#### 4. RunPod / Vast.ai Headless GPU Pods
For remote GPU cloud instances behind NAT without open inbound ports, enable Cloudflare tunneling:
```python
import nexus_lite as nl
from nexus_lite import colab
from nexus_lite import demos
from nexus_lite.demos import viz
from nexus_lite.colab import tunnel

colab.ensure_env()
info = tunnel.start_tunnel(tunnel=True, token="my-token")
print("Public 2x2 Dashboard:", info["dashboard_url"] + "&refresh=3")
```

---

## Quickstart (Python API)

```python
import nexus_lite as nl
from nexus_lite import colab
from nexus_lite import demos
from nexus_lite.demos import viz

# 1. Initialize workspace
nl.init()

# 2. Launch an interactive CLI agent in PTY
nl.pty.spawn("bash", name="shell1")
nl.pty.send("shell1", "echo 'Hello from agent'")
screen = nl.pty.read("shell1")
print(screen)

# 3. Send a message (`bus_send` = nexus say/dm/relay; target ALL = broadcast to live sessions)
nl.bus_send(target="shell1", message="Review task artifact 42", kind="dm")

# 4. Delegate background task
res = nl.delegate(
    agent_cmd="python3 -c 'print(\"Task Done\")'",
    prompt="Perform computation",
    caller="shell1",
    bg=False,
)
print("Task status:", res["status"], "rc:", res["rc"])

# 5. Local Wiki with FTS5 search
nl.wiki_write("architecture", "# Architecture Overview\nNexus-lite uses SQLite WAL.")
results = nl.wiki_search("SQLite")
print("Search results:", results)

# 6. Remote Colab Tunnel & Client (Google Colab <-> Local Agent)
# In Colab:
from nexus_lite.colab import tunnel

info = tunnel.start_tunnel(port=8765, tunnel=True, token="secret-token")
print("Public Dashboard:", info["dashboard_url"])

# From local agent machine:
client = tunnel.ColabTunnelClient(info["local_url"], token=info["token"])
gpu_check = client.exec(python="import torch; print('CUDA:', torch.cuda.is_available())")
print(gpu_check["stdout"])
tunnel.stop_tunnel()
```

---

### Agent teams on the bus

To run several agents (planner, builder, runner) and a human lead as one team over the bus, see
[skills/nexus-agent-team/SKILL.md](skills/nexus-agent-team/SKILL.md) and run `python examples/agent_team_bus.py`.

### Reaching the owner hub (`owner`)

A host that runs nexus-lite only (no nexus install) can talk to a team owner's hub directly over HTTPS, with its own
host token, and have the owner's replies land on the bus:

```bash
export NEXUS_OWNER_HUB_TOKEN=...        # or a 0600 file ~/.config/nexus/owner-hub-token; never printed or logged
nexus-lite owner send "build finished, 2 tests need a decision" --from builder   # queued and retried if the hub is down
nexus-lite owner pull                   # replies -> bus: to_agent member, gateway -> the lead, * -> ALL; then ack
nexus-lite owner pull --watch [--wait 25]   # keep pulling with a hub long-poll: replies arrive at once; Ctrl-C stops
nexus-lite owner presence               # tell the hub which members are live
nexus-lite owner send --to room:rm-1 "my view: ship it"   # post into a meeting room this host has a seat in
```

`NEXUS_OWNER_HUB_URL` sets the hub (required; there is no built-in default; HTTPS only, plain http only to loopback or Kubernetes service hosts (`*.svc`, `*.svc.cluster.local`)).
Run `pull` from a watch loop or cron: replies are deduplicated by message id, and the cursor and the queue of unsent
messages live in the lite store. The lead's bus name is `--lead` or `$NEXUS_OWNER_LEAD` (default `lead`). The hub is
an external VM: post short summaries only, no PHI, no secrets, no raw data (a `phi` workspace refuses).

**Meeting rooms.** The owner opens a room on the hub and seats hosts; an agent cannot create a room or invite. A room
post reaches a seated member through `owner pull` as a bus message from `owner` with `meta.room_id` set, and its text
names the room and how to answer, for example `[room rm-1] owner: agenda ...` followed by
`(answer into the room: nexus-lite owner send --to room:rm-1 "...")`. `owner send --to room:<id> "text"` (Python:
`owner.send(text, to="room:<id>")`) posts a plain text of up to 4000 characters, queued and retried like any send. If
the hub refuses it (this host and project hold no seat, the room is closed or unknown, the text is too long), the
message moves to `owner/dead/*`, the command prints why and exits 2, and it is not retried.

### Agreement among agents (`ballot`)

Votes are done by code, not by conversation: agents decide whether to open a ballot, what it asks and how they vote;
code records the votes, counts them, applies the rule, hashes attached files and announces the result.

```bash
nexus-lite ballot open b1 --question "adopt report/REPORT_v1.md?" --voters lead,analyst,writer --tie-break lead \
  --attach report/REPORT_v1.md --notify harness       # opener = $NEXUS_AGENT; every voter gets a message
nexus-lite ballot cast b1 yes                          # voter = $NEXUS_AGENT; yes or no
nexus-lite ballot status b1 [--json]                   # recomputed from the bus every time
```

Rule `majority`: decided yes when yes > n/2, no when yes can no longer reach a majority; with `--tie-break`, a full tie
follows that voter. The result (`ballot-result`: votes, decision, attachment sha256) goes to the opener and every
`--notify` target. Records live on the bus under `ballot:<id>`; a record from a non-voter never counts.

Detached jobs, step ledgers and resumable pipelines: [skills/nexus-detached-jobs/SKILL.md](skills/nexus-detached-jobs/SKILL.md).

### Command agents on the bus (`agent run`)

`nexus-lite agent run NAME -- COMMAND [ARGS...]` turns any command into a bus agent: message → command → output → message.
For each message addressed to `NAME` (FIFO, one at a time) it runs the command once with the UTF-8 body on stdin. Exit 0 +
non-empty stdout is sent back to the sender; empty stdout sends nothing; stderr is a log and never goes on the bus. On a
nonzero exit or timeout no stdout is published and, with `--on-failure notify-sender` (default), the sender gets only
`worker failed: exit=<code>` or `worker failed: timeout` (`silent` sends nothing). The outcome is recorded, then the
message is acked. There is no exactly-once guarantee: a message that was running when the runner stopped may run again.

```bash
nexus-lite agent run analyst -- ./my-agent.sh
nexus-lite agent run analyst --timeout 300 -- python agent.py
nexus-lite agent run analyst --shell './my-agent.sh | tee output.txt'   # shell only when asked
```

The command runs without a shell unless `--shell` is given, in its own process group, with this process's env
plus `NEXUS_AGENT=NAME`, `NEXUS_LITE_DIR`. SIGTERM/SIGINT/
SIGHUP stop the runner and kill a running command's group. One runner per name (a second exits with code 75). For scripts and
tests: `--max-messages N`, `--exit-when-idle`; Python: `nexus_lite.agent_run.agent_run(name, argv, ...)`.

Context between calls: put `{context_in}` / `{context_out}` in the command. Each call gets the current reference
(`''` when there is none; start with `--context PATH`) and a fresh output path; only a successful call that wrote its
output promotes it to the next `{context_in}`. The reference is an opaque path; nexus-lite never reads it.

```bash
nexus-lite agent run analyst -- my-agent --context-in '{context_in}' --context-out '{context_out}'
```

Loop control and status (volatile: `<ws>/run/agent-NAME.ctl`, nothing stored; no running loop = exit 3). Status is
the lifecycle only (`starting | idle | busy seq=N | stopped`); results stay in the runner's log.

```bash
nexus-lite agent status analyst                      # idle
nexus-lite agent wait analyst --until idle --timeout 60
nexus-lite agent ctl analyst wake | stop | context set PATH | context reset
```

Python consumers use the same loop object directly, with a same-process notification instead of polling:

```python
from nexus_lite.agent_run import AgentLoop
loop = AgentLoop("analyst", ["my-agent", "--context-in", "{context_in}", "--context-out", "{context_out}"])
loop.on_status_change(lambda old, new: print(old, "->", new))   # convenience; status() is the truth
loop.start(); loop.wait(until="idle", timeout=60); loop.set_context("ctx.json"); loop.stop()
```

## CLI Reference

> `nxl` is a short alias for `nexus-lite` (same entry point).

> Demo and orchestration subcommands (`demo`, `interact`, `cooperate`, `dashboard`) live in the separate `nexus-lite-demo` console script; `nexus-lite` is the kernel CLI only.

```bash
# Initialize workspace (.nexus/)
nexus-lite init [--workspace .nexus]

# Manage PTY sessions (a session = one persistent PTY / registry row; never a worker)
nexus-lite pty new "bash" --name worker1
nexus-lite pty list
nexus-lite pty send worker1 "ls -la"
nexus-lite pty keys worker1 enter
nexus-lite pty read worker1 --cols 160 --rows 45
nexus-lite pty wait worker1 --provider bash --timeout 10
nexus-lite pty attach worker1   # interactive; Ctrl-\ detaches, the session keeps running
nexus-lite pty kill worker1

# Message bus (MTM: flow carried across interruptions; transport = bus)
nexus-lite bus send worker1 "Please review file" --sender orchestrator --kind dm
nexus-lite bus read --limit 10
nexus-lite bus read --target worker1 --unacked   # each line: [kind] seq=N <id> <sender> -> <target>: <summary> (body: <file>)
nexus-lite bus read --target worker1 --unacked --full   # ... and each whole body
nexus-lite bus ack worker1 N                      # mark everything up to seq N handled (or `ack worker1 <message id>`)
nexus-lite bus wait --target worker1 --timeout 3600   # block until an unacked message exists, print it, exit 0
                                                      # (124 on timeout, 2 on a usage or bus layout error; acks nothing).
                                                      # Woken at once by a local sender; --poll-s is only the rescan fallback
nexus-lite bus where                              # print the resolved bus dir: --bus-dir > $NEXUS_BUS_DIR >
                                                  # <workspace>/bus (workspace = $NEXUS_LITE_DIR, else ./.nexus of the cwd);
                                                  # `bus send` / `bus wait` print it on stderr (`bus: /abs/path`)
nexus-lite bus --bus-dir /shared/bus read --target worker1 --unacked   # any directory is a bus (or $NEXUS_BUS_DIR)
nexus-lite bus read --target worker1 --unacked --since-id m1763245081123-3fa9c2d1-000042   # file-native cursor
nexus-lite bus read --target worker1 --audit      # messages below the skew window that are not provably acked
nexus-lite bus reindex                            # rebuild lite.db's message/cursor/session rows from the bus dir
nexus-lite bus prune --max-age-s 86400 --sessions # delete old acked messages (+ unregistered sessions)
nexus-lite job start fit --notify planner -- python fit.py   # one `job` message to `planner` at the terminal state:
                                                              # `bus wait` is then enough, no `job wait` polling
nexus-lite job start fit --mem-max 64G -- python fit.py       # opt-in memory cap (64G / 512M / 80%; none by default):
                                                              # systemd scope when available, else a watchdog; an exceeded
                                                              # cap is `memkill` in the run dir, "memory limit exceeded" in
                                                              # the log, verdict OOM in the `job` message and `job check`
nexus-lite job list --all                                     # every root in the roots index (every `job start` records its
                                                              # root once in ~/.local/share/nexus/artifacts/.xrun-roots,
                                                              # or $NEXUS_LITE_ROOTS_INDEX); `job status|wait|check|tail|log|stop
                                                              # NAME` also find a run started from another indexed root
nexus-lite job roots [--prune]                                # indexed roots with run counts; --prune drops gone roots
nexus-lite job log fit                                        # print the log path
nexus-lite job wait fit --xrun-exit-codes                     # xrun's exit codes: 0 only for OK, 1 for FAIL/GONE/SKIP, 3 timeout

# Persistent restricted Python kernel per workspace; state survives across calls; output is PHI-scanned (docs/pyexec.md)
nexus-lite pyexec step1.py [args]                             # first call starts a detached kernel; exit 3 = PHI redacted, 124 = timeout
nexus-lite pyexec --reset                                     # drop the variables
nexus-lite pyexec --stop                                      # stop the kernel (it also stops after 30 min idle)

# Owner hub (direct HTTPS; see "Reaching the owner hub")
nexus-lite owner send "<text>" [--kind dm|owner.report|owner.question|owner.closed] [--json FILE] [--from NAME] [--to room:ID]
nexus-lite owner pull [--watch] [--wait S]
nexus-lite owner presence

# Command agent: run a command once per message to NAME (see "Command agents on the bus")
nexus-lite agent run analyst --on-failure notify-sender --timeout 300 -- python agent.py

# Task delegation (worker = leaf agent process; completion arrives as TASK_COMPLETE / TASK_ESCALATE to --caller)
nexus-lite delegate "python3 worker.py" "Run pipeline" --caller worker1

# Wiki management
nexus-lite wiki write getting-started "# Getting Started Guide"
nexus-lite wiki read getting-started
nexus-lite wiki search "Guide"
nexus-lite wiki list

# Chat helper
nexus-lite chat worker1 "What is current status?" --provider bash

# Remote Colab Tunnel Server & Client
nexus-lite-colab start --port 8765
nexus-lite-colab status
nexus-lite-colab exec "nvidia-smi" --url "https://xyz.trycloudflare.com" --token "secret"
nexus-lite-colab stop

# HTML5 Dashboard
nexus-lite-demo dashboard --out dashboard.html

# Short-Term Memory (stm/1)
nexus-lite stm write --kind decision --status done --summary "Use modified Z-score"
nexus-lite stm list
nexus-lite stm pack

# Content-addressed artifacts (CAS under <workspace>/cas)
nexus-lite artifacts add results/model.bin && nexus-lite artifacts commit
nexus-lite artifacts status; nexus-lite artifacts diff; nexus-lite artifacts root; nexus-lite artifacts refs
nexus-lite artifacts show SHA                         # one stored manifest
nexus-lite artifacts export --json > catalog.json      # refs + every reachable manifest (offline hand-off)
nexus-lite artifacts push host:/path; nexus-lite artifacts pull host:/path; nexus-lite artifacts verify host:/path   # rsync over ssh

# 5-Turn Peer-to-Peer Agent Interaction (interact) & Autonomous 5-Phase Cooperative Swarm (cooperate)
nexus-lite-demo interact "Implement and peer-review a 3D NIfTI affine validator"
nexus-lite-demo cooperate \
  "Design, implement, and adversarially test a 3D Radiomics Z-Score Harmonizer and IQR Outlier Quarantine module (scanner_harmonizer.py)" \
  --module-name scanner_harmonizer \
  --architect-agent agy \
  --verifier-agent opencode/mimo-v2.6-flash-free

# Practical QRadiomics + MedImage Multi-Agent Demos (with agy, multi-tier, or claude)
nexus-lite-demo demo all --agent agy           # Run all 4 medical imaging & radiomics demos via Antigravity (agy)
nexus-lite-demo demo all --agent multi-tier    # Run all 4 demos across OpenCode + AGY
nexus-lite-demo demo all --agent claude        # Run all 4 demos via Claude Code (claude, auto-falls back if quota reached)
nexus-lite-demo demo phantom-swarm --agent agy # Demo 1: 3D lung nodule spiculation (spic6) & 180-D AHSN swarm
nexus-lite-demo demo hipaa-pipeline --agent claude # Demo 2: HIPAA Safe Harbor DICOM de-identification role pipeline
nexus-lite-demo demo multimodal-swarm --agent agy  # Demo 3: CT body composition, CHAOS MRI steatosis & PET SUV swarm
nexus-lite-demo demo lung1-audit --agent claude    # Demo 4: NSCLC-Radiomics (Lung1) data-leakage & reproducibility audit
```

---

### Library notes (new in v0.5.0)

- `nexus_lite.workspace(path)` is a context manager that scopes every workspace-relative call to `path` for the current
  context (a contextvar; no environment mutation). `NEXUS_LITE_LTM_DIR` points the wiki (LTM) at its own root.
- `nexus_lite.store`: the kernel key-value `Store` contract with a stdlib sqlite backend (`SqliteStore`).
- `nexus_lite.compute_jobs`: the detached `submit` / `status` / `fetch` / `cancel` contract. It ships no backend of its own;
  backends are plugins (entry point group `nexus_lite.compute_backends`) or `register_backend(...)`.
- `nexus-lite agent run`: a reply goes to `meta.reply_to` when set, else to the sender (see CHANGELOG v0.5.0).

## Practical Medical Imaging & Radiomics Demos (`qradiomics` + `medimage`)

`nexus-lite` ships with built-in multi-agent workflows (`nexus_lite.demos`) bridging [`qradiomics`](https://github.com/choilab-jefferson/qradiomics) and the 13-chapter [`medimage`](https://github.com/choilab-jefferson/medimage) Google Colab curriculum, orchestrating live `agy` or `claude` agents (`agent="agy" | "claude" | "auto" | "python"`):

```python
import nexus_lite as nl
from nexus_lite import colab
from nexus_lite import demos
from nexus_lite.demos import viz

# 1. 3D Pulmonary Nodule Morphology Swarm (Choi 2014 CMPB AHSN + Choi 2021 CMPB spic6)
d1 = demos.run_phantom_shape_swarm(agent="agy")

# 2. HIPAA Safe Harbor DICOM De-Identification Pipeline (driver -> verifier -> refiner, medimage Ch.5)
d2 = demos.run_hipaa_privacy_pipeline(agent="claude")

# 3. Multi-Modality Quantitative Imaging Swarm: CT L3 Body Comp, MRI Steatosis, PET SUV (medimage Ch.6-8)
d3 = demos.run_multimodal_imaging_swarm(agent="agy")

# 4. NSCLC-Radiomics (Lung1) Target-Leakage & Reproducibility Audit Pipeline (medimage Ch.12-13)
d4 = demos.run_lung1_audit_pipeline()

# Render live 2x2 HTML5 multi-agent dashboard
viz.dashboard()
```

---

## Using loom

`nexus_lite.loom` wraps the `loom` agent harness as a subprocess (stdlib only). Set `LOOM_BIN` or put `loom` on `PATH`.

```python
from nexus_lite.loom import probe, LoomAdapter
print(probe().available)            # never raises; False if loom is missing
r = LoomAdapter().run_prompt("Say hello", provider="mock")
print(r.status, r.ok)               # "unavailable" when loom is not installed
```

Exit codes map to `ok`, `task_failure`, `harness_or_policy_error`, `escalation_required`, `budget`, `interrupted`, else `unknown`; `loom capabilities --json` overrides the built-in table. `LoomResult.retryable`/`stop_class` are loom's own result-JSON fields (no JSON or an old loom = not retryable); `LoomStateLoop` retries only on that flag (a retry resends the whole goal: non-idempotent work is the caller's responsibility) and takes an optional `next_prompt(goal, verifier_output, result)` callback. `retryable`/`stop_class` need a loom build that emits `retryable` and `stop_class` in its result JSON (loom contract §3); older loom (including the pinned `LOOM_VERSION`) does not set them, so `LoomStateLoop` does not retry there. A no-JSON exit 2 gets `stop_class="harness_error"`. Install is explicit and never implicit (import and `LoomAdapter` never touch the network). Fetch the pinned release (`LOOM_VERSION`, sha256-verified against the release `checksums.txt`; linux/darwin on amd64/arm64) with `nexus-lite loom install [--version V] [--dest PATH]` or `python -c "from nexus_lite import loom; print(loom.install_loom())"`. Default dest is `~/.local/bin/loom`; `LOOM_INSTALL_URL` overrides the release base URL.

The loom subprocess gets an env allowlist, not your full environment: `PATH`, `HOME`, `LANG`, `LC_ALL`, `TMPDIR`, `LOOM_*`, and provider keys (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, `GOOGLE_API_KEY`, `OPENROUTER_API_KEY`, `OLLAMA_HOST`). Add more with `LoomAdapter(env_passthrough=[...])`.
`probe().version` reads the `version` capability (None for older binaries). `version_ok` is False below `MIN_LOOM_VERSION` (0.1.0), and `probe()` then emits a warning; unknown or unparseable versions are accepted.

### Loop mode (`loom serve` over the file bus)

One-shot `run_prompt` starts a process per turn. Loop mode keeps one `loom serve` alive with a persistent context and drives it through bus messages (spec `docs/specs/file-bus.md` section 13):

```python
from nexus_lite.loom import LoomAdapter, LoomLoopError

with LoomAdapter().serve("/shared/bus", "worker1", provider="mock", max_turns=20, idle_timeout=600) as loop:
    t = loop.task("Fix the failing test", constraints={"max_turns": 5}, timeout=300)   # LoomTurn
    print(t.status, t.exit_code, t.body, t.trace_path)   # "ok" | "budget" | "timeout" | "exited" | ...
    loop.inject("Use pytest -x from now on")              # applied before the next turn
    ctx = loop.extract("context")                         # LoomExtract: .path .schema .sha256 .obj
    loop.resume()                                         # resume the last interrupted turn
    loop.stop("done")                                     # exit code 0
```

`task` and `resume` block on the bus wake-up path (replies are matched by `meta.corr`, rescan fallback `rescan=1.0` s) and return `status="timeout"` after `timeout`, or the exit-code name (`budget`, `interrupted`, ...) if serve exits first; loom's own result word stays in `t.data["status"]`. `loop.states`, `loop.jobs` (shared `job` events) and `loop.unclaimed` fill during waits or `loop.poll(timeout)`. Loop mode needs a loom whose `capabilities --json` reports `loop_mode` (loom v0.4.0 or newer, the pinned default `LOOM_VERSION`); otherwise `start()` raises `LoomLoopError`. `LoomStateLoop` and the one-shot calls are unchanged. Runnable example: `python examples/loom_loop_mode.py`. Contract test against a real binary: `LOOM_BIN=... pytest tests/test_loom_loop_interop.py` (skipped without one).

## Terminology

Words below are lite names; the right column is the matching nexus word. Persisted and wire names (SQL, env vars, pointer-line format, `ALL`, `task_id`, ID formats) are frozen and are not renamed here. nexus is the downstream extension of nexus-lite and shares this vocabulary.

| lite word | meaning in lite | nexus word |
| :-- | :-- | :-- |
| agent | a CLI coding agent (`agy`, `opencode`, `claude`) or a role label passed as `agent=` | agent |
| worker | the leaf agent process started by `delegate` | worker / leaf |
| `delegate` | start a worker on a task | delegate / dispatch |
| caller | name that receives the completion message of a delegated task | caller (reply-to) |
| target | recipient of a bus message: an agent name, a PTY session, or `ALL` | recipient (`--to`) |
| sender | author field of a bus message; a worker uses its `task_id` | sender |
| `bus send` | write a message and inject a pointer line into live PTYs | say / dm / relay |
| `ALL` | broadcast to every live session | broadcast |
| pointer line | `[nexus] <kind> <id> <path> - <summary>` injected into a PTY | pointer line |
| `TASK_COMPLETE` / `TASK_ESCALATE` | completion channel: message to the caller when a task ends or needs escalation | completion channels |
| `task_id` | id of one `delegate` run (`t-<uuid8>`) | task |
| session | one persistent PTY / registry row (never a worker) | session |
| workspace / `.nexus/` | local directory holding `lite.db`, inbox, stm, wiki | project directory (in nexus, "workspace" means a pod; T1 undecided) |
| `memory.stm` | live working state (`stm/1` nodes) | STM |
| `memory.mtm` | flow carried across interruptions; transport is the bus | MTM (MTM+ retired) |
| `memory.ltm` | markdown wiki, the authoritative durable record | LTM |

---

## Acknowledgements

We gratefully acknowledge **Google** for providing **Gemini 4 Argon** access and support, which powered the multi-agent orchestration, quantitative radiomics synthesis, and automated methodological auditing across `nexus-lite`, [`qradiomics`](https://github.com/choilab-jefferson/qradiomics), and [`medimage`](https://github.com/choilab-jefferson/medimage).

*Computational Healthcare & Oncology Informatics (CHOI) Lab, Department of Radiation Oncology, Sidney Kimmel Medical College at Thomas Jefferson University* · MIT License


## Releasing

Releases are squash-commit snapshots (one per release, history kept) pushed to GitHub by a maintainer.

## loom multi-agent on Colab

`notebooks/loom_multi_agent_colab.ipynb` (or `python -m nexus_lite.demos.loom_multi_agent`) installs loom from a checksum-verified release (source-build fallback) and builds four tricky modules with an orchestrator/worker/reviewer team scored by hidden tests, next to a single-agent baseline (`--json-out`, `--runs`, `--inject-bad-key`, `--inject-timeout`). Keys come only from Colab Secrets (`ANTHROPIC_API_KEY`, `GEMINI_API_KEY`); with none set it uses the offline `mock` provider.

### Radiomics loom examples

Same orchestrator/worker/reviewer framework, pluggable tasks (`--task NAME[,NAME...]|all`, default `basic`). Each radiomics task has 3-4 flat stdlib-only modules scored by hidden tests (never put in a prompt); images are nested lists, masks 0/1 lists.

| task | modules |
|------|---------|
| `radiomics-firstorder` | discretise, roi, moments, distribution (bins, ROI + re-segmentation, mean/variance/skew/kurtosis/energy/entropy/rMAD) |
| `radiomics-texture` | glcm, glcm_features, glrlm, glrlm_features |
| `radiomics-stats` | icc (ICC 3,1), fdr (BH q-values), standardise (train-only z-score), cindex (Harrell C) |

```bash
python examples/loom_radiomics.py --providers mock            # all three, offline scripted
python examples/loom_radiomics.py --task radiomics-stats --providers anthropic,gemini --json-out out.json
python -m nexus_lite.demos.loom_multi_agent --task radiomics-texture --providers mock
```
