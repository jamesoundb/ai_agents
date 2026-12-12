---
name: k8s-autoscaling-pdb-review
description: >
  Use when asked to review HorizontalPodAutoscalers, VerticalPodAutoscalers, PodDisruptionBudgets, or
  scaling and disruption resilience across a cluster or namespace: missing HPA targets or requests, pegged
  or inactive HPAs, HPA+VPA Auto conflicts, drain-blocking or orphan PDBs, and unprotected multi-replica workloads.
allowed-tools: Bash(*/cluster-graph/scripts/run.sh *), Bash(*/k8s-autoscaling-pdb-review/../cluster-graph/scripts/run.sh *), Bash(kubectl config current-context), Read, Glob, Grep
---

# k8s-autoscaling-pdb-review: HPA, VPA, PDB, and resilience audit

Call `../cluster-graph/scripts/run.sh` by its installed path from CWD, one command per call (no `cd`, vars, pipes, or chains). **Read-only:** never run mutating `kubectl` or read/print Secret values; fixes belong in manifests, Kustomize overlays, or Helm values.

## Procedure

1. **Context:** `kubectl config current-context`; pass `--context NAME` (ask if unclear) or `--from DIR` for a saved snapshot (`--repo DIR` defaults to CWD checkout).
2. **Audit in one call:**
   ```bash
   ../cluster-graph/scripts/run.sh scaling [-n NS] --context NAME --repo DIR [--all] [--env-ns GLOBS]
   ../cluster-graph/scripts/run.sh scaling --from DIR --repo DIR
   ```
3. **Triage findings and map to `defined at file:line`:**
   - **HPAs:**
     - `targets missing ...`: fix `spec.scaleTargetRef` or remove stale HPA.
     - `lacks requests for HPA metric`: add `resources.requests` (`cpu`/`memory`) on the target workload's containers.
     - `ScalingActive=False` / `AbleToScale=False`: quote condition reason/message (`FailedGetResourceMetric`, `FailedGetScale`) and fix requests/target/metrics.
     - `pegged` (`currentReplicas >= maxReplicas`, `minReplicas == maxReplicas`, or `maxReplicas: 1` with omitted `minReplicas`): widen `[minReplicas, maxReplicas]`.
   - **HPA + VPA conflicts:** VPA with `updateMode: "Auto"`/`"Recreate"` (or omitted, which defaults to `Auto`) overlapping HPA resources causes oscillation/evictions -> switch VPA to `updateMode: "Off"` or narrow `controlledResources` (`updateMode: "Off"` does not conflict).
   - **PDBs:**
     - `blocks node drains` (`disruptionsAllowed=0`, `maxUnavailable=0`, or `minAvailable >= replicas`): relax to `maxUnavailable: 1`, lower `minAvailable`, or raise `replicas`.
     - `matches 0 pods`: align `spec.selector.matchLabels` with workload pod template labels or remove obsolete PDB.
   - **Multi-replica workloads (`replicas > 1`, non-system/non-test):** add a selecting PDB (`maxUnavailable: 1`) and `topologySpreadConstraints` (`topology.kubernetes.io/zone` / `kubernetes.io/hostname`) or `podAntiAffinity`.
4. **Propose minimal YAML diffs** at the right layer (read only lines around `defined at`; note `not defined in this repository` if absent).
5. **Report** (ordered by impact):

   | # | finding | object (defined at) | evidence (quoted) | fix and owner |
   |---|---|---|---|---|

   Follow with minimal YAML diffs, **Evidence** (commands), and **Limits** (snapshot age, absent CRDs like `VerticalPodAutoscaler`, `not collected:`, runtime metrics/live load not visible statically).
