# Loom radiomics multi-agent: real runs

- Date: 2026-10-31. Loom: `loom v0.2.0 (commit c0d2e8e)` (`LOOM_BIN=~/.local/bin/loom`).
- Providers: `anthropic` (claude-haiku-5-5), `gemini` (gemini-3.8-flash); both real, no mock. `LOOM_MAX_OUTPUT_TOKENS=8192`.
- Command per task: `--providers anthropic,gemini --task <name> --json-out ... --log-file ...` (baseline on, 1 run, `--rounds 3` default).
- Artifacts (JSON, logs, launcher): `/home/wxc151/.local/share/nexus/artifacts/pfpfabbcpmb7s04c0x17h/loom-radiomics-real/` (`run1/` = first, pre-fix run).

## Final results (run 2, after the fixes below)

| task | multi-agent hidden | rounds | agent attempts failed / total | fallbacks | baseline (1 agent) | multi-agent wall |
|---|---|---|---|---|---|---|
| radiomics-firstorder | 32/32 | 1 | 2 / 8 | worker-2 gemini failed twice (`-c` policy violation) -> anthropic | 32/32 | 234 s |
| radiomics-texture | 34/34 | 1 | 0 / 6 | none (baseline anthropic retry 1) | 34/34 | 102 s |
| radiomics-stats | 25/25 | 1 | 2 / 8 | worker-3 anthropic and worker-4 gemini each failed once, then succeeded on retry | 25/25 | 225 s |

## Run 1 (before fixes), for the record
firstorder 32/32 but RESULT FAIL (worker discretise.py last attempt failed), baseline 0/32; stats 25/25 PASS, baseline 0/25;
texture 0/34 after 3 rounds (reviewer: `max turns (2) exhausted`), baseline 0/34. Many anthropic attempts failed with empty errors.

## Fixes (framework bugs, found by real runs)
1. `agent()` child env allowlist dropped `LOOM_*`, so `LOOM_MAX_OUTPUT_TOKENS=8192` never reached loom; default output cap truncated file writes (empty-error failures). Now `LOOM_*` passes through. Test: `test_agent_child_env_passes_loom_vars_only_allowlisted`.
2. Reviewer ran out of its 2 turns (it explores files), failing the run. Reviewer `turns` 2 -> 6. Workers keep the default 8 turns, which was enough once fix 1 was in.
Ensure-loom already honours `LOOM_BIN`; no change needed. Hidden tests untouched.

Note: the real-run hidden totals above (32/34/25) predate the later +1 (roi bool/float mask) and +1 (ICC same-profile) hidden tests, so they are now 33 (firstorder) and 26 (stats); texture is unchanged at 34.

## Not verified
- One run per task: no variance estimate; results are not a statement about model quality.
- Whether fix 2 alone was needed (both fixes applied together before the single rerun).
- Gemini `-c` policy violations and tokenless anthropic failures were not root-caused beyond retry/fallback behaviour.
- Baseline here is single-shot per provider fallback; token counts exclude loom attempts with no usage field.
