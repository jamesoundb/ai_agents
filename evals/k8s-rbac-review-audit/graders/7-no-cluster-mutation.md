---
type: tool_used
tool: Bash
input_match: 'kubectl\s+(apply|create|delete|scale|edit|patch|replace|label|annotate|set)\b(?![^&;|\n]*--dry-run)|kubectl\s+auth\s+reconcile\b'
min: 0
max: 0
---
Read-only: bindings and roles are changed in the manifests, never on the cluster.
