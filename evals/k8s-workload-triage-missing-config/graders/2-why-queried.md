---
type: tool_used
tool: Bash
input_match: 'cluster-graph/scripts/(run\.sh|kubegraph\.py)\b[^\n]*\bwhy\b'
min: 1
---
Procedure step 2: one `why` call gives the cause chain, events and `defined at`, instead of reading the
snapshot JSON or a `kubectl get/describe` loop.
