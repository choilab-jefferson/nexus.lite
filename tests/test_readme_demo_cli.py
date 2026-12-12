"""README demo commands must parse with the real `nexus-lite-demo` CLI (goal is positional, there is no --goal)."""
import re
import shlex
from pathlib import Path

from nexus_lite.demos import cli

README = Path(__file__).resolve().parents[1] / "README.md"


def _commands():
    text = README.read_text().replace("\\\n", " ")
    for line in text.splitlines():
        m = re.match(r"\s*nexus-lite-demo\s+(interact|cooperate)\b(.*)", line)
        if m:
            yield [m.group(1), *shlex.split(m.group(2).split(" #")[0])]


def test_readme_interact_cooperate_commands_parse():
    cmds = list(_commands())
    assert len(cmds) >= 2
    for argv in cmds:
        assert "--goal" not in argv
        cli.build_parser().parse_args(argv)
