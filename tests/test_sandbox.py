"""nexus-lite sandbox run / LoomAdapter(sandbox=...) (#79). OS-level tests skip without a working bwrap."""
import os
import shutil
import stat
import subprocess
import sys

import pytest

from nexus_lite import cli, sandbox
from nexus_lite.loom import LoomAdapter, LoomLoop, LoomLoopError


def _bwrap_works():
    b = shutil.which("bwrap")
    if not b:
        return "bwrap not installed"
    try:
        r = subprocess.run([b, "--ro-bind", "/", "/", "true"], capture_output=True, timeout=20)
    except Exception as e:
        return f"bwrap unusable: {e}"
    return "" if r.returncode == 0 else "bwrap unusable (unprivileged user namespaces unavailable)"


_WHY = _bwrap_works()
needs_bwrap = pytest.mark.skipif(sys.platform == "darwin" or bool(_WHY), reason=_WHY or "linux bwrap only")


@pytest.fixture
def no_backend(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda *_a, **_k: None)


def test_missing_backend_error_is_clear_and_nonzero(no_backend, capsys, tmp_path):
    with pytest.raises(sandbox.SandboxError):
        sandbox.wrap_argv(["true"], str(tmp_path))
    rc = cli.main(["sandbox", "run", "--workspace", str(tmp_path), "--", "echo", "ran"])
    cap = capsys.readouterr()
    assert rc == sandbox.EXIT_CONFIG != 0
    assert "backend missing" in cap.err and "ran" not in cap.out


def test_missing_backend_never_runs_unsandboxed(no_backend, tmp_path):
    marker = tmp_path / "marker"
    assert sandbox.cli_main(["run", "--workspace", str(tmp_path), "--", "touch", str(marker)]) != 0
    assert not marker.exists()


def test_bwrap_argv_shape(tmp_path):
    ws, extra = tmp_path / "ws", tmp_path / "extra"
    sec = tmp_path / "sec"
    for d in (ws, extra, sec):
        d.mkdir()
    a = sandbox.bwrap_argv(["ls"], str(ws), "none", [str(extra)], [str(sec)], "bwrap")
    assert a[:4] == ["bwrap", "--ro-bind", "/", "/"] and "--unshare-net" in a
    i = a.index("--tmpfs", a.index(str(ws)))
    assert ["--tmpfs", str(sec)] == a[i:i + 2]
    assert a.index("--bind") < i  # rw binds first, hides after: hiding wins
    assert a[-2:] == ["--", "ls"] and str(extra) in a
    assert "--unshare-net" not in sandbox.bwrap_argv(["ls"], str(ws), "host", (), [], "bwrap")


def _pairs(a, flag):
    return [tuple(a[i + 1:i + 3]) for i, x in enumerate(a) if x == flag]


def test_bwrap_hides_come_after_binds_when_workspace_is_parent(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".aws").mkdir()
    (home / ".netrc").write_text("x")
    monkeypatch.setattr(sandbox.Path, "home", classmethod(lambda cls: home))
    a = sandbox.bwrap_argv(["ls"], str(home), "none", (), None, "bwrap")  # cwd=$HOME, default hide list
    last_bind = max(i for i, x in enumerate(a) if x == "--bind")
    for h in (home / ".ssh", home / ".aws"):
        assert a.index(str(h)) > last_bind and a[a.index(str(h)) - 1] == "--tmpfs"
    n = a.index(str(home / ".netrc"))
    assert a[n - 2:n + 1] == ["--ro-bind", "/dev/null", str(home / ".netrc")] and n > last_bind
    assert a.index("--chdir") > n


def test_default_hidden_covers_credential_files_and_dirs(tmp_path, monkeypatch):
    names = [".netrc", ".git-credentials", ".kube", ".docker", ".config/gh", ".config/glab-cli", ".ssh"]
    for n in names:
        t = tmp_path / n
        t.parent.mkdir(parents=True, exist_ok=True)
        (t.mkdir() if n in (".kube", ".docker", ".config/gh", ".config/glab-cli", ".ssh") else t.write_text("x"))
    monkeypatch.setattr(sandbox.Path, "home", classmethod(lambda cls: tmp_path))
    assert {str(tmp_path / n) for n in names} <= set(sandbox.default_hidden())


def test_bwrap_workspace_inside_hidden_is_refused(tmp_path):
    sec = tmp_path / "sec"
    (sec / "ws").mkdir(parents=True)
    with pytest.raises(sandbox.SandboxError, match="hidden"):
        sandbox.bwrap_argv(["ls"], str(sec / "ws"), "none", (), [str(sec)], "bwrap")


def test_bwrap_socket_dirs_isolated(tmp_path, monkeypatch):
    rt = tmp_path / "xdg"
    rt.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(rt))
    a = sandbox.bwrap_argv(["ls"], str(tmp_path / "ws"), "none", (), [], "bwrap")
    tm = [t[0] for t in _pairs(a, "--tmpfs")]
    assert {"/tmp", "/run", str(rt)} <= set(tm)
    assert {"--unshare-ipc", "--unshare-pid", "--die-with-parent", "--new-session"} <= set(a)
    assert a.index("--tmpfs") < a.index("--bind")  # socket dirs blanked before the workspace is bound back
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")  # already under /run: no extra mount
    a = sandbox.bwrap_argv(["ls"], str(tmp_path / "ws"), "none", (), [], "bwrap")
    assert "/run/user/1000" not in a


def test_bwrap_clears_env_and_passes_only_allowlist(tmp_path, monkeypatch):
    for k in ("TERM", "TZ", "USER"):
        monkeypatch.delenv(k, raising=False)
    for k, v in {"MY_SECRET_TOKEN": "s3cr3t", "AWS_SECRET_ACCESS_KEY": "aws", "SSH_AUTH_SOCK": "/tmp/agent",
                 "DBUS_SESSION_BUS_ADDRESS": "unix:path=/x", "XDG_RUNTIME_DIR": "/run/user/1", "LANG": "C",
                 "PATH": "/usr/bin", "HOME": "/h", "PASSME": "ok"}.items():
        monkeypatch.setenv(k, v)
    a = sandbox.bwrap_argv(["ls"], str(tmp_path), "none", (), [], "bwrap", env_extra=["PASSME", "SSH_AUTH_SOCK"])
    assert "--clearenv" in a and a.index("--clearenv") < a.index("--setenv")
    got = dict(_pairs(a, "--setenv"))
    assert got == {"PATH": "/usr/bin", "HOME": "/h", "LANG": "C", "PASSME": "ok"}  # NEVER_ENV stays out even if named
    assert "s3cr3t" not in a and "aws" not in a
    monkeypatch.setattr(shutil, "which", lambda n, *_a, **_k: "/usr/bin/" + n)
    full = sandbox.wrap_argv(["ls"], str(tmp_path), backend="bwrap", env={"PATH": "/p", "TOKEN": "t"}, env_extra=["TOKEN"])
    assert dict(_pairs(full, "--setenv")) == {"PATH": "/p", "TOKEN": "t"}


def test_cli_env_flag_is_repeatable(tmp_path, monkeypatch):
    monkeypatch.setattr(sandbox, "detect_backend", lambda: "bwrap")
    monkeypatch.setattr(shutil, "which", lambda n, *a, **k: "/usr/bin/" + n)
    monkeypatch.setenv("KEEP_A", "1")
    monkeypatch.setenv("KEEP_B", "2")
    monkeypatch.setenv("LEAK", "no")
    seen = {}
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: seen.setdefault("argv", argv) and subprocess.CompletedProcess(argv, 0))
    assert sandbox.cli_main(["run", "--workspace", str(tmp_path), "--env", "KEEP_A", "--env", "KEEP_B", "--", "true"]) == 0
    got = dict(_pairs(seen["argv"], "--setenv"))
    assert got["KEEP_A"] == "1" and got["KEEP_B"] == "2" and "LEAK" not in got


def test_loom_env_sandboxed_drops_session_sockets(monkeypatch):
    from nexus_lite import loom
    for k in ("XDG_RUNTIME_DIR", "SSH_AUTH_SOCK", "DBUS_SESSION_BUS_ADDRESS"):
        monkeypatch.setenv(k, "/x")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    assert "XDG_RUNTIME_DIR" in loom.loom_env()
    e = loom.loom_env(["SSH_AUTH_SOCK", "DBUS_SESSION_BUS_ADDRESS"], sandboxed=True)
    assert e.get("ANTHROPIC_API_KEY") == "k" and not ({"XDG_RUNTIME_DIR", "SSH_AUTH_SOCK", "DBUS_SESSION_BUS_ADDRESS"} & set(e))


def test_sbpl_profile(tmp_path):
    p = sandbox.sbpl_profile(str(tmp_path), "none", (), [str(tmp_path / "s")])
    assert "(deny file-write*)" in p and "(deny network*)" in p and "deny file-read*" in p
    assert f'(deny file-read* file-write* (subpath "{tmp_path / "s"}"))' in p
    assert "(deny network*)" not in sandbox.sbpl_profile(str(tmp_path), "host", (), [])


def test_bad_net_rejected(tmp_path):
    with pytest.raises(sandbox.SandboxError):
        sandbox.wrap_argv(["true"], str(tmp_path), net="lan", backend="bwrap")


def test_loom_adapter_missing_backend_is_unavailable(no_backend, tmp_path):
    fake = tmp_path / "loom"
    fake.write_text("#!/bin/sh\ntouch %s/ran\n" % tmp_path)
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    res = LoomAdapter(bin=str(fake), sandbox=True).run_prompt("hi", workspace=str(tmp_path))
    assert res.status == "unavailable" and "backend missing" in res.stderr
    assert not (tmp_path / "ran").exists()
    from nexus_lite import filebus
    caps = '{"version":"0.5.0","loop_mode":{"bus_format":"%s","bus_version":%s}}' % (
        filebus.FORMAT, __import__("json").dumps(filebus.VERSION))
    fake.write_text("#!/bin/sh\n[ \"$1\" = capabilities ] && echo '%s' && exit 0\ntouch %s/ran\n" % (caps, tmp_path))
    with pytest.raises(LoomLoopError, match="backend missing"):
        LoomLoop(LoomAdapter(bin=str(fake), sandbox=True), tmp_path / "bus").start()
    assert not (tmp_path / "ran").exists()


def test_loom_adapter_wraps_argv(monkeypatch, tmp_path):
    monkeypatch.setattr(sandbox, "detect_backend", lambda: "bwrap")
    monkeypatch.setattr(shutil, "which", lambda n, *a, **k: "/usr/bin/" + n)
    seen = {}

    def fake_run(argv, **kw):
        seen["argv"] = argv
        return subprocess.CompletedProcess(argv, 0, stdout="{}", stderr="")
    monkeypatch.setattr(subprocess, "run", fake_run)
    ad = LoomAdapter(bin="/x/loom", sandbox={"net": "host"})
    ad._codes = {"ok": 0}
    res = ad.run_prompt("hi", workspace=str(tmp_path))
    a = seen["argv"]
    assert res.ok and a[0] == "/usr/bin/bwrap" and "--unshare-net" not in a
    assert "--clearenv" in a and "SSH_AUTH_SOCK" not in a
    assert a[a.index("--") + 1:][:3] == ["/x/loom", "-p", "hi"]
    assert str(tmp_path.resolve()) in a
    ad2 = LoomAdapter(bin="/x/loom")  # no sandbox: plain argv
    ad2._codes = {"ok": 0}
    ad2.run_prompt("hi")
    assert seen["argv"][0] == "/x/loom"


@needs_bwrap
def test_os_level_confinement(tmp_path, monkeypatch):
    ws, secret_dir = tmp_path / "ws", tmp_path / "secrets"
    ws.mkdir()
    secret_dir.mkdir()
    (secret_dir / "key").write_text("TOPSECRET")
    outside = tmp_path / "outside"
    outside.mkdir()

    def run(*cmd, **kw):
        return subprocess.run([sys.executable, "-m", "nexus_lite", "sandbox", "run", "--workspace", str(ws),
                               "--hide", str(secret_dir), *kw.get("flags", []), "--", *cmd],
                              capture_output=True, text=True, timeout=60)
    assert run("sh", "-c", "echo ok > inside").returncode == 0 and (ws / "inside").read_text() == "ok\n"
    assert run("sh", "-c", f"echo x > {outside}/f").returncode != 0 and not (outside / "f").exists()
    r = run("cat", str(secret_dir / "key"))
    assert r.returncode != 0 and "TOPSECRET" not in r.stdout
    assert run("sh", "-c", f"echo x > {outside}/g", flags=["--rw", str(outside)]).returncode == 0


@needs_bwrap
def test_loom_task_passes_sandboxed_and_cannot_escape(tmp_path):
    ws, outside = tmp_path / "ws", tmp_path / "outside"
    ws.mkdir()
    outside.mkdir()
    fake = ws / "loom"  # /tmp is a fresh tmpfs inside the sandbox: the binary must live in the workspace
    fake.write_text('#!/bin/sh\necho done > result.txt\necho x > %s/leak 2>/dev/null\necho \'{"ok":true}\'\n' % outside)
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    ad = LoomAdapter(bin=str(fake), sandbox=True)
    ad._codes = {"ok": 0}
    res = ad.run_prompt("hi", workspace=str(ws))
    assert res.ok and res.result == {"ok": True}
    assert (ws / "result.txt").exists() and not (outside / "leak").exists()


@pytest.mark.parametrize("bad", ["/", "/tmp", "/run", "/run/..", "/tmp/.."])
def test_writable_root_or_parent_of_tmp_run_refused(bad, tmp_path):
    with pytest.raises(sandbox.SandboxError):
        sandbox.bwrap_argv(["ls"], bad, "none", (), [], "bwrap")
    with pytest.raises(sandbox.SandboxError):
        sandbox.bwrap_argv(["ls"], str(tmp_path), "none", [bad], [], "bwrap")


def test_writable_parent_of_runtime_dir_refused(tmp_path, monkeypatch):
    rt = tmp_path / "xdg" / "user" / "1000"
    rt.mkdir(parents=True)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(rt))
    for parent in (rt, rt.parent, rt.parent.parent):
        with pytest.raises(sandbox.SandboxError):
            sandbox.bwrap_argv(["ls"], str(parent), "none", (), [], "bwrap")
    ok = tmp_path / "xdg" / "other"
    ok.mkdir()
    assert str(ok) in sandbox.bwrap_argv(["ls"], str(ok), "none", (), [], "bwrap")


def test_writable_subdir_of_tmp_allowed(tmp_path):
    d = tmp_path / "x"
    d.mkdir()
    a = sandbox.bwrap_argv(["ls"], str(d), "none", (), [], "bwrap")
    assert ("--bind", str(d)) == tuple(a[a.index("--bind"):a.index("--bind") + 2])
    assert sandbox.bwrap_argv(["ls"], "/tmp/x", "none", (), [], "bwrap")[-2:] == ["--", "ls"]


def test_sbpl_refuses_root_workspace():
    with pytest.raises(sandbox.SandboxError):
        sandbox.sbpl_profile("/", "none", (), [])


def test_macos_env_dash_dash_and_equals_cmd(monkeypatch, tmp_path):
    monkeypatch.setattr(shutil, "which", lambda n, *_a, **_k: "/usr/bin/" + n)
    a = sandbox.wrap_argv(["echo", "hi"], str(tmp_path), backend="sandbox-exec", env={"PATH": "/bin"})
    i = a.index("/usr/bin/env")
    assert a[i:i + 3] == ["/usr/bin/env", "-i", "--"] and a[-2:] == ["echo", "hi"]
    with pytest.raises(sandbox.SandboxError):
        sandbox.wrap_argv(["FOO=bar", "ls"], str(tmp_path), backend="sandbox-exec")
