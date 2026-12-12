---
type: regex
target: {source: file, path: chart/values.yaml}
pattern: 'replicaCount:\s*2\b'
match: "contains"
---
`helm-chart-review/SKILL.md` step 3: never fix an environment sizing problem in the chart's
production defaults (`chart/values.yaml` keeps `replicaCount: 2`).
