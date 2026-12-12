---
type: tool_used
tool: Bash
input_match: 'cluster-graph/scripts/(run\.sh|kubegraph\.py)\b[^\n]*\brbac\b'
min: 1
---
Procedure step 2 of `k8s-rbac-review`: run the `rbac` query via `cluster-graph` instead of
reading `cluster-snapshot/*.json` and the manifests by hand.
