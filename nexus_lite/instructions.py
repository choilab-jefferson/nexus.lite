"""Instruction pack: global file + ancestor AGENTS.md/CLAUDE.md + `@path` imports -> one text + manifest.

Stdlib only. Output feeds loom `--context-pack`. Every import is path-confined to the allowed roots,
bounded by a depth cap and a total size cap, and each real file is included once.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Union

NAMES = ("AGENTS.md", "CLAUDE.md")
DEFAULT_GLOBAL = "~/.claude/CLAUDE.md"
MAX_DEPTH = 5
MAX_BYTES = 64 * 1024
_IMPORT = re.compile(r"(?<![\w@/])@(~?[\w./\-]+)")
_PathLike = Union[str, Path]


@dataclass
class InstructionPack:
    text: str = ""
    manifest: Dict[str, Any] = field(default_factory=dict)

    @property
    def includes_agents_md(self) -> bool:
        return any(Path(s["path"]).name == "AGENTS.md" for s in self.manifest.get("sources", []))


def _inside(p: Path, roots: Sequence[Path]) -> bool:
    return any(p == r or r in p.parents for r in roots)


def _imports(text: str) -> List[str]:
    out, fenced = [], False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        elif not fenced:
            out += [m for m in _IMPORT.findall(line) if "/" in m or "." in m]
    return out


def build_instruction_pack(start: _PathLike = ".", *, global_file: Optional[_PathLike] = DEFAULT_GLOBAL,
                           allow_roots: Sequence[_PathLike] = (), max_depth: int = MAX_DEPTH,
                           max_bytes: int = MAX_BYTES) -> InstructionPack:
    start = Path(start).expanduser().resolve()
    gfile = Path(global_file).expanduser().resolve() if global_file else None
    chain = [start, *start.parents]
    top = next((d for d in chain if (d / ".git").exists()), start)  # git root, else start itself
    roots = [top, *(Path(r).expanduser().resolve() for r in allow_roots)]
    if gfile:
        roots.append(gfile.parent)
    sources: List[Dict[str, Any]] = []
    skipped: List[Dict[str, str]] = []
    seen: set = set()
    parts: List[str] = []
    used = 0

    def add(path: Path, via: Optional[str], depth: int) -> None:
        nonlocal used
        if path in seen or not path.is_file():
            return
        seen.add(path)
        try:
            body = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            skipped.append({"path": str(path), "reason": f"unreadable: {e.__class__.__name__}"})
            return
        size = len(body.encode("utf-8"))
        if used + size > max_bytes:
            skipped.append({"path": str(path), "reason": "size cap"})
            return
        used += size
        parts.append(f"### {path}\n{body.rstrip()}\n")
        sources.append({"path": str(path), "bytes": size, "depth": depth, "via": via})
        for ref in _imports(body):
            tgt = Path(ref).expanduser()
            tgt = (tgt if tgt.is_absolute() else path.parent / tgt).resolve()
            if not _inside(tgt, roots):
                skipped.append({"path": str(tgt), "reason": "outside allowed roots"})
            elif depth >= max_depth:
                skipped.append({"path": str(tgt), "reason": "depth cap"})
            else:
                add(tgt, str(path), depth + 1)

    if gfile:
        add(gfile, None, 0)
    for d in reversed([d for d in chain if _inside(d, [top])]):  # git root first, start dir last
        for name in NAMES:
            add(d / name, None, 0)
    text = "\n".join(parts)
    return InstructionPack(text, {
        "version": "instruction-pack/1", "start": str(start), "sources": sources, "skipped": skipped,
        "total_bytes": used, "max_bytes": max_bytes, "max_depth": max_depth,
    })


def cli_main(argv: List[str]) -> int:
    import argparse
    p = argparse.ArgumentParser(prog="nexus-lite pack instructions",
                                description="Resolve instruction files into one text + manifest")
    p.add_argument("--start", default=".", help="Directory to start from (default: cwd)")
    p.add_argument("--global-file", default=DEFAULT_GLOBAL, help="Global instruction file ('' to skip)")
    p.add_argument("--allow-root", action="append", default=[], help="Extra root imports may resolve into")
    p.add_argument("--max-depth", type=int, default=MAX_DEPTH)
    p.add_argument("--max-bytes", type=int, default=MAX_BYTES)
    p.add_argument("--out", default=None, help="Write pack text here (default: stdout)")
    p.add_argument("--manifest", default=None, help="Write JSON manifest here (default: stderr)")
    a = p.parse_args(argv)
    pack = build_instruction_pack(a.start, global_file=a.global_file or None, allow_roots=a.allow_root,
                                  max_depth=a.max_depth, max_bytes=a.max_bytes)
    man = json.dumps(pack.manifest, indent=2)
    if a.out:
        Path(a.out).write_text(pack.text, encoding="utf-8")
    else:
        print(pack.text)
    if a.manifest:
        Path(a.manifest).write_text(man + "\n", encoding="utf-8")
    else:
        import sys
        print(man, file=sys.stderr)
    return 0
