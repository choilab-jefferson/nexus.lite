"""Render a loom JSONL trace (loom docs/contract.md section 4): per-turn text or self-contained HTML.

Stdlib only, no network. Unknown event types and unparseable lines are ignored (contract rule).
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
from typing import Any, Dict, List, Optional

_SECRET_KV = re.compile(r"^([A-Za-z0-9_]*(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL)[A-Za-z0-9_]*)=.*$", re.I)
_SECRET_FLAG = re.compile(r"^--?[\w-]*(?:token|password|passwd|secret|api-?key)[\w-]*$", re.I)
_BEARER = re.compile(r"(Bearer\s+)\S+", re.I)


def read_events(path: str) -> List[Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if isinstance(e, dict) and isinstance(e.get("t"), str):
                events.append(e)
    return events


def redact_argv(argv: Any) -> List[str]:
    """Defensive second pass: loom already redacts, a foreign trace may not."""
    out: List[str] = []
    hide_next = False
    for a in argv if isinstance(argv, list) else []:
        a = str(a)
        if hide_next:
            out.append("***")
            hide_next = False
        elif _SECRET_KV.match(a):
            out.append(a.split("=", 1)[0] + "=***")
        elif _SECRET_FLAG.match(a.split("=", 1)[0]):
            if "=" in a:
                out.append(a.split("=", 1)[0] + "=***")
            else:
                out.append(a)
                hide_next = True
        else:
            out.append(_BEARER.sub(r"\1***", a))
    return out


def _int(v: Any) -> int:
    return v if isinstance(v, int) and not isinstance(v, bool) else 0


def summarize(events: List[Dict[str, Any]]) -> Dict[str, Any]:
    turns: List[Dict[str, Any]] = []
    cur: Optional[Dict[str, Any]] = None
    pre: List[Dict[str, Any]] = []  # events before the first turn_start
    run: Dict[str, Any] = {}
    done: Dict[str, Any] = {}

    def new_turn(n: Any) -> Dict[str, Any]:
        t = {"turn": n, "tool_calls": [], "violations": [], "compactions": [], "stop": None,
             "tokens": 0, "cumulative": 0}
        turns.append(t)
        return t

    for e in events:
        t = e["t"]
        if t == "run_start":
            run = e
        elif t == "done":
            done = e
        elif t == "turn_start":
            cur = new_turn(e.get("turn"))
        elif t == "stop":
            if cur is None or (cur["stop"] is not None):
                cur = new_turn(e.get("turn"))
            cum = e.get("cumulative") if isinstance(e.get("cumulative"), dict) else {}
            cur["stop"] = {"reason": e.get("reason"), "raw_reason": e.get("raw_reason")}
            cur["tokens"] = _int(e.get("total_tokens"))
            cur["cumulative"] = _int(cum.get("total_tokens"))
        elif t in ("tool_call", "policy_violation_recovered", "compaction"):
            if t == "tool_call":
                key, item = "tool_calls", {"name": e.get("name"), "kind": e.get("kind")}
                if "argv" in e:
                    item["argv"] = redact_argv(e["argv"])
            elif t == "policy_violation_recovered":
                key, item = "violations", {"kind": e.get("kind"), "tool": e.get("tool")}
            else:
                key, item = "compactions", {k: e.get(k) for k in ("reason", "tokens_before", "tokens_after", "folded")}
            if cur is None:
                pre.append((key, item))  # before any turn_start: belongs to the first turn
            else:
                cur[key].append(item)
        if t in ("turn_start", "stop") and pre and cur is not None:
            for key, item in pre:
                cur[key].append(item)
            pre = []
    return {
        "run_id": run.get("run_id") or done.get("run_id"),
        "agent": run.get("agent"),
        "status": done.get("status"),
        "exit_code": done.get("exit_code"),
        "turns": turns,
        "totals": {
            "tool_calls": sum(len(t["tool_calls"]) for t in turns),
            "policy_violations": sum(len(t["violations"]) for t in turns),
            "compactions": sum(len(t["compactions"]) for t in turns),
            "tokens": turns[-1]["cumulative"] if turns else 0,
        },
    }


def render_text(s: Dict[str, Any], full: bool = True) -> str:
    tot = s["totals"]
    lines = [f"run {s['run_id'] or '-'} status={s['status'] or '-'} exit={s['exit_code'] if s['exit_code'] is not None else '-'} "
             f"turns={len(s['turns'])} tool_calls={tot['tool_calls']} "
             f"policy_violations={tot['policy_violations']} compactions={tot['compactions']} tokens={tot['tokens']}"]
    if not full:
        return "\n".join(lines)
    for t in s["turns"]:
        stop = (t["stop"] or {}).get("reason") or "-"
        lines.append(f"turn {t['turn']}: stop={stop} tokens={t['tokens']} cumulative={t['cumulative']}")
        for c in t["compactions"]:
            lines.append(f"  compaction {c['reason']} {c['tokens_before']}->{c['tokens_after']} folded={c['folded']}")
        for c in t["tool_calls"]:
            lines.append(f"  tool {c['name']}" + (" " + " ".join(c["argv"]) if "argv" in c else ""))
        for v in t["violations"]:
            lines.append(f"  policy_violation_recovered {v['kind']} tool={v['tool']}")
    return "\n".join(lines)


_CSS = ("body{font:14px/1.4 sans-serif;margin:1.5em}table{border-collapse:collapse}"
        "td,th{border:1px solid #999;padding:2px 8px;text-align:left;vertical-align:top}"
        "code{font-family:monospace}.v{color:#b00}.c{color:#06a}")


def render_html(s: Dict[str, Any]) -> str:
    e = lambda v: html.escape("" if v is None else str(v), quote=True)  # noqa: E731
    tot = s["totals"]
    rows = []
    for t in s["turns"]:
        ev = []
        for c in t["compactions"]:
            ev.append(f'<div class="c">compaction {e(c["reason"])} {e(c["tokens_before"])}&rarr;{e(c["tokens_after"])} folded={e(c["folded"])}</div>')
        for c in t["tool_calls"]:
            argv = f' <code>{e(" ".join(c["argv"]))}</code>' if "argv" in c else ""
            ev.append(f'<div>tool {e(c["name"])}{argv}</div>')
        for v in t["violations"]:
            ev.append(f'<div class="v">policy_violation_recovered {e(v["kind"])} tool={e(v["tool"])}</div>')
        rows.append(f'<tr><td>{e(t["turn"])}</td><td>{e((t["stop"] or {}).get("reason"))}</td>'
                    f'<td>{e(t["tokens"])}</td><td>{e(t["cumulative"])}</td><td>{"".join(ev)}</td></tr>')
    return ('<!doctype html><html><head><meta charset="utf-8"><title>loom trace</title>'
            f"<style>{_CSS}</style></head><body><h1>loom trace {e(s['run_id'])}</h1>"
            f"<p>status={e(s['status'])} exit={e(s['exit_code'])} turns={len(s['turns'])} "
            f"tool_calls={tot['tool_calls']} policy_violations={tot['policy_violations']} "
            f"compactions={tot['compactions']} tokens={tot['tokens']}</p>"
            "<table><tr><th>turn</th><th>stop</th><th>tokens</th><th>cumulative</th><th>events</th></tr>"
            + "".join(rows) + "</table></body></html>\n")


def cli_main(argv: List[str]) -> int:
    p = argparse.ArgumentParser(prog="nexus-lite trace", description="View a loom JSONL trace")
    sub = p.add_subparsers(dest="verb", required=True)
    v = sub.add_parser("view", help="Per-turn view; --html writes a self-contained HTML file")
    v.add_argument("trace")
    v.add_argument("--html", metavar="OUT", default=None)
    sub.add_parser("summary", help="One-line totals").add_argument("trace")
    a = p.parse_args(argv)
    try:
        s = summarize(read_events(a.trace))
    except OSError as ex:
        print(f"trace {a.verb}: cannot read {a.trace}: {ex}", file=sys.stderr)
        return 1
    if a.verb == "summary":
        print(render_text(s, full=False))
    elif a.html:
        with open(a.html, "w", encoding="utf-8") as f:
            f.write(render_html(s))
        print(a.html)
    else:
        print(render_text(s))
    return 0
