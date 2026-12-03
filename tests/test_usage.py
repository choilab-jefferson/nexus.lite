"""nexus-lite usage: USD pricing, per agent/run/day rollup, budget honoured by the next turn."""

import json

import pytest

from nexus_lite import _db, usage as U
from nexus_lite.cli import main

# claude-sonnet-5-5 default (loom table): in 2, out 10, cache_read 0.1, cache_write 2.5 USD per M
U_ONE = {"input_tokens": 1_000_000, "output_tokens": 100_000, "cache_read_tokens": 2_000_000}  # 2+1.0+0.2 = 3.2


@pytest.fixture(autouse=True)
def ws(tmp_path, monkeypatch):
    w = tmp_path / "ws"
    w.mkdir()
    monkeypatch.setenv("NEXUS_LITE_DIR", str(w))
    monkeypatch.setenv("NEXUS_LITE_HOME", str(w))
    monkeypatch.chdir(tmp_path)
    _db.reset_init()
    return w


def test_known_tokens_give_expected_usd():
    r = U.record("a", "r1", "claude-sonnet-5-5", U_ONE)
    assert r["usd"] == pytest.approx(3.2)
    assert r["tokens"] == {"input": 1_000_000, "output": 100_000, "cache_read": 2_000_000, "cache_write": 0}


def test_reasoning_is_not_double_counted_and_unknown_model_is_unpriced():
    # loom: reasoning_tokens is a subset of completion_tokens, so it must not add cost
    r = U.record("a", "r1", "claude-sonnet-5-5", {"output_tokens": 500_000, "reasoning_tokens": 500_000})
    assert r["usd"] == pytest.approx(5.0)
    assert r["tokens"]["output"] == 500_000
    assert U.record("a", "r2", "no-such-model", U_ONE)["usd"] is None
    assert U.summary("agent")["a"]["unpriced"] == 1


def test_loom_shaped_usage_json():
    loom = {"prompt_tokens": 1_000_000, "completion_tokens": 200_000, "cache_creation_tokens": 400_000,
            "cache_read_tokens": 3_000_000, "reasoning_tokens": 150_000}
    r = U.record("a", "r1", "claude-haiku-5-5", loom)
    assert r["tokens"] == {"input": 1_000_000, "output": 200_000, "cache_read": 3_000_000, "cache_write": 400_000}
    assert r["usd"] == pytest.approx(0.10 + 0.10 + 0.03 + 0.05)  # in + out + cache_read + cache_write


def test_user_price_file_overrides_default_and_is_versioned(ws):
    U.init_prices()
    t = json.loads((ws / "prices.json").read_text())
    assert t["version"] == 1 and t["needs_owner_review"] is True
    t["models"]["m"] = {"input": 2.0, "output": 4.0}
    (ws / "prices.json").write_text(json.dumps(t))
    assert U.record("a", "r", "m", {"input_tokens": 1_000_000, "output_tokens": 1_000_000})["usd"] == pytest.approx(6.0)
    t["version"] = 99
    (ws / "prices.json").write_text(json.dumps(t))
    with pytest.raises(ValueError):
        U.load_prices()


def test_summary_per_agent_run_day_matches_sum_of_records():
    day1, day2 = 1_700_000_000.0, 1_700_000_000.0 + 86400
    usages = [("a", "r1", day1, 1_000_000), ("a", "r2", day2, 2_000_000), ("b", "r3", day2, 3_000_000)]
    for ag, run, ts, n in usages:
        U.record(ag, run, "claude-sonnet-5-5", {"input_tokens": n}, ts=ts)
    expect = {ag: 0.0 for ag in "ab"}
    for ag, _, _, n in usages:
        expect[ag] += n * 2.0 / 1e6
    by_agent = U.summary("agent")
    assert {k: g["usd"] for k, g in by_agent.items()} == pytest.approx(expect)
    assert by_agent["a"]["runs"] == 2
    assert set(U.summary("day")) == {"2023-11-14", "2023-11-15"}
    assert U.summary("run")["r3"]["usd"] == pytest.approx(6.0)
    assert sum(g["usd"] for g in U.summary("day").values()) == pytest.approx(sum(expect.values()))


def test_budget_exhaustion_stops_next_turn():
    assert U.check_budget() is None  # no budget: free
    U.set_budget(5.0)
    assert U.check_budget() == pytest.approx(5.0)
    U.record("a", "r1", "claude-sonnet-5-5", {"input_tokens": 2_000_000})  # 4 USD
    assert U.check_budget() == pytest.approx(1.0)
    U.record("a", "r2", "claude-sonnet-5-5", {"input_tokens": 2_000_000})  # 8 > 5
    with pytest.raises(U.BudgetExhausted):
        U.check_budget()
    with pytest.raises(U.BudgetExhausted):
        U.max_total_tokens("claude-sonnet-5-5")


def test_unpriced_usage_warns_on_budget_check(capsys):
    U.set_budget(5.0)
    U.check_budget()
    assert capsys.readouterr().err == ""
    U.record("a", "r1", "no-such-model", U_ONE)
    assert U.check_budget() == pytest.approx(5.0)  # still counts as 0 USD ...
    assert "no price" in capsys.readouterr().err  # ... but says so


def test_spend_before_budget_does_not_count():
    U.record("a", "r0", "claude-sonnet-5-5", {"input_tokens": 10_000_000}, ts=1.0)
    U.set_budget(1.0)
    assert U.budget_state()["spent"] == 0.0


def test_remaining_usd_converts_to_max_total_tokens_at_dearest_rate():
    U.set_budget(2.0)
    U.record("a", "r1", "claude-sonnet-5-5", {"input_tokens": 1_000_000})  # spent 2 -> exhausted
    U.set_budget(10.0)  # fresh window, sonnet dearest rate 10/M
    assert U.max_total_tokens("claude-sonnet-5-5") == 1_000_000
    assert U.max_total_tokens("claude-sonnet-5-5", remaining_usd=1.0) == 100_000
    with pytest.raises(ValueError):
        U.max_total_tokens("no-such-model")


def test_cli_record_summary_budget(capsys, tmp_path):
    f = tmp_path / "res.json"
    f.write_text(json.dumps({"status": "ok", "usage": U_ONE}))
    assert main(["usage", "record", "--agent", "a", "--run", "r1", "--model", "claude-sonnet-5-5",
                 "--result", str(f)]) == 0
    assert main(["usage", "record", "--agent", "a", "--run", "r2", "--model", "claude-sonnet-5-5",
                 "--input", "1000000"]) == 0
    capsys.readouterr()
    assert main(["usage", "summary", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["a"]["usd"] == pytest.approx(5.2)
    assert main(["usage", "budget", "set", "--usd", "10"]) == 0
    assert main(["usage", "budget", "check"]) == 0
    assert main(["usage", "budget", "tokens", "--model", "claude-sonnet-5-5"]) == 0
    capsys.readouterr()
    U.record("a", "r3", "claude-sonnet-5-5", {"output_tokens": 1_000_000})
    assert main(["usage", "budget", "check"]) == 3
    assert main(["usage", "budget", "set", "--usd", "-1"]) == 2
