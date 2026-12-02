"""Developer tool: build the golden fixtures of tests/test_pty_screen_golden.py.

The goldens compare nexus_lite.pty.screen with pyte (the emulator it replaces) on REAL raw terminal output of agent
CLIs. pyte is needed only here (and for the optional live parity checks); it is never imported by nexus_lite.

    python scripts/make_pty_goldens.py cut MANIFEST.json tests/fixtures/pty
        Cut windows out of recorded raw terminal streams into <name>.bin, scrubbing secrets (same-length
        replacement, so wrapping is unchanged). MANIFEST.json: [{"name": "claude_a", "src": "/path/raw.log",
        "skip": 120, "windows": [[0.0, 12288], [0.5, 12288], [1.0, 12288]]}]; each window is [fraction of the stream,
        bytes]; the cut is moved to a safe boundary (UTF-8 start, not inside an escape sequence).
    python scripts/make_pty_goldens.py expect tests/fixtures/pty
        Render every <name>.bin with pyte at each size in SIZES and write <name>.expected.json.

The reference is the screen of nexus.code's turn detector: pyte.Screen + ByteStream, a row-scroll counter and a
scrolled-rows deque filled in ``index`` (rows leaving the top of a full-height region), ``ESC[3J`` ignored.
"""

from __future__ import annotations

import collections
import copy
import json
import re
import sys
from pathlib import Path

SIZES = [(200, 60), (240, 45), (100, 24)]  # (columns, lines)

_SECRETS = [
    (re.compile(rb"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), None),
    (re.compile(rb"glpat-[A-Za-z0-9_-]{10,}"), None),
    (re.compile(rb"(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}"), None),
    (re.compile(rb"gh[pousr]_[A-Za-z0-9]{20,}"), None),
    (re.compile(rb"AIza[A-Za-z0-9_-]{20,}"), None),
    (re.compile(rb"eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}"), None),
    (re.compile(rb"(?i)bearer [A-Za-z0-9._~+/=-]{16,}"), None),
    (re.compile(rb"(?i)(?:token|secret|password|passwd|api[_-]?key)=[^\s\x1b\"']{6,}"), None),
]
_SUBST = [(b"wxc151", b"user01"), (b"wxc1", b"usr1")]  # a name split by cursor moves leaves a fragment


def scrub(data: bytes) -> bytes:
    for pat, _ in _SECRETS:
        data = pat.sub(lambda m: b"x" * len(m.group()), data)
    for a, b in _SUBST:
        data = data.replace(a, b)
    return data


_ESCSEQ = re.compile(rb"\x1b(?:\[[0-?]*[ -/]*[@-~]|[\]PX^_][^\x07\x1b]*(?:\x07|\x1b\\)|[ -/]*[0-~])")


def _boundary(data: bytes, pos: int, forward: bool) -> int:
    """Cut position near ``pos`` that is safe for a stream slice: right after a newline when one is close, always on
    a UTF-8 character start and outside any escape sequence."""
    pos = max(0, min(pos, len(data)))
    if forward:
        nl = data.find(b"\n", pos, pos + 2048)
        pos = nl + 1 if nl != -1 else pos
    else:
        nl = data.rfind(b"\n", max(0, pos - 2048), pos)
        pos = nl + 1 if nl != -1 else pos
    while pos < len(data) and data[pos] & 0xC0 == 0x80:
        pos += 1
    esc = data.rfind(b"\x1b", max(0, pos - 8192), pos)
    if esc != -1:
        m = _ESCSEQ.match(data, esc)
        if m and m.end() > pos:  # pos is inside this sequence
            pos = m.end() if forward else esc
    return pos


def cmd_cut(manifest: str, outdir: str) -> None:
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    for ent in json.loads(Path(manifest).read_text()):
        data = Path(ent["src"]).read_bytes()
        if data.startswith(b"Script started"):
            data = data[data.index(b"\n") + 1:]
        data = data[:data.rfind(b"Script done")] if b"Script done" in data[-400:] else data
        data = data[ent.get("skip", 0):]
        if ent.get("stop_at_alt_exit"):
            m = re.search(rb"\x1b\[\?(?:1049|1047|47)l", data)
            if m:
                data = data[:m.start()]
        for k, (frac, size) in enumerate(ent["windows"]):
            n = len(data)
            if size >= n:
                start, end = 0, n
            else:
                start = _boundary(data, int((n - size) * frac), True) if frac > 0 else 0
                end = _boundary(data, min(n, start + size), False)
            blob = scrub(data[start:end])
            suffix = "" if len(ent["windows"]) == 1 else f"_{k}"
            (out / f"{ent['name']}{suffix}.bin").write_bytes(blob)
            print(f"{ent['name']}{suffix}: {len(blob)} bytes (stream offset {start})")


_PYTE_LEAKS = re.compile(rb"\x1b\[[<=][0-?]*[ -/]*[@-~]|\x1b\[[0-?]*[ -/]*[!\"#%&()*+,.\-/][ -/]*[@-~]")


def _pyte_safe(data: bytes) -> bytes:
    """pyte draws the final byte of ``CSI < ... u`` / ``CSI = ... u`` (kitty keyboard protocol) and of CSI sequences
    with an ``! " # % & ( ) * + , - . /`` intermediate as text, so the reference input has them removed (nexus_lite
    drops them, as every terminal does)."""
    return _PYTE_LEAKS.sub(b"", data)


def reference(data: bytes, cols: int, lines: int):
    """pyte reference: (display rows, cursor, pushed, scrolled rows)."""
    import pyte
    from wcwidth import wcwidth

    class TurnScreen(pyte.Screen):
        def __init__(self, *a):
            super().__init__(*a)
            self.scrolled = collections.deque(maxlen=2000)
            self.pushed = 0
            self._alt = False

        def index(self) -> None:
            top, bottom = self.margins or pyte.screens.Margins(0, self.lines - 1)
            if self.cursor.y == bottom and top == 0 and not self._alt:
                row = self.buffer[top]
                self.scrolled.append("".join(row[x].data for x in range(self.columns)).rstrip())
                self.pushed += 1
            super().index()

        def erase_in_display(self, how: int = 0, *args, **kwargs) -> None:
            if how == 3:
                return
            super().erase_in_display(how, *args, **kwargs)

        # pyte has no alternate screen (it paints alt-screen output over the main screen). The reference adds the
        # minimal swap so that leaving the alternate screen restores the main one, as every real terminal does.
        def set_mode(self, *modes, **kwargs):
            if kwargs.get("private") and not self._alt and any(m in (47, 1047, 1049) for m in modes):
                self._alt, self._main = True, (self.buffer, self.margins, copy.copy(self.cursor), 1049 in modes)
                self.buffer = collections.defaultdict(
                    lambda: pyte.screens.StaticDefaultDict(self.default_char))
                self.margins = None
            super().set_mode(*modes, **kwargs)

        def reset_mode(self, *modes, **kwargs):
            if kwargs.get("private") and self._alt and any(m in (47, 1047, 1049) for m in modes):
                self.buffer, self.margins, cursor, restore = self._main
                self._alt = False
                if restore:
                    self.cursor = cursor
                    self.ensure_hbounds()
                    self.ensure_vbounds()
            super().reset_mode(*modes, **kwargs)

    # pyte raises TypeError (aborting the rest of the chunk) when a handler without a ``private`` parameter receives a
    # ``CSI ? ... <final>`` sequence (``CSI ? Ps n``, ``CSI ? Ps m``, ...). The reference drops the flag instead, which
    # is what a crash-tolerant caller effectively gets.
    def _tolerant(name):
        def handler(self, *args, **kwargs):
            if kwargs.pop("private", False) and name in ("set_mode", "reset_mode", "erase_in_display", "erase_in_line"):
                kwargs["private"] = True
            return getattr(super(TurnScreen, self), name)(*args, **kwargs)
        return handler

    for _name in ("report_device_status", "select_graphic_rendition", "cursor_up", "cursor_down", "cursor_forward",
                  "cursor_back", "cursor_to_column", "cursor_to_line", "cursor_position", "insert_lines",
                  "delete_lines", "insert_characters", "delete_characters", "erase_characters", "set_margins",
                  "clear_tab_stop", "cursor_up1", "cursor_down1"):
        setattr(TurnScreen, _name, _tolerant(_name))

    def screen_lines(screen):
        try:
            return screen.display
        except (IndexError, AssertionError):
            pass
        out = []
        for y in range(screen.lines):
            line = screen.buffer[y]
            chars, skip = [], False
            for x in range(screen.columns):
                if skip:
                    skip = False
                    continue
                d = line[x].data
                if not d:
                    continue
                chars.append(d)
                skip = wcwidth(d[0]) == 2
            out.append("".join(chars))
        return out

    screen = TurnScreen(cols, lines)
    stream = pyte.ByteStream(screen)
    stream.feed(_pyte_safe(data))
    return screen_lines(screen), (screen.cursor.x, screen.cursor.y), screen.pushed, list(screen.scrolled)


def cmd_expect(fixdir: str) -> None:
    for p in sorted(Path(fixdir).glob("*.bin")):
        data = p.read_bytes()
        exp = {}
        for cols, lines in SIZES:
            display, cursor, pushed, scrolled = reference(data, cols, lines)
            rows = [r.rstrip() for r in display]
            while rows and not rows[-1]:
                rows.pop()
            exp[f"{cols}x{lines}"] = {"display": rows, "cursor": list(cursor),
                                      "pushed": pushed, "scrolled": scrolled}
        p.with_suffix(".expected.json").write_text(json.dumps(exp, ensure_ascii=False, separators=(",", ":")) + "\n",
                                                   encoding="utf-8")
        print(f"{p.name}: {len(data)} bytes, pushed {exp['200x60']['pushed']}")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "cut":
        cmd_cut(sys.argv[2], sys.argv[3])
    elif len(sys.argv) == 3 and sys.argv[1] == "expect":
        cmd_expect(sys.argv[2])
    else:
        sys.exit(__doc__)
