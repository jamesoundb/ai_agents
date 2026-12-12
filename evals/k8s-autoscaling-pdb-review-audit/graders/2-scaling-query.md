---
type: tool_used
tool: Bash
input_match: 'cluster-graph/scripts/(run\.sh|kubegraph\.py)\b[^\n]*\bscaling\b'
min: 1
---
Uses the cluster-graph `scaling` query rather than grepping cluster-snapshot/*.json by hand.
