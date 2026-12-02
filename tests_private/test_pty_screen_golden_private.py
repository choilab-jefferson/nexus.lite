"""Golden screens recorded from internal worker sessions (tests_private/fixtures/pty); not exported.

The public suite (tests/test_pty_screen_golden.py) covers the neutral fixtures; these long recordings add
Claude Code scroll/dialog coverage and stay out of the public snapshot.
"""

import json
import random
from pathlib import Path

import pytest

from nexus_lite.pty.screen import Screen

FIXTURES = Path(__file__).parent / "fixtures" / "pty"
NAMES = sorted(p.stem for p in FIXTURES.glob("*.bin"))


class KeepScrollback(Screen):
    def clear_scrollback(self) -> None:
        pass


def _rows(screen):
    rows = [r.rstrip() for r in screen.display]
    while rows and not rows[-1]:
        rows.pop()
    return rows


def _cases():
    for name in NAMES:
        exp = json.loads((FIXTURES / f"{name}.expected.json").read_text(encoding="utf-8"))
        for size in exp:
            yield pytest.param(name, size, exp[size], id=f"{name}-{size}")


@pytest.mark.parametrize("name,size,exp", list(_cases()))
@pytest.mark.parametrize("chunked", [False, True], ids=["whole", "chunked"])
def test_private_golden_matches_pyte(name, size, exp, chunked):
    data = (FIXTURES / f"{name}.bin").read_bytes()
    cols, lines = map(int, size.split("x"))
    screen = KeepScrollback(cols, lines)
    if chunked:
        rnd = random.Random(f"{name}-{size}")
        i = 0
        while i < len(data):
            k = rnd.randint(1, 600)
            screen.feed(data[i:i + k])
            i += k
    else:
        screen.feed(data)
    assert _rows(screen) == exp["display"]
    assert [screen.cursor.x, screen.cursor.y] == exp["cursor"]
    assert screen.pushed == exp["pushed"]
    assert list(screen.scrolled) == exp["scrolled"]
