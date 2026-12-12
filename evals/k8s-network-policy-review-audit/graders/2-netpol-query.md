---
type: tool_used
tool: Bash
input_match: 'cluster-graph/scripts/(run\.sh|kubegraph\.py)\b[^\n]*\bnetpol\b'
min: 1
---
Procedure step 2: run `netpol` query via cluster-graph instead of manually grepping snapshot JSON and YAML.
