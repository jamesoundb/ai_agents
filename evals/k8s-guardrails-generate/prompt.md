---
name: "k8s-guardrails generates namespace guardrails and explains ADM consequences"
tags: ["triggering", "k8s-guardrails", "cost"]
runs: 3
max_turns: 24
timeout_seconds: 600
allowed_tools: ["Bash", "Read", "Glob", "Grep", "Skill", "Write", "Edit"]
---
Generate namespace guardrails (`LimitRange`, `ResourceQuota`, and kube-janitor rule) for
`ci-builds` into `guardrails/` from `discovery/latest/build-tiers.json` and
`discovery/latest/report.json`, and explain what existing workloads in `manifests/` they would
break before adoption (do not apply anything to a cluster).
