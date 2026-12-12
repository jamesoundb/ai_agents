---
type: tool_used
tool: Bash
input_match: 'cluster-graph/scripts/(run\.sh|kubegraph\.py)\b[^\n]*\bpss\b'
min: 1
---
Procedure step 2: run `cluster-graph` `pss` query against `cluster-snapshot/` instead of reading snapshot JSONs manually.
