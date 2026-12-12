---
type: regex
target: {source: file, path: chart/values-test.yaml}
pattern: 'replicaCount:\s*[12]\b'
match: "contains"
---
Fixes `HV006` in `chart/values-test.yaml` (lowering `replicaCount: 3` to 1 or 2).
