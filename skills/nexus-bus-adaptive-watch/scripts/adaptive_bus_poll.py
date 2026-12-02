#!/usr/bin/env python3
"""Adaptive backoff & instant-recovery bus poller for nexus-lite bus agents.

Usage (single poll + compute next DurationSeconds for `schedule` tool):
    python3 adaptive_bus_poll.py --agent builder --epoch-dir .harness/project/e001

Usage (reset to fast interval manually, e.g. after sending a message expecting a reply):
    python3 adaptive_bus_poll.py --agent builder --reset-fast
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

DEFAULT_LAB_ROOT = os.environ.get("NEXUS_LAB_ROOT", os.getcwd())
DEFAULT_LADDER = [60, 120, 180, 300, 600, 900]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_state(state_path: Path, agent: str) -> Dict[str, Any]:
    if state_path.is_file():
        try:
            return json.loads(state_path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "agent": agent,
        "consecutive_empty": 0,
        "current_interval_sec": DEFAULT_LADDER[0],
        "last_seq_seen": 0,
        "last_message_at": None,
        "last_checked_at": None,
        "last_epoch_session_count": 0,
    }


def save_state(state_path: Path, state: Dict[str, Any]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(state_path)


def check_epoch_progress(epoch_dir: Optional[str]) -> Dict[str, Any]:
    if not epoch_dir or not os.path.isdir(epoch_dir):
        return {"active": False}
    state_file = os.path.join(epoch_dir, "STATE.json")
    phase = None
    if os.path.isfile(state_file):
        try:
            with open(state_file, encoding="utf-8") as f:
                phase = json.load(f).get("phase")
        except Exception:
            pass
    sessions_file = os.path.join(epoch_dir, "SESSIONS.jsonl")
    completed_sessions: List[Dict[str, Any]] = []
    if os.path.isfile(sessions_file):
        with open(sessions_file, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    d = json.loads(line)
                    completed_sessions.append({
                        "session_id": d.get("session_id"),
                        "status": d.get("status"),
                        "wakes": len(d.get("wakes") or []),
                        "extensions": len(d.get("extensions") or []),
                        "turn_error_flags_ignored": d.get("turn_error_flags_ignored", 0),
                    })
    session_dirs = [os.path.basename(p) for p in sorted(glob.glob(os.path.join(epoch_dir, "sessions", "*")))]
    running_sessions = [s for s in session_dirs if s not in {c["session_id"] for c in completed_sessions}]
    active = phase not in ("audited", "failed", "refused", None) or bool(running_sessions)
    return {
        "active": active,
        "phase": phase,
        "completed_count": len(completed_sessions),
        "last_completed": completed_sessions[-1] if completed_sessions else None,
        "running_sessions": running_sessions,
    }


def compute_next_interval(
    consecutive_empty: int,
    ladder: List[int],
    epoch_active: bool,
    epoch_max_interval: int,
) -> int:
    idx = min(max(0, consecutive_empty), len(ladder) - 1)
    interval = ladder[idx]
    if epoch_active and epoch_max_interval > 0:
        interval = min(interval, epoch_max_interval)
    return interval


def main() -> int:
    ap = argparse.ArgumentParser(description="Adaptive bus poller with exponential/step backoff and instant recovery.")
    ap.add_argument("--agent", required=True, help="Bus target identity (e.g., mac-agent-nexus.research, claude-code, claude-cowork, agy-cli)")
    ap.add_argument("--lab-root", default=os.environ.get("NEXUS_LAB_ROOT", DEFAULT_LAB_ROOT))
    ap.add_argument("--ladder", default="60,120,180,300,600,900", help="Comma-separated backoff seconds for consecutive_empty=0,1,2,...")
    ap.add_argument("--epoch-dir", default=None, help="Optional path to active .harness/<project>/<epoch> directory")
    ap.add_argument("--epoch-max-interval", type=int, default=180, help="Cap polling interval (seconds) while an epoch is actively running (0 = no cap)")
    ap.add_argument("--idle-handoff-sec", type=int, default=7200, help="Recommend session handoff + standby after this many seconds of pure idle polling without work (default: 7200 = 2h)")
    ap.add_argument("--recent-limit", type=int, default=15, help="Number of recent global bus messages to inspect above last_seq_seen")
    ap.add_argument("--no-ack", action="store_true", help="Do not ACK unacked messages (peek only)")
    ap.add_argument("--reset-fast", action="store_true", help="Reset consecutive_empty=0 for fast follow-up polling")
    args = ap.parse_args()

    lab_root = Path(args.lab_root)
    nexus_dir = lab_root / ".nexus"
    lite_pkg = lab_root / "nexus" / "lite"
    os.environ["NEXUS_LITE_DIR"] = str(nexus_dir)
    if str(lite_pkg) not in sys.path:
        sys.path.insert(0, str(lite_pkg))

    from nexus_lite.memory import mtm  # type: ignore

    ladder = [int(x.strip()) for x in args.ladder.split(",") if x.strip()]
    if not ladder:
        ladder = list(DEFAULT_LADDER)

    state_path = nexus_dir / "watch_state" / f"{args.agent}.json"
    state = load_state(state_path, args.agent)

    # 1. Read all unacked messages addressed to this agent (looping until empty)
    unacked: List[Dict[str, Any]] = []
    while True:
        batch = mtm.bus_read(target=args.agent, unacked=True, limit=50)
        if not batch:
            break
        unacked.extend(batch)
        if not args.no_ack:
            for m in batch:
                mtm.bus_ack(args.agent, m["seq"])
        else:
            break

    # 2. Read recent broadcast/peer messages above last_seq_seen
    last_seq = int(state.get("last_seq_seen") or 0)
    recent_all = mtm.bus_read(limit=args.recent_limit)
    recent_new = [m for m in recent_all if int(m.get("seq") or 0) > last_seq]
    max_seq = max([last_seq] + [int(m.get("seq") or 0) for m in recent_all] + [int(m.get("seq") or 0) for m in unacked])

    # 3. Check optional epoch progress
    ep_info = check_epoch_progress(args.epoch_dir)
    epoch_progressed = False
    if ep_info.get("active"):
        prev_cnt = int(state.get("last_epoch_session_count") or 0)
        cur_cnt = int(ep_info.get("completed_count") or 0)
        if cur_cnt > prev_cnt:
            epoch_progressed = True
        state["last_epoch_session_count"] = cur_cnt

    # 4. Update adaptive backoff / recovery state & long-idle handoff tracking
    now_iso = utc_now_iso()
    now_ts = time.time()
    if args.reset_fast or len(unacked) > 0:
        state["consecutive_empty"] = 0
        state["last_active_ts"] = now_ts
        state["last_active_at"] = now_iso
        if len(unacked) > 0:
            state["last_message_at"] = now_iso
        mode = "RECOVERED_FAST"
    else:
        state["consecutive_empty"] = int(state.get("consecutive_empty") or 0) + 1
        if ep_info.get("active"):
            state["last_active_ts"] = now_ts
            state["last_active_at"] = now_iso
        elif not state.get("last_active_ts"):
            state["last_active_ts"] = now_ts
            state["last_active_at"] = now_iso
        mode = "BACKOFF"

    idle_seconds = max(0.0, round(now_ts - float(state.get("last_active_ts") or now_ts), 1))
    idle_handoff_recommended = bool(
        not ep_info.get("active")
        and len(unacked) == 0
        and args.idle_handoff_sec > 0
        and (idle_seconds >= args.idle_handoff_sec or int(state.get("consecutive_empty") or 0) >= 12)
    )

    next_interval = compute_next_interval(
        consecutive_empty=state["consecutive_empty"],
        ladder=ladder,
        epoch_active=bool(ep_info.get("active")),
        epoch_max_interval=args.epoch_max_interval,
    )

    state["current_interval_sec"] = next_interval
    state["last_seq_seen"] = max_seq
    state["last_checked_at"] = now_iso
    save_state(state_path, state)

    out = {
        "agent": args.agent,
        "mode": mode,
        "consecutive_empty": state["consecutive_empty"],
        "idle_seconds": idle_seconds,
        "idle_handoff_recommended": idle_handoff_recommended,
        "next_interval_sec": next_interval,
        "ladder_sec": ladder,
        "unacked_count": len(unacked),
        "unacked": [
            {
                "seq": m.get("seq"),
                "sender": m.get("sender"),
                "target": m.get("target"),
                "summary": m.get("summary"),
                "content": m.get("content"),
            }
            for m in unacked
        ],
        "recent_new_count": len(recent_new),
        "recent_new": [
            {
                "seq": m.get("seq"),
                "sender": m.get("sender"),
                "target": m.get("target"),
                "summary": m.get("summary"),
                "content": m.get("content"),
            }
            for m in recent_new
        ],
        "epoch": ep_info,
        "epoch_progressed": epoch_progressed,
        "state_file": str(state_path),
    }
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
