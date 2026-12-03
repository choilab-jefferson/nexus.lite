import json
import os
import stat
import sys

import pytest

from nexus_lite import loom
from nexus_lite.loom import LoomAdapter, LoomResult, probe

FAKE = r'''#!{py}
import json, os, sys, time
a = sys.argv[1:]
if a[:1] == ["capabilities"]:
    mode = os.environ.get("LOOM_FAKE_CAPS", "ok")
    if mode == "bad":
        print("not json"); sys.exit(0)
    if mode == "fail":
        sys.exit(5)
    print(json.dumps({{"exit_codes": {{"ok": 0, "task_failure": 1}}, "providers": ["mock"],
                       "schema_version": 1, "spec_version": "1", "harness": "loom",
                       **({{"version": os.environ["LOOM_FAKE_VER"]}} if "LOOM_FAKE_VER" in os.environ else {{}})}}))
    sys.exit(0)
if os.environ.get("LOOM_FAKE_SLEEP"):
    time.sleep(float(os.environ["LOOM_FAKE_SLEEP"]))
if "--trace" in a:
    with open(a[a.index("--trace") + 1], "w") as f:
        f.write(json.dumps({{"event": "start"}}) + "\n" + "garbage\n" + json.dumps({{"event": "end"}}) + "\n")
rc = int(os.environ.get("LOOM_FAKE_RC", "0"))
if os.environ.get("LOOM_FAKE_CRASH"):
    import signal
    os.kill(os.getpid(), signal.SIGKILL)
if os.environ.get("LOOM_FAKE_BAD"):
    print("this is not json"); sys.exit(rc)
if os.environ.get("LOOM_FAKE_JSON"):
    print(os.environ["LOOM_FAKE_JSON"]); sys.exit(rc)
if rc == 3:
    print(json.dumps({{"escalate": "need human"}}))
else:
    info = {{"args": a, "env": sorted(os.environ), "retryable": rc == 1, "stop_class": "task" if rc == 1 else "none"}}
    if "--task-file" in a:
        info["task"] = json.load(open(a[a.index("--task-file") + 1]))
    print(json.dumps(info))
sys.exit(rc)
'''


@pytest.fixture
def fake(tmp_path, monkeypatch):
    p = tmp_path / "loom"
    p.write_text(FAKE.format(py=sys.executable))
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("LOOM_BIN", str(p))
    return str(p)


def test_not_installed(monkeypatch):
    monkeypatch.delenv("LOOM_BIN", raising=False)
    monkeypatch.setattr(loom.shutil, "which", lambda _n: None)
    assert loom.find_loom() is None
    pr = probe()
    assert not pr.available and pr.capabilities is None and pr.error
    r = LoomAdapter().run_prompt("hi")
    assert r.status == "unavailable" and not r.ok and r.returncode is None
    assert LoomAdapter().run_task({"a": 1}).status == "unavailable"


def test_probe_success(fake):
    pr = probe()
    assert pr.available and pr.path == fake
    assert pr.capabilities["providers"] == ["mock"]


@pytest.mark.parametrize("mode", ["bad", "fail"])
def test_probe_bad(fake, monkeypatch, mode):
    monkeypatch.setenv("LOOM_FAKE_CAPS", mode)
    pr = probe()
    assert not pr.available and pr.error


def test_probe_missing_binary(tmp_path):
    pr = probe(str(tmp_path / "nope"))
    assert not pr.available and pr.error


@pytest.mark.parametrize("rc,status", [(0, "ok"), (1, "task_failure"), (2, "harness_or_policy_error"),
                                       (3, "escalation_required"), (4, "budget"), (130, "interrupted"),
                                       (77, "unknown")])
def test_exit_codes(fake, monkeypatch, rc, status):
    monkeypatch.setenv("LOOM_FAKE_RC", str(rc))
    r = LoomAdapter().run_prompt("hi", provider="mock", model="m", max_turns=3)
    assert r.returncode == rc and r.status == status
    assert r.ok == (rc == 0) and r.retryable == (rc == 1)
    if rc != 3:
        assert r.result["args"][:2] == ["-p", "hi"]
        assert "--provider" in r.result["args"] and "--max-turns" in r.result["args"]


def test_escalation_json(fake, monkeypatch):
    monkeypatch.setenv("LOOM_FAKE_RC", "3")
    r = LoomAdapter().run_prompt("hi")
    assert r.result == {"escalate": "need human"}


def test_trace(fake, tmp_path):
    tp = tmp_path / "t.jsonl"
    r = LoomAdapter().run_prompt("hi", trace_path=str(tp))
    assert r.trace == [{"event": "start"}, {"event": "end"}]
    assert r.trace_path == str(tp)


def test_run_task_dict_and_path(fake, tmp_path):
    r = LoomAdapter(bin=fake).run_task({"goal": "x"})
    assert r.ok and r.result["task"] == {"goal": "x"}
    f = tmp_path / "task.json"
    f.write_text('{"goal": "y"}')
    assert LoomAdapter().run_task(f).result["task"] == {"goal": "y"}


def test_timeout(fake, monkeypatch):
    monkeypatch.setenv("LOOM_FAKE_SLEEP", "5")
    r = LoomAdapter(timeout=0.5).run_prompt("hi")
    assert r.status == "timeout" and not r.ok and r.returncode is None


def test_env_allowlist(fake, monkeypatch):
    monkeypatch.setenv("SECRET_TOKEN", "x")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("LOOM_MODEL", "m")
    monkeypatch.setenv("LOOM_X", "1")
    env = LoomAdapter().run_prompt("hi").result["env"]
    assert "SECRET_TOKEN" not in env
    assert "ANTHROPIC_API_KEY" in env and "LOOM_MODEL" in env and "LOOM_X" not in env


def test_env_passthrough_extension(fake, monkeypatch):
    monkeypatch.setenv("MY_VAR", "1")
    assert "MY_VAR" not in LoomAdapter().run_prompt("hi").result["env"]
    assert "MY_VAR" in LoomAdapter(env_passthrough=["MY_VAR"]).run_prompt("hi").result["env"]


def test_version_missing(fake):
    pr = probe()
    assert pr.version is None and pr.version_ok


def test_version_ok(fake, monkeypatch):
    monkeypatch.setenv("LOOM_FAKE_VER", "v0.1.2")
    pr = probe()
    assert pr.version == "v0.1.2" and pr.version_ok


def test_version_old_warns(fake, monkeypatch):
    monkeypatch.setenv("LOOM_FAKE_VER", "0.0.9")
    with pytest.warns(UserWarning):
        pr = probe()
    assert not pr.version_ok


def test_version_unparseable(fake, monkeypatch):
    monkeypatch.setenv("LOOM_FAKE_VER", "dev")
    pr = probe()
    assert pr.version == "dev" and pr.version_ok


def test_crash_by_signal_is_explicit_status(fake, monkeypatch):
    monkeypatch.setenv("LOOM_FAKE_CRASH", "1")
    monkeypatch.setenv("LOOM_MODEL", "m")  # no-op marker; loom config names are forwarded
    r = LoomAdapter().run_prompt("hi")
    assert r.returncode < 0 and r.status == "crash" and not r.ok and not r.retryable


def test_rc0_non_json_is_bad_output_not_ok(fake, monkeypatch):
    monkeypatch.setenv("LOOM_FAKE_BAD", "1")
    r = LoomAdapter().run_prompt("hi")
    assert r.returncode == 0 and r.status == "bad_output"
    assert not r.ok and r.result is None and "not json" in r.stdout


def test_nonzero_non_json_keeps_exit_status(fake, monkeypatch):
    monkeypatch.setenv("LOOM_FAKE_BAD", "1")
    monkeypatch.setenv("LOOM_FAKE_RC", "1")
    r = LoomAdapter().run_prompt("hi")
    assert r.status == "task_failure" and not r.retryable and not r.ok  # no JSON: lite never guesses


def test_openai_base_url_allowlisted(fake, monkeypatch):
    monkeypatch.setenv("OPENAI_BASE_URL", "http://127.0.0.1:8123/v1")
    r = LoomAdapter().run_prompt("hi")
    assert "OPENAI_BASE_URL" in r.result["env"]


def test_exec_stdin_is_devnull(fake, monkeypatch):
    seen = {}
    real = loom.subprocess.run

    def spy(*a, **kw):
        seen.update(kw)
        return real(*a, **kw)

    monkeypatch.setattr(loom.subprocess, "run", spy)
    assert LoomAdapter().run_prompt("hi").ok
    assert seen["stdin"] is loom.subprocess.DEVNULL


def test_loom_env_passes_wakeup_socket_dir(monkeypatch):
    """loom must compute the same wake-up run dir as lite (file-bus spec impl. note 6)."""
    from nexus_lite.loom import loom_env
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/1000")
    monkeypatch.setenv("NEXUS_BUS_RUN_DIR", "/tmp/x")
    monkeypatch.setenv("SOME_SECRET", "no")
    env = loom_env()
    assert env["XDG_RUNTIME_DIR"] == "/run/user/1000" and env["NEXUS_BUS_RUN_DIR"] == "/tmp/x"
    assert "SOME_SECRET" not in env


@pytest.mark.parametrize("payload,retryable,stop_class", [
    ('{"retryable": true, "stop_class": "task"}', True, "task"),
    ('{"retryable": true}', True, None),                      # stop_class missing
    ('{"retryable": true, "stop_class": 5}', True, None),     # non-string stop_class
    ('{"retryable": "yes", "stop_class": "task"}', False, "task"),  # non-bool retryable
    ('{"result": "old loom"}', False, None),                  # old loom: valid JSON, no hints
    ('[1, 2]', False, None),                                  # non-dict JSON
])
def test_stop_class_and_retryable_parsing(fake, monkeypatch, payload, retryable, stop_class):
    monkeypatch.setenv("LOOM_FAKE_RC", "1")
    monkeypatch.setenv("LOOM_FAKE_JSON", payload)
    r = LoomAdapter().run_prompt("hi")
    assert r.status == "task_failure" and r.retryable is retryable and r.stop_class == stop_class


def test_exit2_no_json_is_harness_error(fake, monkeypatch):
    monkeypatch.setenv("LOOM_FAKE_BAD", "1")
    monkeypatch.setenv("LOOM_FAKE_RC", "2")
    r = LoomAdapter().run_prompt("hi")
    assert r.stop_class == "harness_error" and not r.retryable


@pytest.mark.parametrize("payload,stop_class", [
    (" ", "harness_error"),                                      # exit 2, empty stdout
    ('{"retryable": false, "stop_class": "policy"}', "policy"),  # exit 2 with JSON: loom's own class wins
    ('{"retryable": false}', None),                              # exit 2 with JSON, no class: no invented harness_error
])
def test_exit2_stdout_variants(fake, monkeypatch, payload, stop_class):
    monkeypatch.setenv("LOOM_FAKE_RC", "2")
    monkeypatch.setenv("LOOM_FAKE_JSON", payload)
    r = LoomAdapter().run_prompt("hi")
    assert r.stop_class == stop_class and not r.retryable


def test_loomresult_stop_class_is_last_field():
    r = LoomResult(1, "task_failure", False, True, {"a": 1}, "o", "e", "tp", [{"x": 1}])
    assert r.result == {"a": 1} and r.stdout == "o" and r.trace == [{"x": 1}] and r.stop_class is None


LOOM_KEY_NAMES = [
    "ANTHROPIC_API_KEY", "NEXUS_ANTHROPIC_API_KEY", "OPENAI_API_KEY", "NEXUS_OPENAI_API_KEY",
    "GEMINI_API_KEY", "GOOGLE_API_KEY", "NEXUS_GEMINI_API_KEY", "NEXUS_GOOGLE_AGENT_API_KEY",
    "TYPESAFE_API_KEY", "LOOM_API_KEY",
]
CLOUD_CONFIG_NAMES = ["NEXUS_GCP_PROJECT", "NEXUS_GCP_LOCATION", "NEXUS_GAP_CREDIT_CONFIG"]


KEY_PROVIDER = {
    "ANTHROPIC_API_KEY": "anthropic", "NEXUS_ANTHROPIC_API_KEY": "anthropic", "OPENAI_API_KEY": "openai",
    "NEXUS_OPENAI_API_KEY": "openai", "GEMINI_API_KEY": "gemini", "GOOGLE_API_KEY": "gemini",
    "NEXUS_GEMINI_API_KEY": "gemini", "NEXUS_GOOGLE_AGENT_API_KEY": "google-agent-platform",
    "TYPESAFE_API_KEY": "typesafe", "LOOM_API_KEY": "openai",
}


@pytest.fixture(autouse=True)
def _clean_sel_env(monkeypatch):
    for n in ("NEXUS_SENSITIVITY", "LOOM_PROVIDER"):
        monkeypatch.delenv(n, raising=False)


@pytest.mark.parametrize("name", LOOM_KEY_NAMES)
def test_loom_env_forwards_each_provider_key(name, monkeypatch):
    monkeypatch.setenv(name, "k")
    monkeypatch.setenv("UNRELATED_SECRET", "no")
    env = loom.loom_env(provider=KEY_PROVIDER[name])
    assert env[name] == "k" and "UNRELATED_SECRET" not in env


def _keys(env):
    return sorted(n for n in LOOM_KEY_NAMES + CLOUD_CONFIG_NAMES if n in env)


@pytest.mark.parametrize("prov", ["ollama", "mock", "foo"])
def test_ollama_mock_unknown_get_zero_keys(monkeypatch, prov):
    _set_all_keys(monkeypatch)
    assert _keys(loom.loom_env(provider=prov)) == []
    # loom does not parse provider@model (cmd/loom, pkg/providers): the model never selects keys
    assert _keys(loom.loom_env(provider=prov, model="anthropic@x")) == []


def test_anthropic_keeps_only_its_keys(monkeypatch):
    _set_all_keys(monkeypatch)
    for prov in ("anthropic", "anthropic-api"):
        assert _keys(loom.loom_env(provider=prov)) == ["ANTHROPIC_API_KEY", "NEXUS_ANTHROPIC_API_KEY"]


def test_gemini_gets_google_api_key_gap_does_not(monkeypatch):
    _set_all_keys(monkeypatch)   # gemini.go:31, main.go:965; google-agent-platform reads NEXUS_GOOGLE_AGENT_API_KEY only
    assert _keys(loom.loom_env(provider="gemini")) == ["GEMINI_API_KEY", "GOOGLE_API_KEY", "NEXUS_GEMINI_API_KEY"]
    gap = _keys(loom.loom_env(provider="google-agent-platform"))
    assert "GOOGLE_API_KEY" not in gap and "NEXUS_GOOGLE_AGENT_API_KEY" in gap


def test_typesafe_provider_gets_typesafe_key_only(monkeypatch):
    _set_all_keys(monkeypatch)
    assert _keys(loom.loom_env(provider="typesafe")) == ["TYPESAFE_API_KEY"]
    assert _keys(loom.loom_env(provider="jev")) == ["TYPESAFE_API_KEY"]
    assert _keys(loom.loom_env(model="jev@x")) != ["TYPESAFE_API_KEY"]   # model@ is not a provider


def test_auto_picks_first_present_in_order(monkeypatch):
    for n in LOOM_KEY_NAMES:
        monkeypatch.delenv(n, raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "o")
    monkeypatch.setenv("TYPESAFE_API_KEY", "t")
    for kw in ({}, {"provider": "auto"}, {"model": "claude-x"}, {"model": "auto@x"}):
        assert _keys(loom.loom_env(**kw)) == ["OPENAI_API_KEY"]   # typesafe is never auto-picked
    monkeypatch.setenv("GOOGLE_API_KEY", "g")                     # gemini outranks openai (providers.go:507)
    assert _keys(loom.loom_env()) == ["GOOGLE_API_KEY"]
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    assert _keys(loom.loom_env()) == ["GEMINI_API_KEY", "GOOGLE_API_KEY"]
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a")
    assert _keys(loom.loom_env()) == ["ANTHROPIC_API_KEY"]


def test_auto_ignores_blank_keys_and_picks_loom_api_key(monkeypatch):
    for n in LOOM_KEY_NAMES:
        monkeypatch.delenv(n, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "   ")
    monkeypatch.setenv("LOOM_API_KEY", "l")
    assert _keys(loom.loom_env()) == ["LOOM_API_KEY"]


def test_explicit_provider_wins_over_loom_provider(monkeypatch):
    _set_all_keys(monkeypatch)   # providers.go:532: LOOM_PROVIDER only when provider is empty or auto
    monkeypatch.setenv("LOOM_PROVIDER", "typesafe")
    assert _keys(loom.loom_env(provider="anthropic")) == ["ANTHROPIC_API_KEY", "NEXUS_ANTHROPIC_API_KEY"]
    assert _keys(loom.loom_env(provider="ollama")) == []
    assert _keys(loom.loom_env()) == ["TYPESAFE_API_KEY"]
    assert _keys(loom.loom_env(provider="auto")) == ["TYPESAFE_API_KEY"]
    monkeypatch.setenv("LOOM_PROVIDER", "ollama")
    assert _keys(loom.loom_env(provider="anthropic")) == ["ANTHROPIC_API_KEY", "NEXUS_ANTHROPIC_API_KEY"]
    assert _keys(loom.loom_env()) == []


def test_loom_api_key_only_with_openai(monkeypatch):
    _set_all_keys(monkeypatch)
    for prov in ("anthropic", "gemini", "typesafe", "ollama"):
        assert "LOOM_API_KEY" not in loom.loom_env(provider=prov)
    assert "LOOM_API_KEY" in loom.loom_env(provider="openai")


def test_loom_wildcard_is_an_allowlist(monkeypatch):
    for n in ("LOOM_TOKEN", "LOOM_SECRET", "LOOM_OPENAI_KEY", "LOOM_API_KEY_2", "LOOM_api_key", "LOOM_FOO_API_KEY"):
        monkeypatch.setenv(n, "x")
    monkeypatch.setenv("LOOM_HTTP_TIMEOUT", "5")
    monkeypatch.setenv("LOOM_RETRY_MAX_WAIT_XAI", "9")
    for prov in ("ollama", "openai"):
        env = loom.loom_env(provider=prov)
        assert not [k for k in env if k.startswith("LOOM_") and k not in
                    ("LOOM_HTTP_TIMEOUT", "LOOM_RETRY_MAX_WAIT_XAI", "LOOM_API_KEY")]
        assert env["LOOM_HTTP_TIMEOUT"] == "5" and env["LOOM_RETRY_MAX_WAIT_XAI"] == "9"


def test_sensitivity_value_is_stripped(monkeypatch):
    _set_all_keys(monkeypatch)
    monkeypatch.setenv("NEXUS_SENSITIVITY", " phi \n")
    env = loom.loom_env(provider="anthropic")
    assert _keys(env) == []
    assert env["NEXUS_SENSITIVITY"] == "phi"  # loom's EqualFold has no TrimSpace
    assert not [n for n in LOOM_KEY_NAMES + CLOUD_CONFIG_NAMES if n in env]


def _set_all_keys(monkeypatch):
    for n in LOOM_KEY_NAMES + CLOUD_CONFIG_NAMES:
        monkeypatch.setenv(n, "v-" + n)
    monkeypatch.setenv("UNRELATED_SECRET", "no")


def test_typesafe_key_value_reaches_child_and_nothing_else(fake, monkeypatch):
    _set_all_keys(monkeypatch)
    monkeypatch.setenv("TYPESAFE_API_KEY", "k")
    monkeypatch.setenv("UNRELATED_SECRET", "no")
    assert loom.loom_env(provider="typesafe")["TYPESAFE_API_KEY"] == "k"
    env = LoomAdapter().run_prompt("hi", provider="typesafe").result["env"]
    assert "TYPESAFE_API_KEY" in env and "UNRELATED_SECRET" not in env
    assert not [n for n in LOOM_KEY_NAMES if n != "TYPESAFE_API_KEY" and n in env]


def test_no_egress_forwards_no_cloud_key_or_config(monkeypatch):
    _set_all_keys(monkeypatch)
    monkeypatch.setenv("OPENROUTER_API_KEY", "x")
    env = loom.loom_env(["ANTHROPIC_API_KEY"], sandboxed=True, egress=False)
    assert not [n for n in LOOM_KEY_NAMES + CLOUD_CONFIG_NAMES + ["OPENROUTER_API_KEY"] if n in env]
    assert "UNRELATED_SECRET" not in env


def test_phi_drops_cloud_keys(monkeypatch):
    _set_all_keys(monkeypatch)
    monkeypatch.setenv("NEXUS_SENSITIVITY", "PHI")
    env = loom.loom_env()
    assert not [n for n in LOOM_KEY_NAMES + CLOUD_CONFIG_NAMES if n in env]
    assert env["NEXUS_SENSITIVITY"] == "PHI"  # forwarded so loom enforces its own PHI mode


def test_sensitivity_forwarded_and_egress_keeps_keys(monkeypatch):
    _set_all_keys(monkeypatch)
    monkeypatch.setenv("NEXUS_SENSITIVITY", "normal")
    env = loom.loom_env(provider="typesafe")
    assert env["NEXUS_SENSITIVITY"] == "normal" and env["TYPESAFE_API_KEY"] == "v-TYPESAFE_API_KEY"
    env = loom.loom_env(provider="google-agent-platform")
    assert env["NEXUS_GCP_PROJECT"] == "v-NEXUS_GCP_PROJECT"


def test_sealed_sandbox_wrap_has_no_key_in_argv(monkeypatch):
    from nexus_lite import sandbox as sb
    seen = {}
    monkeypatch.setattr(sb, "wrap_argv", lambda argv, ws, net, rw, hide, backend, env=None, env_extra=None:
                        seen.update(net=net, env=env, extra=env_extra) or argv)
    _set_all_keys(monkeypatch)
    ad = LoomAdapter(sandbox=True)
    assert ad._egress() is False
    ad._wrap(["loom"], "/tmp")
    assert seen["net"] == "none"
    assert not [n for n in LOOM_KEY_NAMES + CLOUD_CONFIG_NAMES if n in seen["env"] or n in seen["extra"]]
    assert LoomAdapter(sandbox={"net": "host"})._egress() is True


def test_provider_and_model_reach_loom_env_from_exec_and_wrap(fake, monkeypatch):
    calls = []
    real = loom.loom_env
    monkeypatch.setattr(loom, "loom_env", lambda extra=None, sandboxed=False, egress=True, provider=None, model=None:
                        calls.append((provider, model)) or real(extra, sandboxed, egress, provider, model))
    LoomAdapter().run_prompt("hi", provider="gemini", model="gm")
    assert calls[-1] == ("gemini", "gm")
    LoomAdapter().run_task({"prompt": "x"}, provider="openai", model="om")
    assert calls[-1] == ("openai", "om")
    from nexus_lite import sandbox as sb
    monkeypatch.setattr(sb, "wrap_argv", lambda argv, *a, **k: argv)
    LoomAdapter(sandbox=True)._wrap(["loom"], "/tmp", provider="anthropic", model="am")
    assert calls[-1] == ("anthropic", "am")
