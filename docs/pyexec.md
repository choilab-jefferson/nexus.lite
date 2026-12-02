# `nexus-lite pyexec`: a persistent, restricted Python executor

`nexus-lite pyexec <file.py> [args...]` runs a Python file inside a **persistent per-workspace kernel**. Variables and
loaded data survive across calls, so a multi-step task costs one call per step instead of re-reading data each time.
Stdout and stderr are scanned for PHI before they are printed. Stdlib only. Built for loom's request for a controlled Python channel: loom
runs it through its normal allowlist, e.g. `run_script {interpreter: ["nexus-lite", "pyexec"], ...}`; loom core is unchanged.

> **Honesty note.** The restrictions below are a `sys.addaudithook` inside the kernel. It is a **guard rail, not a
> sandbox**: it stops accidents and obvious escapes by well-meaning code, and a determined script written in Python can
> often get around an audit hook (native code, `gc`/introspection, state the hook does not see). The **OS sandbox around
> loom is the security boundary**. The PHI scan is a regex detector for identifier patterns, not a de-identification
> guarantee.

```bash
nexus-lite pyexec step1.py            # first call starts the kernel (detached), runs the file
nexus-lite pyexec step2.py a b        # same kernel: globals from step1 are still there; sys.argv = [path, a, b]
nexus-lite pyexec --reset             # drop the variables (kernel keeps running)
nexus-lite pyexec --stop              # stop the kernel
```

Options (before the file): `--phi-strict`, `--phi-profile conservative|aggressive` (default conservative), `--timeout SEC` (wall, default
120), `--cpu-timeout SEC` (default 60), `--workspace DIR`. Anything after the file is the script's own arguments.
loom runs commands with a scrubbed environment, so put host settings in the interpreter argv
(`["nexus-lite","pyexec","--phi-strict"]`) rather than relying on env vars.

## Exit codes

| code | meaning |
|------|---------|
| 0 | ok |
| 1 | error in the script (traceback on stderr, scanned for PHI like any output) |
| 2 | usage error |
| 3 | PHI found in the output: redacted, with `[pyexec: PHI redacted N]` appended to stdout; with `--phi-strict` nothing is printed |
| 124 | wall or CPU limit exceeded (the call is interrupted; the kernel and its state are kept when possible) |
| 125 | kernel could not be started, or died during the call (memory limit or crash; state lost, the next call starts a fresh kernel) |

## Design

- **Workspace** = the current directory (`--workspace` or `$NEXUS_PYEXEC_WORKSPACE` override). One kernel per workspace,
  state in `<workspace>/.nexus/pyexec/`: `kernel.sock` (0600, dir 0700), `kernel.pid`, `kernel.log`. The script must be
  inside the workspace.
- **Detached.** The first call spawns the kernel with `start_new_session=True` (own session and process group), so a
  caller that kills its process group when the call ends (as loom does) does not kill it. A caller that kills by cgroup
  would. Concurrent first calls are serialised by a lock and start one kernel.
- **Protocol.** One JSON line in (`path`, `args`, limits, PHI mode), one JSON object out (`rc`, `stdout`, `stderr`).
  Output is returned when the call ends (it must be scanned as a whole), not streamed. Only Python-level stdout/stderr
  is captured (not C-level writes to fd 1/2). Each stream is capped at 1,000,000 chars.
- **Idle stop.** The kernel exits after `$NEXUS_PYEXEC_IDLE` seconds without a call (default 1800).
- **Reset** replaces the kernel's globals; imported modules stay cached.
- **Environment.** The kernel gets only `PATH`, `LANG`/`LC_*`, `TZ`, `PYTHONPATH` and `NEXUS_PYEXEC_*`; `HOME` and
  `TMPDIR` point into `.nexus/pyexec/`. No inherited secrets.
- **Limits.** `RLIMIT_AS` (default 4096 MB, `$NEXUS_PYEXEC_MEM_MB`; over it a `MemoryError` is raised in the script), a
  wall timer and a CPU timer per call, both raising an exception in the script that a plain `except Exception` does not
  catch. If the script swallows it or sits in native code past the grace period (`$NEXUS_PYEXEC_GRACE`, default 10 s),
  the kernel answers 124 and exits; the next call starts a fresh one.

## What the audit hook denies

Installed after the control socket is bound, and active for all user code including threads it starts:

- subprocess, `os.system`, `os.exec*`, `os.spawn*`, `os.posix_spawn`, `os.fork*`, `pty.spawn`, `os.kill*`;
- every socket event: new sockets, connect, bind, DNS lookups (so `asyncio` and anything network-based fails);
- importing `ctypes` (`ImportError`), `ctypes.dlopen`;
- `open` of any path whose **realpath** is outside the workspace. Reads are also allowed under the interpreter and
  library directories (`sys.prefix`, `sys.path`, `/usr/lib`), tzdata and `/proc/self`, `/dev/null`, `/dev/urandom`, so imports work (extra
  read-only roots: `$NEXUS_PYEXEC_READ_ROOTS`, `os.pathsep`-separated). Writes are allowed only inside the workspace (and `/dev/null`);
- `os.listdir`, `os.scandir`, `os.chdir` outside those roots; `os.mkdir/remove/rename/...` outside the workspace.

Denials raise `PermissionError` (`ImportError` for `ctypes`). Not covered: `os.stat`/`os.access`, reading through a
descriptor opened earlier, native extensions, and anything that is not audited. PHI written to a file inside the
workspace is not scanned; only what is printed is.

## PHI scan

`nexus_lite.phi.phi_scan(text, profile)` (stdlib regex core ported from the Nexus PHI scrubber; the optional local-NER
layer is not ported). The default is the light last wall: nexus runs on data that anonymisation, double anonymisation and
pre-filtering already cleaned upstream, so the scan only catches what is certain and never breaks normal output.

The default `conservative` profile catches: SSN (`123-45-6789`), email, formatted phone numbers, a labelled date of
birth (`DOB:`, `Date of Birth:`, `Birth date:` plus a date), labelled or titled names (`Patient:`, `Patient Name:`, `Surname:`,
`Mr./Mrs./Ms./Dr. Name`, `LAST, First` after a label) and street addresses (number, capitalised street name, suffix such
as St, Ave, Rd). It has no number-only rule, so floats, large integers, hashes, ISO dates, versions, paths and a bare
`MRN: 12345678` pass untouched. `aggressive` (`--phi-profile aggressive` or `NEXUS_PHI_PROFILE=aggressive`) is an
explicit opt-in that adds URL, IPv4, MAC, VIN-like ids, labelled record/account/plan ids, all dates, labelled age and
ZIP, unlabelled `LAST, First`, bare `Name:` and staff name labels, two-letter+digits ids and any 7+ digit number; over-redaction is
accepted there. Neither profile finds unlabelled free-text names. Each hit becomes `[REDACTED:KIND]`.
