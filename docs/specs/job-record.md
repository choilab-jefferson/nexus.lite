# Spec: job record (run directory layout, status derivation, writer contract)

Status: spec_version 1. Describes the behavior of `nexus_lite/jobs.py` as implemented; where an external writer
differs from lite's own supervisor, the text says so.
Consumers: `nexus-lite job ...` (`nexus_lite/jobs.py`) and external supervisors that want their runs to be readable
by lite (and the reverse). Key words MUST / SHOULD / MAY are used in the RFC 2119 sense, but only in sections marked
normative. Section 8 is non-normative.

## 1. Goal

A detached job's state lives on disk, not in any process or context window. Any reader that can list a directory and
read small files can answer "is it running, did it finish, with what exit code" without having watched the job.
This spec pins the file layout and the rules that make those answers unambiguous, so a second implementation (for
example a Go supervisor) can write a record that lite reads correctly.

## 2. Run directory (normative)

A job is a directory `<root>/<name>/`.

- `<name>` matches `^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$` (no `/`, no leading `.`).
- `<root>` is resolved as: explicit `root` argument, then `$NEXUS_LITE_JOBS_ROOT`, then `<workspace>/jobs`
  (`default_root()`). An external supervisor that wants lite to see its runs points `NEXUS_LITE_JOBS_ROOT` (or the
  `root` argument) at its own run root.
- All files are UTF-8 text. Single-value files hold one value, surrounding whitespace is ignored by readers.

| File | Content | Written by / when |
|---|---|---|
| `meta.json` | JSON object, section 3 | at launch, before anything else |
| `launched` | epoch seconds | after the command was exec'd in its cwd (or the exec failed and `rc` exists) |
| `pid` | decimal pid of the group leader (the supervisor wrapper, not necessarily the user command) | after the identity files |
| `pgid` | decimal process group id of the leader | before `pid` |
| `pidstart` | process start time as the kernel reports it (Linux: field 22 of `/proc/<pid>/stat`; macOS: whitespace-normalised `ps lstart`) | before `pid` |
| `boot_id` | Linux: `/proc/sys/kernel/random/boot_id`; macOS: `kern.boottime` epoch seconds | before `pid` |
| `started` | epoch seconds (readers also accept `YYYY-MM-DDTHH:MM:SSZ`) | before `pid` |
| `log` | combined stdout and stderr of the supervisor and command, append-only | created at launch |
| `assert` | `PASS` or `FAIL <reason>`; present only when the job has an assertion (`sentinel` plus `min_size` or `assert`) | after the command exits, before `ended` |
| `ended` | epoch seconds (same formats as `started`) | after the command exits |
| `rc` | integer exit code, negative for death by signal | last; the commit point of the run |
| `skipped` | the sentinel path; the sentinel was already valid, so nothing was launched | instead of a launch |
| `memkill` | `used_kb=<n> limit_kb=<n>`; the opt-in memory cap was exceeded | by the memory enforcer, before `rc` |
| `notified` | empty marker file | by whoever sent the terminal notification, section 6 |

Run files known to lite: `pid pgid pidstart boot_id started ended rc assert skipped memkill log meta.json notified
launched` (`RUN_FILES`). Readers MUST ignore files they do not know, so a writer may add private files.

### 2.1 Rotation (`prev/`)

Starting a name again never deletes the previous run. Before the new run is written, every known run file present in
`<name>/` is moved with `os.replace` into `<name>/prev/<stamp>/`:

- `<stamp>` = UTC `YYYYMMDDTHHMMSS.mmmZ` derived from the old run's `started`, else `ended`, else the mtime of its
  `meta.json`. On a collision the suffix `-1`, `-2`, ... is appended.
- With `keep=N` the oldest directories beyond `N` are removed (lexicographic order); without it all are kept.
- A run's identity is its `meta.json.run_id`. A supervisor that outlives a forced restart finds its run again by
  scanning `<name>/` then `<name>/prev/*/` for that `run_id` and records its results there (`_home_of`).
- A name whose current run is not terminal (RUNNING with a different command or cwd, AMBIGUOUS, UNKNOWN) is refused
  by `start` unless forced. RUNNING with the same `cmd` and `cwd` is reported as "already started".

## 3. `meta.json` (normative)

One JSON object, written once at launch with an atomic temp-file plus rename.

| Field | Type | Meaning |
|---|---|---|
| `spec_version` | integer | Section 4. |
| `name` | string | The job name; equals the directory name. |
| `cmd` | string or array of strings | A string runs through a shell, an array runs without one. |
| `cwd` | string | Absolute working directory of the command. |
| `sentinel` | string or null | Absolute path of the file whose validity means "this work is done". |
| `assert` | string or null | Shell command that validates the sentinel; run with `SENTINEL`, `LOG`, `RC` in its environment, cwd = `cwd`, exit 0 = valid. Mutually exclusive with `min_size`. |
| `min_size` | integer or null | Minimum sentinel size in bytes. |
| `env_keys` | array of strings | Sorted names (never values) of the extra environment the caller passed. |
| `created` | number | Epoch seconds at launch. |
| `run_id` | string | 32 hex characters, unique per run. |
| `mem` | object, optional | `{ "max_kb": int, "enforcer": "scope" \| "watchdog" \| "none" }`; present only when a memory cap was requested. |
| `notify` | object, optional | `{ "target": str, "bus_dir": str, "workspace": str }`; section 6. |

`assert` and `min_size` need a `sentinel`. A reader that cannot parse `meta.json` treats it as empty (`{}`); status
derivation does not depend on `meta.json` (section 5), only `skipped`, `rc`, `pid`, and the identity files matter.

## 4. `spec_version` (normative)

`spec_version` is an integer field of `meta.json`. This document defines version 1.

- External writers MUST write `"spec_version": 1`.
- Lite readers treat an absent field as 1. Lite's own supervisor does not emit the field yet; adding it is a separate
  code change and does not alter any rule below.
- A reader that sees a higher value than it knows SHOULD still derive status by section 5 but MUST NOT assume it
  understands new fields; it MUST NOT signal (section 7) a run whose version it does not know.

## 5. Status derivation (normative)

A reader derives the state of `<root>/<name>/` in this order; the first rule that applies wins (`_status_once`).

0. Directory missing: `UNKNOWN` ("no such job").
1. `skipped` exists: `SKIP` (source: sentinel).
2. `rc` exists and parses as an integer (optionally negative):
   - `assert` starts with `FAIL`: `FAIL`.
   - else `rc == 0`: `OK`; any other `rc`: `FAIL`.
   - `memkill` additionally marks the run as OOM; the state is unchanged.
3. No `rc`, no usable `pid` (missing or not digits): `UNKNOWN` ("no rc and no pid recorded").
4. `pid` is not alive (no such process, or a zombie): `GONE`.
5. `pid` is alive. Read the process's current start time and the current boot id. If either cannot be read:
   `AMBIGUOUS` (never terminal, never signalled).
6. Compare with the recorded `pidstart` and `boot_id`. `pidstart` must be equal. `boot_id` must be equal, except
   that two all-digit ids (macOS epoch seconds) match within 120 seconds. Any mismatch: `GONE` (the pid was reused
   by another process; it is never signalled).
7. Both match: `RUNNING`. `log_idle_s` = now minus mtime of `log`.

Terminal states are `OK`, `FAIL`, `GONE`, `SKIP`. `RUNNING`, `UNKNOWN`, and `AMBIGUOUS` are not terminal, and
`UNKNOWN` and `AMBIGUOUS` are never to be read as success.

Re-read rule: when the first pass yields `GONE` or `AMBIGUOUS` and `rc` now exists, status is derived once more
(`status`), because an exiting process briefly has no readable start time.

Notification verdicts are a refinement of the state: `GONE` stays `GONE`; an OOM run that is not `OK` is `OOM`; a
negative `rc` with state `OK`/`FAIL` is `KILLED`; otherwise the state.

## 6. Writer order and notification ownership (normative for external writers)

### 6.1 Write order

An external writer MUST create files in this order. Readers can look at any moment, so the order is what keeps the
derivation in section 5 correct:

1. `meta.json` (atomic temp file in the same directory, then rename).
2. `log` (create it; append from then on).
3. `pgid`, `pidstart`, `boot_id`, `started`, in any order.
4. `pid`, after step 3. A reader that sees `pid` must also see what identifies it; with `pid` but no `pidstart` the
   comparison in step 6 of section 5 fails and the run reads as `GONE`.
5. `launched`, once the command is exec'd in its cwd (lite writes it after the exec; callers use it as "the cwd may
   now be removed"). If the exec fails, write `rc` instead and skip `launched`.
6. When the command exits: `assert` (if configured), then `ended`, then the terminal notification if one is owed
   (6.2), then `rc` with an atomic temp-file plus rename. `rc` is the commit point and is written last: a run is
   terminal exactly when `rc` exists.

Lite's own supervisor writes `pidstart`, `boot_id`, `pgid`, `started`, `pid` in that order and creates `log` before
them (`_wrap`, `_spawn`); `launched` follows the exec (`_wrap`).

### 6.2 Notification ownership

- Only the writer of a run whose `meta.json` carries `notify.target` sends the terminal notification, once. A run
  without `notify.target` is never announced.
- The notification is one `job` message on the file bus (see the file-bus spec) with `data` = `name`, `verdict`,
  `rc`, `run_dir`, `ts`, `supervisor`, `job_id` (= `run_id`); sender `job:<name>`.
- The `notified` marker deduplicates. Create it with exclusive creation (`O_EXCL`) before sending; if the file
  already exists, do not send. If the send fails, remove the marker so a later observer may retry.
- Ordering: send before writing `rc`, so a waiter that sees a terminal state implies the message is already on the
  bus. Lite's `wait` sends the message itself for a terminal run (not `SKIP`) that has `notify` and no `notified`
  marker, for the case where the supervisor died.
- An external writer that supervises its own runs and sets `notify.target` is the notifier for them. A writer that
  adopts a run another supervisor already owns MUST NOT set `notify` on it, and MUST NOT create `notified`, or the
  target is told twice.

## 7. Stop (normative)

- The supervised command MUST run as the leader of a new session and process group (`setsid`; lite starts the
  wrapper with `start_new_session=True`). `pid` is that leader and `pgid == pid`.
- `stop` signals only a run whose state is `RUNNING` (identity verified, section 5); any other state is refused.
- If `pgid == pid` the signal goes to the whole group (`killpg`), otherwise only to `pid`. `SIGTERM` is sent first,
  then after a grace period (default 5 s) or when the leader has died, `SIGKILL`.
- On macOS, descendants that left the group are also signalled, each guarded by a recorded start time against pid
  reuse.
- Limit: if the group leader itself is SIGKILLed, its command may keep running in the same group while status reads
  `GONE` (no `rc`, leader dead); `stop` then refuses by design and the group must be ended by hand.

## 8. Planned (non-normative)

- `job adopt`: register a run that another supervisor started. Limitation: an adopted run without an `rc` file can
  only ever read `GONE` after its process ends, because lite cannot recover the exit code it never observed.
- A read-only importer for an external supervisor's run records (a `.loom/jobs` tree), so lite can list and
  check them without writing into them.
- The external supervisor's adapter sets `NEXUS_LITE_JOBS_ROOT` so both sides share one run root.
- This spec is pending an acknowledgement from the external supervisor's maintainers before it is treated as a
  shared contract.
