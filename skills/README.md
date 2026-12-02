# nexus-lite Skills (Tier-1 Public / Open-Core)

Five skills ship with `nexus-lite` as the public, Open-Core agent skill set. They are
agent-runtime neutral: each is a `SKILL.md` plus optional stdlib-only helper scripts.

| Skill | Purpose |
| :--- | :--- |
| `nexus-agent-team` | Coordinate a team of agents over the nexus-lite bus (roles, plans, reports, delegation). |
| `nexus-bus-adaptive-watch` | Adaptive-backoff wakeup loop for the bus (60s -> 900s), instant recovery on new messages, long-idle handoff trigger. |
| `nexus-session-handoff` | Write a handoff file and post `[HANDOFF]` so another session can resume cleanly. |
| `nexus-detached-jobs` | Run long jobs detached, log to files, and inspect results afterwards. |
| `nexus-colab` | Bootstrap the same kernel on Google Colab (tunnel/SSH/standalone). |

## Public-release guarantee

- Zero internal hostnames, internal paths, or organization-specific identifiers.
- 100% Python standard library: helpers import only stdlib and `nexus_lite`.
- Safe to publish unchanged on the public mirror.

## How the skills relate

- `nexus-agent-team` <-> `nexus-bus-adaptive-watch` <-> `nexus-session-handoff`:
  team agents watch the bus with adaptive backoff; prolonged idle (`idle_handoff_recommended`)
  hands control to `nexus-session-handoff`.
- `nexus-detached-jobs`: the execution primitive for any long job, local or remote.
- `nexus-colab`: zero-preinstall kernel shipping to Google Colab.

## Deployment

- **Workspace**: place or symlink skills under `.agents/skills/` in the workspace; agents discover them there.
- **Installed**: `nexus install` copies them into provider config directories via `sync-to-config.sh`.
