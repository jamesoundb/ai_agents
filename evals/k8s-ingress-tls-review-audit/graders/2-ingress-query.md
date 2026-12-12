---
type: tool_used
tool: Bash
input_match: 'cluster-graph/scripts/(run\.sh|kubegraph\.py)\b[^\n]*\bingress\b'
min: 1
---
Runs the cluster-graph `ingress` query (with `--from cluster-snapshot`) instead of manually parsing snapshot JSONs.
