"""Turing SLURM backend (target `turing` / `hpc`): srun, sbatch or plain ssh on an HPC login node."""
from __future__ import annotations

import base64
import json
import os
import shlex
import subprocess
from pathlib import Path
from typing import Any, Optional

from nexus_lite.compute import RESULT_MARKER, pack_self_contained_script, parse_runner_output

DEFAULT_TURING_HOST = "turing"
DEFAULT_TURING_JUMP_HOST = ""

# Scheduler details the remote runner copies into every result (see `env_fields` in nexus_lite.compute).
_ENV_FIELDS = {
    "slurm_job_id": ["SLURM_JOB_ID"],
    "slurm_nodelist": ["SLURM_JOB_NODELIST", "SLURMD_NODENAME"],
}


def _run_ssh_stdin(
    host: str,
    remote_cmd: list[str],
    stdin_text: str,
    timeout: float = 300.0,
    jump_host: Optional[str] = None,
) -> subprocess.CompletedProcess:
    """Run a remote command over SSH, with automatic fallback via `jump_host` if direct SSH fails (rc 255)."""
    base_ssh = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
    direct_argv = [*base_ssh, host, *remote_cmd]
    proc = subprocess.run(
        direct_argv,
        input=stdin_text,
        text=True,
        capture_output=True,
        timeout=timeout,
    )
    if proc.returncode == 255 and jump_host and jump_host != host:
        inner = " ".join(shlex.quote(x) for x in ["ssh", "-o", "BatchMode=yes", host, *remote_cmd])
        jump_argv = [*base_ssh, jump_host, inner]
        return subprocess.run(
            jump_argv,
            input=stdin_text,
            text=True,
            capture_output=True,
            timeout=timeout,
        )
    return proc


def run_on_turing(
    *,
    python: Optional[str] = None,
    cmd: Optional[str] = None,
    lite_argv: Optional[list[str]] = None,
    files: Optional[dict[str, str]] = None,
    collect_files: Optional[list[str]] = None,
    mode: str = "srun",
    partition: str = "batch",
    gres: Optional[str] = None,
    cpus: int = 2,
    mem: Optional[str] = None,
    time_limit: str = "00:10:00",
    ssh_host: Optional[str] = None,
    jump_host: Optional[str] = None,
    remote_python: str = "python3",
    job_id: Optional[str] = None,
    include_extras: bool = True,
    timeout: float = 300.0,
) -> dict[str, Any]:
    """Ship `nexus_lite` to an SSH / SLURM HPC cluster and execute a computation.

    Modes:
    - `mode="srun"` (default): Stages `nexus_lite` onto shared NFS (`~/.cache/nexus_lite`) on the login
      node, then executes the runner on a SLURM compute node via `srun`.
    - `mode="ssh"`: Runs directly on the SSH login node without SLURM allocation.
    - `mode="sbatch"`: Stages `nexus_lite` and submits a non-blocking SLURM batch job via `sbatch`,
      returning `slurm_job_id` and `job_dir`.
    """
    if mode not in ("srun", "ssh", "sbatch"):
        raise ValueError(f"Unsupported Turing mode {mode!r}; expected 'srun', 'ssh', or 'sbatch'")

    host = ssh_host or os.environ.get("NEXUS_TURING_HOST") or os.environ.get("NEXUS_HPC_HOST") or DEFAULT_TURING_HOST
    jhost = (
        jump_host
        if jump_host is not None
        else (os.environ.get("NEXUS_TURING_JUMP_HOST") or os.environ.get("NEXUS_HPC_JUMP_HOST") or DEFAULT_TURING_JUMP_HOST)
    )

    runner_src, bundle_sha, resolved_job_id = pack_self_contained_script(
        python=python,
        cmd=cmd,
        lite_argv=lite_argv,
        files=files,
        collect_files=collect_files,
        job_id=job_id,
        target="turing",
        mode=mode,
        include_extras=include_extras,
        env_fields=_ENV_FIELDS,
    )

    if mode == "ssh":
        proc = _run_ssh_stdin(host, [remote_python, "-"], runner_src, timeout=timeout, jump_host=jhost)
        res = parse_runner_output(proc.stdout, proc.stderr, proc.returncode)
        res.setdefault("target", "turing")
        res.setdefault("mode", "ssh")
        return res

    # For srun and sbatch, stage runner.py onto shared NFS (~/.cache/nexus_lite/jobs/<job_id>/runner.py)
    # on the login node, then invoke srun or sbatch.
    runner_b64 = base64.b64encode(runner_src.encode("utf-8")).decode("ascii")
    slurm_opts = {
        "mode": mode,
        "job_id": resolved_job_id,
        "bundle_sha": bundle_sha,
        "partition": partition,
        "gres": gres,
        "cpus": int(cpus),
        "mem": mem,
        "time_limit": time_limit,
        "remote_python": remote_python,
        "runner_b64": runner_b64,
    }
    stage_script = f"""
import base64, json, os, shlex, subprocess, sys
from pathlib import Path

opts = json.loads({json.dumps(slurm_opts)!r})
job_dir = (Path.home() / ".cache" / "nexus_lite" / "jobs" / opts["job_id"]).resolve()
job_dir.mkdir(parents=True, exist_ok=True)
runner_path = job_dir / "runner.py"
runner_path.write_bytes(base64.b64decode(opts["runner_b64"]))
runner_path.chmod(0o755)

if opts["mode"] == "srun":
    cmd = [
        "srun",
        f"--job-name={{opts['job_id']}}",
        f"--partition={{opts['partition']}}",
        "--ntasks=1",
        f"--cpus-per-task={{opts['cpus']}}",
        f"--time={{opts['time_limit']}}",
    ]
    if opts.get("gres"):
        cmd.append(f"--gres={{opts['gres']}}")
    if opts.get("mem"):
        cmd.append(f"--mem={{opts['mem']}}")
    cmd += [opts["remote_python"], str(runner_path)]
    proc = subprocess.run(cmd, cwd=str(job_dir), text=True, capture_output=True)
    sys.stdout.write(proc.stdout or "")
    sys.stderr.write(proc.stderr or "")
    raise SystemExit(proc.returncode)
else:
    lines = [
        "#!/bin/bash",
        f"#SBATCH --job-name={{opts['job_id']}}",
        f"#SBATCH --partition={{opts['partition']}}",
        "#SBATCH --ntasks=1",
        f"#SBATCH --cpus-per-task={{opts['cpus']}}",
        f"#SBATCH --time={{opts['time_limit']}}",
        f"#SBATCH --output={{job_dir / 'slurm.out'}}",
        f"#SBATCH --error={{job_dir / 'slurm.err'}}",
    ]
    if opts.get("gres"):
        lines.append(f"#SBATCH --gres={{opts['gres']}}")
    if opts.get("mem"):
        lines.append(f"#SBATCH --mem={{opts['mem']}}")
    lines.append(f"exec {{shlex.quote(opts['remote_python'])}} {{shlex.quote(str(runner_path))}}")
    sbatch_path = job_dir / "job.sbatch"
    sbatch_path.write_text("\\n".join(lines) + "\\n", encoding="utf-8")
    proc = subprocess.run(["sbatch", "--parsable", str(sbatch_path)], cwd=str(job_dir), text=True, capture_output=True)
    slurm_id = (proc.stdout or "").strip().split(";")[0]
    payload = {{
        "ok": proc.returncode == 0 and bool(slurm_id),
        "status": "submitted" if proc.returncode == 0 else "failed",
        "target": "turing",
        "mode": "sbatch",
        "job_id": opts["job_id"],
        "bundle_sha": opts["bundle_sha"],
        "slurm_job_id": slurm_id or None,
        "job_dir": str(job_dir),
        "rc": proc.returncode,
        "stdout": proc.stdout or "",
        "stderr": proc.stderr or "",
    }}
    sys.stdout.write("\\n" + {RESULT_MARKER!r} + json.dumps(payload) + "\\n")
    raise SystemExit(proc.returncode)
"""
    proc = _run_ssh_stdin(host, [remote_python, "-"], stage_script, timeout=timeout, jump_host=jhost)
    return parse_runner_output(proc.stdout, proc.stderr, proc.returncode)


def turing_job_status(
    job_id: str,
    *,
    slurm_job_id: Optional[str] = None,
    ssh_host: Optional[str] = None,
    jump_host: Optional[str] = None,
    remote_python: str = "python3",
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Query the status and result of a `mode="sbatch"` job on an SSH / SLURM HPC cluster."""
    host = ssh_host or os.environ.get("NEXUS_TURING_HOST") or os.environ.get("NEXUS_HPC_HOST") or DEFAULT_TURING_HOST
    jhost = (
        jump_host
        if jump_host is not None
        else (os.environ.get("NEXUS_TURING_JUMP_HOST") or os.environ.get("NEXUS_HPC_JUMP_HOST") or DEFAULT_TURING_JUMP_HOST)
    )
    probe = f"""
import json, subprocess, sys
from pathlib import Path

job_id = {job_id!r}
slurm_id = {slurm_job_id!r}
job_dir = (Path.home() / ".cache" / "nexus_lite" / "jobs" / job_id).resolve()
res_file = job_dir / "result.json"
if res_file.is_file():
    data = json.loads(res_file.read_text(encoding="utf-8"))
    sys.stdout.write("\\n" + {RESULT_MARKER!r} + json.dumps(data) + "\\n")
    raise SystemExit(0)

state = "unknown"
if slurm_id:
    sq = subprocess.run(["squeue", "-h", "-j", str(slurm_id), "-o", "%T"], text=True, capture_output=True)
    state = (sq.stdout or "").strip() or "finished_or_not_in_queue"
payload = {{
    "ok": True,
    "status": state.lower(),
    "target": "turing",
    "mode": "sbatch",
    "job_id": job_id,
    "slurm_job_id": slurm_id,
    "job_dir": str(job_dir),
    "stdout": (job_dir / "slurm.out").read_text(encoding="utf-8", errors="replace") if (job_dir / "slurm.out").is_file() else "",
    "stderr": (job_dir / "slurm.err").read_text(encoding="utf-8", errors="replace") if (job_dir / "slurm.err").is_file() else "",
}}
sys.stdout.write("\\n" + {RESULT_MARKER!r} + json.dumps(payload) + "\\n")
"""
    proc = _run_ssh_stdin(host, [remote_python, "-"], probe, timeout=timeout, jump_host=jhost)
    return parse_runner_output(proc.stdout, proc.stderr, proc.returncode)


# --- Job contract (submit / status / fetch / cancel), see `nexus_lite.compute_jobs` -------------------------------
# remote_id is "<lite job id>:<slurm job id>", persisted by the caller's run record; the state strings below are the
# contract's (queued/running/done/failed/cancelled).

_SLURM_STATE = {
    "PENDING": "queued", "CONFIGURING": "queued", "REQUEUED": "queued", "RESV_DEL_HOLD": "queued",
    "RUNNING": "running", "COMPLETING": "running", "SUSPENDED": "running",
    "COMPLETED": "done",
    "CANCELLED": "cancelled",
}  # any other terminal Slurm state (FAILED, TIMEOUT, OUT_OF_MEMORY, NODE_FAIL, ...) maps to "failed"


def _split_remote_id(remote_id: str) -> tuple[str, str]:
    job_id, _, slurm_id = remote_id.partition(":")
    if not job_id or not slurm_id.isdigit():
        raise ValueError(f"bad Turing remote id {remote_id!r}")
    return job_id, slurm_id


def _probe(remote_script: str, timeout: float) -> dict[str, Any]:
    host = os.environ.get("NEXUS_TURING_HOST") or os.environ.get("NEXUS_HPC_HOST") or DEFAULT_TURING_HOST
    jhost = os.environ.get("NEXUS_TURING_JUMP_HOST") or os.environ.get("NEXUS_HPC_JUMP_HOST") or DEFAULT_TURING_JUMP_HOST
    proc = _run_ssh_stdin(host, ["python3", "-"], remote_script, timeout=timeout, jump_host=jhost)
    return parse_runner_output(proc.stdout, proc.stderr, proc.returncode)


_SLURM_PROBE = """
import json, subprocess, sys
slurm_id = {slurm_id!r}
def out(argv):
    return subprocess.run(argv, text=True, capture_output=True).stdout.strip()
state, rc = (out(["squeue", "-h", "-j", slurm_id, "-o", "%T"]) or "").split("\\n")[0], None
if not state:
    line = (out(["sacct", "-n", "-P", "-X", "-j", slurm_id, "-o", "State,ExitCode"]).split("\\n") or [""])[0]
    state, _, code = line.partition("|")
    rc = int(code.split(":")[0]) if code.split(":")[0].isdigit() else None
payload = {{"ok": True, "slurm_state": state.split()[0] if state else "", "rc": rc}}
sys.stdout.write("\\n" + {marker!r} + json.dumps(payload) + "\\n")
"""


def turing_submit(script: str, inputs: dict, resources: dict) -> str:
    """Submit `script` (shell) as a batch job. Resources: cpus, mem, time, gpu, partition, outputs (list of files)."""
    res = run_on_turing(
        cmd=script,
        mode="sbatch",
        files={str(k): str(v) for k, v in (inputs or {}).items()},
        collect_files=list(resources.get("outputs") or []),
        partition=resources.get("partition") or "batch",
        gres=resources.get("gpu") and f"gpu:{resources['gpu']}" or None,
        cpus=int(resources.get("cpus") or 2),
        mem=resources.get("mem"),
        time_limit=resources.get("time") or "00:10:00",
    )
    if not res.get("ok") or not res.get("slurm_job_id"):
        raise RuntimeError(f"turing submit failed: {str(res.get('stderr') or res)[:300]}")
    return f"{res['job_id']}:{res['slurm_job_id']}"


def turing_status(remote_id: str) -> dict[str, Any]:
    """A finished job's `result.json` is ground truth; otherwise squeue, then sacct once the job left the queue."""
    job_id, slurm_id = _split_remote_id(remote_id)
    done = turing_job_status(job_id, slurm_job_id=slurm_id)
    if "rc" in done and done.get("status") in ("completed", "failed"):
        return {"state": "done" if done["rc"] == 0 else "failed", "rc": done["rc"]}
    probe = _probe(_SLURM_PROBE.format(slurm_id=slurm_id, marker=RESULT_MARKER), 30.0)
    state = _SLURM_STATE.get(str(probe.get("slurm_state", "")).upper(), "failed" if probe.get("slurm_state") else "queued")
    return {"state": state, "rc": probe.get("rc")}


def turing_fetch(remote_id: str, dest: str) -> list[str]:
    """Pull results: stdout, stderr and the `outputs` files requested at submit, written under `dest`."""
    job_id, slurm_id = _split_remote_id(remote_id)
    res = turing_job_status(job_id, slurm_job_id=slurm_id)
    names = []
    for name, text in {"stdout.txt": res.get("stdout", ""), "stderr.txt": res.get("stderr", "")}.items():
        (Path(dest) / name).write_text(text or "", encoding="utf-8")
        names.append(name)
    for rel, text in dict(res.get("artifacts") or {}).items():
        target = (Path(dest) / rel).resolve()
        if not str(target).startswith(str(Path(dest).resolve()) + os.sep):
            continue  # an output name must stay inside dest
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        names.append(rel)
    return names


def turing_cancel(remote_id: str) -> None:
    _, slurm_id = _split_remote_id(remote_id)
    _probe(f"import subprocess\nsubprocess.run(['scancel', {slurm_id!r}])\n", 30.0)


class TuringBackend:
    """`nexus_lite.compute` plugin: `run` is `run_on_turing`; the CLI options map straight onto it."""

    def run(self, **kwargs: Any) -> dict[str, Any]:
        return run_on_turing(**kwargs)

    submit = staticmethod(turing_submit)
    status = staticmethod(turing_status)
    fetch = staticmethod(turing_fetch)
    cancel = staticmethod(turing_cancel)

    def add_cli_arguments(self, parser) -> None:
        parser.add_argument("--mode", default="srun", choices=["srun", "ssh", "sbatch"], help="HPC execution mode (default: srun)")
        parser.add_argument("--partition", "-p", default="batch", help="SLURM partition name (default: batch)")
        parser.add_argument("--gres", default=None, help="SLURM GRES specification (e.g. gpu:1 or gpu:l40s:1)")
        parser.add_argument("--cpus", type=int, default=2, help="SLURM CPUs per task (default: 2)")
        parser.add_argument("--mem", default=None, help="SLURM memory limit (e.g. 16G)")
        parser.add_argument("--time", dest="time_limit", default="00:10:00", help="SLURM time limit (default: 00:10:00)")
        parser.add_argument("--host", default=None, help="Override HPC SSH host (default: $NEXUS_TURING_HOST / $NEXUS_HPC_HOST / 'turing')")
        parser.add_argument("--status", dest="status_job_id", default=None, help="Check status/result of an sbatch job ID")
        parser.add_argument("--slurm-id", default=None, help="Optional SLURM numeric job ID when checking --status")

    def cli_run(self, args, *, timeout: float, **common: Any) -> dict[str, Any]:
        if args.status_job_id:
            return turing_job_status(args.status_job_id, slurm_job_id=args.slurm_id, ssh_host=args.host, timeout=timeout)
        return run_on_turing(
            **common,
            mode=args.mode,
            partition=args.partition,
            gres=args.gres,
            cpus=args.cpus,
            mem=args.mem,
            time_limit=args.time_limit,
            ssh_host=args.host,
            timeout=timeout,
        )
