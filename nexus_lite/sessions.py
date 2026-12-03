"""Named loom sessions: a file registry in the workspace lite store (no daemon).

One directory per session: ``<ws>/sessions/NAME/`` holding ``session.json`` (the record) and ``context.json`` (the
``loom.context.v1`` file chained through ``--context-in/--context-out``). Traces go to ``trace-N.jsonl`` beside them.
Verbs: ``new | list | show | continue [NAME|--latest] | fork NAME NEW``. Any agent can read the files.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from ._db import get_workspace
from .artifacts import mkdir_private, replace_private

_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def sessions_dir() -> Path:
    return get_workspace() / "sessions"


def _dir(name: str) -> Path:
    if not _NAME.match(name):
        raise ValueError(f"invalid session name {name!r} (use letters, digits, . _ -; max 64)")
    return sessions_dir() / name


def _save(rec: Dict[str, Any]) -> None:
    replace_private(_dir(rec["name"]) / "session.json", json.dumps(rec, indent=2, sort_keys=True) + "\n")


def load(name: str) -> Dict[str, Any]:
    p = _dir(name) / "session.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise KeyError(f"no such session: {name}") from None


def list_sessions() -> List[Dict[str, Any]]:
    """All records, most recently updated first."""
    out = []
    for p in sessions_dir().glob("*/session.json"):
        try:
            out.append(json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return sorted(out, key=lambda r: (r.get("updated", 0), r.get("name", "")), reverse=True)


def latest() -> Dict[str, Any]:
    recs = list_sessions()
    if not recs:
        raise KeyError("no sessions")
    return recs[0]


def new(name: str, workspace: Optional[str] = None, context: Optional[str] = None,
        parent: Optional[str] = None) -> Dict[str, Any]:
    """Create a session. `context` seeds the context file (copied); none = the first turn starts without."""
    d = _dir(name)
    if (d / "session.json").exists():
        raise FileExistsError(f"session exists: {name}")
    mkdir_private(d)
    ctx = d / "context.json"
    if context:
        shutil.copyfile(context, ctx)
    now = time.time()
    rec = {"name": name, "workspace": str(Path(workspace).resolve()) if workspace else None,
           "context": str(ctx), "trace": None, "status": "new", "usage": None, "turns": 0,
           "parent": parent, "created": now, "updated": now}
    _save(rec)
    return rec


def fork(name: str, new_name: str) -> Dict[str, Any]:
    """Copy the context file into a new session; the parent is not touched."""
    src = load(name)
    child = new(new_name, workspace=src.get("workspace"), parent=name)
    if Path(src["context"]).exists():
        shutil.copyfile(src["context"], child["context"])
    return child


def continue_(name: str, prompt: str, adapter=None, **opts) -> Dict[str, Any]:
    """One turn on the session's context. Only a successful call that wrote its context file promotes it."""
    from .loom import LoomAdapter
    rec = load(name)
    d = _dir(name)
    ctx, out = d / "context.json", d / "context.next.json"
    out.unlink(missing_ok=True)
    trace = d / f"trace-{rec['turns'] + 1}.jsonl"
    args = (["--context-in", str(ctx)] if ctx.exists() else []) + ["--context-out", str(out)]
    res = (adapter or LoomAdapter()).run_prompt(
        prompt, workspace=opts.get("workspace") or rec.get("workspace"), provider=opts.get("provider"),
        model=opts.get("model"), max_turns=opts.get("max_turns"), trace_path=str(trace), extra_args=args)
    if res.ok and out.exists():
        out.replace(ctx)
    else:
        out.unlink(missing_ok=True)
    usage = res.result.get("usage") if isinstance(res.result, dict) else None
    rec.update(status=res.status, trace=str(trace), usage=usage if usage is not None else rec.get("usage"),
               turns=rec["turns"] + 1, updated=time.time())
    _save(rec)
    rec["_result"] = res
    return rec


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="nexus-lite session", description="Named loom sessions (file registry).")
    sub = p.add_subparsers(dest="verb", required=True)
    n = sub.add_parser("new", help="Create a session")
    n.add_argument("name")
    n.add_argument("--workspace", default=None, help="loom --workspace for its turns")
    n.add_argument("--context", default=None, metavar="PATH", help="seed context file (copied)")
    sub.add_parser("list", help="List sessions, newest first").add_argument("--json", action="store_true")
    s = sub.add_parser("show", help="Print one record as JSON")
    s.add_argument("name")
    c = sub.add_parser("continue", help="Run one turn on a session")
    c.add_argument("name", nargs="?")
    c.add_argument("--latest", action="store_true", help="the most recently updated session")
    c.add_argument("-p", "--prompt", required=True)
    for f in ("provider", "model", "workspace"):
        c.add_argument(f"--{f}", default=None)
    c.add_argument("--max-turns", type=int, default=None)
    f = sub.add_parser("fork", help="Copy a session's context into a new session")
    f.add_argument("name")
    f.add_argument("new_name")
    return p


def cli_main(argv: Sequence[str]) -> int:
    a = _parser().parse_args(list(argv))
    try:
        if a.verb == "new":
            print(json.dumps(new(a.name, a.workspace, a.context), indent=2))
        elif a.verb == "list":
            recs = list_sessions()
            if a.json:
                print(json.dumps(recs, indent=2))
            for r in ([] if a.json else recs):
                print(f"{r['name']}\t{r['status']}\tturns={r['turns']}\tparent={r.get('parent') or '-'}")
        elif a.verb == "show":
            print(json.dumps(load(a.name), indent=2))
        elif a.verb == "fork":
            print(json.dumps(fork(a.name, a.new_name), indent=2))
        elif a.verb == "continue":
            if bool(a.name) == bool(a.latest):
                print("session continue: give NAME or --latest (not both)", file=sys.stderr)
                return 2
            name = latest()["name"] if a.latest else a.name
            rec = continue_(name, a.prompt, provider=a.provider, model=a.model, workspace=a.workspace,
                            max_turns=a.max_turns)
            res = rec.pop("_result")
            if res.stderr:
                sys.stderr.write(res.stderr)
            print(json.dumps(res.result) if res.result is not None else res.stdout.rstrip())
            return 0 if res.ok else 1
    except (KeyError, ValueError, OSError) as e:
        print(f"session {a.verb}: {e}", file=sys.stderr)
        return 1
    return 0
