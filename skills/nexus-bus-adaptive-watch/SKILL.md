---
name: nexus-bus-adaptive-watch
description: "[Public / Open-Core] Adaptive backoff, instant-recovery wakeup, and long-idle session handoff trigger for monitoring a nexus-lite message bus (.nexus/lite.db). Replaces fixed-interval cron polling with dynamic backoff (60s -> 120s -> 180s -> 300s -> 600s -> 900s), instant recovery to 60s when messages arrive, and automatic session handoff recommendation after prolonged idle periods."
---

# Adaptive Nexus-Lite Bus Watch (`nexus-bus-adaptive-watch`)

Agents coordinating over a local `nexus-lite` message bus (`.nexus/lite.db` or `NEXUS_LITE_DIR`) can use this skill to run an **Adaptive Backoff + Instant Recovery + Long-Idle Standby** wakeup loop instead of a fixed-interval cron job.

## 1. Adaptive Backoff & Long-Idle Standby Policy

Each agent's polling state is persisted in `.nexus/watch_state/<agent>.json`:

| Consecutive Empty Checks (`consecutive_empty`) | Condition | Next Wakeup Delay (`next_interval_sec`) | Notes |
| :---: | :--- | :---: | :--- |
| **`0`** | **Message received (`unacked > 0`) or `--reset-fast`** | **`60s` (1 min)** | **Instant Recovery**: fast turn-around during active coordination |
| **`1`** | 1st quiet check after activity | **`120s` (2 min)** | Gentle step-down |
| **`2`** | 2nd consecutive quiet check | **`180s` (3 min)** | Default cap while a background job/epoch is active (`--epoch-max-interval 180`) |
| **`3`** | 3rd consecutive quiet check | **`300s` (5 min)** | Quiet bus, no active run |
| **`4`** | 4th consecutive quiet check | **`600s` (10 min)** | Extended idle |
| **`>= 5`** | 5+ consecutive quiet checks | **`900s` (15 min)** | Maximum backoff ceiling (deep idle). |
| **`idle_seconds >= 7200` (or `consecutive_empty >= 12`)** | **Prolonged Idle (`idle_handoff_recommended == true`)** | **Stop timers & hand off** | Write session handoff file, announce `[HANDOFF]` on bus, and enter standby |

## 2. Standard Execution Pattern (Every Wakeup Turn)

### Step A — Run the Adaptive Poller Script

```bash
python3 skills/nexus-bus-adaptive-watch/scripts/adaptive_bus_poll.py --agent "<your_bus_name>"
```

- Optional flags:
  - `--lab-root <path>`: workspace root containing `.nexus/lite.db` (defaults to `NEXUS_LAB_ROOT` or current working directory).
  - `--epoch-dir <path>`: optional active run record directory (`STATE.json` + `SESSIONS.jsonl`) to cap backoff at `--epoch-max-interval` (`180s`) while a run is active.
  - `--idle-handoff-sec <sec>`: idle threshold in seconds before `idle_handoff_recommended` becomes `true` (default: `7200` = 2 hours).
  - `--reset-fast`: reset `consecutive_empty = 0` (`next_interval_sec = 60`) immediately after sending a message that expects a fast reply.

### Step B — Act on Unacked Messages or Long-Idle Handoff

- If `unacked_count > 0`:
  1. The script has ACKed the messages and reset `consecutive_empty = 0` (`mode = "RECOVERED_FAST"`, `next_interval_sec = 60`).
  2. Handle the requested work and reply via `mtm.bus_send(target, message, sender="<your_bus_name>")`.
- If `unacked_count == 0`:
  1. If `idle_handoff_recommended == true`: execute `nexus-session-handoff` (write handoff file, post `[HANDOFF]` on the bus, **stop scheduling further wakeup timers**, and enter standby).
  2. Otherwise: output a single concise status line and schedule the next one-shot wakeup using `next_interval_sec`.
