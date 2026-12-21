# Changelog

Release notes for nexus-lite. Each GitHub Release uses its version section.

## v0.7.0

### Added
- **Colab notebook `herdr_agent_team_colab.ipynb`**: two Antigravity CLI (`agy`) agents run in [herdr](https://herdr.dev) panes and talk only over the file bus; a loom worker joins the same bus. Runs with stand-in agents when `agy` is not signed in.
- **`examples/herdr_bus_bridge.py`**: wakes an idle herdr agent when its bus target has unread messages. It reads the bus without acking and types one fixed line into the agent; it never forwards message text.

### Removed
- **`nexus_lite.tracking`** (optional MLflow adapter) and the `mlflow` extra: no remaining caller in notebooks, examples, skills or downstream users.
- **`nexus_lite.loom_lead`** (`nexus-lite loom workers|send|inject|steer|followup|wait|collect`, `docs/specs/lead-loom.md`): no remaining caller in notebooks, examples, skills or downstream users; the loom adapter, `loom serve` file-bus contract and `loom install` stay.
- **`run_multi_tier_swarm`** (`nexus-lite-demo multi-tier`, the tunnel `multi_tier_swarm` action and `ColabTunnelClient.run_multi_tier_swarm`): no remaining caller in notebooks, examples, skills or downstream users. `demo --agent multi-tier`, A2A `interact`, `cooperate` and the dashboard stay.

## v0.6.0

### Added
- **Ballot announce channel**: `nexus-lite ballot open --channel TARGET` (Python: `open_ballot(channel=...)`) announces the question and posts the result once on a bus target instead of a direct message per voter. The channel is recorded in the ballot, so the result goes to the same target, and `ballot status` reports it. Ballots opened before this field existed keep direct messages.
- **Team channel `ALL` for ballots**: `NEXUS_LITE_BALLOT_CHANNEL=ALL` makes ballots announce and report on the team channel `ALL` by default, so everyone reads the question, the discussion and the result in one place. Votes are recorded the same way. Unset keeps direct messages.
- **`NEXUS_LITE_BALLOT_LIVE_VOTERS`**: when set (and not `0`), opening a ballot is refused if a voter has no running session, so a ballot can no longer be opened for members who left the team and could never be decided. New helper `nexus_lite.memory.mtm.bus_live_names()` returns the names of the bus-live sessions.

### Changed
- **`ALL` messages are not echoed to their sender**: a message sent to `ALL` is no longer injected into the sender's own PTY, and `bus read --unacked` no longer lists a target's own `ALL` messages as unhandled.

### Fixed
- **README demo commands**: `nexus-lite-demo interact` / `cooperate` take the goal as a positional argument; the docs no longer show a non-existent `--goal` flag, and a test parses the README commands with the real CLI.
- **Lead protocol `loom steer`**: the busy check counts an unacknowledged steer, and the usage of every result, including an interrupted turn, is filed.
- **Job database**: the WAL journal-mode switch is retried when several processes initialise the database at the same time (`database is locked` on first use).
- **Tests**: the demo tests that need the `[demos]` extra are skipped when its dependencies are missing; the Colab agent world fixture uses a hermetic STM directory.

## v0.5.4

### Added
- **`nexus-lite loom workers start|ls|stop`, `loom send|inject|wait|collect`**: lead protocol for `loom serve` workers over the file bus, no daemon (spec: `docs/specs/lead-loom.md`). Workers are lite jobs; status, results, usage and trace paths are derived from the bus, job records and usage rollup. Per-class policy (caps, USD limit, retries, sealed egress) is data in `loom-policy.json`.
- **`nexus-lite batch run|status|collect`**: run a JSONL task set N-wide (`--cmd` template with `{task}`/`{id}`/`{dir}`, `--workers`, `--slice A:B`, `--filter RE`, `--redo-existing`, optional `--notify TARGET` for a `batch.done` bus message per task). Each task is a detached job with a ledger step and a validated sentinel `DIR/<id>/result.json`, so a rerun runs only the missing tasks. `status`/`collect` print one table (status, exit code, usage); `collect` also writes `results.jsonl`.
- **`nexus-lite usage prices|record|summary|budget`**: USD pricing for loom runs. A versioned, user-editable price table (`<workspace>/prices.json`, USD per M input/output/cache tokens; shipped defaults are placeholders that need owner review), per agent/run/day/model rollup of recorded usage in the workspace store, and `usage budget set --usd N` with `check` (exit 3 when spent) and `tokens --model M` (remaining USD as a `--max-total-tokens` value). Python: `nexus_lite.usage.check_budget()` / `max_total_tokens()`. No global cross-user ceiling (that is nexus.code).
- **`nexus-lite sandbox run [--net none|host] [--rw DIR] [--hide DIR] -- CMD`**: OS-level confinement with bubblewrap (Linux) or `sandbox-exec` (macOS). Workspace read-write, the rest read-only, secret dirs (`~/.ssh`, `~/.gnupg`, `~/.aws`, `$NEXUS_SECRETS_DIR`, ...) hidden, network cut by default. A missing backend exits 78 with a clear error and never runs the command unsandboxed. `LoomAdapter(sandbox=True|"bwrap"|{net,rw,hide,backend})` wraps `run_task`, `run_prompt` and `serve`.
- **`nexus-lite session new|list|show|continue|fork`**: a named loom session registry in the workspace store. `continue` resumes a session by name, `fork` starts a new one from an existing session.
- **`nexus-lite loom` instruction pack**: a `pack` verb builds the instruction pack for a worker, and `--context-pack` / `--no-agents-md` opt in or out of it per run.
- **`nexus-lite trace view|summary`**: a loom trace viewer that prints a run as text or writes a self-contained HTML page.
- **Job record spec v1** (`docs/`): the on-disk job record format as a written spec.

### Changed
- `install_loom()` defaults to loom v0.6.2 (was v0.5.0); the binary is still verified against the release `checksums.txt`.
- **`LoomStateLoop`** retries when loom marks a failure as retryable, and takes a caller-supplied `next_prompt`; `stop_class` is the last field and a no-JSON exit 2 is reported as a harness error.
- **Lead protocol**: `loom send` claims a task with the owner token and applies the class `max_usd`; the send-claim has a TTL and retry docs were added.
- **Lead protocol verbs `loom steer` / `loom followup`**: `nexus-lite loom steer NAME TEXT` sends `loom.steer` and `loom followup NAME TASK` sends `loom.followup` (never refused as busy). `tasks_of` counts a followup as a task row, so `wait` and `collect` track it. `followup` and a queued `send` share one admission gate (alive check, usage filing, budget check, class `max_usd`) and take the `loom:send:<name>` claim. `file_usage` rolls up every `loom.result`, including steer-started turns. Spec: `docs/specs/lead-loom.md`.
- **`loom_env` forwards loom v0.6.1 provider keys**: loom v0.6.1 no longer falls back to a local key file, so `NEXUS_ANTHROPIC_API_KEY`, `NEXUS_OPENAI_API_KEY`, `NEXUS_GEMINI_API_KEY`, `NEXUS_GOOGLE_AGENT_API_KEY`, `TYPESAFE_API_KEY` and the GCP config vars (`NEXUS_GCP_PROJECT`, `NEXUS_GCP_LOCATION`, `NEXUS_GAP_CREDIT_CONFIG`) now reach the child. Only one provider's keys are kept, chosen as loom does: the explicit `provider` argument first, then `LOOM_PROVIDER` (applied when the argument is empty or `auto`), then `auto`, which picks the first of anthropic, gemini, openai that has a non-blank key. A `provider@model` prefix is not parsed, and `model` plays no part in the choice. ollama, mock and unknown providers get no cloud key, and `LOOM_API_KEY` is forwarded only for `openai`. A sealed worker (`egress=False`) and a `NEXUS_SENSITIVITY=phi` run forward no key.

### Fixed
- **Lead protocol follow-ups**: usage is filed before the budget check, `stop` does not kill an already started worker twice, a stale session is detected, the policy merge and worker names are corrected, and the retry send is guarded.
- **Public CI**: a multiprocess contention test runs through a subprocess because a fork hung in CI.
- **Interop tests for the lead protocol**: tests against the real loom binary (mock provider; skipped when loom is absent or older than v0.6.1) and a loopback Ollama stub cover a steer at a turn boundary and during a tool call, and a followup while busy and mid-turn. Fixes the `loom.steer` / `loom.followup` verbs' budget gate and claim found in review.

## v0.5.3

### Added
- **`nexus-lite owner send|pull|presence`**: a direct HTTPS client for the owner hub, for hosts that run nexus-lite only. `send` is idempotent (a message id) and a failed send is queued in the lite store and retried by the next `send` or `pull`; `pull` writes each reply to the bus for the member in `to_agent` (`gateway` to the lead, `*` announcements to ALL), acks, and dedupes by message id; `presence` posts the live members. Token from `$NEXUS_OWNER_HUB_TOKEN` or a 0600 file, never printed; HTTPS only.
- **`nexus-lite pyexec`**: a persistent per-workspace Python kernel (detached, unix socket under `.nexus/pyexec/`) that runs a file with state kept across calls. Audit-hook guard rails (no subprocess, sockets or ctypes; `open` confined to the workspace), memory/CPU/wall limits, idle stop, and PHI-scanned output (`nexus_lite.phi.phi_scan`, exit code 3). The audit hook is a guard rail, not a sandbox. See `docs/pyexec.md`.
- **`owner presence`** also lists active non-PTY bus members (`--members FILE` names them explicitly) and posts one directory row per team member (project, iid, provider, model, role, agent, main, state, last seen), so a lite host appears in the owner hub's seat picker.
- **`nexus-lite owner pull --watch [--wait 25]`** long-polls the owner hub (`GET /api/agent/replies?...&wait=S`) so replies reach the bus at once instead of on a periodic pull. A network error backs off 2 s to 60 s; a hub that does not long-poll is pulled every 10 s.
- **Meeting rooms in `nexus-lite owner`**: `owner send --to room:<id> "text"` (and `owner.send(text, to="room:<id>")`) posts into a room the owner opened and seated this host in. `owner pull` keeps `room_id` in the bus message `meta`, and the text names the room and how to answer. A refused post (no seat, room closed or unknown, text over 4000 characters) moves to `owner/dead/*` with the reason and is not retried.

### Changed
- **`nexus-lite owner` state is kept per hub URL**: the cursor, the send queue, dead letters and the seen set live under `owner/<key>/`, where `<key>` is a short hash of the normalized hub URL, so a host that switches endpoint (for example a laptop with the VPN on or off) never mixes cursors or queues. A send stays under the URL it was queued for and is flushed when that endpoint is active again. State from earlier versions is moved under the current URL on first use, nothing is lost. An optional `~/.config/nexus/hub-token.<key>` (0600) is read before the shared `~/.config/nexus/owner-hub-token` file. The hub URL comes from `$NEXUS_OWNER_HUB_URL`; there is no built-in default.
- **`nexus-lite owner`** also accepts plain `http` for Kubernetes service hosts (`*.svc`, `*.svc.cluster.local`; the traffic stays inside the cluster), matched on the parsed hostname suffix. Any other `http` URL except loopback is still refused.
- **`phi_scan` default profile is `conservative`**, a light last wall for data that is already de-identified: it holds only certain identifiers (SSN, email, formatted phone, labelled date of birth, patient-anchored names, street addresses). Number-only and likely-to-hit rules (URL, IP, MAC, VIN, record ids, bare dates, ZIP, age, 7+ digit ids, a bare `Name:` label) moved to the explicit `aggressive` profile.

### Fixed
- **`nexus-lite job` on macOS**: the job engine no longer needs /proc. Process start time and boot time come from `ps -o lstart=` / `sysctl kern.boottime` (a boot time that moves by a clock adjustment within 120 s is still the same boot), `stop` also ends children that left the job's process group (found through `ps`), and `--mem-max` uses a `ps -o rss=` watchdog. Linux is unchanged. `scripts/macos_job_smoke.sh` checks it on a real Mac.
- **Loom loop wake-up** now reaches `loom serve` when `XDG_RUNTIME_DIR` or `NEXUS_BUS_RUN_DIR` is set: both are passed to loom, so lite and loom bind and notify in the same wake-up socket directory. Before, replies arrived only on loom's 30 s rescan.
- **`phi_scan`** runs in linear time on long output (the email rule no longer rescans a long run without `@`), and a float is no longer taken for a phone number or a VIN.
- **`pyexec` replies over ~8 KiB** arrive whole on macOS/BSD: the accepted socket no longer inherits the listener's non-blocking mode, which cut a long reply and made the client report a dead kernel (exit 125).
- **`agent_run`** refuses a broadcast (`ALL`) reply target by its own check, and an invalid `reply_to` falls back to the sender.
- **Tests and demos** run against a temporary workspace store: the project id from the host environment is cleared, so a suite run can no longer write into a real workspace flow.
- **Public release checks**: internal references were removed from exported files, and a CI job now exports the public tree on every merge request and checks it for leaks.
- **Public CI** installs `qradiomics` only on Python 3.11+ (its 0.9.x releases require it), so the Python 3.10 leg no longer fails at install.

## v0.5.2

### Fixed
- **Loom multi-agent demo** passed `--no-stm` to loom, a flag loom removed in v0.2.3, so every live-provider run failed immediately with "flag provided but not defined". The flag is dropped, and a test now checks the demo's loom flags against the installed `loom run --help`.
- **`run_on_colab(ssh_host=...)`** no longer routes to an ambient Colab tunnel (`NEXUS_COLAB_URL`, `./.nexus/tunnel.json`, or `/content/.nexus/tunnel.json`); an explicit SSH target wins, as `bootstrap_out` already did.

### Added
- **`loom_multi_agent_colab.ipynb`**: a new section runs a three-step `LoomStateLoop` on loom's offline mock provider and shows each step chaining the previous step's `loom.context.v1` context.

### Changed
- **Public CI** now runs the whole `tests/` suite on Python 3.10 and 3.12 (it used to run a subset of test files).

## v0.5.1

### Changed
- **`store.kv_update`**: `fn` returning `None` now writes nothing and `kv_update` returns `None` (it used to store JSON `null`). `fn(None)` for a missing key is unchanged.

### Fixed
- **`loom.LOOM_VERSION`** is `0.5.0` (was a stale `0.4.0`).
- **`LoomStateLoop`** passed a plain-text file as `--context-in`, which loom v0.5.0 rejects (exit 2, "invalid context JSON"), so every run failed. It now chains loom's own `--context-out` (`loom.context.v1`) into the next step's `--context-in` and sends the frozen system/pack text via `--context-pack`. `render_context` is replaced by `render_pack`, and the unused `max_context_chars` argument is gone (loom compacts the history itself).
- **`AgentLoop`**: a `set_context` made right after a call turned busy could become that call's input and then be overwritten by the call's own output; the context is now read before the loop reports `busy`, so an external set made during a call wins.
- **`run_on_colab(bootstrap_out=...)`** now always writes the standalone bootstrap script, even when an ambient tunnel (`NEXUS_COLAB_URL`/`NEXUS_COLAB_SSH` or a `tunnel.json`) is present; pass `url`, `ssh_host` or `colab_session` to use a tunnel.
- **`examples/make_notebooks.py`** writes a trailing newline, matching the release notebook stripper, so the generated notebooks stay byte-identical in the published tree.

## v0.5.0

Short alias: the console script `nxl` runs the same entry point as `nexus-lite`.

### Fixed
- **`examples/ollama_agent.py`** (and the local-LLM Colab notebooks) sends `think: false` by default, so thinking models (gemma4) no longer burn the token budget on reasoning and return empty output; `--think` opts in, and a thinking-only response is returned instead of an empty string.

### Removed
Breaking for code that still used these deprecated or internal names.
- **`nexus_lite.ptyd`** (module and `python -m nexus_lite.ptyd`). Use `python -m nexus_lite.pty serve|attach`. Also gone: the `pty -a SOCK` legacy attach form, the `PTYD_MODULE` / `--serve` master recognition in `pty.control` (sessions started by pre-v0.3.2 daemons are no longer found), and the `pty.control._find_dtach_pid` alias (use `find_dtach_master_pid`).
- **`nexus_lite.core` deprecated re-exports** (`bus_send`, `wiki_*`, `stm_*`, `run_multi_tier_swarm`, `detect_env`, `ensure_env`, ... via `__getattr__`). Import from `nexus_lite.memory.{mtm,ltm,stm}`, `nexus_lite.demos.orchestration` and `nexus_lite.colab.env`. The top-level `nexus_lite.bus_send` etc. are unchanged.
- **Module shims** `nexus_lite.viz`, `loom_multi_agent`, `loom_multi_task`, `loom_radiomics_tasks`. Use `nexus_lite.demos.viz` and `nexus_lite.demos.loom_*`.
- **`run_swarm(live_viz=)`**: the parameter was ignored since v0.3.0; delete it from calls.
- **Legacy job `skip` file**: `jobs.status` reads only `skipped` (the name since v0.4.0).
- **`nexus_lite.stm` shim** (use `nexus_lite.memory.stm`), the **`core._is_quota_or_auth_failure` / `_QUOTA_OR_AUTH_MARKERS` aliases**, the **`opencode --version` probe**, and **`meta.sender_verified`** (bus messages no longer carry it).
- **`NEXUS_ARTIFACT_DIR`**: workers get only `NEXUS_TASK_DIR` now, and `task_dir_from_env` reads only that name (`artifacts.TASK_DIR_ENV_DEPRECATED` is gone).
- **`NEXUS_ALLOW_NESTED_MININEXUS`** and `guard.ALLOW_NESTED_MININEXUS_ENV`: the per-role nested-orchestrator rule (and the `nested_orchestrator=` argument of `leaf_guard_error`) is gone; the delegation depth cap is the only recursion rule.
- **`agent run --env VAR`**, the `pass_env=` parameter of `agent_run()` / `agent_env()` / `AgentLoop`, and `agent_run.ENV_ALLOWLIST`.
- The `/tmp` ownership check in `agent_run._run_dir` and the `/tmp` socket-dir refusals in `pty.control`.

### Breaking behaviour change
- **`agent run` children now inherit the full parent environment** (plus `NEXUS_AGENT=NAME` and `NEXUS_LITE_DIR`) instead of a 9-variable allowlist. Run an agent under `env -i ...` if it must not see the parent's variables.

### Changed
- **`agent run` now honours `meta.reply_to`, and a reply failure never blocks the ack:** a reply goes to the message's `meta.reply_to` (it takes precedence over the sender) when that is a valid bus target, else to the sender when that is one; otherwise (e.g. an address sender) it is logged and dropped, and the message is still acked. A broadcast reply target (`ALL`, from `meta.reply_to` or the sender) is refused the same way: one log line, no send, message acked.
- **A message `sender` may contain `/` (a structured address such as `uid/project/iid`).** New `protocol.validate_sender` replaces `validate_bus_field` for senders in `bus_send`: control chars (incl. newlines), backslash, empty, `.` and `..` are still rejected. A sender is only stored (DB column, message record, body frontmatter); it never names a file, so target, id, kind and consumer validation is unchanged.
- PTY golden fixtures no longer ship recordings of internal sessions; a fresh `claude_startup` golden replaces them. `docs/specs/` (file bus, PTY package) and `docs/artifact-primitives.md` are now part of the public snapshot.
- `LoomStateLoop.render_context()` prompt header renamed to `[Frozen Context Pack]`.
- The Colab demo notebook's cooperative-swarm cell raises when the final pytest rc is not 0.
- README, docstrings and the kernel-primitives notebook describe the file bus (a message is a file; `seq` is a local index counter) instead of "Bus v3".

### Added
- **`nexus_lite.store`: kernel store contract.** `Store` (`get`, `set(nx, ttl)`, `cas_row`, `rows`, `sweep_expired`) Protocol with a stdlib sqlite backend (`SqliteStore`, table `store_kv`); the bus stays the file bus. A host passes its own connection factory; the default is `_db.connect`.
- **`artifacts` verbs:** `artifacts root` / `refs` (with stable `cas` / `locations` `__all__` and a provenance `version`), `artifacts show`, `artifacts export --json` (one JSON bundle of refs and every reachable manifest), and rsync-over-ssh `artifacts push` / `pull` / `verify` (an empty push is a no-op).
- **`workspace(path)`:** contextvar-scoped workspace for the current context; no environment mutation, no lock.
- **`NEXUS_LITE_LTM_DIR`:** the wiki (LTM) can have its own root.
- **Compute job contract** (`nexus_lite.compute_jobs`): `submit` / `status` / `fetch` / `cancel` over any backend, with job-backend discovery. It ships no backend; backends are plugins.
- **`Store.delete(key)`** (also `SqliteStore.delete`) and **`store.kv_update(store, key, fn, ttl=, attempts=)`**, an atomic JSON read-modify-write helper.
- **`nexus-lite ledger`** subcommand (`step`, `begin`, `mark`, `commit`) for resumable step ledgers.
- Top-level **`nexus_lite.get_bus_dir()`** and **`nexus_lite.connect_at(path)`**.
- `pty.protocol.sock_lock` is now re-entrant per thread.
- **`nxl`** console script, an alias of `nexus-lite`.

### Fixed
- One sqlite connection per db path per process, and `_close_all` never closes a connection in use.
- Colab dotdir sync fsyncs the files instead of calling a host-wide `os.sync()`.
- The CAS index now lives at `<ws>/cas/index.json`; the legacy `<ws>/.nexus/cas/index.json` is still read as a fallback.

## v0.4.0

Loom loop mode (`LoomAdapter.serve()`) needs loom v0.4.0 or newer; the pinned default `LOOM_VERSION` is now 0.4.0.

### Changed
- **Run-dir layout: a valid sentinel is recorded as `skipped` (the sentinel path), as xrun does;** the old `skip` file is still read.
- **`nexus-lite job wait` no longer polls every 0.2 s:** it blocks on a kernel exit event (Linux `os.pidfd_open` + `select`, macOS `select.kqueue` NOTE_EXIT) after verifying the pid against the recorded start time and boot id; the fallback poll is 1 s (`poll_s` default 1.0).
- Bus names (target, consumer, session) must not start with `.` or `_` and are at most 128 bytes; `ALL` is stored upper-case.

### Fixed
- **PTY server lock no longer collides with launchers:** the server serializes on `<sock>.lite.lock` instead of `<sock>.lock` (a launcher may hold that one while it starts the server, which made the server fail with a lock timeout), checks that an existing socket's master is alive before replacing it, forwards input before the activity stamp, and throttles the stamp to once per 0.5 s.
- **Jobs: `job start` no longer prepends lite's package dir to the job's `PYTHONPATH`** (the job sees the caller's environment plus `--env`). The launcher and supervisor run as `python -I -c ...` from the run dir with lite's parent appended to `sys.path`, so a stale backport in a site-packages dir (for example `dataclasses` 0.6) or a stray `json.py` in the job cwd can no longer shadow the stdlib. `start` returns only after the command was exec'd (new run file `launched`).
- **PTY spawn no longer crashes programs that are still starting up or whose resize handler is not reentrant:** `spawn()` set the initial geometry through an ATTACH + WINCH + DETACH connection, so the server signalled one extra SIGWINCH right before the capture worker attached; it now sends only the WINCH geometry.

### Added
- **`LoomAdapter.serve()` / `LoomLoop`: loom loop mode over the file bus (spec section 13).** Launches `loom serve --bus-dir DIR --name ID` and drives it with `task`, `inject`, `extract`, `resume` and `stop` messages; replies are matched by `meta.corr` and awaited on the wake-up path. Requires loom v0.4.0 or newer, i.e. a loom with `loop_mode` in `capabilities --json` (else `LoomLoopError`). `tests/test_loom_loop.py` uses a scripted fake serve; `tests/test_loom_loop_interop.py` is the Python<->Go contract test against a real binary (skipped without `LOOM_BIN`). Example: `examples/loom_loop_mode.py`.
- **`nexus-lite job` is a full detached-job engine (parity with xrun).** `job start --mem-max SIZE` (`64G`, `512M`, `N%`; none by default, `$NEXUS_LITE_MEM_MAX`): a systemd user scope with `MemoryMax=` when systemd really applies it, else a stdlib watchdog that kills the job's process group when its summed Pss/RSS passes the cap; the job dies alone, the run dir gets `memkill`, the log "memory limit exceeded", `meta.json` records `mem` (cap and enforcer), `status` shows the OOM, `check` adds `oom` / `mem_max_kb` and the `job` message verdict of a failed job is `OOM` (new `nexus_lite.jobs_mem`). A roots index (`nexus_lite.jobs_roots`; `~/.local/share/nexus/artifacts/.xrun-roots`, `$NEXUS_LITE_ROOTS_INDEX` / `$XRUN_ROOTS_INDEX`; one root per line, flock + rename, paths only): `job list --all`, `job roots [--prune]`, and `status|wait|check|tail|log|stop NAME` find a run started from another indexed root. `job log NAME` prints the log path. `job wait --xrun-exit-codes` (only OK exits 0; FAIL/GONE/SKIP 1; timeout 3). A job now sees `RUN_DIR` (its run dir unless one is inherited; `start --own-run-dir`). Run dirs written by xrun (ISO `started`/`ended`, `skipped`) are read correctly.
- **File bus: files are the bus source of truth, `lite.db` is lite's local, rebuildable index (spec `docs/specs/file-bus.md`).** New stdlib-only `nexus_lite.filebus`: one JSON file per message under `<workspace>/bus/msg/<target>/` (ids `m<ms>-<writer>-<ctr>`, tmp file + atomic rename, no lock; blobs for bodies over 256 KiB), per-(target, consumer) cursor files with a high-water mark and a 300 s skew window (late arrivals are still delivered once; older ones are only reported by `bus read --audit`), session heartbeat files, a `VERSION` file (a newer major is refused, exit 2). Any directory is a bus: `NEXUS_BUS_DIR` or `nexus-lite bus --bus-dir DIR ...`, so a VM, a sandbox, Colab/Drive or loom shares it by sharing the folder and the file-mailbox relay is no longer needed. The public `mtm` API and `nexus-lite bus` commands keep their semantics: `seq` is now this index's local ingest counter; `bus_read` / `bus_wait` take `since_id` (file-native); `bus_ack` also takes a message id; new `bus read --audit`, `bus reindex`, `bus prune --sessions`, `bus where` (prints the resolved bus dir: `--bus-dir` > `$NEXUS_BUS_DIR` > `<workspace>/bus`); `bus send` and `bus wait` print `bus: <dir>` on stderr so a sender and a waiter that resolved different `.nexus` dirs are visible. Writers still create `.nexus/inbox/<id>.md` and `path` points at it for one more release. An existing `lite.db` bus is migrated into files by schema migration 5 (unacked messages, sessions and cursors; deterministic ids, so a retry rewrites the same files).
- **Wake-up layer:** a sender pings the target's waiters through a local Unix datagram socket (outside the bus dir; `$NEXUS_BUS_RUN_DIR`, `$XDG_RUNTIME_DIR/nexus-bus`), a session file may advertise a Unix socket or a loopback-only TCP port; `bus wait` and `bus_watch` block on it and rescan every `--poll-s` as the fallback (slower after 60 s idle). A lost signal costs latency, never a message.
- **`nexus-lite job start NAME --notify TARGET`:** the job supervisor sends one `job` bus message (summary `<name> <verdict> rc=<rc>`, `data` name/verdict/rc/run_dir/ts/supervisor/job_id) when the job reaches a terminal state, so a waiter needs only `bus wait`.
- `nexus-lite bus wait --target NAME [--timeout S]`: blocks until the target has an unacked message, prints it as `bus read` does and exits 0 (124 on timeout). Nothing is acked. Run it in the background to be woken when a message arrives, instead of polling.

## v0.3.2

### Fixed
- **PTY tests and errors on macOS.** The pty test harnesses keep the slave side open and keep reading while they wait for exit, as a shell and a terminal emulator do (XNU drops unread output when the last slave descriptor closes, and `tcsetattr(TCSADRAIN)` blocks until the master reads pending output). The long socket path test uses `control.SUN_PATH_MAX` (103 bytes, the macOS limit). `serve` and `attach` now print `AF_UNIX path too long` instead of `None` for a socket path that is too long.
- **Picker relist race:** after an attach returns, the picker waits up to 2 s for an ended session's socket to disappear, so the relisted table no longer shows a session that just exited.
- PTY golden fixtures no longer contain local paths or issue references.

### Changed
- **qradiomics demos for qradiomics v0.9.8+:** pyradiomics is optional (qradiomics uses its `rtools` engine by default); the Colab demo notebook and `nexus_lite.demos` work without it. `v022_primitives_colab.ipynb` is now `kernel_primitives_colab.ipynb`. `skills/nexus-colab` describes two tiers: in-notebook bootstrap and the optional remote tunnel.
- **PTY sessions need no `dtach` binary.** `pty.spawn()` now starts every session with the stdlib server `nexus_lite.ptyd` (`python -m nexus_lite.ptyd -r winch <sock> -- <cmd...>`), an independent implementation of the dtach 0.9 client interface: the 10-byte `<BB8s` packets (PUSH, ATTACH, DETACH, WINCH, REDRAW with the none/ctrl_l/winch methods), several clients at once, output only to attached clients, socket mode 0600 plus the owner execute bit while a client is attached, double-fork detach, the program as its own session and process-group leader, SIGCHLD reaping (no zombies), and socket removal on exit. Existing dtach clients (nexus-lite's own, other dtach-compatible controllers, `dtach -a/-p`) work unchanged. The server writes `<sock>.pid`; its argv carries the socket path as an exact token. `NEXUS_LITE_DTACH=binary` opts back into an installed `dtach` binary. `colab.ensure_env()` / `ensure_colab()` no longer apt-install `dtach`; CI, the dev container and the notebooks no longer install it.
- `find_dtach_master_pid` / `kill_session` recognise `nexus_lite.ptyd` masters, `dtach` binary masters, and the previous `python -m nexus_lite.pty --serve` daemon, so sessions started before the upgrade can still be found and killed. The `--serve` fallback daemon is removed.

### Added
- **`nexus_lite.pty` is now a package and the complete, dependency-free PTY primitive.** `pty.py` + `ptyd.py` became `nexus_lite/pty/`: `protocol` (dtach 0.9 `<BB8s` packets), `server` (holds the PTY, serves the socket), `client` (interactive `attach` and the programmatic `Connection`), `control` (`spawn` / `send` / `keys` / `read` / `wait` / `kill` / discovery), `screen`, `agents` (agent command normalization), `cli`. Every name `nexus_lite.pty` exported before is still importable from the package (`pty.spawn(...)` etc.), and `nexus_lite.ptyd` (module and `python -m nexus_lite.ptyd` command line) stays as a re-export shim for one release. Specification: `docs/specs/pty-package.md`.
- **Session server command line `python -m nexus_lite.pty serve|attach`**, dtach-compatible flags: `-A` attach-or-create (stale socket safe, under the socket lock: never two masters, also when several `-A` race), `-c` create-and-attach, `-N` foreground without forking (exit code = the program's, `128+N` on a signal, `127` when it cannot be executed), `-z` accepted as a no-op, `-r`, `-e`, `-E`. `spawn()` now starts `python -m nexus_lite.pty serve -r winch SOCK -- CMD`; the master's argv still carries the socket path as an exact token, and `find_dtach_master_pid` / `kill_session` recognise the new form besides `nexus_lite.ptyd`, `dtach` binary and the old `--serve` masters. A plain `serve` (and `-A`/`-c`) replaces a stale socket file instead of failing with "Address already in use", and never unlinks a path that is not a socket.
- **ATTACH alone triggers the winch redraw** when the session redraw method is `winch` (dtach 0.9 `-r winch`): no REDRAW packet is needed.
- **`nexus_lite.pty.screen`: a stdlib VT text-screen reader replaces `pyte`**, `nexus-lite` has no runtime dependencies any more. Character grid only (no colours or attributes): CR/LF/BS/TAB, CUP/CUU/CUD/CUF/CUB/CNL/CPL/CHA/HPA/VPA, ED/EL/ECH, ICH/DCH/IL/DL, DECSTBM + IND/RI/NEL/SU/SD, DECSC/DECRC, alternate screen (47/1047/1049), DECOM/DECAWM/IRM/LNM, wide/combining/zero-width characters; SGR, OSC, DCS/APC and unknown sequences are parsed and dropped. Own bounded scrollback of the rows scrolled off the top (`Screen.scrolled`, `Screen.pushed`); `ESC[3J` clears the scrollback only. Every control function is an overridable method with the pyte-compatible name (the documented extension point: cells are opaque to the movement operations, a subclass overrides `make_cell` / `blank_cell` / `cell_text` / `select_graphic_rendition` to track attributes). Golden tests render recorded raw output of claude, agy, codex, copilot, gemini, opencode and bash identically to pyte (tests/fixtures/pty); pyte stays only as a dev extra for generating and cross-checking those goldens.
- **`nexus-lite pty ls` and an interactive attach picker.** `pty ls` prints NO / NAME / PROVIDER / AGE / ATTACHED / ALIVE (provider and age from a new `<sock>.meta` written by `spawn`; ATTACHED = a person is attached). `pty attach` without a name is a numbered picker that returns to the list after every detach; `pty attach <number|name>` matches a number, an exact name or a unique substring. Detach key `Ctrl-\` (dtach-compatible), `-e CHAR` / `$NEXUS_PTY_DETACH` to change it, `-E` to disable it; `--ro` watches without ever sending PUSH (`q` also detaches). Hint `[attached: NAME - Ctrl-\ to detach]` and `[detached: NAME]`, winsize + winch redraw on attach, local terminal restored. Works for dtach-binary sessions. New module `nexus_lite.pty.picker`; `pty.attach(name, ..., ro=, label=, redraw=)`.
- **Human input stamp:** the stdlib server writes the epoch time of every keystroke an attached interactive client sends to `<sock>.input` (atomic, mode 0600, removed with the socket and `.pid`); `pty.last_human_input(sock)` reads it. `control.send` / `keys` connections never ATTACH, so programmatic injection does not stamp. Output-capture sidecars mark themselves with `MSG_SIDECAR` (type 5, a nexus-lite extension that dtach ignores) and count neither as attached nor as human.
- `scripts/make_pty_goldens.py` (golden fixture generator) and `tests/test_pty_server_cli.py`, `tests/test_pty_screen.py`, `tests/test_pty_screen_golden.py`.
- `nexus-lite pty attach NAME [-e ^X | -E]` and `pty.attach(name)`: interactive raw-mode attach (detach with Ctrl-\\ by default; no suspend key, Ctrl-Z goes to the program). Also `python -m nexus_lite.ptyd -a SOCK`.
- `scripts/ptyd_stress.py`: bounded stress run (N sessions, attach/redraw/push/detach cycles, fd and RSS flatness, teardown checks).

## v0.3.1

### Fixed
- **Colab Drive FUSE socket fallback**: `pty.default_sock_dir()` now detects Drive FUSE prefixes (`/content/drive`, `/mnt/drive`, `/Volumes/GoogleDrive`) and probes `AF_UNIX` `bind()` capability (`_dir_supports_unix_socket()`), falling back to a private `/tmp/nx-<hash>` directory instead of letting `dtach` fail after 4 seconds on Drive FUSE. `colab.ensure_colab()` also sets `NEXUS_LITE_SOCK_DIR` under `/tmp/nexus-lite-<tag>` when `drive_path` points to a Drive FUSE mount, and `pty.spawn()` now closes its initial WINCH geometry `AF_UNIX` socket via a context manager even when a short-lived session exits immediately.
- **Notebooks (`nexus_lite_colab_demo.ipynb`, `qradiomics_medimage_colab_demo.ipynb`, `local_llm_swarm_colab_*.ipynb`) & Examples**:
  - Updated `nexus_lite_colab_demo.ipynb` to install `nexus-lite` directly from PyPI (`!pip install -qU nexus-lite pytest`), keep runtime DB/bus/sockets on local disk via `ensure_colab(gemini_drive_path=..., install_opencode=True)` with `colab.colab_sync_to_drive()` guidance, set `NEXUS_LITE_ALLOW_INSTALL=1` before starting a public `cloudflared` tunnel, fall back cleanly to `run_opencode_free_demo()` when `agy` is unauthenticated, clear inherited `NEXUS_LITE_*` env vars before running `pytest`, and import from `nexus_lite.demos.loom_multi_agent`.
  - Updated `qradiomics_medimage_colab_demo.ipynb` to install `nexus-lite[demos]`, `pyte>=0.8.1`, and `pytest>=7.0.0` directly from PyPI, skip unauthenticated `agy` cleanly, and use `nexus_lite.demos.loom_multi_agent`.
  - Updated `examples/make_notebooks.py` (`!pip install -qU nexus-lite`, `mkdir(parents=True, exist_ok=True)`, `ensure_colab(install_opencode=False)`) and regenerated the `local_llm_swarm_colab_{tiny,t4,a100_pro}.ipynb`, `loom_multi_agent_colab.ipynb`, and `v022_primitives_colab.ipynb` notebooks; updated `examples/ollama_agent.py` to honor `OLLAMA_HOST`; updated `examples/remote_compute_and_loom.py` to import `nexus_lite.demos.loom_multi_agent`; updated `examples/loom_multi_agent.py`, `README.md`, and `skills/nexus-colab/SKILL.md` to use PyPI `pip install -U nexus-lite`.
- **`loom` version & `spic6` phantom demo**: Bumped default `loom.LOOM_VERSION` to `0.3.2` and tuned `demos.scenarios.run_phantom_shape_swarm()` phantom geometry so `soft_benign_nodule` has `0` acute spikes while spiculated and attached cancers separate cleanly under `qradiomics.shape.spiculation_from_voxel` (falling back cleanly to `make(name, size=48)` / skipping `add_soft_spike` when older `qradiomics.shape` builds lack those arguments, and recording `fallback_error` whenever reference geometry fallback triggers).
- **macOS test portability**: Patched `os.path.isdir("/proc")` in `tests/test_pty_primitive.py::_fake_proc` and scoped `NEXUS_COLAB_REMOTE_TMP` when `/dev/shm` is absent in `tests/test_colab_agent_pc.py::test_pc_reduced_cli_roundtrips`.

## v0.3.0

### Added
- `skills/nexus-agent-team/` section 8: handoffs (the `[nexus] handoff caller - <summary>` return convention on the existing `parse_handoffs` grammar, `handoff/<task_id>.md` status enum, clean-exit-only, gates before handoff, lead-configured limits. Docs only, no code change.
- Jobs J2: `nexus-lite job digest` (check for several jobs; check now carries the assertion and the most frequent error signature), `job load` (our runnable processes, not counting itself, against our CPU quota, which must be given: `--quota` or `$NEXUS_LITE_CPU_QUOTA`), `job wait-for` (poll an external state until terminal; one line with the state capped at 200 characters; interval and timeout have no defaults; each poll is bounded by the remaining time), `nexus_lite.ledger` with `job ledger step|begin|mark|commit` (one `#nexus.ledger/2` row per step event, skip only on a sentinel that passes its assertion now, atomic commit), `job scaffold` (a Python driver with preflight, ledger, resume and a quota gate; an existing driver is kept unless `--force`); step logs are appended per execution under a header, and the skill `skills/nexus-detached-jobs/`.
- `protocol.EdgeKind`, `normalize_edge`, `normalize_spawn`, `NON_LINK_KINDS`: agent links for orchestration, a general agent-to-agent relation primitive. `normalize_edge(messages row)` and `normalize_spawn(tasks row)` project to exactly `{from, to, kind, ts}` (kinds dm, handoff, broadcast, task, receipt, spawn) or None when the row is not a link; no body, summary or path is ever emitted. Consumers: Office lines, the research viewer, handoff lineage.
- `skills/nexus-agent-team/`: how to run several agents and a human lead as one team over the bus (roles, message ids and pointers, draining with cursors, `bus_watch` consumers, a file-mailbox relay for agents without database access, approvals from the lead); `examples/agent_team_bus.py` runs it with scripted agents.
- `nexus_lite.jobs` and `nexus-lite job start|status|wait|check|tail|stop|list`: detached jobs whose state lives on disk (new session and process group, stdin closed; run dir with pid, pgid, process start time, boot id, rc). Liveness answered once: a recorded rc is ground truth, a failed sentinel assertion turns rc 0 into FAIL, a pid counts only when its start time and boot id match (reused pids are GONE and never signalled), unmeasurable is UNKNOWN/AMBIGUOUS and never terminal; a valid resume sentinel is SKIP. `wait` prints one line with an exit code from the state; `check` gives a verdict without the raw log. Root: `--root`, `$NEXUS_LITE_JOBS_ROOT`, or `<workspace>/jobs`.
  Re-running a name moves the previous run to `<name>/prev/<stamp>/` (all kept unless `keep`/`--keep` is set); a name whose job is not terminal (AMBIGUOUS, UNKNOWN, RUNNING with another command) is refused unless `force`; `start` returns the verified state (UNKNOWN with a detail when no pid or rc appeared; CLI exit 3). Each run has a `run_id`; a run moved to `prev/` by a forced restart records its rc there, never over the new run; force on a verified running job stops it first; `keep` must be an integer >= 0.
- `delegate(..., completion_detail=False)` and the `run_swarm` spec key `completion_detail`: the TASK_COMPLETE /
  TASK_ESCALATE message carries the status only, never worker output or the escalation reason.
- Artifact primitives: path-free logical manifest (schema 2: `cas.logical_entry`/`put_logical_manifest`/`write_logical_manifest`/`logical_manifest`), machine-local location registry `nexus_lite.locations` (`record`/`record_many`/`by_sha256`/`by_artifact_id`/`forget`), and `cas.DERIVED_EXTENSIONS` + `exclude_ext=` on `manifest`/`add`/`diff`/`status`. See `docs/artifact-primitives.md`.
- `delegate(..., route_handoffs=False)` and the `run_swarm` spec key `route_handoffs`: opt-in routing of `[nexus] handoff <target> - <summary>` lines in task output via `bus_send(kind="handoff", sender=task_id)`. Invalid targets are skipped and logged to stderr, never raised. New `protocol.parse_handoffs`.
- `memory.mtm.bus_watch()`: generator/callback consumer over `bus_read(unacked=True, consumer=...)` + `bus_ack`; independent "watch" cursor, `timeout`, `ack=False` replay.
- PTY on macOS/POSIX: `find_dtach_master_pid` checks a `<sock>.pid` sidecar, then `/proc`, then a `ps -axo` parse (no `pgrep`); `kill()` SIGTERM->SIGKILLs the master on macOS too and removes the sidecar. When the `dtach` binary is absent (or `NEXUS_LITE_DTACH=python`) `spawn()` runs a stdlib fallback daemon (`python -m nexus_lite.pty --serve <sock> -- <cmd>`: `os.forkpty` + AF_UNIX + `select`, same `<BB8s` protocol, writes `<sock>.pid`, exits when the child exits or `<sock>` is unlinked). The `dtach` binary is now optional. New `pty.inject_or_send(name, text=None, *, bus_kind=None, summary=None, ...)` pushes raw text or a bus pointer and returns the settled screen tail.
- Bus multi-consumer cursors (schema v3): `bus_read(..., unacked=True, consumer=)` and `bus_ack(target, seq, consumer=)` keep independent cursors per (target, consumer), e.g. a PTY watcher vs a turn prompt builder; `consumer=None` is the old default cursor (existing rows migrate to it). `bus_prune` deletes a direct message only when every consumer of its target acked it.
- `run_swarm` dependency sub-waves: optional spec keys `id`/`task_id`, `depends_on`, `subwave`, `prompt_fn(results_so_far)` (lazy), `inject_bus_inbox` (default False; prepends unacked pointers, consumer `turn`), `bus_targets` (TASK_COMPLETE to each after the spec ends). Unknown dep or cycle raises `ValueError` before dispatch; specs without these keys behave as before.
- `nexus-lite pc ...` and `nexus-lite colab ...` (start/stop/status/exec/pc) are now available on the main `nexus-lite` CLI via lazy dispatch to `nexus_lite.colab.tunnel`; `nexus-lite-colab` keeps working. `nexus_lite.cli` still never imports `nexus_lite.colab` at import time.
- `notebooks/v022_primitives_colab.ipynb` (generated by `examples/make_notebooks.py`): Colab walkthrough of memory tiers (`nexus_lite.memory.{stm,mtm,ltm}`), Bus v1 (`seq`, `bus_ack`/`bus_cursors`, `bus_register` offline redelivery, `bus_prune`), the `NEXUS_SENSITIVITY=phi` gate with `stm/1` summary redaction, and zero-preinstall remote compute (`pack_self_contained_script` / `run_on_colab`). All 7 Colab notebooks are linked in the top badge table of `README.md`; hygiene tests in `tests/test_notebooks.py`.

### Removed
- Non-Colab remote compute: `run_on_turing`, `turing_job_status`, the `hpc`/`turing` targets of `compute_run` and `nexus-lite compute`, and the SLURM/SSH-cluster options. `colab` and `local` targets remain; `compute_run` now defaults to `colab`.

### Fixed
- Review fixes. PHI: under `NEXUS_SENSITIVITY=phi` the `TASK_COMPLETE`/`TASK_ESCALATE`, `bus_targets`, pipeline `HANDOFF` and routed handoff messages carry only task id + status (never worker output/reason); `mtm.bus_send` redacts non-pointer `task`/`handoff` text; handoff target `ALL` is always rejected. Perms: workspace/inbox/artifacts/pcs dirs 0700 and inbox/artifact/pc-meta files 0600; the tunnel token dir is verified (real dir, own uid, 0700) and token files are opened `O_NOFOLLOW`; `--token` (colab start/exec/pc bind) is deprecated with a warning in favour of `--token-file` / `NEXUS_LITE_TOKEN`. Cursors: the `turn` cursor is acked only after the spec was dispatched; `bus_prune` keeps `ALL` messages a live registered session without a cursor has not read; `bus_register` re-sends everything above the lowest cursor in use; a timed-out sub-wave task is marked `timeout` and its dependents are skipped (`status: skipped`); agent commands are parsed with `shlex` like the PHI gate.
- `loom_multi_agent.secrets_env()` now falls back to `os.environ` when `google.colab.userdata` is importable but returns nothing or raises; tests resolve repo paths from `__file__` so `pytest` passes from any working directory (e.g. Colab `/content`).

## v0.2.2

### Added
- `nexus_lite.loom.install_loom` + CLI `nexus-lite loom install [--version V] [--dest PATH]`: explicit, opt-in install of the pinned released loom binary (`LOOM_VERSION`), sha256-verified against the release `checksums.txt`; never runs implicitly.
- Bus v1 (schema v2): integer monotonic `messages.seq` (returned by `bus_send`), `bus_cursors` + `bus_ack`, `bus_register`/`bus_unregister` over `sessions` (new `last_seen`; `ALL` reaches only live registered sessions, TTL `LIVE_TTL_S`; unacked direct messages re-emitted once on register), `bus_read(since_seq=, unacked=)`, `bus_prune` + CLI `bus ack|register|unregister|prune`, control-char/type validation (`protocol.validate_bus_field`). Single-instance scope; additive.
- `nexus_lite.phi.phi_gate_error`: minimal opt-in PHI gate. With `NEXUS_SENSITIVITY=phi`, `core.delegate` refuses non-local runners (allowed: `ollama` except `launch`, `sh/bash/zsh/dash`, python) and forces `fallback_cmd=None`; `run_multi_tier_swarm(phi=True)` now builds Tier-0 as `ollama run <model>` (default `llama3.2`) instead of opencode. Unset/other value = no change. Stateless: no store, no endpoint probe.
- `nexus_lite.provider_errors`: pure stdlib quota/auth classifier (`classify_provider_error` -> `rate_limit|quota|auth|None`, JSON error bodies, `is_quota_or_auth_failure`); `core` keeps private aliases. Marker lists merged with those of downstream consumers.
- `nexus_lite.guard`: env-driven delegation depth / leaf guard primitive (`leaf_guard_error`, `current_delegation_depth`, `max_delegation_depth`); honors `NEXUS_MAX_DELEGATION_DEPTH`, `NEXUS_DELEGATED_ROLE`, `NEXUS_ALLOW_NESTED_MININEXUS`. Downstream consumers import and extend it.

- `nexus_lite.artifacts`: one task-artifact layout contract (file-name constants, `artifacts_root`, `task_dir`, `export_env`, `task_dir_from_env`). `delegate` now also writes `result.md` (same bytes as `output.md`) and `meta.json` `{task_id, agent, status, rc, started, finished}`; workers get the per-task dir as `NEXUS_TASK_DIR`; the artifact root is an argument (default `<workspace>/artifacts`, no env override).

### Changed
- `core.delegate` uses the guard instead of a hardcoded depth 2; default env behaviour unchanged, an unparseable `NEXUS_DELEGATION_DEPTH` is now refused instead of treated as 0.

### Breaking Changes
- **Colab Tunnel Relocation**: Relocated `nexus_lite.bridge` out of the core kernel into a standalone Colab utility `nexus_lite.colab.tunnel` (`ColabTunnelClient`, `start_tunnel`, `stop_tunnel`, `get_tunnel_info`, `is_tunnel_alive`).
- Dropped the `bridge` subcommand from the main `nexus-lite` CLI; exposed the utility as its own console script `nexus-lite-colab` and `python -m nexus_lite.colab.tunnel`.
- Core kernel no longer imports or lazy-loads the network service daemon (`nexus_lite.colab.tunnel`), adhering to the Open-Core-Kernel Unix CLI architecture (§2: no daemon in core). Removed all compatibility shims under the old `bridge` name.
- Added: public `nexus_lite.pty.find_dtach_master_pid`, `PROVIDER_MANIFESTS`, `classify` (states `none|needs_input|working|idle`); `is_busy`/`is_idle` now derive from the manifests. `_find_dtach_pid` kept as an alias.
- Fixed: dtach master resolver no longer falls back to `matches[0]` when no/several candidates own children (ambiguous -> `None`).
- Added: public packet aliases `nexus_lite.pty.PKT`, `PUSH_MAX`, `packet`, `winch_packet` (private names kept) for downstream imports.

### Changed
- **Memory package**: the three memory tiers are now separate modules under `nexus_lite.memory`: `stm` (was `nexus_lite.stm` plus `core.stm_*`), `mtm` (file/SQLite bus and inbox pointer delivery: `bus_send`, `bus_read`), `ltm` (markdown wiki plus FTS5: `wiki_write/read/search/list`). Workspace path and SQLite helpers moved to `nexus_lite._db` (still re-exported by `core`). No function renamed; CLI subcommands, SQLite tables, `.nexus/` layout, `stm/1` files and pointer lines are unchanged. Top-level `nexus_lite.bus_send` etc. keep working without warning.
- `import nexus_lite` is now lazy for `core`: only `pty`, `roles`, `protocol` load eagerly, so `import nexus_lite.memory.<tier>` pulls in no other tier, core, colab, demos or viz.

### Kernel/demo split
- **Breaking: CLI.** `demo`, `multi-tier`, `interact`, `cooperate` and `dashboard` left `nexus-lite`; they are now `nexus-lite-demo <subcommand>` (`python -m nexus_lite.demos`). `nexus-lite --help` lists kernel subcommands only.
- **Breaking: module paths.** `nexus_lite.demos` is now a package: `demos.scenarios` (old `demos.py`), `demos.orchestration` (`run_multi_tier_swarm`, `run_agent_interaction`, `run_cooperative_problem_solver`, formerly in `core`), `demos.viz`, `demos.loom_multi_agent|loom_multi_task|loom_radiomics_tasks`. The old `nexus_lite.viz` / `nexus_lite.loom_*` paths remain as deprecated shim modules. Colab helpers (`colab_sync_*`, `sync_dotdir_to_drive`, `ColabInitResult`, `detect_env`, `ensure_colab`, `ensure_env`) moved to `nexus_lite.colab.env` (also exported from `nexus_lite.colab`).
- **Breaking:** `get_db` and `get_db_path` are no longer in `nexus_lite.__all__` (import from `nexus_lite._db`). The `loom.py` adapter stays in the core namespace.
- `run_swarm(live_viz=...)` is ignored with a `DeprecationWarning` (the core renders no dashboards). The unused `max_turns` key in the multi-tier Tier-0 spec was removed.
- `nexus_lite.__version__` now comes from the installed package metadata (pyproject is the single source; falls back to an adjacent `pyproject.toml`).
- The core (`core`, `cli`, `memory`, ...) never imports `nexus_lite.demos` or `nexus_lite.colab`; a test enforces it. `ensure_opencode` stays in `core` because `run_swarm` uses it.

### Deprecated
- `NEXUS_ARTIFACT_DIR` (per-task dir env): still exported with the same value as `NEXUS_TASK_DIR` and accepted on read (canonical wins); removed after one release.
- Old names `core.{run_multi_tier_swarm,run_agent_interaction,run_cooperative_problem_solver,colab_sync_to_drive,colab_sync_from_drive,sync_dotdir_to_drive,ColabInitResult,detect_env,ensure_colab,ensure_env,...}` and top-level `nexus_lite.{run_*_demo*,dashboard,render_dashboard_html,watch,ensure_env,ensure_colab,detect_env,sync_dotdir_to_drive,get_db,get_db_path,...}`: resolved lazily with a `DeprecationWarning`; removed after one release.
- `nexus_lite.stm` (import path), and `nexus_lite.core.{bus_send,bus_read,wiki_write,wiki_read,wiki_search,wiki_list,stm_write,stm_read,stm_list,stm_rebuild_index,stm_search,stm_pack}`: still work via thin aliases but emit `DeprecationWarning`; removed after one release. Use `nexus_lite.memory.*`.

## v0.2.1
- loom adapter: `crash` status for signal exits (rc<0); `bad_output` status when rc=0 but stdout is not JSON (was ok with `result=None`).
- loom multi-agent example: now a real build (orchestrator splits a spec, workers write files with loom `write_file` into a kept sandbox, reviewer plus harness run pytest, up to 3 review rounds (at most 2 rework rounds), single-agent baseline, per-agent table). Mock path is offline and deterministic (harness writes scripted payloads).
- `agent()` no longer raises on timeout/OSError; no longer passes `--max-total-tokens` (rejected by loom v0.1.1; loom v0.2.x accepts it, still not passed).
- loom multi-agent example, reworked: four-module spec with subtle traps (caseless identifiers, half-open intervals, TTL boundary, ties-to-even rounding); hidden acceptance tests outside the sandbox (never in prompts; workers see only failing test names and failure kinds); single-agent baseline scored on the same hidden tests (optional separate self-repair rounds).
- A failed orchestrator/worker/reviewer now fails the run (exit 1, `RESULT: FAIL (...)` line) instead of reporting PASS. Per-agent stderr summaries with key redaction (`sk-ant-`, `AIza`, `*_API_KEY=`, bearer tokens, exact secret values); new `auth` status.
- Bounded retries (`--retries`, none for auth errors) and provider fallback; per-agent failure injection (`--inject-bad-key ROLE`, `--inject-timeout ROLE=SEC`) with deterministic mock equivalents (`mock,mock2` providers).
- Default loom is release `v0.2.1` (`LOOM_TAG`, override via env; checksum-verified `loom-linux-amd64`, source-build fallback). v0.2.1 adds `usage` in `--json`, recoverable policy-violation tool errors and an 8192 default output cap; a flag named only `--key` is not yet redacted in trace argv.
- Observability and CLI: loom version (or `n/a (reason)`), tokens or `n/a (reason)`, `--runs N`, `--json-out`, `--log-file`. `examples/loom_multi_agent.py` prefers the checkout over an older installed nexus-lite and prints an install hint if the module is missing.
- Tests: failure injection (bad/missing key, crash, timeout, bad output, provider fallback, checksum mismatch, key hygiene); loom tests added to GitLab and GitHub CI.

## v0.2.0
- Colab multi-agent notebook and loom adapter.
