---
type: tool_used
tool: Bash
input_match: 'cluster-graph/scripts/(run\.sh|kubegraph\.py)\b[^\n]*\bhygiene\b'
min: 1
---
Grounded on: `cluster-graph/scripts/run.sh hygiene -n app-prod --from cluster-snapshot --repo .`
which outputs `hygiene: 11 finding(s) in app-prod`.
