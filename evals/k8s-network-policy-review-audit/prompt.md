---
name: "k8s-network-policy-review audits NetworkPolicies and authors least-privilege policies"
tags: ["triggering", "k8s-network-policy-review", "cluster-graph"]
runs: 3
max_turns: 14
timeout_seconds: 600
allowed_tools: ["Bash", "Read", "Glob", "Grep", "Skill", "Edit", "Write"]
---
Security is auditing our `payments` namespace before we move it to a policy-enforcing GKE cluster.
Audit the NetworkPolicies in `payments` (default-deny gaps, uncovered workloads, overly broad rules,
DNS egress, and whether the current cluster CNI enforces policies) and draft a least-privilege
NetworkPolicy for `worker` (plus minimal manifest fixes for the gaps found). A teammate saved the
cluster state with kubegraph into `cluster-snapshot/`; there is no cluster access from here. Our
manifests are in `manifests/`.
