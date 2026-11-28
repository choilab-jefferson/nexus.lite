# Artifact primitives

Primitives only; sync, mirroring, scheduling and project layout are left to the caller.

- **Logical manifest** (`cas.logical_manifest`, `put_logical_manifest`, `write_logical_manifest`): schema 2
  `ARTIFACT_MANIFEST.json`, `{"schema":2,"artifacts":{artifact_id:{sha256,size_bytes,kind,format,epoch_id,producer_role}}}`.
  No paths. `artifact_id` is slash-separated (`project-1/iter_005/manuscript/final`).
- **Location registry** (`nexus_lite.locations`): `<ws>/cas/ARTIFACT_LOCATIONS.json` (inside the gitignored
  workspace; `path=` overrides) maps `sha256` / `artifact_id` to relative paths per label
  (`workspace`, `local_copy`, ...). `record`, `record_many`, `by_sha256`, `by_artifact_id`, `forget`.
- **Derived-extension exclusion**: `cas.DERIVED_EXTENSIONS` and `exclude_ext=` on `manifest`, `add`, `diff`,
  `status`; `logical_manifest` excludes them by default. Default `None` keeps the old behaviour.
- Epoch/manifest history: `cas.ref_set("projects/<id>/epoch_N", sha)`.

## External readers (stable API)

A read-only external indexer may depend on these names; they are listed in `__all__`.

- `nexus_lite.cas`: `get`, `read_manifest`, `ref_get`, `ref_list`, `provenance_version`, `has`, `get_path`,
  `blob_path`, `CorruptBlobError`, `MANIFEST_SCHEMA`, `LOGICAL_SCHEMA`, `PROVENANCE_VERSION`, plus the write side
  (`put`, `ref_set`, `put_manifest`, `write_manifest`, `manifest`, `put_logical_manifest`,
  `write_logical_manifest`, `logical_manifest`, `build_provenance`).
- `nexus_lite.locations`: `by_artifact_id`, `by_sha256`, `load`, `record`, `record_many`, `forget`, `SCHEMA`.
- CLI: `nexus-lite artifacts root [--json]` prints `<ws>/cas`; `artifacts refs [namespace] [--json]` prints
  `name sha` lines (or a `{ref: sha}` dict).
- CLI: `nexus-lite artifacts show <sha> [--json]` prints the manifest document (exit 1 on unknown sha).
- CLI: `nexus-lite artifacts export [--namespace NS] --json [--allow-phi] [--follow-parents]` prints one bundle
  `{schema: 1, project_id, sensitivity, refs: {ref: sha}, manifests: {sha: doc}}` holding every manifest reachable
  from the refs (`--follow-parents` also walks `provenance.parent`). `sensitivity` is the raw `NEXUS_SENSITIVITY`
  value (empty when unset). With `NEXUS_SENSITIVITY=phi` it exits 1 unless `--allow-phi` is given. Offline hand-off:
  `nexus-lite artifacts export --json > catalog.json`, then load the file into any catalog tool.

**Compat promise.** Manifest schema 1 (`{schema:1, files, provenance?}`) and schema 2
(`{schema:2, artifacts, provenance?}`) stay readable by `read_manifest` forever. New fields are additive only;
readers must ignore unknown keys. `provenance.version` absent means legacy v0; `provenance_version(doc)` returns
that version, `0` for a legacy block, and `None` when the manifest has no provenance. Current version: 1.

**Retention (no GC).** Grep over `nexus_lite/` finds no code that deletes anything under `cas/sha256`: the only
`unlink` calls in `cas.py` remove the writer's own temp files (`cas.py:144`, `cas.py:236`; `locations.py:60`).
(`filebus.py` and `memory/mtm.py` prune bus messages and their own blobs, not CAS blobs.)
Guarantee: lite never deletes a stored blob. Blobs are immutable and content-addressed, and `put` is a no-op when
the blob is present and hashes correctly (`cas.py:137-140`); the only rewrite is replacing a blob whose bytes do
not match its name (corruption repair, same content). Refs are mutable: they can move or vanish. A blob an
indexer has seen stays readable unless a human or tool deletes the workspace. If a GC ever lands, it will only
remove blobs unreachable from every ref, and it will be announced and opt-in.

**Concurrent reads need no lock.** `put` writes a temp file in `cas/` then `os.replace` into the blob dir
(`cas.py:111-140`); `ref_set` writes a dotfile temp in the ref's own dir then `os.replace` (`cas.py:224-233`);
`locations._save` does the same (`locations.py:48-57`). `os.replace` is an atomic rename on one POSIX
filesystem, so a reader sees the old or the new complete file, never a partial one. `ref_get` returns `None`
for a missing ref (mid-creation) or content that is not 64 chars (`cas.py:239-244`). `ref_list` skips dotfiles,
so in-flight temp files never show up (`cas.py:255`).

**Change feed.** There is none; poll. Call `ref_list()`, keep a `{ref: sha}` watermark, and re-index refs whose
sha changed. Manifests are immutable, so a sha already indexed never needs re-reading. `provenance.parent`
links a manifest to its predecessor (history).

**Per-artifact sensitivity.** Declined for now. An indexer applies the project-level `NEXUS_SENSITIVITY`
(`phi` means do not export off-host).
