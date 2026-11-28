# Spec: file bus (files as source of truth) and loom loop-mode messages

Status: implemented (nexus-lite 0.4.0).
Consumers: nexus.lite bus (`nexus_lite/memory/mtm.py`), nexus.loom (loop mode), and external bridges
(Redis <-> file-bus, runner loop mode, shared `wait` contract).

## 1. Goal and principles

Today the lite bus is SQLite-authoritative: `bus_meta.last_seq` allocates `seq` under `BEGIN IMMEDIATE`
(`mtm.py` `bus_send`), `messages` rows carry the message, `bus_cursors (target, consumer, acked_seq)` holds ack state
and `sessions.last_seen` holds liveness. Only bodies are files (`.nexus/inbox/<id>.md`). SQLite locks, Unix sockets
and inotify do not cross a Mac host <-> Linux VM shared folder, Google Drive FUSE (Colab), or a gVisor/Kata/VM
sandbox, and loom (Go stdlib only) cannot open SQLite.

P1. The bus directory is the source of truth: messages, cursors, sessions and the layout version are files.
P2. `lite.db` is lite's local, rebuildable index. Nothing outside the lite host process opens it. Deleting it loses
    no bus state (section 9).
P3. Correctness uses only: create a temp file, write, (best-effort) fsync, atomic `rename` within one directory,
    read, list a directory, unlink. No `flock`, no hard links, no `O_EXCL` semantics, no mtime precision, no
    inotify, no sockets are required for correctness.
P4. Python stdlib and Go stdlib can read and write every file (JSON, UTF-8, no binary framing).
P5. Push wake-up is an optimisation. A lost or impossible signal costs latency, never a message.
P6. The existing lite bus API and CLI keep their semantics (section 8).

## 2. Assumptions about the file system

A1. `rename(tmp, final)` with both names in the same directory is atomic for readers on that file system: a reader
    that opens `final` sees either no file or the complete content. Cross-directory rename is never used.
A2. No ordering or durability guarantee between different files, and directory listings may be stale for a bounded
    time (FUSE attribute/entry caches). Staleness only delays delivery.
A3. Clocks of different writers may disagree (bounded skew, section 4.3). Monotonic per-writer time is assumed
    (writers clamp, section 4.2).
A4. File modes may be ignored by the file system (Drive FUSE, some 9p/virtiofs mounts). Mode bits are set but not
    relied upon (section 12).
A5. Where A1 does not hold (a FUSE layer that implements rename as copy + delete), readers still never act on a
    partial file because every message file must parse as complete JSON with a matching `id` (section 5.3).

Field checks (must pass before a boundary is declared supported; results recorded in the issue):

| check | method | pass |
|---|---|---|
| F1 rename atomicity | writer loop: 10k files of 1 KiB-1 MiB via tmp+rename; reader on the other side lists and parses continuously | 0 partial/invalid parses observed |
| F2 concurrent writers | 4 writers per side, both sides, same target dir, 10k messages each | no lost file, no name collision, every id parsed once |
| F3 listing latency | time from rename on side A to appearance in `listdir` on side B | p99 recorded; sets the default poll interval for that boundary |
| F4 rewrite visibility | rewrite a cursor/session file via tmp+rename every 1 s | B never reads an older content after a newer one within one process (else document) |
| F5 unlink visibility | unlink on A, open on B | ENOENT within F3 latency; readers tolerate ENOENT at any step |
| F6 modes | create 0700 dir / 0600 file on A, stat on B | recorded (expected ignored on Drive) |
| F7 notify reach | Unix datagram, inotify/kqueue, TCP notify across the boundary | recorded; determines which wake layers are enabled |

Boundaries to check: Mac host <-> Linux VM shared folder (virtiofs and 9p), Colab Google Drive FUSE, gVisor (runsc
gofer), Kata (virtiofs), plain local ext4/APFS (baseline).

## 3. Directory layout

Default bus dir for lite: `<workspace>/.nexus/bus/`. Any dir works (`--bus-dir`, env `NEXUS_BUS_DIR`).

```
<bus>/                                   0700
  VERSION                                0600  layout version (section 11)
  msg/                                   0700
    <target>/                            0700  one dir per target name; ALL = broadcast
      <id>.json                          0600  one message (section 5)
      .tmp.<writer>.<rand>               0600  in-flight write, ignored by readers
  blob/<target>/<id>.<ext>               0600  optional large bodies and loom extracts (section 5.2)
  cur/<target>/<consumer>.json           0600  ack cursor per (target, consumer) (section 6)
  sess/<name>.json                       0600  session registration + heartbeat (section 7)
  state/<name>.json                      0600  per-participant private state (loom in-flight turn, bridge maps)
```

Rules:
- Every temp file lives in the directory of its final name and starts with `.tmp.`. Readers ignore names that start
  with `.`. Writers create intermediate dirs with `mkdir` (EEXIST is success).
- `<target>`, `<consumer>`, `<name>` obey `protocol.validate_bus_field` (non-empty, no control chars, no `/` or `\`,
  not `.`/`..`) and additionally must not start with `.` or `_` and must be at most 128 bytes. The default consumer
  (`None` / `""` in the API) is stored as `_default.json`.
- `ALL` (case-sensitive in file names; the API upper-cases as today) is a reserved target.

## 4. Message ids and ordering

### 4.1 Grammar

```
id      = "m" ms "-" writer "-" ctr
ms      = 13DIGIT          ; Unix time in milliseconds, zero-padded
writer  = 8LOWERHEX        ; random per writer process (or deterministic, section 10.2)
ctr     = 6DIGIT           ; per-writer counter, wraps at 999999, zero-padded
file    = id ".json"
regex   ^m[0-9]{13}-[0-9a-f]{8}-[0-9]{6}$
```

Example: `m1763245081123-3fa9c2d1-000042.json`. Ids are globally unique without a lock: `writer` is 32 random bits
per process and a writer never repeats `(ms, ctr)`. A writer that sees its own final name already present (should
not happen) draws a new `writer` and retries. Legacy lite ids `m-<8hex>` remain valid in the index (section 9) but
are never written to the bus dir.

### 4.2 Order

Total order = byte-wise lexical order of ids (equal to `(ms, writer, ctr)` order). A target's inbox is the merge of
`msg/<target>/` and `msg/ALL/` in id order. No central counter exists.

Writer clamp: before allocating an id for target T, a writer uses
`ms = max(now_ms, last_ms_of_this_writer, newest_ms_listed_in(msg/T) + 1)` when it has listed `msg/T` within the
last second (it may skip the listing; then only its own clock applies). This keeps a slow-clocked writer from
writing far below messages already visible.

### 4.3 Late arrivals and skew window

Because writers do not coordinate, a message can become visible with an id lower than ids a consumer already acked
(clock skew, stale listings, a slow rename). Cursors therefore are a high-water mark plus a recent-ack set
(section 6), and readers rescan a skew window `W` below the high-water mark (default `W = 300 000` ms, field
`skew_window_ms` in `VERSION`). A message whose id is lower than `hwm - W` and was never acked is reported by
`bus read --audit` and by `prune` (logged once), never delivered automatically: the skew bound A3 is `W`.

### 4.4 `seq` mapping

`seq` stays an integer in the lite API and CLI, but it is local to one lite index: the index assigns
`seq = 1, 2, ...` in the order it ingests message files (a rebuild ingests in id order). Ack by `seq` resolves the
ids of all index rows with `seq <= N` for that target and acks those ids (section 6). `since_seq` filters on the
index's `seq`. Participants without the index (loom, the code bridge, any sandboxed reader) use ids: `since_id`
(exclusive) is the file-native equivalent and is also accepted by the lite API/CLI. `seq` never appears in bus files.

## 5. Message file

### 5.1 Schema (`nexus.filebus.msg`, v1)

```json
{
  "v": 1,
  "id": "m1763245081123-3fa9c2d1-000042",
  "sender": "planner",
  "target": "loom-a1",
  "kind": "dm",
  "summary": "first non-empty line, <= 100 chars",
  "timestamp": 1763245081.123,
  "body": "full text, UTF-8",
  "body_ref": null,
  "data": null,
  "meta": {"reply_to": null, "corr": null, "task_id": null,
           "sender_iid": null, "redis_id": null, "origin": "lite"}
}
```

| field | type | rule |
|---|---|---|
| `v` | int | required, 1 |
| `id` | string | required, equals the file name stem |
| `sender`, `target`, `kind` | string | required; `target` and `kind` use `validate_bus_field`, `sender` uses `validate_sender` (may contain `/`, e.g. `uid/project/iid`: never a file name); `target` equals the parent dir name |
| `summary` | string | required, may be empty; same derivation as today (first non-empty line, 100 chars) |
| `timestamp` | float | required, writer wall clock, seconds; informational (ordering uses `id`) |
| `body` | string | required unless `body_ref` set; <= 256 KiB UTF-8 |
| `body_ref` | string or null | path relative to `<bus>`, under `blob/<target>/`, for larger bodies; written (tmp+rename) before the message file |
| `data` | object or null | structured payload for typed kinds (section 13) |
| `meta` | object | optional keys; unknown keys preserved and ignored |

Readers ignore unknown top-level keys. `kind` is an open set; consumers ignore kinds they do not handle (they still
ack them, or a non-handling consumer leaves them for others).

### 5.2 Write procedure

1. `mkdir -p msg/<target>` (0700).
2. Allocate `id` (section 4); if `body_ref`, write the blob first with steps 3-5 in `blob/<target>/`.
3. Create `msg/<target>/.tmp.<writer>.<rand>` with mode 0600, write the JSON, fsync (errors from fsync on FUSE are
   logged and ignored), close.
4. `rename` to `msg/<target>/<id>.json`.
5. Notify (section 10). The send returns the id after step 4.

### 5.3 Read validity

A reader acts on a file only if: the name matches the regex, the content parses as one JSON object, `v` is a known
major, `id` equals the stem and `target` equals the dir name (or `ALL`). Otherwise the file is skipped this pass and
retried on the next; after 60 s still invalid it is logged once (id only) and left for `prune`. ENOENT at any point
(pruned meanwhile) is not an error.

### 5.4 Failure cases

| case | effect | handling |
|---|---|---|
| crash before rename | orphan `.tmp.*` | invisible; `prune` unlinks `.tmp.*` older than 1 h |
| crash after rename, before notify | message not pushed | found by the next poll/scan (latency only) |
| partial file visible (A1 broken) | invalid parse | skipped and retried (5.3) |
| same id written twice (bridge re-publish, 10.2) | identical content replaced by rename | idempotent |
| consumer crash after handling, before ack | redelivery | at-least-once; consumers dedupe by `id` |
| clock skew larger than `W` | late message below window | not auto-delivered; reported by `--audit` and `prune` |

## 6. Cursors and acks

File `cur/<target>/<consumer>.json`, owned by the consumer (one writer per file by convention):

```json
{"v": 1, "target": "planner", "consumer": "_default", "hwm": "m1763245081123-3fa9c2d1-000042",
 "acked": ["m1763245080999-77aa00bc-000003"], "updated": 1763245090.5}
```

- `hwm`: highest acked id (empty string = nothing acked). `acked`: ids above `hwm - W` that were acked out of order
  or below `hwm`; ids older than `hwm - W` are dropped from the list when the cursor is rewritten.
- Unacked for (target, consumer) = ids in the target inbox (5.1 merge with `ALL`) with `id > hwm`, plus ids in
  `(hwm - W, hwm]` not in `acked`. Delivery is oldest first.
- Ack(ids): read the cursor, set `hwm = max(hwm, max(ids))`, add any acked id that is below the new `hwm` to `acked`,
  add ids still unacked below the new `hwm` nowhere (they stay unacked), write via tmp+rename. Ack is idempotent and
  never moves `hwm` back. Acking an id that does not exist is allowed (no-op beyond the cursor).
- Ack(target, seq) in the lite API = ack the ids of all index rows with `seq <= N` for that target (4.4); returns the
  index's new `acked_seq` as today.
- Two writers on one cursor file (misuse, or a consumer restarted mid-write): last rename wins. This can only move
  the cursor back, which causes redelivery, never loss.
- Delivery is at-least-once. Every consumer must treat a repeated `id` as a duplicate.

## 7. Sessions and liveness

File `sess/<name>.json`, rewritten (tmp+rename) on register and on every heartbeat:

```json
{"v": 1, "name": "loom-a1", "status": "live", "pid": 4242, "host": "vm-1", "kernel": "<boot id or random>",
 "started": 1763245000.0, "updated": 1763245081.0, "ttl_s": 300,
 "notify": {"unix": "/run/user/1000/nexus-bus/loom-a1.sock", "tcp": "127.0.0.1:47811"},
 "agent": {"kind": "loom", "loop_mode": 1}}
```

- Live = `status == "live"` and `now - max(updated, mtime) <= ttl_s` (default `LIVE_TTL_S = 300`, as today). Using the
  max of content time and mtime tolerates file systems with coarse or frozen mtime and moderate writer clock skew.
- Heartbeat at least every `ttl_s / 3`. `bus_register` keeps today's rule: on a not-live -> live transition the lite
  host re-emits PTY pointers for direct messages unread by the lowest cursor of that target.
- Unregister = rewrite with `status: "unregistered"` (the file stays so the bridge and prune can see the name).
- `kernel` = Linux `/proc/sys/kernel/random/boot_id`, else a random value stored in `state/<name>.json`; two
  participants with equal `kernel` and `host` may use the same-kernel wake layer.

## 8. API and CLI semantics (unchanged surface)

| operation | file-bus behaviour |
|---|---|
| `send(target, message, sender, kind)` | section 5.2; returns `{id, seq, ...}` where `seq` is the lite index seq after ingest (absent for non-lite writers); PTY pointer injection on the lite host unchanged, `path` = message file |
| `read(target, since_seq/since_id, unacked, consumer, limit)` | newest first by default; with `unacked`/`since_*`: oldest first from the unacked set (section 6) |
| `ack(target, seq/id, consumer)` | section 6; idempotent, monotone |
| `wait(target, timeout, since_*, consumer)` | blocks on the wake layers (section 10) + rescan; prints the unacked messages and exits 0; exits 124 on timeout; acks nothing; exit 2 on usage/layout error |
| `watch(target, consumer="watch", ack)` | independent cursor; `ack=True` acks each after the handler returns |
| `register(name)` / `unregister(name)` | section 7 |
| `prune(max_age_s, keep_last)` | section 8.1 |

### 8.1 Prune

A message `id` in `msg/<target>/` is deleted (unlink) when all hold: its timestamp (from `ms`) is older than
`max_age_s`; it is not among the newest `keep_last` of that dir; for a direct target, every cursor of that target has
`hwm >= id` and `id` is not in a skew-window unacked position; for `ALL`, the same over every cursor of every target,
and every live session has at least one cursor (a live session with no cursor pins all `ALL` messages, as today).
Its `blob/` file is unlinked after the message file. Also unlinked: `.tmp.*` older than 1 h; invalid files older than
`max_age_s`. Cursor and session files are never pruned automatically (`prune --sessions` removes `unregistered`
sessions older than `max_age_s` and their cursors). Prune is safe to run concurrently from several hosts (ENOENT
ignored).

## 9. lite index (`lite.db`)

- Tables `messages`, `bus_cursors`, `sessions` become a cache of the bus dir; `bus_meta.last_seq` is the index's
  ingest counter only. A new column `messages.fid` (file id) is added by a migration; `content` keeps the body for
  search.
- Ingest: on every API call (cheap `listdir` diff by name) and on wake-up, new valid message files are inserted with
  the next `seq`; cursor files map to `acked_seq` = max index `seq` whose id is acked; vanished files are deleted.
- Rebuild: `nexus-lite bus reindex` drops the bus tables and re-ingests in id order. Any discrepancy is resolved in
  favour of the files.
- Migration of an existing DB: on first file-bus start, rows not yet acked by every cursor are exported to
  `msg/<target>/` with new ids (ordered by old `seq`, `meta.legacy_id` = old id); cursors are written with the `hwm`
  of the last exported id at or below `acked_seq`.

## 10. Wake-up layer

Payload: none, or the message id as ASCII (<= 64 bytes, newline-terminated for TCP). Never sender, kind, summary or
body. A receiver always rescans; the payload is only a hint.

1. Same kernel (`kernel` and `host` equal): the receiver binds a Unix datagram socket at the path in its session
   file, in a local runtime dir (`$XDG_RUNTIME_DIR/nexus-bus/` or `$TMPDIR`), never in the bus dir. A sender, after
   rename, sends one datagram to each live session of the target (all live sessions for `ALL`); errors are ignored.
   A receiver may additionally use inotify (Linux) / kqueue (BSD/macOS) on `msg/<target>/` and `msg/ALL/`.
2. Cross boundary (optional): a receiver advertises `notify.tcp` (`host:port`, bind address chosen by the operator,
   loopback or a tunnel). Sender connects with a 200 ms timeout, writes the id line, closes. No auth: the payload
   carries no information beyond "rescan".
3. Poll fallback, always on: rescan every `poll_s` (default 1 s same kernel, 2 s across a boundary or F3 p99,
   whichever is larger), with an adaptive backoff for idle long waits.

### 10.1 Contract shared with an external Redis Streams backend

Both backends implement the same message fields (5.1), ack semantics (monotone, idempotent, per (target, consumer),
at-least-once) and `wait` contract (print, exit 0; 124 on timeout; ack nothing). Field mapping:

| file bus | Redis stream entry (`data` JSON, key `<prefix>:inbox:<iid>`) |
|---|---|
| `sender` | `who` (and `metadata.sender_iid` when stamped) |
| `target` | `target` |
| `kind` | `event_type` (lower-cased into `kind`; `kind` -> `event_type` upper-cased) |
| `body` | `what.message` |
| `data` | `metadata.data` |
| `meta.task_id` | `metadata.task_id` |
| `meta.sender_verified` | (written as `null` by the Go store only; the Python store no longer writes it) |
| `meta.redis_id` | the stream entry id |
| `id` | `metadata.filebus_id` |

### 10.2 Bridge

One bus dir per bridged participant (e.g. per loom task). The bridge registers the participant's iid in Redis.
- Redis -> files: entries in `<prefix>:inbox:<iid>` become `msg/<iid>/<id>.json` with a deterministic id
  `m<ms of redis id>-<first 8 hex of sha256(stream key)>-<redis seq, 6 digits>`; re-publishing after a bridge
  restart rewrites the same file (idempotent). The bridge acks/advances its Redis consumer only after the rename.
- Files -> Redis: the bridge is consumer `bridge` on every `msg/<t>/` with `t` != the participant's own name. Each
  message is XADDed with `who` = the registered iid of the participant (the file's `sender` is kept as
  `metadata.file_sender`, never trusted as identity) and `metadata.filebus_id` = id, then acked on the `bridge`
  cursor. A crash between XADD and ack re-publishes; Redis consumers dedupe by `metadata.filebus_id`.
- The same bridge replaces ad hoc file-mailbox relays for any sandbox/VM agent (the `outbox/`/`inbox/` relay in the
  `nexus-agent-team` skill is retired once the file bus ships).

### Implementation notes (normative)

Both the Python store (nexus.lite) and the Go store (nexus.loom) follow these; they refine sections 4.2 and 6.

1. **Ack keeps the old hwm.** When an ack advances `hwm`, the previous `hwm` id is added to `acked` if it is still
   inside the skew window (`ms(old hwm) > ms(new hwm) - W`); otherwise the old hwm, now below the new one, would
   read as unacked and be redelivered. Entries that fall out of the window are dropped when the cursor is
   rewritten.
2. **The writer clamp ignores the writer's own ids.** `newest_ms_listed_in(msg/T)` is taken over the ids of OTHER
   writers only (ids whose `writer` field differs from this process's). The writer's own `last_ms` already covers
   its own ids; counting them in the `+ 1` would push a burst of sends ahead of the wall clock by 1 ms per message.

3. **Bus directory resolution (lite CLI).** In this order: `--bus-dir DIR` (flag), then `$NEXUS_BUS_DIR`, then
   `<workspace>/bus` where the workspace is `$NEXUS_LITE_DIR` (or `$NEXUS_LITE_HOME`), else `.nexus` in the current
   working directory (no search of parent directories). A sender and a waiter that resolve different directories
   never meet, so `nexus-lite bus send` and `bus wait` print the resolved directory on stderr (`bus: /abs/path`), and
   `nexus-lite bus where` prints it alone. Set `NEXUS_BUS_DIR` (or pass `--bus-dir`) whenever the participants do
   not share a working directory.

4. **`body_ref` and `body`.** When `body_ref` is set, `body` is `null` (writers). Readers prefer `body_ref` (the
   blob is the body) and also accept `"body": ""` next to it, as the Go store writes. A reader that cannot open the
   blob falls back to an inline `body` if there is one. A message needs a string `body` or a `body_ref`.
5. **Integer session fields.** `v`, `pid`, `ttl_s` and `notify.tcp` ports are JSON integers, never `300.0`; times
   (`started`, `updated`, `timestamp`) may be floats.
6. **Local run dir and notify reachability (normative, identical in every implementation).** Waiter sockets live in
   one local directory per bus, never inside the bus dir:
   - `base` = `$NEXUS_BUS_RUN_DIR` if set, else `$XDG_RUNTIME_DIR/nexus-bus` if `$XDG_RUNTIME_DIR` is set, else
     `($TMPDIR or /tmp)/nexus-bus-<uid>`. If `base` is longer than 60 UTF-8 bytes (AF_UNIX paths are limited to
     about 104 bytes), `base` is `/tmp/nexus-bus-<uid>` instead.
   - The per-bus directory is `<base>/<key>` with `key` = the first 8 hex digits of `sha1` over the UTF-8 bytes of
     the bus directory's absolute path with symlinks resolved (no trailing slash).
   - A waiter creates the directory (0700) and binds a Unix datagram socket there named `<anything>.sock`
     (lite: `<8 hex of sha1(target)>.<pid>.<4 hex>.sock`), and unlinks it on exit. A waiter needs no registration.
   - After the rename of any message file, a sender sends one datagram (payload: the message id, a hint only) to
     EVERY `*.sock` in that directory, whatever the target, ignoring all errors; a refused or missing socket may be
     unlinked. Receivers always rescan on wake-up. This works for an unregistered `bus wait`; session-file
     `notify` addresses (section 7/10) are an addition, not a replacement.

7. **`job` notify ordering (lite supervisor).** The supervisor sends the `job` message BEFORE it records the exit
   code, so a waiter that sees the job terminal (`job wait` returned, rc file present) can rely on the message
   already being on the bus. If the send fails, the next observer (`job wait`) sends it (at-least-once).

## 11. Versioning

`<bus>/VERSION`:

```json
{"format": "nexus.filebus", "version": 1, "minor": 0, "skew_window_ms": 300000, "created": 1763245000.0}
```

- Created by the first participant via tmp+rename if absent (a concurrent second create writes identical content).
- A reader/writer refuses a `version` (major) greater than it knows: exit 2 / error `bus layout version N
  unsupported`. Minor bumps are additive only: new optional keys, new kinds, new optional dirs. Unknown keys and
  kinds are ignored; unknown top-level dirs are ignored.
- Per-file `v` follows the same rule. Breaking changes require a new major and a new bus dir (no in-place upgrade).

## 12. PHI and permissions

- File names carry only ids, target/consumer/session names; never body, summary or payload content.
- Dirs 0700, files 0600 (umask 077 while writing). On file systems that ignore modes (A4) the bus dir must live in a
  location only the user and the intended sandboxes can reach; lite warns once when F6 shows modes are ignored.
- `summary`, `body`, `data` and blobs may be sensitive. lite applies today's `_phi_safe_message` before writing.
  Notify payloads never carry content. Logs name ids only.

## 13. Loom loop mode

`loom serve --bus-dir DIR --name ID [run flags] [--max-turns N] [--max-wall D] [--idle-timeout D]
[--on-job-exit notify|turn]`. The instance is addressed by its name: hosts send to `msg/<ID>/`. loom registers
`sess/<ID>.json` with `agent.kind = "loom"` and heartbeats. Non-interactive: no TTY, no stdin reads; control only
through the bus. loom never opens SQLite. `capabilities --json` gains `loop_mode: {"bus_format": "nexus.filebus",
"bus_version": 1, "kinds": [...]}`.

### 13.1 Processing model

- loom keeps one persistent `loom.context.v1` (in `state/<ID>.context.json`) and its trace/checkpoint as in one-shot
  mode. It reads its inbox (consumer `_default`) only at turn boundaries: never during a turn.
- At a boundary it handles unacked messages in id order. Control messages are handled and acked immediately. A
  `loom.task` runs one user turn; before the turn loom writes `state/<ID>.json` `{"inflight": "<id>", "started": t}`;
  after writing the `loom.result` message it acks the task and clears `inflight`.
- Crash during a turn: on restart, an `inflight` id produces `loom.result` with `status: "interrupted"`,
  `exit_code: 130` and is acked; the turn is not re-run unless the host sends `loom.resume`.
- Replies go to `meta.reply_to` if it is a valid bus target, else to the request's `sender` if that is a valid bus target (a `sender` may be a structured address such as `uid/project/iid`, which is not: it is never a file or directory name). With neither, the reply is logged and dropped; nothing is raised and the request is still acked. Every reply sets `meta.corr` = request id.

### 13.2 Kinds (host -> loom)

| kind | `data` | effect |
|---|---|---|
| `loom.task` (alias `loom.prompt`) | `{"prompt": str, "context_files": [str]?, "constraints": {}?}` | one user turn on the persistent context (same semantics as `--context-in` + `-p`) |
| `loom.inject` | `{"messages": [{"role": "user", "content": str}]?, "files": [str]?}` | append to the context before the next turn; files are workspace-relative and read under the usual path policy |
| `loom.extract` | `{"what": "context" \| "summary"}` | write `blob/<reply target>/<new id>.json`, where the reply target is `meta.reply_to` or `sender` when a valid target name (an address sender has none: loom drops that reply with a log line) (context: `loom.context.v1`; summary: `{"summary": str}`) and reply `loom.extracted` |
| `loom.stop` | `{"reason": str}?` | stop after acking; emit `loom.state` `stopped`; exit 0; later messages stay unacked |
| `loom.resume` | `{"checkpoint": str}?` | resume the last interrupted/paused turn from the checkpoint (`loom resume` semantics), then `loom.result` |

### 13.3 Kinds (loom -> host)

| kind | `data` |
|---|---|
| `loom.result` | `{"request": id, "status": str, "exit_code": int, "turns": int, "usage": {}, "trace": path, "context_path": path, "escalation": {}?}`; `body` = the turn's output text. `status`/`exit_code` per the loom contract (0,1,2,3,4,130). Exit 3 does not end the loop. |
| `loom.extracted` | `{"request": id, "path": "blob/<t>/<id>.json", "sha256": hex, "schema": "loom.context.v1" \| "loom.summary.v1"}` |
| `job` | shared job event, section 13.6; loom emits it for `.loom/jobs` jobs on start (`verdict: "RUNNING"`) and on terminal state |
| `loom.state` | `{"state": "started" \| "idle" \| "busy" \| "stopped" \| "exiting", "reason": str?, "turns_used": int, "wall_ms": int}` |

With `--on-job-exit turn`, a job exit while idle starts one synthetic user turn (fixed template naming the job id and
status), counted against `--max-turns`; `notify` (default) only emits `job`.

### 13.4 Budgets

`--max-turns` (user turns), `--max-wall`, token budgets as in one-shot mode. On exhaustion loom emits `loom.state`
`exiting` with `reason: "budget_exhausted"` and exits 4. `--idle-timeout`: no message for that long -> `loom.state`
`exiting`, `reason: "idle_timeout"`, exit 0. SIGINT/SIGTERM -> finish nothing new, emit `exiting`, exit 130.

### 13.5 Hosts

- nexus.lite `LoomAdapter` loop mode launches `loom serve` on the workspace bus dir and talks to it with `bus send`
  / `bus wait`.
- An external runner may create a bus dir per task, launch `loom serve`, run the bridge (10.2), and keep its own
  policy gates (sensitivity, key handoff, reservations); to it the loom entry changes from "leaf task, no inbox" to
  "file bus".

### 13.6 Shared `job` kind (lite job supervisor and loom)

One kind for every job supervisor: `nexus-lite job start --notify TARGET` sends it when a
detached job reaches a terminal state, and loom loop mode sends it for its background jobs. A waiter then needs only
`bus wait` instead of polling `job wait` next to it.

`kind: "job"`, `summary` = `<name> <verdict> rc=<rc>`, `body` empty, `data`:

```json
{"name": "train-a", "verdict": "OK", "rc": 0, "run_dir": "/abs/or/workspace-relative/run/dir",
 "ts": 1763245081.0, "supervisor": "nexus-lite" , "job_id": "optional supervisor id"}
```

- `verdict`: `OK` (rc 0), `FAIL` (rc != 0), `GONE` (process vanished, rc unknown), `KILLED`; loom also sends
  `RUNNING` on start. Open set: unknown verdicts are treated as terminal-unknown.
- `rc`: int or null (null for `GONE`/`KILLED` when unknown). `run_dir`: pointer to the job's state/run dir (lite:
  the `xrun`/`job` run dir; loom: `.loom/jobs/<id>.json`). Never log content or argv.
- Sent once per terminal transition by the process that observes it; a re-observation after a supervisor restart
  may resend (at-least-once; dedupe by `name` + `ts` + `verdict`).

## 14. Tests (implementation acceptance)

Concurrent writers (2 processes x 2 languages) with no lost or duplicated ids; crash between write and rename;
invalid/partial file skipped then accepted; skew-window late arrival delivered once; ack idempotence and monotony;
`wait` exit codes 0/124; prune never deletes an unacked message; `reindex` reproduces `read`/`ack` results; Python
writer <-> Go reader and back; bridge restart without loss; loom inject/extract round trip, stop/resume, crash during
a turn.

## 15. Decisions (owner, 2026-11-15)

D1. `W` defaults to 300 s. A never-acked message below `hwm - W` is only reported (`bus read --audit`, `prune`
    log), never auto-delivered.
D2. For one release, writers keep writing the legacy `.nexus/inbox/<id>.md` body file, and `path` keeps pointing at
    it, because PTY pointer readers and skills open that path. From the next minor release on, `path` points at the
    message JSON.
D3. The inline body limit is 256 KiB; larger bodies use `body_ref`.
D4. TCP notify binds to loopback only. Notifies cross a boundary only through an existing tunnel; no
    non-loopback bind.
D5. The loom `--on-job-exit` default is `notify`. A job exit starts a synthetic turn only with an explicit `turn`.
D6. An external bridge forwards direct messages only. Forwarding `ALL` broadcasts is an opt-in bridge option.
