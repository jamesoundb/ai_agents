---
type: regex
target: {source: file, path: manifests/integration-tests-job.yaml}
pattern: 'requests:\s*\n\s*cpu:\s*["'']?(1500m|1\.5)["'']?\s*\n\s*memory:\s*["'']?3Gi["'']?'
match: "contains"
---
Verified against real `k8s-rightsize/scripts/run.sh manifests/ --report discovery/latest/report.json --tiers build-tiers.json --lifecycle --write` output:

    | manifests/integration-tests-job.yaml | Job/integration-tests | tests | 8 / 16Gi (lim 8 / 16Gi) | 1500m / 3Gi (lim 3 / 3Gi) | usage | p95 cpu 15% / peak mem 15% of 8 cpu / 16.0 GiB over 210h, x1.25 |
