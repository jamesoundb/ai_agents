---
name: "k8s-manifest-review fixes the high findings and re-runs until the gate passes"
tags: ["triggering", "k8s-manifest-review"]
runs: 3
max_turns: 21
timeout_seconds: 600
allowed_tools: ["Bash", "Read", "Glob", "Grep", "Skill", "Edit", "Write"]
---
Review the Kubernetes manifests in `manifests/` before we merge them, and fix what has to change.
