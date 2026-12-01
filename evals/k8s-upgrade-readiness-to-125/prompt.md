---
name: "k8s-upgrade-readiness finds what blocks an upgrade to 1.25"
tags: ["triggering", "k8s-upgrade-readiness", "cluster-graph"]
runs: 3
max_turns: 14
timeout_seconds: 600
allowed_tools: ["Bash", "Read", "Glob", "Grep", "Skill", "Edit", "Write"]
---
We want to upgrade our test cluster from 1.24 to 1.25 next week. A teammate saved the cluster state with
kubegraph into `cluster-snapshot/`; there is no cluster access from here. Our manifests are in `manifests/`.
Is it safe, and what do we have to fix first?
