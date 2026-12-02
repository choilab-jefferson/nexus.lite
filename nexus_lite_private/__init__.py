"""nexus_lite_private: internal compute backends for nexus-lite (GitLab only, never exported).

`nexus_lite.compute` imports this package when it is installed and registers `COMPUTE_BACKENDS`
as extra `compute_run` / `nexus-lite compute` targets. Absent from the public GitHub release.
"""
from __future__ import annotations

from .turing import TuringBackend, run_on_turing, turing_job_status

__version__ = "0.1.0"

# Site defaults for `nexus_lite.owner` (the public client has no built-in hub): URL and legacy token file.
OWNER_HUB = {"url": "https://oc.qradiomics.com", "token_files": ["~/.config/nexus/oc-hub-token"]}

_turing = TuringBackend()

COMPUTE_BACKENDS = {"turing": _turing, "hpc": _turing}

__all__ = ["COMPUTE_BACKENDS", "TuringBackend", "run_on_turing", "turing_job_status"]
