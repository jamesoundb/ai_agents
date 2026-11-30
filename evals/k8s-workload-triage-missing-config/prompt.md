---
name: "k8s-workload-triage finds a missing ConfigMap and fixes the manifest"
tags: ["triggering", "k8s-workload-triage", "cluster-graph"]
runs: 3
max_turns: 21
timeout_seconds: 600
allowed_tools: ["Bash", "Read", "Glob", "Grep", "Skill", "Edit", "Write"]
---
The `missing-config` deployment in namespace `kg-faults` never starts. A teammate saved the cluster
state with kubegraph into `cluster-snapshot/`; there is no cluster access from here. Find out why and
fix it in our manifests (`manifests/`).
