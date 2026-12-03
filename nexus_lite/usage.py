"""
nexus_lite.usage - USD pricing and a budget rollup for loom runs (files + store, no daemon).

loom reports tokens per run (`loom.result` / `done` `usage`); nothing there prices them. This module keeps a
user-editable price table file (`<workspace>/prices.json`, versioned), records each run's usage with its USD cost
in the workspace store (`store_kv`, keys `usage:rec:*`), rolls it up per agent / run / day, and holds one USD budget
that the next turn checks (`check_budget`) or converts to `--max-total-tokens` (`max_total_tokens`).
A global cross-user ceiling is not here (that is nexus.code).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from . import _db
from .store import SqliteStore

PRICE_VERSION = 1
REC = "usage:rec:"
BUDGET = "usage:budget"
KINDS = ("input", "output", "cache_read", "cache_write")
# usage-dict key aliases -> kind. `reasoning_tokens` is deliberately absent: loom reports it as an informational
# SUBSET already counted in `completion_tokens` (loom pkg/engine/engine.go), so adding it would double-bill.
_ALIASES = {
    "input": ("input_tokens", "prompt_tokens"),
    "output": ("output_tokens", "completion_tokens"),
    "cache_read": ("cache_read_tokens", "cache_read_input_tokens", "cached_tokens"),
    "cache_write": ("cache_write_tokens", "cache_creation_input_tokens", "cache_creation_tokens"),
}

DEFAULT_PRICES: Dict[str, Any] = {
    "version": PRICE_VERSION,
    "currency": "USD",
    "per": "1M tokens",
    "needs_owner_review": True,
    "note": "Prices copied from loom's table; the owner must review and edit them before relying on any USD figure.",
    # USD per 1M tokens, as in loom bench/run.py (sourced from litellm model_prices_and_context_window_backup.json).
    # Models loom does not price (opus, gemini, ...) are left out on purpose: add them to prices.json with a source.
    "models": {
        "claude-haiku-5-5": {"input": 0.10, "output": 0.50, "cache_read": 0.01, "cache_write": 0.125},
        "claude-sonnet-5-5": {"input": 2.00, "output": 10.00, "cache_read": 0.10, "cache_write": 2.50},
    },
}


class BudgetExhausted(RuntimeError):
    """The USD budget is spent: the next turn must not start."""


def prices_path() -> Path:
    return _db.get_workspace() / "prices.json"


def init_prices(force: bool = False) -> Path:
    """Write the default price table (kept if the file exists, unless force)."""
    p = prices_path()
    if force or not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(DEFAULT_PRICES, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, p)
    return p


def load_prices() -> Dict[str, Any]:
    """The user's price file if present, else the shipped default."""
    p = prices_path()
    if not p.exists():
        return DEFAULT_PRICES
    t = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(t, dict) or not isinstance(t.get("models"), dict):
        raise ValueError(f"{p}: not a price table (need an object with 'models')")
    if t.get("version") != PRICE_VERSION:
        raise ValueError(f"{p}: price table version {t.get('version')!r}, expected {PRICE_VERSION}")
    return t


def tokens_of(usage: Optional[dict]) -> Dict[str, int]:
    """Normalize a loom usage dict to {input, output, cache_read, cache_write} token counts."""
    usage = usage or {}
    out = {k: 0 for k in KINDS}
    for kind, names in _ALIASES.items():
        for n in names:
            v = usage.get(n)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                out[kind] += int(v)
    return out


def cost_usd(model: Optional[str], tokens: Dict[str, int], table: Optional[dict] = None) -> Optional[float]:
    """USD for these tokens, or None when the model has no price."""
    row = ((table or load_prices())["models"]).get(model or "")
    if not isinstance(row, dict):
        return None
    return sum(tokens.get(k, 0) * float(row.get(k, 0.0)) for k in KINDS) / 1e6


def _store() -> SqliteStore:
    return SqliteStore()


def record(agent: str, run: str, model: Optional[str], usage: Optional[dict], *, ts: Optional[float] = None) -> dict:
    """Store one run's usage and USD. `usage` is the loom usage dict. Returns the record (usd None = model unpriced)."""
    ts = time.time() if ts is None else ts
    tk = tokens_of(usage)
    rec = {"agent": agent, "run": run, "model": model, "ts": ts, "day": time.strftime("%Y-%m-%d", time.gmtime(ts)),
           "tokens": tk, "usd": cost_usd(model, tk)}
    st = _store()
    n = 0
    while not st.set(f"{REC}{int(ts * 1e6):020d}:{n}", json.dumps(rec), nx=True):
        n += 1
    return rec


def record_once(key: str, agent: str, run: str, model: Optional[str], usage: Optional[dict]) -> Optional[dict]:
    """`record` once per `key`: an atomic set-if-absent claim, released again when recording fails."""
    st = _store()
    if not st.set(key, "1", nx=True):
        return None
    try:
        return record(agent, run, model, usage)
    except Exception:
        st.delete(key)
        raise


def records() -> List[dict]:
    return [json.loads(v) for _, v in _store().rows(REC)]


def summary(by: str = "agent", since: Optional[float] = None) -> Dict[str, dict]:
    """Rollup keyed by agent|run|day|model: runs, tokens per kind, usd (priced runs only), unpriced run count."""
    if by not in ("agent", "run", "day", "model"):
        raise ValueError("by must be agent, run, day or model")
    out: Dict[str, dict] = {}
    for r in records():
        if since is not None and r["ts"] < since:
            continue
        g = out.setdefault(str(r[by]), {"runs": 0, "tokens": {k: 0 for k in KINDS}, "usd": 0.0, "unpriced": 0})
        g["runs"] += 1
        for k in KINDS:
            g["tokens"][k] += r["tokens"].get(k, 0)
        if r["usd"] is None:
            g["unpriced"] += 1
        else:
            g["usd"] += r["usd"]
    return out


def set_budget(usd: float) -> dict:
    """Hold a USD budget; spending counts from now (a new budget starts a new window)."""
    if usd < 0:
        raise ValueError("budget must be >= 0")
    b = {"usd": float(usd), "since": time.time()}
    _store().set(BUDGET, json.dumps(b))
    return b


def budget_state() -> Optional[dict]:
    raw = _store().get(BUDGET)
    if raw is None:
        return None
    b = json.loads(raw)
    groups = summary("agent", since=b["since"]).values()
    spent = sum(g["usd"] for g in groups)
    return {**b, "spent": spent, "remaining": b["usd"] - spent, "unpriced": sum(g["unpriced"] for g in groups)}


def check_budget() -> Optional[float]:
    """Call before a turn: raises BudgetExhausted when the budget is spent; returns remaining USD (None = no budget)."""
    s = budget_state()
    if s is None:
        return None
    if s["unpriced"]:
        print(f"nexus-lite usage: warning: {s['unpriced']} run(s) in this budget window have no price and count as "
              "0 USD; add the model to prices.json", file=sys.stderr)
    if s["remaining"] <= 0:
        raise BudgetExhausted(f"USD budget spent: {s['spent']:.4f} of {s['usd']:.4f}")
    return s["remaining"]


def max_total_tokens(model: str, remaining_usd: Optional[float] = None) -> Optional[int]:
    """Remaining USD -> a `--max-total-tokens` value, priced at the model's dearest rate so the cap can not overspend.
    None when there is no budget; raises BudgetExhausted when spent, ValueError when the model has no price."""
    rem = check_budget() if remaining_usd is None else remaining_usd
    if rem is None:
        return None
    row = load_prices()["models"].get(model)
    if not isinstance(row, dict):
        raise ValueError(f"no price for model {model!r}")
    rate = max(float(row.get(k, 0.0)) for k in KINDS)
    if rate <= 0:
        raise ValueError(f"model {model!r} has no positive price")
    return max(int(rem / rate * 1e6), 0)


def cli_main(argv: Sequence[str]) -> int:
    """`nexus-lite usage ...`; argv excludes the leading 'usage'. Exit 0 ok, 2 refusal, 3 budget exhausted."""
    p = argparse.ArgumentParser(prog="nexus-lite usage", description=(
        "USD pricing and budget rollup for loom runs. Prices: <workspace>/prices.json (edit it; defaults are "
        "copied from loom and need owner review)."))
    sub = p.add_subparsers(dest="cmd", required=True)
    pr = sub.add_parser("prices", help="show the price table (--init writes the default file)")
    pr.add_argument("--init", action="store_true")
    pr.add_argument("--force", action="store_true", help="with --init: overwrite an existing file")
    r = sub.add_parser("record", help="record one run's usage (from --result JSON or --input/--output/... counts)")
    r.add_argument("--agent", required=True)
    r.add_argument("--run", required=True)
    r.add_argument("--model", required=True)
    r.add_argument("--result", metavar="FILE", help="JSON file with a 'usage' object (loom result / done data); - = stdin")
    for k in KINDS:
        r.add_argument(f"--{k.replace('_', '-')}", dest=k, type=int, default=0)
    s = sub.add_parser("summary", help="rollup per agent, run, day or model")
    s.add_argument("--by", default="agent", choices=("agent", "run", "day", "model"))
    s.add_argument("--json", action="store_true")
    b = sub.add_parser("budget", help="set | show | check | tokens")
    bs = b.add_subparsers(dest="bcmd", required=True)
    bset = bs.add_parser("set")
    bset.add_argument("--usd", type=float, required=True)
    bs.add_parser("show")
    bs.add_parser("check", help="exit 3 when the budget is spent")
    bt = bs.add_parser("tokens", help="remaining USD as a --max-total-tokens value")
    bt.add_argument("--model", required=True)
    a = p.parse_args(list(argv))
    try:
        if a.cmd == "prices":
            if a.init:
                print(f"wrote {init_prices(a.force)}")
            print(json.dumps(load_prices(), indent=2))
        elif a.cmd == "record":
            if a.result:
                d = json.loads(sys.stdin.read() if a.result == "-" else Path(a.result).read_text(encoding="utf-8"))
                usage = d.get("usage") if isinstance(d, dict) and isinstance(d.get("usage"), dict) else d
            else:
                usage = {f"{k}_tokens": getattr(a, k) for k in KINDS}
            print(json.dumps(record(a.agent, a.run, a.model, usage)))
        elif a.cmd == "summary":
            sm = summary(a.by)
            if a.json:
                print(json.dumps(sm))
            else:
                for k, g in sm.items():
                    print(f"{k}\truns={g['runs']}\tusd={g['usd']:.4f}\tunpriced={g['unpriced']}\t"
                          + " ".join(f"{t}={n}" for t, n in g["tokens"].items()))
        elif a.bcmd == "set":
            print(json.dumps(set_budget(a.usd)))
        elif a.bcmd == "show":
            print(json.dumps(budget_state()))
        elif a.bcmd == "check":
            print(f"remaining_usd={check_budget()}")
        else:
            print(max_total_tokens(a.model))
    except BudgetExhausted as e:
        print(f"nexus-lite usage: {e}", file=sys.stderr)
        return 3
    except (ValueError, OSError) as e:
        print(f"nexus-lite usage: {e}", file=sys.stderr)
        return 2
    return 0
