#!/usr/bin/env python3
"""Wake idle herdr agents when they have unread nexus-lite bus messages.

The bus never types into a terminal; herdr (https://herdr.dev) owns the panes. This bridge only reads the bus (it
never acks) and, when a target has unread messages and its herdr agent is idle, types one fixed line into that agent.
It never forwards message text: the agent reads its inbox itself.

  python3 herdr_bus_bridge.py --workspace agent-team --map reviewer=reviewer --map builder=builder [--dry-run]

--map TARGET=NAME pairs a bus target with a herdr agent name (from `herdr agent start NAME ...`) or, for agents
herdr does not name, the label of the pane that runs it.
"""
import argparse
import json
import re
import subprocess
import time

NUDGE = "[bridge] You have unread bus messages for {t}. Read them with: nexus-lite bus read --target {t} --unacked --full"


def sh(*args):
    return subprocess.run(args, capture_output=True, text=True, timeout=20, check=True).stdout


def unread(target):
    """Highest unread seq and count, from `nexus-lite bus read --unacked` (read-only)."""
    seqs = [int(m) for m in re.findall(r"\bseq=(\d+)", sh("nexus-lite", "bus", "read", "--target", target, "--unacked"))]
    return (max(seqs), len(seqs)) if seqs else (0, 0)


def ready_agents(workspace):
    """name or pane label -> (pane id, has a herdr agent name), for idle/done agents in `workspace`."""
    ws = {w["workspace_id"] for w in json.loads(sh("herdr", "workspace", "list"))["result"]["workspaces"]
          if w.get("label") == workspace}
    labels = {p["pane_id"]: p.get("label") for p in json.loads(sh("herdr", "pane", "list"))["result"]["panes"]
              if p.get("workspace_id") in ws}
    out = {}
    for a in json.loads(sh("herdr", "agent", "list"))["result"]["agents"]:
        if a["pane_id"] in labels and a.get("agent_status") in ("idle", "done"):
            if a.get("name"):
                out[a["name"]] = (a["pane_id"], True)
            if labels[a["pane_id"]]:
                out.setdefault(labels[a["pane_id"]], (a["pane_id"], False))
    return out


def nudge(name, pane, named, text):
    quiet = {"timeout": 20, "stdout": subprocess.DEVNULL}
    if named:  # herdr submits text + Enter for a recognized agent
        subprocess.run(["herdr", "agent", "prompt", name, text], **quiet)
    else:
        subprocess.run(["herdr", "pane", "send-text", pane, text], **quiet)
        subprocess.run(["herdr", "pane", "send-keys", pane, "Enter"], **quiet)


def tick(a, targets, first_seen, nudged):
    ready = ready_agents(a.workspace)
    for target, name in targets.items():
        top, n = unread(target)
        if n == 0:
            first_seen.pop(target, None)
            continue
        if first_seen.get(target, (None,))[0] != top:
            first_seen[target] = (top, time.time())  # a newer message restarts the grace period
        if time.time() - first_seen[target][1] < a.grace or nudged.get(target, 0) >= top:
            continue
        if name in ready:
            pane, named = ready[name]
            print(f"{target}: {n} unread, agent {name} ({pane}) idle -> nudge", flush=True)
            if not a.dry_run:
                nudge(name, pane, named, NUDGE.format(t=target))
            nudged[target] = top


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workspace", required=True)
    ap.add_argument("--map", action="append", required=True, help="TARGET=NAME")
    ap.add_argument("--grace", type=float, default=20, help="seconds to let the agent's own waiter react first")
    ap.add_argument("--poll", type=float, default=5)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--once", action="store_true")
    a = ap.parse_args()
    targets = dict(m.split("=", 1) for m in a.map)
    first_seen, nudged = {}, {}
    while True:
        try:
            tick(a, targets, first_seen, nudged)
        except (subprocess.SubprocessError, OSError, ValueError, KeyError) as e:  # herdr restarting, bus busy, ...
            print(f"tick failed: {e!r}", flush=True)
        if a.once:
            return
        time.sleep(a.poll)


if __name__ == "__main__":
    main()
