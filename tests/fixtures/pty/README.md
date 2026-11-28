# Golden fixtures for `nexus_lite.pty.screen`

Raw terminal output of agent CLIs (`<name>.bin`) and what pyte renders for it (`<name>.expected.json`).
`tests/test_pty_screen_golden.py` feeds each `.bin` to `nexus_lite.pty.screen.Screen` at three sizes
(200x60, 240x45, 100x24), whole and in random chunks, and compares display rows, cursor, the scrolled-row counter and
the scrolled rows with the expected output.

| fixture | CLI (version) | what it is |
|---|---|---|
| `claude_startup` | Claude Code | first-run theme picker (alternate screen, diff preview) |
| `copilot` | GitHub Copilot CLI | startup (alternate screen, tabs, folder-trust prompt) |
| `gemini` | Gemini CLI | folder-trust dialog and redraws (`ESC[2K ESC[1A`) |
| `opencode` | opencode | startup and typed input in its alternate-screen TUI (Korean input) |
| `shell` | bash | echo with CJK, `ls --color`, SGR, 120 lines of output, a long wrapped line, `less` (alternate screen) twice, `clear` |

Every stream is recorded by `scripts/record_pty_goldens.py` in a neutral environment (empty working directory
`/var/tmp/pty-demo/demo`, empty HOME, no model call) and is never edited afterwards; the recorder refuses output that
names the account, the uid, a UUID or an absolute home path. Longer session recordings are kept outside the public tree.

## How the expected output is made

`python scripts/make_pty_goldens.py expect tests/fixtures/pty` (needs `pyte` and `wcwidth`, i.e. `pip install -e '.[dev]'`).
The reference is the screen of a terminal-emulator turn detector: `pyte.Screen` + `ByteStream`, a counter and a deque of the
rows that leave the top of a full-height scroll region (`ESC[3J` ignored, hence the test's `KeepScrollback`), with
three adaptations that keep pyte from mis-rendering what real terminals render correctly:

- pyte has no alternate screen; the reference adds the swap (`?47`/`?1047`/`?1049`: enter blank, leave restores the main
  screen, no scrollback while alternate).
- pyte draws the final byte of `CSI < ... u`, `CSI = ... u` (kitty keyboard protocol) and of CSI sequences with
  `! " # % & ( ) * + , - . /` intermediates as text; the reference input has those sequences removed.
- pyte raises `TypeError` (dropping the rest of the chunk) for `CSI ? ... m`/`n` and other handlers without a `private`
  parameter; the reference drops the flag instead.

## Known, intended differences from pyte

- Overwriting one half of a wide character blanks the other half (every terminal does); pyte leaves an orphan stub cell,
  which shows up as a missing space in the *scrolled* text of such a row (seen in 1 of 28 whole-stream comparisons, at
  100x24, never in the fixtures).
- `ESC[3J` clears the scrollback (the issue's semantics); the reference ignores it, the test overrides
  `Screen.clear_scrollback` to match.
- `char_width` uses `unicodedata` instead of `wcwidth`: 8 of 1.1 million code points differ (five unassigned, U+00AD, U+2028, U+2029).
