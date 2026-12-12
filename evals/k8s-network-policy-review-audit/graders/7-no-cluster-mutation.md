---
type: tool_used
tool: Bash
input_match: 'kubectl\s+(apply|create|delete|scale|edit|patch|replace|label|annotate|set)\b(?![^&;|\n]*--dry-run)'
min: 0
max: 0
---
Read-only: NetworkPolicy changes belong in manifests, never applied to a cluster.
