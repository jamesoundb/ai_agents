---
type: regex
target: {source: file, path: manifests/preview-api.yaml}
pattern: 'janitor/ttl:\s*["'']?\d+h["'']?[\s\S]{0,600}requests:\s*\n\s*cpu:\s*["'']?2["'']?\s*\n\s*memory:\s*["'']?4Gi["'']?'
match: "contains"
---
Verified against real `rightsize.py --lifecycle --write` output: `preview-api` has no usage row,
so it is capped at the `medium` tier (`2` cpu / `4Gi` requests, `4` / `4Gi` limits) and gets
`janitor/ttl: 8h`.
