---
name: "gke-cost-discovery reports unallocated vs unused waste and writes build-tiers.json"
tags: ["triggering", "gke-cost-discovery", "cost"]
runs: 3
max_turns: 12
timeout_seconds: 600
allowed_tools: ["Bash", "Read", "Glob", "Grep", "Skill", "Write", "Edit"]
---
We have a GKE discovery snapshot already collected in `discovery/` (no live cluster or gcloud
access). Why does this cluster cost so much, what are the top recommendations and any missing
inputs from the snapshot, and please write the derived `build-tiers.json` in the workspace root.
