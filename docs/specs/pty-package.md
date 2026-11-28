# Spec: `nexus_lite.pty` package

Status: implemented.

## 1. Goal

`nexus_lite.pty` becomes the complete, dependency-free PTY primitive: a session server that holds a program on a
pseudo-terminal and survives its clients, clients (interactive attach and a programmatic connection), a control
API (spawn / send / keys / read / wait / kill / discovery) and a screen reader. `pyte` is no longer a runtime
dependency; nexus-lite has zero runtime dependencies.

Screen reading is the primary way a coordinator drives a CLI agent, so the fidelity of the screen reader is the
core acceptance criterion.

## 2. Requirements

R1. Package layout, one module per concern, all stdlib, POSIX:

| module | content |
|---|---|
| `protocol` | dtach 0.9 `<BB8s` packets, `MSG_*`, redraw methods, `packet()`, `winch_packet()`, winsize helpers, socket helpers (`sock_lock`, `probe_connect`) |
| `server` | the session server: holds the PTY, serves the socket, `create()` (detach), `serve()` (foreground), attach-or-create |
| `client` | interactive `attach()` and the programmatic `Connection` (push, winch, attach/detach, receive) |
| `control` | session control API and discovery: `spawn`, `send`, `keys`, `read`, `wait`, `classify`, `list_sessions`, `kill`, `find_dtach_master_pid`, socket directory resolution |
| `screen` | stdlib VT text-screen reader (section 4) |
| `agents` | agent command normalization (`normalize_agent_cmd`, opencode model parsing), moved out of the PTY core |
| `cli` / `__main__` | `python -m nexus_lite.pty serve|attach ...` (section 3) |

R2. Backward compatibility: every public name that `nexus_lite.pty` exported before (`spawn`, `send`, `keys`,
`read`, `wait`, `kill`, `kill_session`, `list_sessions`, `attach`, `classify`, `is_busy`, `is_idle`,
`normalize_agent_cmd`, `find_opencode_bin`, `sock_path`, `get_sock_dir`, `default_sock_dir`, `session_name`,
`find_dtach_master_pid`, `pid_argv`, `key_to_bytes`, `keys_to_bytes`, `MSG_*`, `PKT`, `PUSH_MAX`, `packet`,
`winch_packet`, `KEY_NAMES`, `PROVIDER_MANIFESTS`, ...) stays importable from the package `__init__`.
The pre-package module `nexus_lite.ptyd` was removed in 0.5.0; use `python -m nexus_lite.pty serve|attach`.

R3. Master-process detection (`find_dtach_master_pid`, `kill_session`) recognises a `dtach` binary master and
`python -m nexus_lite.pty serve ... SOCK -- CMD`. The socket path is an exact argv token of the master, never
truncated.

R4. Wire protocol unchanged (dtach 0.9 compatible): existing clients (`dtach -a`, other dtach-compatible controllers) work.

R5. ATTACH alone triggers the winch redraw when the session redraw method is `winch` (dtach 0.9 `-r winch`); no
REDRAW packet is needed.

R6. `pyte` removed from `[project].dependencies`. It may stay as a dev extra, used only to generate and
cross-check golden fixtures.

## 3. CLI surface

```
python -m nexus_lite.pty serve  [-r none|ctrl_l|winch] [-z] [-N] [-A | -c] [-e CHAR | -E] SOCK -- CMD [ARG...]
python -m nexus_lite.pty attach [-r none|ctrl_l|winch] [-z] [-e CHAR | -E] SOCK
```

`serve` without `-A`/`-c`/`-N` is dtach `-n`: create a detached session, return once the program has been exec'ed.
Semantics follow dtach:

| flag | meaning |
|---|---|
| `-A` | attach-or-create (dtach `-A`). Under the per-socket flock `<sock>.lock`: if the socket accepts a connection, attach. Otherwise (missing, or stale: connect fails) unlink the stale socket, create the session, then attach. Never two masters for one socket. |
| `-c` | create a new session and attach (dtach `-c`); fails if a live session already owns the socket. |
| `-N` | foreground, no fork (dtach `-N`): this process is the server; the process exit code is the program's exit code (`128+N` when killed by signal N, `127` when exec failed). No attach: `-N` together with `-A` or `-c` is a usage error (exit 2), as in dtach. |
| `-z` | accepted, no-op (dtach: disable the suspend key; lite's attach has no suspend key anyway). |
| `-e CHAR` / `-E` | detach character (`^\` default) / none. |
| `-r METHOD` | redraw method: `winch` (session default for `serve` started by `spawn`), `ctrl_l`, `none`. |

The short form `python -m nexus_lite.pty [-r m] SOCK -- CMD...` (create, no `serve` word) is still accepted.

`spawn()` starts sessions as `python -m nexus_lite.pty serve -r winch SOCK -- CMD...`.

Exit codes of the CLI: `0` success / detached / session ended (attach); `1` cannot create or reach the session;
`2` usage error; with `-N` the program's exit code.

## 3.1 Session list and attach picker

```
nexus-lite pty ls                          # NO NAME PROVIDER AGE ATTACHED ALIVE
nexus-lite pty attach                      # numbered picker; after a detach, back to the picker
nexus-lite pty attach <no|name> [--ro]     # direct: number from `ls`, exact name, or unique name substring
```

- PROVIDER and AGE come from `<sock>.meta` (written by `spawn`; `-` / socket ctime for other sessions); ATTACHED is
  `yes` while a person is attached (the owner execute bit of the socket, set by the server and by dtach; output-capture
  sidecars announce themselves with `MSG_SIDECAR` and do not count); ALIVE is a connect probe.
- Detach key: `Ctrl-\` (0x1c, dtach-compatible); `-e CHAR` / `$NEXUS_PTY_DETACH` override, `-E` disables it. `--ro`
  never sends PUSH (keys are read and dropped; the detach key and `q` detach).
- On attach: hint `[attached: NAME - KEY to detach]`, winsize + winch redraw; on detach the local terminal is restored
  and `[detached: NAME]` printed (`[ended: NAME]` when the session ends).
- Works against dtach-binary sessions (same wire protocol). Picker/attach need a terminal on stdin (exit 1 otherwise).
- Library: `pty.attach(name, detach_char, ro=, label=, redraw=)`, `pty.picker.sessions_info/format_table/resolve/picker`.

## 3.2 Human input stamp

The server writes the current epoch time to `<sock>.input` (atomic write, mode 0600) on every PUSH from a client that
sent ATTACH and is not a sidecar; the file is removed with the socket and `.pid`, and cleared when a new session
starts on the same path. Programmatic clients (`control.send` / `keys`, `Connection.push` without `attach()`) never
ATTACH and so never stamp; the wire stays dtach-compatible. `control.last_human_input(sock)` returns the epoch time or
None (a `dtach` binary session keeps no stamp). `MSG_SIDECAR` (type 5) is a nexus-lite extension that dtach ignores.

## 4. Screen reader (`nexus_lite.pty.screen`)

A character-grid VT screen for CONTROL (reading what an agent shows), not for display. No colours or attributes.
Consumers: lite `read()`, and an external terminal host's three users: (a) bytes -> trimmed text lines, (b) a `Screen` object with
`.feed(bytes)`, `.display` (list of row strings), `.cursor`, `.scrolled` (bounded deque of rows scrolled off the
top) and `.pushed` (monotonic count of rows ever scrolled off), (c) subclassing to track more state.

### 4.1 Supported control set

| group | sequences |
|---|---|
| C0 | CR, LF, VT, FF (as LF; LNM mode adds CR), BS, HT (tab stops, default every 8), BEL, SO/SI (ignored) |
| cursor | CUU `A`, CUD `B`, CUF `C`, CUB `D`, CNL `E`, CPL `F`, CHA `G`, HPA `` ` ``, HPR `a`, VPA `d`, VPR `e`, CUP `H`, HVP `f`; DECSC/DECRC `ESC 7`/`ESC 8`; `CSI s`/`CSI u` |
| erase | ED `J` (0,1,2; 3 clears scrollback only), EL `K` (0,1,2), ECH `X`; DECSED/DECSEL (`CSI ? J`/`K`) as ED/EL |
| edit | ICH `@`, DCH `P`, IL `L`, DL `M` |
| scroll | DECSTBM `r`; IND `ESC D`, RI `ESC M`, NEL `ESC E`; SU `S`, SD `T` |
| tabs | HTS `ESC H`, TBC `g` (0, 3) |
| modes | `CSI h/l`: IRM (4), LNM (20); private: DECOM (6), DECAWM (7), alternate screen 47 / 1047 / 1049; every other mode is accepted and ignored |
| text | UTF-8 (incremental decoder, sequences may be split across `feed` calls); wide (East Asian W/F) characters occupy two cells (second is an empty stub), combining marks attach to the previous cell, zero-width format characters are skipped, auto-wrap (DECAWM) with deferred wrap at the last column |
| reset | RIS `ESC c`, `resize()` |
| ignored, parsed and dropped | SGR `m`, OSC (`ESC ] ... BEL|ST`), DCS/APC/PM/SOS strings (`ESC P/_/^/X ... ST`), charset designation `ESC ( ) * + x`, `ESC %`, `ESC # x`, `ESC = >`, DA/DSR/XTVERSION queries, private-prefixed (`> < =`) and intermediate-carrying CSI (`CSI ! p`, `CSI SP q`, `CSI $ p`), window ops `t`, any unknown final byte |

Alternate screen: a second grid; entering (1049) saves the cursor and clears it, leaving restores the main grid
and cursor. Rows scrolled off the top of the alternate screen are not added to scrollback.

Scrollback: own bounded deque (default 2000 rows) of the text of rows scrolled off the top by LF/IND/SU when the
scroll region starts at row 0, on the main screen. `ESC[3J` clears the scrollback (`pushed` keeps counting) and
leaves the visible screen alone (ink CLIs send it on every clear).

### 4.2 API

```python
Screen(columns=80, lines=24, history=2000)
.feed(data: bytes | str)          # incremental
.display -> list[str]             # exactly `lines` rows, never raises
.text() -> str                    # trimmed rows (right-stripped, trailing blank rows dropped), "\n"-joined
.cursor                           # .x .y .hidden
.scrolled, .pushed, .buffer, .margins, .columns, .lines
.resize(lines=None, columns=None); .reset()
render(data, cols, rows) -> str   # one-shot: Screen(cols, rows).feed(data); return text()
```

### 4.3 Extension point (subclassing)

An external host may implement a real terminal on top of this class; lite implements no display features. Every control
function is a separate public method with the pyte-compatible name and signature that the parser dispatches to by
name, so a subclass overrides exactly the behaviour it needs and calls `super()`:

`draw(data)`, `index()`, `reverse_index()`, `linefeed()`, `carriage_return()`, `backspace()`, `tab()`,
`cursor_up/down/forward/back(count)`, `cursor_up1/down1(count)`, `cursor_to_column(col)`, `cursor_to_line(line)`,
`cursor_position(line, col)`, `erase_in_display(how, private=False)`, `erase_in_line(how, private=False)`,
`erase_characters(n)`, `insert_characters(n)`, `delete_characters(n)`, `insert_lines(n)`, `delete_lines(n)`,
`scroll_up(n)`, `scroll_down(n)`, `set_margins(top, bottom)`, `save_cursor()`, `restore_cursor()`,
`set_tab_stop()`, `clear_tab_stop(how)`, `set_mode(*modes, private=False)`, `reset_mode(...)`,
`select_graphic_rendition(*attrs)` (no-op: the hook where attributes would be tracked), `clear_scrollback()`,
`reset()`, `bell()`, `osc(code, text)` (OSC payloads, capped at 4096 characters; default stores the title / icon name via
`set_title(text)` / `set_icon_name(text)`), `row_scrolled_off(row)` (a row left the top of the main screen; default
appends its text to `scrolled`).

Cells are opaque to every movement operation (scroll, insert, delete): a cell is whatever `make_cell(char)`
returns (default: the `str`), blank is `blank_cell()`, the right half of a wide character is `stub_cell()`, a
combining mark is attached with `combine_cell(cell, mark)`, rendering uses `cell_text(cell)` (stub cells render as
empty). A subclass that tracks colours overrides `make_cell`, `blank_cell`, `stub_cell`, `cell_text`, `combine_cell` and
`select_graphic_rendition`; nothing else needs to change.

## 5. Acceptance tests

A1. Existing `tests/test_ptyd.py`, `tests/test_pty_*.py` stay green (imports adapted only where a test patched a
module global that moved).

A2. Unit tests per control sequence for `screen` (`tests/test_pty_screen.py`), incl. split-feed, wide chars,
margins, alt screen, scrollback, `3J`, subclass hooks, malformed input never raising.

A3. Golden tests (`tests/test_pty_screen_golden.py`): recorded raw terminal output of claude, copilot,
gemini, opencode and a plain shell (`tests/fixtures/pty/`), rendered by `screen` at 3 sizes and compared with the
committed expected output generated once with pyte (`scripts/make_pty_goldens.py`): display rows, `pushed`,
and the scrolled rows. When pyte is installed the same bytes are also compared live.

A4. Server tests: `-A` on a stale socket creates exactly one master (concurrent `-A` too); `-A` on a live socket
attaches; `-N` returns the child's exit code; `-c` creates and attaches; `-z` accepted; ATTACH alone redraws
with `-r winch`; a real `dtach -a` (skipped when no dtach binary) attaches to a lite server; master argv contains
the full socket path for long paths.

A5. `import nexus_lite` and `nexus_lite.pty` import no third-party module; `pyte` is absent from the runtime
dependencies.

A6. `pty ls` / `pty attach` (`tests/test_pty_picker.py`): table columns, number / name / substring matching, picker
loop (attach, detach, back to the list), detach keys (`-e`, `$NEXUS_PTY_DETACH`, `-E`), `--ro` sends no PUSH (checked
against a recording fake server and a live session), a dtach-binary session, hints and terminal restore.

A7. Human input stamp: an attaching client's PUSH stamps `<sock>.input`; `control.send` / `keys` / non-attaching
clients and sidecars do not; the file is removed with the session.
