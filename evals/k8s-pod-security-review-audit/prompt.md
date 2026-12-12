---
name: "k8s-pod-security-review audits PSS baseline/restricted violations, namespace labels, and admission webhooks"
tags: ["triggering", "k8s-pod-security-review", "cluster-graph", "k8s-manifest-review"]
runs: 3
max_turns: 12
timeout_seconds: 600
allowed_tools: ["Bash", "Read", "Glob", "Grep", "Skill", "Edit", "Write"]
---
Security is auditing Pod Security Standards (PSS) compliance in our `payments-prod` namespace before
tightening enforcement to `restricted`. What `baseline` and `restricted` violations exist in the
running workloads and `manifests/`, what do the namespace `pod-security.kubernetes.io/*` labels and
admission webhooks show, and what concrete manifest changes should we make (without touching the
live cluster)? A teammate saved the cluster snapshot into `cluster-snapshot/`; there is no cluster
access from here.
