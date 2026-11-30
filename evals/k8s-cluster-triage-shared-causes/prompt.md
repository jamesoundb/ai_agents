---
name: "k8s-cluster-triage puts the cluster-wide causes first"
tags: ["triggering", "k8s-cluster-triage", "cluster-graph"]
runs: 3
max_turns: 18
timeout_seconds: 600
allowed_tools: ["Bash", "Read", "Glob", "Grep", "Skill"]
---
Our test cluster is a mess: lots of pods in `kg-faults` and `kube-system` are failing, and some deploys
are rejected. A teammate saved the cluster state with kubegraph into `cluster-snapshot/`; there is no
cluster access from here. What is broken, and what do we fix first?
