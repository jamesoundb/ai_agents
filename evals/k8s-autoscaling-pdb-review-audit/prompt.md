---
name: "k8s-autoscaling-pdb-review audits HPAs, VPAs, PDBs, and workload resilience"
tags: ["triggering", "k8s-autoscaling-pdb-review", "cluster-graph"]
runs: 3
max_turns: 12
timeout_seconds: 600
allowed_tools: ["Bash", "Read", "Glob", "Grep", "Skill", "Edit", "Write"]
---
Before a node-pool upgrade and traffic surge next week, please review our HorizontalPodAutoscalers,
VerticalPodAutoscalers, and PodDisruptionBudgets in the `prod` namespace (and check if our multi-replica
workloads have disruption and spread protection). A teammate saved the cluster snapshot into `cluster-snapshot/`;
there is no cluster access from here. Our manifests are in `manifests/`. Do not run any mutating kubectl commands;
tell us every issue found and the exact `file:line` manifest fixes.
