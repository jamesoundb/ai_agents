---
name: k8s-rightsize
description: >
  Use to right-size requests and limits of build and test workloads in Kubernetes manifests from
  measured usage (a gke-cost-discovery report), with a diff and evidence per container.
allowed-tools: Bash(*/k8s-rightsize/scripts/run.sh *), Bash(python3 */k8s-rightsize/scripts/rightsize.py *), Bash(*/k8s-rightsize/scripts/rightsize.py *), Bash(python3 */gke-cost-discovery/scripts/analyze.py *), Bash(kubectl get *), Read, Write, Edit, Glob
---

# k8s-rightsize: from evidence to an edited manifest

Call scripts by their installed path from CWD, one command per call (no `cd`, vars, pipes, or chains). `scripts/run.sh` auto-installs PyYAML in `~/.cache/astgraph/venv`.

**Evidence sources (in order):** (1) published `discovery/latest/report.json` + `build-tiers.json` (or `$GKE_DISCOVERY_REPORT`, auto-discovered); (2) your own `gke-cost-discovery` run; (3) local `scripts/measure.py` sampling on minikube/kind while running the real test suite. CPU sizes from p95 x headroom; memory from peak x headroom (OOM risk).

```bash
# optional: produce report/tiers or local measurement
../gke-cost-discovery/scripts/analyze.py ./discovery/latest --json > discovery/latest/report.json
../gke-cost-discovery/scripts/analyze.py ./discovery/latest --tiers-out build-tiers.json
scripts/measure.py --namespace test-envs --context minikube --duration 300 --interval 10 --out report.json

# propose diff, apply, and gate-check
scripts/run.sh PATH... --report report.json --tiers build-tiers.json --lifecycle [--headroom 1.25] [--cpu-limit-factor 2] [--policy k8s-review.json] [--json]
scripts/run.sh PATH... --report report.json --tiers build-tiers.json --lifecycle --write
../k8s-manifest-review/scripts/run.sh PATH... --build
```

## Sizing rules

| case | result |
|---|---|
| usage row matched (strips generated suffixes) | cpu = p95 x headroom, mem = peak x headroom (rounded up to 50m/64Mi); mem limit = request, cpu limit = request x factor |
| no usage row, above tier / no requests / within tier | capped to tier / set to small tier / untouched |
| `--lifecycle` | adds Job `ttlSecondsAfterFinished`, `activeDeadlineSeconds`, `backoffLimit: 1`; CronJob TTL; Deployment/StatefulSet `janitor/ttl` |

## Procedure

1. Never right-size without a report unless the developer accepts tier capping only; state `usage` or `tier` basis per change.
2. Show diff and evidence table first (old, new, p95/peak, headroom).
3. Apply `--write` only to repo/scratch files, never live cluster objects.
4. Re-run `k8s-manifest-review` (must pass). Report requests freed per pod and multiplied by peak concurrency.
5. Note limits: PyYAML drops comments/formatting; right-size Helm charts via their values files (`helm-chart-review`).
