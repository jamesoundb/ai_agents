---
name: "k8s-rbac-review audits who can do what before a security review"
tags: ["triggering", "k8s-rbac-review", "cluster-graph"]
runs: 3
max_turns: 15
timeout_seconds: 600
allowed_tools: ["Bash", "Read", "Glob", "Grep", "Skill", "Edit", "Write"]
---
Security is reviewing our test cluster next week. Who can do what in the kg-helm namespace, which service
accounts can read secrets, and what should we fix first? A teammate saved the cluster state with kubegraph
into `cluster-snapshot/`; there is no cluster access from here. Our RBAC manifests are in `manifests/`.
