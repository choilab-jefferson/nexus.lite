"""The demo's loom argv must only use flags the real loom accepts."""
import re
import shutil
import subprocess

import pytest

from nexus_lite.demos import loom_multi_agent as m


def _argv():
    return m.build_argv("loom", "hi", "anthropic", "/tmp/ws", 3, allow=("python",))


def test_no_removed_stm_flag():
    assert "--no-stm" not in _argv()


@pytest.mark.skipif(shutil.which("loom") is None, reason="loom not on PATH")
def test_argv_flags_exist_in_loom_run_help():
    # `--max-turns` is a core flag parsed outside `loom run --help`; covered by the smoke test below.
    p = subprocess.run(["loom", "run", "--help"], capture_output=True, text=True, timeout=30)
    known = set(re.findall(r"^\s+-{1,2}([\w-]+)", p.stdout + p.stderr, re.M))
    used = {a.lstrip("-") for a in _argv() if a.startswith("--")} - {"max-turns"}
    assert not (used - known), f"flags unknown to loom: {used - known}"


@pytest.mark.skipif(shutil.which("loom") is None, reason="loom not on PATH")
def test_argv_accepted_by_real_loom_mock_provider(tmp_path):
    cmd = m.build_argv("loom", "hi", "mock", str(tmp_path), 2, allow=("python",))
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    assert "not defined" not in p.stderr
