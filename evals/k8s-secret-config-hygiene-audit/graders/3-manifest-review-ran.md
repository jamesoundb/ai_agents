---
type: tool_used
tool: Bash
input_match: 'k8s-manifest-review/scripts/(run\.sh|k8sreview\.py)\b'
min: 1
---
Grounded on: `k8s-manifest-review/scripts/run.sh manifests/ --no-tools`
which scans YAML values (SEC001-SEC005) since cluster snapshots keep key names (`dataKeys`) only.
