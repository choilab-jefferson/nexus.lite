#!/usr/bin/env python3
"""Release-only public snapshot export (stdlib only, repo-agnostic).

export:     git archive <sha> filtered to an allowlist -> dest dir (+ optional one-commit git init)
leak-check: scan a directory for internal-only strings; exit 1 on any hit.
release:    snapshot tree commit + annotated tag + git bundle; prints the push
            commands for a human (one squash commit per release on GitHub main, no force). See docs/RELEASE.md.

Never adds a remote and never pushes.

SHARED SCRIPT: byte-identical copy vendored in nexus.lite and nexus.loom. All repo
specifics live in publish_snapshot.json next to it (dist_name, source_name, bundle_name,
tag_prefix, version_source = pyproject|ldflags|none, allowlist, extra_leak_patterns,
public_author_*, license, github_url, optional deny = [paths or dir/ prefixes
excluded even when inside an allowlisted dir], optional leak_allow = {rule: [path globs]} for
product files that legitimately mention a flagged string). Do not edit one copy alone: change it in one repo,
bump SCRIPT_VERSION, copy to the other, and confirm
    python3 scripts/publish_snapshot.py script-info
prints the same version and sha256 in both repos (sha256sum scripts/publish_snapshot.py).
"""
SCRIPT_VERSION = "1.2.0"

import argparse
import fnmatch
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

CONFIG_PATH = Path(__file__).with_name("publish_snapshot.json")

# Hard exclusions, applied even if someone adds them to the allowlist.
DENY = (".gitlab-ci.yml", ".worktrees/", ".claude/", "AGENTS.md", "CLAUDE.md", "wiki/", "build/")

# (rule, regex) scanned per line. `.nexus/` and `AGENTS.md` mentions in product
# code/docs are legit (nexus-lite's own workspace layout); those names are only
# flagged as *paths* of exported files, see PATH_RULES.
LINE_RULES = [
    ("internal-host", re.compile(r"ser4988|tjh\.tju|tju\.edu|:8929\b|:2224\b")),
    ("local-path", re.compile(r"/home/|wxc151|\.pyenv")),
    ("internal-email", re.compile(r"nexus\.local")),
    ("credential", re.compile(
        r"tokens\.env|\.ssh/|sk-[A-Za-z0-9]{16,}|AIza[0-9A-Za-z_-]{20,}|ghp_|glpat-|PRIVATE KEY")),
    ("internal-ref", re.compile(
        r"nexus\.(lite|code|loom|wiki)#\d+|nexus/nexus#\d+|/-/wikis/|/-/issues/")),
    ("agent-config", re.compile(r"\.claude/|CLAUDE\.md")),
    ("worktree", re.compile(r"\.worktrees")),
]
PATH_RULES = [
    ("agent-config-file", re.compile(r"(^|/)(\.claude|\.nexus)/|(^|/)(AGENTS|CLAUDE)\.md$")),
    ("worktree", re.compile(r"(^|/)\.worktrees(/|$)")),
]


def load_config(path=CONFIG_PATH):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _allowed(name, allowlist, extra_deny=()):
    if any(name == d.rstrip("/") or name.startswith(d) for d in (*DENY, *extra_deny)):
        return False
    for a in allowlist:
        if a.endswith("/"):
            if name.startswith(a):
                return True
        elif name == a:
            return True
    return False


def _git_identity_hits(root, config, rev_range=None):
    """Hits for every commit (default: all of HEAD) whose author or committer is not the
    configured public identity, or whose message trips a line rule. No .git -> no hits."""
    if not (root / ".git").exists():
        return []
    want = "%s <%s>" % (config["public_author_name"], config["public_author_email"])
    cmd = ["git", "-C", str(root), "log", "--format=%H%x1f%an <%ae>%x1f%cn <%ce>%x1f%B%x1e"]
    cmd.append(rev_range or "HEAD")
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        return ["git:0:log-failed"]
    hits = []
    for rec in p.stdout.split("\x1e"):
        if not rec.strip():
            continue
        sha, an, cn, msg = rec.strip("\n").split("\x1f", 3)
        if an != want:
            hits.append("git:%s:author-identity" % sha[:12])
        if cn != want:
            hits.append("git:%s:committer-identity" % sha[:12])
        for rule, rx in _line_rules(config):
            if rule != "worktree" and rx.search(msg):
                hits.append("git:%s:message-%s" % (sha[:12], rule))
    return hits


def _line_rules(config):
    extra = [(r[0], re.compile(r[1])) for r in (config or {}).get("extra_leak_patterns", [])]
    return LINE_RULES + extra


def leak_check(directory, config=None, rev_range=None):
    """Return list of 'file:line:rule' hits for every file under directory. With a config
    and a .git dir, also checks commit identities/messages (see _git_identity_hits)."""
    root = Path(directory)
    rules = _line_rules(config)
    hits = []
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if rel == ".git" or rel.startswith(".git/"):
            continue
        for rule, rx in PATH_RULES:
            if rx.search(rel):
                hits.append(f"{rel}:0:{rule}")
        if not p.is_file():
            continue
        try:
            text = p.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            for rule, rx in rules:
                if any(fnmatch.fnmatch(rel, g) for g in ((config or {}).get("leak_allow") or {}).get(rule, [])):
                    continue
                if rule == "worktree" and rel == ".gitignore":
                    continue  # ignoring .worktrees/ is fine; it is not a leak
                if rx.search(line):
                    hits.append(f"{rel}:{i}:{rule}")
    if config and "public_author_name" in config and "public_author_email" in config:
        hits += _git_identity_hits(root, config, rev_range)
    return hits


def _flagged_files(directory, config=None):
    return {h.rsplit(":", 2)[0] for h in leak_check(directory, config)}


def strip_notebook(path):
    nb = json.loads(Path(path).read_text(encoding="utf-8"))
    for cell in nb.get("cells", []):
        if cell.get("cell_type") == "code":
            cell["outputs"] = []
            cell["execution_count"] = None
    Path(path).write_text(json.dumps(nb, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def export(sha, dest, config, repo="."):
    """Extract allowlisted files of <sha> into dest. Returns resolved full sha."""
    full = subprocess.check_output(["git", "-C", repo, "rev-parse", sha], text=True).strip()
    dest = Path(dest)
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    data = subprocess.check_output(["git", "-C", repo, "archive", "--format=tar", full])
    allow = config["allowlist"]
    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
        members = [m for m in tf.getmembers() if m.isfile() and _allowed(m.name, allow, config.get("deny", ()))]
        for m in members:
            tf.extract(m, dest, filter="data")
    if not (dest / "LICENSE").exists():
        print("WARNING: LICENSE missing (license: %s)" % config.get("license"), file=sys.stderr)
    mode = config.get("strip_notebook_outputs", "if-flagged")
    if mode in ("if-flagged", "always"):
        flagged = _flagged_files(dest, config) if mode == "if-flagged" else None
        for nb in dest.rglob("*.ipynb"):
            if flagged is None or nb.relative_to(dest).as_posix() in flagged:
                strip_notebook(nb)
    return full


def _ident_env(config):
    name, email = config["public_author_name"], config["public_author_email"]
    return dict(os.environ, GIT_AUTHOR_NAME=name, GIT_AUTHOR_EMAIL=email,
                GIT_COMMITTER_NAME=name, GIT_COMMITTER_EMAIL=email)


def snapshot(dest, version, sha, config, branch="main"):
    """git init dest, ONE commit with configured identity. No remote, no push."""
    env = _ident_env(config)
    run = lambda *a: subprocess.run(["git", "-C", str(dest), *a], check=True, env=env,
                                    stdout=subprocess.DEVNULL)
    run("init", "-q", "-b", branch)
    run("add", "-A")
    run("-c", "commit.gpgsign=false", "commit", "-q", "-m",
        f"Release {version} (snapshot of {config.get('source_name', 'source')}@{sha[:12]})")
    bad = _git_identity_hits(Path(dest), config)
    if bad:
        raise SystemExit("snapshot: identity/leak check failed on commit: " + ", ".join(bad))


def _tag_re(config):
    return re.compile("^%s\\d+\\.\\d+\\.\\d+$" % re.escape(config.get("tag_prefix", "v")))


def _pyproject_version(tree):
    f = Path(tree) / "pyproject.toml"
    if not f.exists():
        return None
    in_proj = False
    for line in f.read_text(encoding="utf-8").splitlines():
        if line.startswith("["):
            in_proj = line.strip() == "[project]"
        elif in_proj:
            m = re.match(r'\s*version\s*=\s*"([^"]+)"', line)
            if m:
                return m.group(1)
    return None


def _version_problem(version, tree, config):
    """None if the tag matches the configured version source, else a message.
    pyproject: tag minus prefix must equal [project] version. ldflags/none: no file check."""
    src = config.get("version_source", "none")
    if src not in ("pyproject", "ldflags", "none"):
        return "unknown version_source %r" % src
    if src != "pyproject":
        return None
    want = version[len(config.get("tag_prefix", "v")):]
    have = _pyproject_version(tree)
    if have != want:
        return "tag %s != pyproject version %s" % (version, have)
    return None


def release(version, sha, out_dir, config, dry_run=False, repo="."):
    """Build snapshot commit + tag + bundle. Never pushes, never adds a remote."""
    if not _tag_re(config).match(version):
        print("release: bad version %r (want %sX.Y.Z)" % (version, config.get("tag_prefix", "v")),
              file=sys.stderr)
        return 2
    todo = [k for k in ("public_author_name", "public_author_email", "license")
            if "TODO" in str(config.get(k, ""))]
    if todo:
        msg = "placeholder config fields: " + ", ".join(todo)
        if not dry_run:
            print("release: refusing, " + msg, file=sys.stderr)
            return 2
        print("WARNING: " + msg, file=sys.stderr)
    tmp = tempfile.mkdtemp(prefix="release-") if dry_run else None
    base = Path(tmp) if dry_run else Path(out_dir or "build/release/%s" % version)
    try:
        tree = base / "tree"
        bundle = (base / ("%s-%s.bundle" % (config.get("bundle_name", config.get("dist_name", "release")),
                                      version))).resolve()
        full = export(sha, tree, dict(config, strip_notebook_outputs="always"), repo=repo)
        if not (tree / "LICENSE").exists() and not dry_run:
            print("release: refusing, LICENSE missing from tree", file=sys.stderr)
            return 2
        problem = _version_problem(version, tree, config)
        if problem:
            if not dry_run:
                print("release: refusing, " + problem, file=sys.stderr)
                return 2
            print("WARNING: " + problem + " (bump before the real release)", file=sys.stderr)
        hits = leak_check(tree, config)
        for h in hits:
            print(h)
        if hits:
            print("release: leak-check FAIL (%d hits); nothing committed" % len(hits))
            return 1
        print("leak-check: OK")
        branch = "release/" + version
        snapshot(tree, version, full, config, branch=branch)
        env = _ident_env(config)
        git = lambda *a: subprocess.run(["git", "-C", str(tree), *a], check=True, env=env,
                                        stdout=subprocess.DEVNULL)
        git("-c", "tag.gpgsign=false", "tag", "-a", version, "-m", "Release " + version)
        git("bundle", "create", str(bundle), branch, version)
        git("bundle", "verify", str(bundle))
        snap = subprocess.check_output(["git", "-C", str(tree), "rev-parse", "HEAD"],
                                       text=True).strip()
        url = config.get("github_url", "<github_url>")
        print("snapshot commit: %s" % snap)
        print("bundle: %s%s" % (bundle, " (dry-run, deleted on exit)" if dry_run else ""))
        name, email = config["public_author_name"], config["public_author_email"]
        ident = '-c user.name="%s" -c user.email="%s"' % (name, email)
        print("\nHuman push steps (plain shell, inside any clone; identity is forced so the")
        print("public history never carries a personal or bot identity):")
        print("  git fetch %s %s:%s" % (bundle, branch, branch))
        print("  git fetch %s main:gh-main" % url)
        print("  git switch -c publish/%s gh-main" % version)
        print("  git read-tree -u --reset %s" % branch)
        print('  git %s commit --author="%s <%s>" -m "Release %s"' % (ident, name, email, version))
        print("  python3 %s leak-check . --config %s --range gh-main..HEAD"
              % (Path(__file__).resolve(), CONFIG_PATH.resolve()))
        print("  git push %s publish/%s:refs/heads/main" % (url, version))
        # The bundle carries a tag of the same name on the parentless snapshot commit and
        # the fetch above auto-follows it; delete it so the tag lands on the publish commit.
        print("  git tag -d %s" % version)
        print('  git %s tag -a %s -m "Release %s"' % (ident, version, version))
        print("  git push %s refs/tags/%s" % (url, version))
        print("  git ls-remote %s refs/heads/main 'refs/tags/%s^{}'   # both SHAs must match"
              % (url, version))
        print("(the tag push triggers the publish workflow: PyPI upload + GitHub Release)")
        return 0
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export")
    e.add_argument("--sha", default="HEAD")
    e.add_argument("--dest", required=True)
    e.add_argument("--config", default=str(CONFIG_PATH))
    e.add_argument("--commit", action="store_true")
    e.add_argument("--version", default="v0.0.0")
    e.add_argument("--repo", default=".")
    lc = sub.add_parser("leak-check")
    lc.add_argument("dir")
    lc.add_argument("--config", default=str(CONFIG_PATH))
    lc.add_argument("--range", dest="rev_range", help="git rev range for the identity check")
    sub.add_parser("script-info")
    r = sub.add_parser("release")
    r.add_argument("--version", required=True)
    r.add_argument("--sha", default="HEAD")
    r.add_argument("--out-dir")
    r.add_argument("--config", default=str(CONFIG_PATH))
    r.add_argument("--dry-run", action="store_true")
    r.add_argument("--repo", default=".")
    a = ap.parse_args(argv)
    if a.cmd == "release":
        return release(a.version, a.sha, a.out_dir, load_config(a.config), a.dry_run,
                       repo=a.repo)
    if a.cmd == "script-info":
        sha = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        print("publish_snapshot SCRIPT_VERSION=%s sha256=%s" % (SCRIPT_VERSION, sha))
        return 0
    if a.cmd == "leak-check":
        cfg = load_config(a.config) if Path(a.config).exists() else None
        hits = leak_check(a.dir, cfg, a.rev_range)
        for h in hits:
            print(h)
        print("leak-check: %s" % ("FAIL (%d hits)" % len(hits) if hits else "OK"))
        return 1 if hits else 0
    cfg = load_config(a.config)
    full = export(a.sha, a.dest, cfg, repo=a.repo)
    hits = leak_check(a.dest, cfg)
    for h in hits:
        print(h)
    if hits:
        print("export: leak-check FAIL (%d hits); not committing" % len(hits))
        return 1
    if a.commit:
        snapshot(a.dest, a.version, full, cfg)
    print("export OK: %s @ %s" % (a.dest, full[:12]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
