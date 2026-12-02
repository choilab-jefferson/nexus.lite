#!/bin/bash
# macOS smoke test for the nexus-lite job engine (also runs on Linux). Needs only python3 >= 3.10 (stdlib), ps and
# sleep; no sudo, no installs. bash 3.2 compatible (the macOS default bash).
#
#   bash scripts/macos_job_smoke.sh            # from a nexus.lite checkout
#   PYTHON=/path/to/python3 bash scripts/macos_job_smoke.sh
#   NEXUS_LITE="nexus-lite" bash scripts/macos_job_smoke.sh     # use an installed CLI instead of the checkout
#
# Prints one PASS/FAIL line per check and exits 1 if any check failed. Everything lives in a temp directory that is
# removed at the end; every process the script started is stopped.

PYTHON="${PYTHON:-python3}"
HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
T="$(mktemp -d "${TMPDIR:-/tmp}/nl-smoke.XXXXXX")" || { echo "FAIL cannot create a temp dir"; exit 1; }
JROOT="$T/jobs"
FAILS=0

nl() {
    if [ -n "${NEXUS_LITE:-}" ]; then
        $NEXUS_LITE job --root "$JROOT" "$@"
    else
        PYTHONPATH="$REPO${PYTHONPATH:+:$PYTHONPATH}" "$PYTHON" -m nexus_lite job --root "$JROOT" "$@"
    fi
}
pass() { echo "PASS $1"; }
fail() { echo "FAIL $1"; FAILS=$((FAILS + 1)); }
alive() { # a live, non-zombie process
    kill -0 "$1" 2>/dev/null || return 1
    case "$(ps -o stat= -p "$1" 2>/dev/null)" in Z*) return 1 ;; esac
    return 0
}
gone() { # gone PID: wait up to 10 s for the process to disappear
    local i=0
    while [ $i -lt 100 ]; do
        alive "$1" || return 0
        sleep 0.1
        i=$((i + 1))
    done
    return 1
}
wait_file() { # wait_file FILE: up to 15 s for a non-empty file
    local i=0
    while [ $i -lt 150 ]; do
        [ -s "$1" ] && return 0
        sleep 0.1
        i=$((i + 1))
    done
    return 1
}
cleanup() {
    for n in tree surv par1 par2 par3 par4 mem; do
        nl stop "$n" >/dev/null 2>&1
    done
    for f in "$T"/*.pid; do
        [ -f "$f" ] && kill -9 "$(cat "$f")" 2>/dev/null
    done
    rm -rf "$T"
}
trap cleanup EXIT

echo "nexus-lite job smoke test: $(uname -s) $(uname -r), $("$PYTHON" -V 2>&1), temp dir $T"

if ! "$PYTHON" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
    fail "python >= 3.10 needed (set PYTHON=/path/to/python3)"
    exit 1
fi
pass "python >= 3.10"

# ---- 1. a job that spawns children: one in its group, one in its own session (escapes killpg)
cat >"$T/parent.py" <<EOF
import os, subprocess, sys, time
a = subprocess.Popen(["sleep", "300"])                          # same process group
b = subprocess.Popen(["sleep", "300"], start_new_session=True)  # own session: not reached by killpg
open(os.path.join(r"$T", "child_a.pid"), "w").write(str(a.pid))
open(os.path.join(r"$T", "child_b.pid"), "w").write(str(b.pid))
print("parent started", flush=True)
time.sleep(300)
EOF
START_OUT="$(nl start tree --cwd "$T" -- "$PYTHON" "$T/parent.py" 2>&1)"
echo "     start: $START_OUT"
case "$START_OUT" in *RUNNING*) pass "start returns with the job RUNNING" ;; *) fail "start returns with the job RUNNING" ;; esac
wait_file "$T/child_a.pid" && wait_file "$T/child_b.pid" && pass "job spawned its children" || fail "job spawned its children"
CA="$(cat "$T/child_a.pid" 2>/dev/null)"
CB="$(cat "$T/child_b.pid" 2>/dev/null)"
echo "$CA" >"$T/a.pid"
echo "$CB" >"$T/b.pid"

STATUS_LINE="$(nl status tree 2>&1)"
echo "     status: $STATUS_LINE"
case "$STATUS_LINE" in *" RUNNING"*) pass "status says RUNNING" ;; *) fail "status says RUNNING" ;; esac
TAIL_OUT="$(nl tail tree 5 2>&1)"
case "$TAIL_OUT" in *"parent started"*) pass "tail prints the log" ;; *) fail "tail prints the log (got: $TAIL_OUT)" ;; esac
JPID="$(cat "$JROOT/tree/pid" 2>/dev/null)"
[ -n "$JPID" ] && alive "$JPID" && pass "recorded pid is alive" || fail "recorded pid is alive"
[ -s "$JROOT/tree/pidstart" ] && [ -s "$JROOT/tree/boot_id" ] && pass "start time and boot id recorded" || fail "start time and boot id recorded"

STOP_OUT="$(nl stop tree 2>&1)"
echo "     stop: $STOP_OUT"
gone "$JPID" && pass "stop ended the job" || fail "stop ended the job"
gone "$CA" && pass "stop ended the child in the job's group" || fail "stop ended the child in the job's group"
if [ "$(uname -s)" = "Darwin" ]; then
    gone "$CB" && pass "stop ended the child that left the group (own session)" || fail "stop ended the child that left the group (own session)"
else
    echo "SKIP stop of a child in its own session (only the macOS engine sweeps the ps process tree)"
    kill -9 "$CB" 2>/dev/null
fi
case "$(nl status tree 2>&1)" in *RUNNING*) fail "status after stop is not RUNNING" ;; *) pass "status after stop is not RUNNING" ;; esac

# ---- 2. exit code is recorded, and the log is kept
nl start rc7 --cwd "$T" -- sh -c 'echo hello-from-job; exit 7' >/dev/null 2>&1
WAIT_LINE="$(nl wait rc7 --timeout 60 2>&1)"
echo "     wait: $WAIT_LINE"
case "$WAIT_LINE" in *" FAIL rc=7"*) pass "exit code 7 recorded (state FAIL rc=7)" ;; *) fail "exit code 7 recorded" ;; esac
[ "$(cat "$JROOT/rc7/rc" 2>/dev/null)" = "7" ] && pass "rc file holds 7" || fail "rc file holds 7"
case "$(nl tail rc7 3 2>&1)" in *hello-from-job*) pass "log of a finished job is readable" ;; *) fail "log of a finished job is readable" ;; esac
nl start rc0 --cwd "$T" -- sh -c 'exit 0' >/dev/null 2>&1
case "$(nl wait rc0 --timeout 60 2>&1)" in *" OK rc=0"*) pass "exit code 0 recorded (state OK)" ;; *) fail "exit code 0 recorded" ;; esac

# ---- 3. the job survives the session that launched it
bash -c "JROOT='$JROOT' REPO='$REPO' PYTHON='$PYTHON' NEXUS_LITE='${NEXUS_LITE:-}'; $(declare -f nl); \
nl start surv --cwd '$T' -- sleep 120" >/dev/null 2>&1
sleep 1
case "$(nl status surv 2>&1)" in *" RUNNING"*) pass "job survives its launching shell" ;; *) fail "job survives its launching shell" ;; esac
nl stop surv >/dev/null 2>&1

# ---- 4. several jobs in parallel
for n in par1 par2 par3 par4; do
    nl start "$n" --cwd "$T" -- sleep 120 >/dev/null 2>&1
done
RUNNING_N="$(nl status 2>&1 | grep -c ' RUNNING')"
[ "$RUNNING_N" -ge 4 ] && pass "4 jobs RUNNING in parallel" || fail "4 jobs RUNNING in parallel (saw $RUNNING_N)"
PIDS=""
for n in par1 par2 par3 par4; do
    PIDS="$PIDS $(cat "$JROOT/$n/pid" 2>/dev/null)"
    nl stop "$n" >/dev/null 2>&1
done
ALLGONE=1
for p in $PIDS; do gone "$p" || ALLGONE=0; done
[ "$ALLGONE" = 1 ] && pass "all 4 jobs stopped" || fail "all 4 jobs stopped"

# ---- 5. opt-in memory cap (watchdog on macOS): a job that allocates ~300 MB under a 100 MB cap is killed alone
NEXUS_LITE_MEM_POLL=0.5 nl start mem --cwd "$T" --mem-max 100M -- "$PYTHON" -c \
    "import time; x = b'x' * (300 * 1024 * 1024); time.sleep(120)" >/dev/null 2>&1
MEM_LINE="$(nl wait mem --timeout 60 2>&1)"
echo "     mem: $MEM_LINE"
case "$MEM_LINE" in *"memory limit exceeded"*) pass "memory cap kills the job (OOM)" ;; *) fail "memory cap kills the job (OOM)" ;; esac

echo
if [ "$FAILS" -eq 0 ]; then
    echo "PASS all checks"
    exit 0
fi
echo "FAIL $FAILS check(s) failed"
exit 1
