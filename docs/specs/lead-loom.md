# Spec: lead protocol for loom workers over the bus

Status: implemented in `nexus_lite/loom_lead.py`. Builds on `file-bus.md` section 13 (loop mode) and `job-record.md`.

nexus-lite has no central manager. A lead (an agent or a script) coordinates N `loom serve` workers with files and bus
messages only. The lead is not a process: every verb below is a short command that reads and writes files, so any
process on the shared bus dir can run any verb, and a crashed lead loses nothing.

## 1. Names and layout

- Worker name `NAME` follows the session-name rule (`^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$`); it is the bus target of the
  worker (`msg/NAME/`) and its `sess/NAME.json` heartbeat name. The lead inbox is `lead` (all replies, `loom.state`
  and `job` events land in `msg/lead/`; `meta.reply_to` is always `lead`).
- A worker is a lite job `loom-NAME` (`loom serve --bus-dir BUS --name NAME ...`, started with `--notify lead`), so its
  process state is the job record, not a lock or a pidfile. `<workspace>/loom-workers/NAME.json` records class,
  provider, model, workspace and job name.
- No ledger is stored. Tasks sent = `loom.task` messages in `msg/NAME/`; answers = `loom.result` messages in
  `msg/lead/`. Everything the lead reports is a fold over those files.

## 2. Bus kinds

Lead sends (to `NAME`): `loom.task` `{"prompt"}`, `loom.stop` `{"reason"?}`, `loom.inject` `{"messages": [...]}`,
`loom.steer` `{"prompt"}` (read between model calls of a running turn; it has no result of its own, the turn's
result answers; one that reaches an idle worker starts a turn like a task), `loom.followup` `{"prompt"}` (a task a
running turn leaves unacked: it runs as the next turn with its own `loom.result`). Both need loom >= v0.6.1.
Lead reads (from `lead`): `loom.result` (`request`, `status`, `exit_code`, `usage`, `trace`; body = output text),
`loom.state` (`started|idle|busy|stopped|exiting`, `reason`), `job` (shared kind, file-bus 13.6: worker process ended).

## 3. Rules

- **One task at a time.** `send` is refused while an earlier task of that worker has no result; `--queue` lifts it
  (the worker then processes them in id order at turn boundaries, file-bus 13.1). The check and the send run under a
  short store claim (`loom:send:NAME`, set-if-absent, ttl 60 s), so concurrent sends cannot both pass the check.
- **Ack.** The worker acks a task only after its `loom.result` is written. A task with no result is therefore either
  being worked on or not reached.
- **Crash.** Row status for a task without a result: `pending` (worker process running), `interrupted` (worker is gone
  and `state/NAME.json` `inflight` names this task), `unstarted` (worker is gone and never reached it). Restarting the
  same name continues the unacked inbox; loom answers the in-flight id with `loom.result` `exit_code 130`.
- **Liveness** is the job identity check (pid + start time), not the `sess/` file: a killed worker keeps a `live`
  heartbeat for `ttl_s`. `ls` shows both (state from the job, heartbeat from `sess/`).
- **Dedupe of re-run turns.** Results are keyed by request id (`meta.corr`). A non-interrupted result replaces an
  interrupted one for the same request; otherwise the first result wins. A retry is a new task whose `meta.task_id`
  is the origin id; `collect` shows `origin` so retries group with the task they repeat.
- **Stop.** `loom.stop` is honoured at the next turn boundary; after `--grace` seconds the job is terminated. `--kill`
  skips the message (the in-flight turn ends as `interrupted`).

## 4. Verbs

`nexus-lite loom workers start NAME... [--class C] [--provider P] [--model M] [--workspace D]`,
`workers ls [--json]`, `workers stop NAME...|--all [--kill] [--grace S]`, `send NAME TASK|-  [--queue]`,
`inject NAME TEXT`, `steer NAME TEXT`, `followup NAME TASK`, `wait NAME|--all [--timeout S] [--no-policy]` (exit 124 on timeout),
`collect [NAME...] [--json]`: per task worker, class, status, exit code, result, usage, USD, trace path.
`wait` and `collect` read the inbox without acking it (idempotent); `collect` also files each new result's usage in
the usage rollup (`agent` = worker, `run` = task id), once.

## 5. Policy is data

`<workspace>/loom-policy.json` overlays the defaults: `{"default_class": "...", "classes": {NAME: {...}}}`. A class
field is a limit read from the usage rollup, or a flag for a mechanism that already exists:

| field | effect |
|---|---|
| `max_turns`, `max_wall`, `idle_timeout` | `loom serve` flags at `workers start` |
| `egress: false` | worker runs under `nexus_lite.sandbox` with `net: none`; no backend = start fails, never unsealed |
| `max_usd` | `wait` stops a worker whose rollup USD reaches it (see the bound below) |
| `retries`, `retry_on` | `wait` resends a task whose result code is in `retry_on`, up to `retries` times, when the worker is idle |

`retry_on` is empty in every default class: a re-send repeats a task that may already have had side effects, so retrying
is opt-in per class, e.g. `{"classes": {"weak": {"retry_on": [130]}}}` retries interrupted turns.

**Budget bound.** USD reaches the rollup when a turn's `loom.result` arrives, and `loom.stop` is honoured at a turn
boundary, so `max_usd` and the global budget can be overshot by the cost of one turn. The turn is bounded by
`--max-wall` and loom's default `--max-agent-turns` (agent steps inside one user turn); `--max-turns` is the
session-wide user-turn cap, not a per-turn bound. `weak` and `local` set `--max-wall` and `--max-turns`, and a class
with `max_usd` but no `max_wall` gets `--max-wall 30m`. `frontier` has no caps, so its overshoot is unbounded by design (light audit).

The global USD budget (`usage budget`) stops every worker the same way and makes `send` refuse; `send` also refuses once a
worker's rollup reaches its class `max_usd`. Strength follows the
model class: `frontier` = light audit (no caps), `weak` = harness-enforced caps and retries, `local` = sealed against
egress. These are values in a file, not extra control layers; the harness loop is `wait` itself.
Limit: a sealed worker needs a model it can reach inside the sandbox; the default `net: none` suits offline
providers only.
