# Releasing nexus-lite

Maintainer doc (not exported to the public snapshot). The release notes live in `CHANGELOG.md`.

## Branch model (owner decision 2026-11-15, same as qradiomics)

| Branch | Role |
|--------|------|
| `dev` | Development. The lab checkout tracks it. Feature branches merge here or to `main` (the two carry the same code). |
| `main` | Release prep. Always releasable; internal-only code lives in the in-repo package `nexus_lite_private/`, not on a separate branch. |
| `release/vX.Y.Z` | Scrubbed snapshot built by `scripts/publish_snapshot.py release` (bundle branch). |
| `public` (GitHub `main`) | One squash commit per release, tag `vX.Y.Z`, fast-forward only. |

`dev` and `main` have no code delta: private features are not a branch difference. `nexus_lite_private/` (internal compute backends, the `nexus-remote-compute` skill, the `glab_stamp` identity wrapper) and `tests_private/` (incl. internal PTY golden recordings) exist in the GitLab repo only. The export allowlist in `scripts/publish_snapshot.json` never lists them and `deny` repeats them, so they cannot reach GitHub.

Public code reaches the private package only through the plugin hook in `nexus_lite.compute`: entry point group `nexus_lite.compute_backends` (name = target, object = backend with `run(**kwargs)`, optional `add_cli_arguments(parser)` and `cli_run(args, **common)`), plus a guarded import of `nexus_lite_private` (its `COMPUTE_BACKENDS` mapping). `nexus-lite info` reports whether the overlay is installed and which targets exist. `pyproject.toml` packages `nexus_lite*` and `nexus_lite_private*`; a build from the exported tree has no private directory, so the wheel ships `nexus_lite*` only.

Before a release check, on the exported tree: `git grep -nE "turing|slurm|sbatch|srun"` is empty, the suite is green without the private package, and `unzip -l` of the built wheel shows no `nexus_lite_private`.

## Policy

- GitLab is for development only. All history lives there.
- GitHub `main` keeps release history: one squash commit per release, stacked on the previous release, tagged `vX.Y.Z`, fast-forward only. No dev history, no force push.
- Public author and committer are always `Wookjin Choi <wookjin.choi@jefferson.edu>`. The script forces it for the snapshot commit and rejects any other commit identity (author or committer) or internal string (`nexus.local`, `ser4988`, `tju.edu` hosts, `/home/`, `wxc151` paths, `nexus.code#N`-style refs) in the exported files. Earlier GitHub history has mixed authors (bot, noreply); do not repeat it.
- A release is pushed by a human from a plain shell. Agents cannot push to github.com (push gate, by design). `scripts/publish_snapshot.py` never pushes and never adds remotes.
- Package: PyPI `nexus-lite`, published by GitHub Actions trusted publishing (OIDC, no stored token) when a `v*` tag is pushed. License MIT, copyright "Choi Lab (Thomas Jefferson University)".
- External contact: GitHub Issues only. Pull requests are not merged on GitHub (see `CONTRIBUTING.md`).

## Procedure

1. Bump `version` in `pyproject.toml` (`[project]`), add a `## vX.Y.Z` section to `CHANGELOG.md`, merge to GitLab `main`. The tag must equal the pyproject version (script and `publish.yml` both check it).
2. Local package check (optional but cheap):

       python -m pip install build twine
       python -m build && python -m twine check dist/*

3. Dry run (builds in a temp dir, deletes it, prints the commands):

       python3 scripts/publish_snapshot.py release --version vX.Y.Z --dry-run

   Leak-check must print `OK`. Any hit blocks the release (rc 1). The dry run reads the committed `HEAD`, not the working tree.
4. Real run (default output `build/release/vX.Y.Z/`, gitignored):

       python3 scripts/publish_snapshot.py release --version vX.Y.Z

   Notebook outputs are always stripped. Result: bundle `nexus-lite-vX.Y.Z.bundle` holding branch `release/vX.Y.Z` and annotated tag `vX.Y.Z`.
5. Human publish: run the commands the script prints, from a plain shell inside a clone of the GitHub repo (`gh` token needs the `workflow` scope). They fetch the bundle, branch from `github/main`, `read-tree` the snapshot, commit with the forced identity, run `leak-check . --config <checkout>/scripts/publish_snapshot.json --range gh-main..HEAD` (script and config come from the GitLab checkout; they are not in the GitHub clone) (identity of the new commit), push `publish/vX.Y.Z:refs/heads/main`, then tag and push the tag. Pushing the tag triggers `publish.yml` (build, `twine check`, PyPI upload, GitHub Release with the dist files).

   `main` only advances by fast-forward. If the push is rejected, fetch and redo the branch. Tag the GitHub publish commit, never the GitLab commit or the bundle tag.

   Prohibited: any force push to GitHub, especially `git push --force <github_url> release/vX.Y.Z:refs/heads/main`. It replaces release history and drops tags.

6. Verify: `main` has one new commit on top of the previous release authored by the public identity, tag `vX.Y.Z` points at it, CI and Publish are green, the version is on PyPI (`pip install nexus-lite==X.Y.Z` in a fresh venv imports `nexus_lite`), the GitHub Release has the sdist and wheel.

## Leak gate on every MR

CI job `public-leak-check` (`.gitlab-ci.yml`) exports the allowlisted tree of the pipeline commit and runs `leak-check` on it, on every MR and on main. Any internal issue/MR ref, host, uuid fixture or agent path in an exported file fails the pipeline. MRs must pass it before merge. Locally: `python3 scripts/publish_snapshot.py export --sha HEAD --dest /tmp/ex --config scripts/publish_snapshot.json`. Fix the file; never widen the patterns to silence a hit.

## One-time GitHub history identity cleanup (2026-11, owner-authorized exception)

The "no force push" rule above has exactly one authorized exception: a single history rewrite per owner decision. Public history still carries identities `taznux@gmail.com`, `wxc151+nexus-bot@jefferson.edu`, `choilab-jefferson@users.noreply.github.com` and a `Nexus-Agent` commit trailer. A human rewrites every author and committer to `Wookjin Choi <wookjin.choi@jefferson.edu>`, strips `Nexus-*` trailers, force-pushes `main` and the tags, then restores protection: `main` protection must be relaxed for the push and restored right after. Exact ordered commands are in the hand-off note on nexus/nexus#283. After it is done, the no-force-push rule applies again with no exception.

## One-time setup

### PyPI trusted publisher

1. Create the project on PyPI (first release: *pending publisher*, so no token is ever needed): pypi.org -> Your account -> Publishing -> add a pending publisher.
2. Fields: PyPI project `nexus-lite`, owner `choilab-jefferson`, repository `nexus.lite`, workflow `publish.yml`, environment `pypi`.
3. GitHub repo -> Settings -> Environments -> create `pypi` (optionally require a reviewer to approve each publish).
4. No `PYPI_API_TOKEN` secret anywhere. If one exists, delete it.

### GitHub repository settings

- Branch protection on `main`: no force push, no deletion, require the `Nexus-Lite & QRadiomics CI` check to pass.
- Tag protection (rules) for `v*`: no deletion or update.
- Issues: on. Pull requests: leave open for visibility but state in `CONTRIBUTING.md` that they are not merged (close with a pointer). Discussions: off. Wiki and Projects: off.
- Topics: `agents`, `multi-agent`, `colab`, `llm`, `python`. Description and website: match `pyproject.toml`.
- Actions: allow GitHub-authored and `pypa/*` actions; default workflow permissions read-only.

## Shared script with loom

`scripts/publish_snapshot.py` is one script shared with nexus.loom: byte-identical in both repos, all repo specifics in each repo's `scripts/publish_snapshot.json` (`dist_name`, `source_name`, `bundle_name`, `tag_prefix`, `version_source` = `pyproject` | `ldflags` | `none`, `allowlist`, `extra_leak_patterns`, author, license, `github_url`).

Sync rule: change the script in one repo only, bump `SCRIPT_VERSION`, copy it byte-for-byte to the other repo in the same working session, and check that both print the same line:

    python3 scripts/publish_snapshot.py script-info

(`SCRIPT_VERSION` and sha256). A mismatch blocks a release in either repo. Repo-specific behaviour goes in the JSON, never in a forked script.
