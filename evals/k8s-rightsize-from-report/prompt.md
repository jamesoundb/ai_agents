---
name: "k8s-rightsize updates manifests from usage report and tier fallback"
tags: ["triggering", "k8s-rightsize", "cost"]
runs: 3
max_turns: 20
timeout_seconds: 600
allowed_tools: ["Bash", "Read", "Glob", "Grep", "Skill", "Write", "Edit"]
---
Right-size the Kubernetes manifests in `manifests/` (including missing lifecycle settings)
using `discovery/latest/report.json` and `build-tiers.json`, apply the changes to `manifests/`,
and verify with `k8s-manifest-review` without touching any live cluster.
