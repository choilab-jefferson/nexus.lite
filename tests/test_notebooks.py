"""Notebook hygiene: README badge coverage, generator determinism, kernel primitives notebook runs."""
import json
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
NB_DIR = ROOT / "notebooks"
COLAB = "https://colab.research.google.com/github/choilab-jefferson/nexus.lite/blob/main/notebooks/"


def test_every_notebook_has_readme_badge():
    readme = (ROOT / "README.md").read_text()
    names = [p.name for p in NB_DIR.glob("*.ipynb")]
    assert names
    missing = [n for n in names if f"[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)]({COLAB}{n})" not in readme]
    assert not missing


def test_generator_is_deterministic_and_matches_committed():
    before = {p.name: p.read_text() for p in NB_DIR.glob("*.ipynb")}
    subprocess.run([sys.executable, str(ROOT / "examples" / "make_notebooks.py")], check=True, capture_output=True)
    try:
        for name, text in before.items():
            now = (NB_DIR / name).read_text()
            json.loads(now)
            assert now == text, f"{name} out of date: run examples/make_notebooks.py"
    finally:
        for name, text in before.items():
            (NB_DIR / name).write_text(text)


def test_kernel_primitives_notebook_code_cells_run(tmp_path):
    nb = json.loads((NB_DIR / "kernel_primitives_colab.ipynb").read_text())
    src = "\n\n".join(
        "".join(l for l in c["source"] if not l.lstrip().startswith("!"))
        for c in nb["cells"] if c["cell_type"] == "code"
    )
    script = tmp_path / "nb.py"
    script.write_text(src)
    r = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=120, cwd=tmp_path,
                       env={**__import__("os").environ, "PYTHONPATH": str(ROOT), "NEXUS_LITE_HOME": str(tmp_path / "h")})
    assert r.returncode == 0, r.stderr[-2000:]
    assert (
        "pty output : True" in r.stdout
        and "ballot     : yes" in r.stdout
        and "BLOCKED" in r.stdout
        and "run_on_colab result" in r.stdout
    )


def test_loom_state_loop_notebook_cells_run(tmp_path):
    from nexus_lite.loom import find_loom
    if not find_loom():
        pytest.skip("no loom binary")
    nb = json.loads((NB_DIR / "loom_multi_agent_colab.ipynb").read_text())
    src = "\n\n".join(
        "".join(c["source"]) for c in nb["cells"]
        if c["cell_type"] == "code" and ("LoomStateLoop" in "".join(c["source"]) or "context-step" in "".join(c["source"]))
    )
    assert "LoomStateLoop" in src
    script = tmp_path / "nb.py"
    script.write_text(src)
    r = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=120, cwd=tmp_path,
                       env={**__import__("os").environ, "PYTHONPATH": str(ROOT)})
    assert r.returncode == 0, r.stderr[-2000:]
    assert "schema_version=loom.context.v1" in r.stdout and "step 3:" in r.stdout


def test_herdr_agent_team_notebook_cells_compile_and_bridge_runs():
    nb = json.loads((NB_DIR / "herdr_agent_team_colab.ipynb").read_text())
    for cell in nb["cells"]:
        if cell["cell_type"] == "code":
            src = "".join(cell["source"])
            assert not any(line.lstrip().startswith(("!", "%")) for line in src.splitlines()), "no shell magics"
            compile(src, "cell", "exec")
    r = subprocess.run([sys.executable, str(ROOT / "examples" / "herdr_bus_bridge.py"), "--help"],
                       capture_output=True, text=True)
    assert r.returncode == 0 and "--map" in r.stdout
