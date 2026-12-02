# glab identity stamp

`scripts/nexus-lite-glab` wraps `glab` and appends an attribution block
(`_Nexus Attribution_`, same shape as nexus core) to bodies of
`issue note|create|update` and `mr note|create|update`. Stdlib only; auth is
`GITLAB_TOKEN` from the environment.

```
export NEXUS_LITE_AGENT=my-agent NEXUS_LITE_MODEL=my-model   # model optional
scripts/nexus-lite-glab issue note 12 -m "done"
```

- Block already present: body unchanged. `NEXUS_LITE_AGENT` unset: plain glab.
- Other verbs (`issue list`, `mr view`, `api`, ...) pass straight through.
- Logic: `nexus_lite_private/glab_stamp.py`.
