---
name: gke-cost-discovery
description: >
  Use when asked why a GKE cluster costs too much, to derive build size tiers, or before tuning node
  pools: unused vs unallocated capacity, over-requested workloads, stale test environments.
allowed-tools: Bash(*/gke-cost-discovery/scripts/collect.sh *), Bash(*/gke-cost-discovery/scripts/analyze.py *), Bash(*/gke-cost-discovery/scripts/synth.py *), Bash(python3 */gke-cost-discovery/scripts/*), Bash(gcloud * describe *), Bash(gcloud * list *), Bash(gcloud * get-credentials *), Bash(kubectl get *), Bash(kubectl top *), Read, Write
---

# gke-cost-discovery: measure before you cut

Two read-only scripts: `scripts/collect.sh` gathers evidence (missing sources become `MISSING-*` notes); `scripts/analyze.py` produces a waste report, top offenders, proposed build tiers, and recommendations. Call by installed path from CWD, one command per call (no `cd`, vars, pipes, or chains).

```bash
set -a; . ./gke-cost-discovery.env; set +a
scripts/collect.sh ./discovery/latest
scripts/analyze.py ./discovery/latest [--build-namespaces a,b] [--headroom 1.25] [--idle-hours 4] [--tiers-out build-tiers.json] [--json]
# demo only (never cluster evidence): scripts/synth.py /tmp/discovery-demo && scripts/analyze.py /tmp/discovery-demo
```

## Waste model (read in order)

1. **Unallocated** (`allocatable - requested`): cluster/node-pool fault (min sizes, machine shapes, scale-down blockers like bare pods/`safe-to-evict=false`/PDBs, on-demand pools). Fix node pools before manifests if this dominates.
2. **Unused** (`requested - p95`): manifest fault (over-requested templates). Report lists top offenders, recommended request (`p95 x headroom`), and est. monthly waste.
3. **Lifecycle waste**: stale test envs, Jobs without TTL/deadline, lingering completed pods, pods without requests.
4. **Demand (TeamCity)**: builds/day, peak/mean concurrency (sizes build pool max; min usually 0), duration vs queue time.
5. **Namespaces by cost**: ranked monthly estimate (or actuals from `billing.csv`), p95 utilization, and applicable mitigations.

## Procedure

1. Locate or ask for `.env` values (project, cluster, location, build namespaces, TeamCity URL/token); run anyway if some are missing.
2. Run `collect.sh` then `analyze.py` (strictly read-only).
3. Present "Where the waste is" numbers first, then top 3 Recommendations with their quoted evidence lines.
4. Write `--tiers-out build-tiers.json` beside build manifests for `k8s-manifest-review` and `k8s-guardrails`.
5. Note that dollar figures are list-price estimates for ranking; billing export is the authority.

**Read-only access needed:** `roles/container.clusterViewer`, `monitoring.viewer`, `logging.viewer`, cluster `view`, read-only TeamCity token. Metrics/queries: `reference/metrics.md`; autoscaler codes: `reference/autoscaler-reasons.md`; pricing: `reference/pricing.json`.
