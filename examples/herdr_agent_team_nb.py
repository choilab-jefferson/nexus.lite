"""Builds notebooks/herdr_agent_team_colab.ipynb (called by make_notebooks.py).

Code cells are plain Python (no ! or % magics), so they also run outside Colab.
"""

cells = []


def md(s):
    cells.append({"cell_type": "markdown", "metadata": {}, "source": s.strip("\n").splitlines(True)})


def code(s):
    cells.append({"cell_type": "code", "metadata": {}, "execution_count": None, "outputs": [],
                  "source": s.strip("\n").splitlines(True)})


md("""
# A team of coding agents on Colab: herdr + nexus-lite + loom

[![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/choilab-jefferson/nexus.lite/blob/main/notebooks/herdr_agent_team_colab.ipynb)

Three small tools, one job each:

| Layer | Tool | Job |
|---|---|---|
| Workspace | [herdr](https://herdr.dev) (Apache-2.0) | keeps agent terminals alive in a background server, knows whether each agent is working or idle, types into a pane on request |
| Messaging | **nexus-lite** (this repo) | file bus: `bus send`, `bus read`, `bus ack`, `bus wait` |
| Worker | [loom](https://github.com/choilab-jefferson/nexus.loom) | one bounded task per turn, no terminal; `loom serve` answers on the bus |

The bus cannot type into a terminal, and an agent sitting at its prompt does not read its inbox by itself. A small
bridge ([`examples/herdr_bus_bridge.py`](https://github.com/choilab-jefferson/nexus.lite/blob/main/examples/herdr_bus_bridge.py))
closes the gap: when a bus target has unread messages and herdr reports its agent idle, it types one fixed line
into that agent ("you have unread bus messages"). It never acks and never forwards message text.

This notebook runs two Antigravity CLI (`agy`) agents, **builder** and **reviewer**, in herdr panes. They talk only
over the bus: builder fixes a bug and asks reviewer for a review, reviewer answers. Colab ships `agy` pre-installed;
if it is not signed in, the agents run on [opencode](https://opencode.ai) with a free model, and without network
access to that, on two small stand-in agents, so every cell still works. A loom worker joins the same bus at the end.

Who decides what the agents do (roles, review rules, when to stop) is up to you: the tools carry no policy.
""")

md("## 1. Install nexus-lite, loom and herdr")
code(r'''
import hashlib, os, platform, shutil, subprocess, sys, urllib.request
from pathlib import Path

IN_COLAB = "google.colab" in sys.modules or Path("/content").is_dir()
WORK = Path(os.environ.get("AGENT_TEAM_DIR", "/content/agent-team" if IN_COLAB else "agent-team")).resolve()
BIN = Path.home() / ".local" / "bin"
BIN.mkdir(parents=True, exist_ok=True)
os.environ["PATH"] = f"{BIN}{os.pathsep}{os.environ['PATH']}"

def run(*args, check=True, **kw):
    """Run a command and return its stdout (stderr is shown on failure)."""
    r = subprocess.run(args, capture_output=True, text=True, **kw)
    if check and r.returncode:
        raise RuntimeError(f"{' '.join(map(str, args))} -> {r.returncode}\n{r.stderr.strip()}")
    return r.stdout

if shutil.which("nexus-lite") is None:
    run(sys.executable, "-m", "pip", "install", "-q", "-U", "nexus-lite")

from nexus_lite import loom
LOOM_VERSION = "0.7.0"   # the latest loom release
if not loom.find_loom() or loom.probe().version != f"v{LOOM_VERSION}":   # none yet, or an older one
    os.environ["LOOM_BIN"] = str(loom.install_loom(LOOM_VERSION, dest=BIN / "loom"))   # release checksums.txt, sha256-verified
from importlib.metadata import version
print("nexus-lite", version("nexus-lite"))
print("loom:", loom.probe().version)

# herdr: pinned release binary, checked against the sha256 in https://herdr.dev/latest.json for this version
HERDR_VERSION = "0.9.5"
HERDR_SHA256 = {
    "linux-x86_64": "14d9e8bc8b4a9e0118d77c32266f76d461f09b40342eb23752960bd89f59929d",
    "linux-aarch64": "17d7536f2da50859523680ef279dffcac8e4a235f4e46fe8da6c2ec44141897c",
}
if shutil.which("herdr") is None:
    target = f"linux-{'aarch64' if platform.machine() in ('aarch64', 'arm64') else 'x86_64'}"
    url = f"https://github.com/herdrdev/herdr/releases/download/v{HERDR_VERSION}/herdr-{target}"
    data = urllib.request.urlopen(url, timeout=120).read()
    assert hashlib.sha256(data).hexdigest() == HERDR_SHA256[target], "herdr sha256 mismatch"
    (BIN / "herdr").write_bytes(data)
    (BIN / "herdr").chmod(0o755)
print(run("herdr", "--version").strip())

# no background update or manifest checks; this notebook pins the version
cfg = Path.home() / ".config" / "herdr" / "config.toml"
if not cfg.exists():
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text("[update]\nversion_check = false\nmanifest_check = false\n")
''')

md("""
## 2. Pick the agent: `agy`, else `opencode`, else stand-ins

Colab pre-installs the Antigravity CLI. If it is not signed in yet, open **Terminal** in Colab, run `agy` once and
log in, then rerun this cell. To keep the login across sessions, mount Drive here: `nexus_lite.colab.ensure_colab`
links `~/.gemini` to Drive without overwriting files that are already there (the same step as in
`nexus_lite_colab_demo.ipynb`).

Without a signed-in `agy`, the cell installs [opencode](https://opencode.ai) and uses one of its free models, which
need no sign-up (the same fallback as `nexus_lite_colab_demo.ipynb`). If that is not reachable either, the rest of
the notebook runs with two small stand-in agents.
""")
code(r'''
USE_DRIVE = False   # set True to keep the agy login in Drive (MyDrive/.gemini)
if IN_COLAB and USE_DRIVE:
    from google.colab import drive
    from nexus_lite import colab
    drive.mount("/content/drive")
    colab.ensure_colab(gemini_drive_path="/content/drive/MyDrive/.gemini", install_opencode=False)

USE_OPENCODE = True                           # fall back to opencode when agy is not signed in
OPENCODE_MODEL = "opencode/mimo-v2.6-flash-free"   # a free model; `opencode models` lists the others

def answers_ready(cmd, timeout=120):
    """True if the CLI answers READY. No stdin, so a login prompt cannot hang the cell."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except (subprocess.TimeoutExpired, OSError):
        return False
    out = (r.stdout + r.stderr).lower()
    return r.returncode == 0 and "ready" in out and not any(
        w in out for w in ("not authenticated", "authentication required", "sign in", "login", "unauthorized"))

PROBE = "Reply with the single word READY."
AGENT = None   # "agy", "opencode" or None (stand-ins)
if shutil.which("agy") and answers_ready(["agy", "-p", PROBE, "--print-timeout", "90s"]):
    AGENT = "agy"
elif USE_OPENCODE:
    OPENCODE_BIN = Path.home() / ".opencode" / "bin"
    os.environ["PATH"] = f"{OPENCODE_BIN}{os.pathsep}{os.environ['PATH']}"
    if shutil.which("opencode") is None:
        subprocess.run("curl -fsSL https://opencode.ai/v2/install | bash -s -- --no-modify-path",
                       shell=True, capture_output=True, timeout=300)
    if shutil.which("opencode") and answers_ready(["opencode", "run", "--standalone", "-m", OPENCODE_MODEL, "--archived", PROBE]):
        AGENT = "opencode"
print("agents:", {"agy": "agy (signed in)", "opencode": f"opencode ({OPENCODE_MODEL})"}.get(AGENT, "stand-ins"))
''')

md("""
## 3. Start herdr and lay out the team

`herdr server` runs headless: no window is needed. Panes are real terminals inside it. In Colab you can watch them
live: open **Terminal** and run `herdr` (detach again with the herdr prefix key, then `q`).
""")
code(r'''
import json, re, time

WORK.mkdir(parents=True, exist_ok=True)
os.chdir(WORK)
os.environ["NEXUS_LITE_DIR"] = str(WORK / ".nexus")     # the bus lives in .nexus/bus of this folder
shutil.rmtree(WORK / ".nexus", ignore_errors=True)       # a rerun starts with an empty bus, not the last run's answers
(WORK / "demo").mkdir(exist_ok=True)
(WORK / "demo" / "slugify.py").write_text(
    'def slugify(title):\n'
    '    """Lower-case words joined by single hyphens: "Hello,  World!" -> "hello-world"."""\n'
    '    return "-".join(title.lower().split(" "))\n')

def herdr(*args):
    return json.loads(run("herdr", *args))["result"]

def server_running():
    return "status: running" in run("herdr", "status", "server", check=False)

STARTED_SERVER = not server_running()
if STARTED_SERVER:
    # the Colab kernel has no SHELL or TERM; panes need both
    env = {**os.environ, "SHELL": os.environ.get("SHELL") or shutil.which("bash") or "/bin/sh",
           "TERM": os.environ.get("TERM") if os.environ.get("TERM") not in (None, "", "dumb") else "xterm-256color"}
    log = open(WORK / "herdr-server.log", "a")
    server = subprocess.Popen(["herdr", "server"], stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                              env=env, start_new_session=True)
    for _ in range(150):
        if server_running() or server.poll() is not None:
            break
        time.sleep(0.2)
    if not server_running():
        raise RuntimeError(f"herdr server did not start (exit {server.poll()}):\n"
                           + (WORK / "herdr-server.log").read_text()[-3000:])
print(run("herdr", "status", "server").splitlines()[0])

for old in herdr("workspace", "list")["workspaces"]:   # a workspace left by an earlier run keeps its agents' names
    if old.get("label") == "agent-team":
        run("herdr", "workspace", "close", old["workspace_id"], check=False)
ws = herdr("workspace", "create", "--cwd", str(WORK), "--label", "agent-team", "--no-focus")
WS_ID = ws["workspace"]["workspace_id"]
PANES = {"builder": ws["root_pane"]["pane_id"]}
PANES["reviewer"] = herdr("pane", "split", PANES["builder"], "--direction", "right",
                          "--cwd", str(WORK), "--no-focus")["pane"]["pane_id"]
for name, pane in PANES.items():
    herdr("pane", "rename", pane, name)
    # the panes get the same PATH and bus as this notebook
    tools = os.pathsep.join(dict.fromkeys(
        [str(BIN), str(Path(shutil.which("nexus-lite")).parent)]
        + ([str(Path(shutil.which(AGENT)).parent)] if AGENT else [])))
    run("herdr", "pane", "run", pane, f"export PATH=\"{tools}:$PATH\" NEXUS_LITE_DIR=\"{WORK / '.nexus'}\"")
print(PANES)
''')

md("""
### Start the agents

Each agent gets one role prompt that teaches it the three bus commands. `herdr agent start` names the agent, so the
bridge can address it as `builder` or `reviewer`. `--dangerously-skip-permissions` (agy) and `--auto` (opencode) let
the agent run the bus commands without asking; use them only in a throwaway VM like this one. On first use `agy` asks
whether to trust the folder; the cell answers yes because the notebook created that folder itself.
""")
code(r'''
ROLE = {
    "builder": "You are 'builder' on a nexus-lite message bus. When told you have unread messages: read them with "
               "`nexus-lite bus read --target builder --unacked --full`, do the work they ask for in this folder, "
               "send any request or answer with `nexus-lite bus send <target> \"<text>\" --sender builder --kind dm`, "
               "then ack with `nexus-lite bus ack builder <highest seq>`. Keep messages short. Now wait.",
    "reviewer": "You are 'reviewer' on a nexus-lite message bus. When told you have unread messages: read them with "
                "`nexus-lite bus read --target reviewer --unacked --full`, review what they point to (do not edit files), "
                "answer the sender with `nexus-lite bus send <sender> \"VERDICT: APPROVE|CHANGES: <one line>\" "
                "--sender reviewer --kind dm`, then ack with `nexus-lite bus ack reviewer <highest seq>`. Now wait.",
}

STANDIN = r"""
import os, re, subprocess, sys
name, pane = sys.argv[1], os.environ["HERDR_PANE_ID"]
def state(s):
    subprocess.run(["herdr", "pane", "report-agent", pane, "--source", "notebook", "--agent", name, "--state", s])
def sh(*a):
    return subprocess.run(a, capture_output=True, text=True).stdout
state("idle"); print(f"{name} (stand-in) waiting", flush=True)
for line in sys.stdin:
    state("working")
    out = sh("nexus-lite", "bus", "read", "--target", name, "--unacked")
    seqs = [int(s) for s in re.findall(r"\bseq=(\d+)", out)]
    for m in out.splitlines():
        print("read:", m.split(" (body:")[0], flush=True)
    if seqs:
        sh("nexus-lite", "bus", "ack", name, str(max(seqs)))
        sender = re.findall(r" (\S+) -> " + name, out)[-1]
        if name == "reviewer":
            reply = (sender, "VERDICT: APPROVE (stand-in reviewer)")
        elif sender == "reviewer":
            reply = ("lead", "reviewer says: " + out.split("reviewer -> builder: ")[-1].split(" (body:")[0])
        else:
            reply = ("reviewer", "please review demo/slugify.py")
        sh("nexus-lite", "bus", "send", reply[0], reply[1], "--sender", name, "--kind", "dm")
    state("idle")
"""

def agent_status(name):
    return next((a["agent_status"] for a in herdr("agent", "list")["agents"] if a.get("name") == name), None)

# --standalone: each opencode gets its own server; a shared background server left by an earlier run can hang it
AGENT_ARGS = {"agy": ["--dangerously-skip-permissions"], "opencode": ["--auto", "--standalone"]}
if AGENT == "opencode":   # the free model for both agents, set per folder
    (WORK / "opencode.json").write_text(json.dumps({"$schema": "https://opencode.ai/config.json",
                                                    "model": OPENCODE_MODEL}))
if AGENT:
    for name, pane in PANES.items():
        run("herdr", "agent", "start", name, "--kind", AGENT, "--pane", pane, "--timeout", "120000",
            "--", *AGENT_ARGS[AGENT], check=False)
        # On first use agy asks whether to trust the folder. This notebook created the folder, so it answers yes.
        for _ in range(60):
            if agent_status(name) == "idle":
                break
            if "trust the contents of this project" in run("herdr", "pane", "read", pane, "--source", "visible"):
                run("herdr", "pane", "send-keys", pane, "Enter")
            time.sleep(2)
        print(name, agent_status(name))
        time.sleep(3)   # an agent can report idle before its prompt box takes input
        for attempt in range(3):   # retry only when herdr saw no reaction to the prompt
            r = subprocess.run(["herdr", "agent", "prompt", name, ROLE[name], "--wait", "--timeout", "180000"],
                               capture_output=True, text=True)
            if r.returncode == 0 or "agent_prompt_stalled" not in r.stdout + r.stderr:
                break
            time.sleep(5)
        if r.returncode:
            raise RuntimeError(f"herdr agent prompt {name} -> {r.returncode}\n{(r.stdout + r.stderr).strip()}")
else:
    (WORK / "standin_agent.py").write_text(STANDIN)
    for name, pane in PANES.items():
        run("herdr", "pane", "run", pane, f"python3 standin_agent.py {name}")
    time.sleep(3)

for a in herdr("agent", "list")["agents"]:
    if a["pane_id"] in PANES.values():
        print(a["pane_id"], a.get("name") or a["agent"], a["agent_status"])
''')

md("""
## 4. Run the bridge

The bridge polls the bus every few seconds. `--grace 5` keeps the demo quick; in daily use a longer grace lets an
agent's own `bus wait` react first.
""")
code(r'''
BRIDGE = WORK / "herdr_bus_bridge.py"
if not BRIDGE.exists():
    src = os.environ.get("HERDR_BRIDGE_SRC",
        "https://raw.githubusercontent.com/choilab-jefferson/nexus.lite/main/examples/herdr_bus_bridge.py")
    BRIDGE.write_bytes(Path(src).read_bytes() if Path(src).exists() else urllib.request.urlopen(src, timeout=60).read())

bridge_log = open(WORK / "bridge.log", "w")
bridge = subprocess.Popen([sys.executable, str(BRIDGE), "--workspace", "agent-team", "--grace", "5", "--poll", "2",
                           "--map", "builder=builder", "--map", "reviewer=reviewer"],
                          stdout=bridge_log, stderr=subprocess.STDOUT)
print("bridge pid", bridge.pid)
''')

md("""
## 5. Give the team a task

You (`lead`) send one message to builder and wait on your own inbox. Everything in between happens over the bus:
builder fixes the bug and asks reviewer for a review; reviewer answers builder; builder reports back to you.
""")
code(r'''
TASK = ("demo/slugify.py breaks on punctuation and repeated spaces (see its docstring). Fix it, then ask reviewer "
        "over the bus to review demo/slugify.py. When reviewer answers, send the verdict to lead.")
print(run("nexus-lite", "bus", "send", "builder", TASK, "--sender", "lead", "--kind", "dm").strip())

r = subprocess.run(["nexus-lite", "bus", "wait", "--target", "lead", "--timeout", "600"], capture_output=True, text=True)
print("lead inbox:" if r.returncode == 0 else f"no answer yet (exit {r.returncode})", r.stdout.strip())
seqs = [int(s) for s in re.findall(r"\bseq=(\d+)", r.stdout)]
if seqs:  # lead acks what it read, like the agents do
    run("nexus-lite", "bus", "ack", "lead", str(max(seqs)))
''')

code(r'''
# What happened, in order
print(run("nexus-lite", "bus", "read", "--limit", "20"))
print(open(WORK / "bridge.log").read())
print(open(WORK / "demo" / "slugify.py").read())
''')

code(r'''
# The last lines of each agent's terminal
for name, pane in PANES.items():
    print(f"===== {name} =====")
    print("\n".join(l for l in run("herdr", "pane", "read", pane, "--lines", "25").splitlines() if l.strip()))
''')

md("""
## 6. Add a loom worker on the same bus

Interactive agents suit work someone watches. For unattended work, a loom worker answers on the same bus with no
terminal at all. Here it uses Gemini when a `GEMINI_API_KEY` Colab secret exists, else the offline `mock` provider.
""")
code(r'''
from nexus_lite.loom import LoomAdapter

provider = "mock"
if IN_COLAB:
    try:
        from google.colab import userdata
        os.environ["GEMINI_API_KEY"] = userdata.get("GEMINI_API_KEY")
        provider = "gemini"
    except Exception:
        pass

bus_dir = run("nexus-lite", "bus", "where").strip()
with LoomAdapter().serve(bus_dir, "worker1", provider=provider, workspace=str(WORK / "demo"),
                         max_turns=3, idle_timeout=300) as w:
    t = w.task("Read slugify.py and add three doctest examples to its docstring.",
               constraints={"max_turns": 15}, timeout=300)
    print(t.status, t.exit_code, (t.body or "")[:300])
    w.stop("done")
''')

md("## 7. Clean up")
code(r'''
bridge.terminate()
run("herdr", "workspace", "close", WS_ID, check=False)
if STARTED_SERVER:
    run("herdr", "server", "stop", check=False)
print("done; the bus history stays in", WORK / ".nexus")
''')

md("""
## Where to go next

- Keep the bridge running under systemd or launchd on your own machine; the same three commands work there.
- Swap the agent for any other one herdr recognizes (`claude`, `codex`, `gemini`, ...): only `--kind` and its flags change.
- Write your own policy on top: who reviews whom, when to merge, when to stop.
""")



def build():
    return {"cells": cells, "metadata": {"language_info": {"name": "python"}, "colab": {"provenance": []},
                                         "kernelspec": {"name": "python3", "display_name": "Python 3"}},
            "nbformat": 4, "nbformat_minor": 5}
