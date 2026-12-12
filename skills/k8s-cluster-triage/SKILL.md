---
name: k8s-cluster-triage
description: >
  Use when a cluster or namespace misbehaves broadly (many pods failing, deploys rejected, nodes
  NotReady, HPAs blind): a live health sweep, shared causes first, each finding with evidence.
allowed-tools: Bash(*/cluster-graph/scripts/run.sh *), Bash(*/k8s-cluster-triage/../cluster-graph/scripts/run.sh *), Bash(kubectl config current-context), Bash(kubectl get *), Bash(kubectl describe *), Bash(kubectl logs *), Bash(kubectl top *), Read
---

# k8s-cluster-triage: one sweep, shared causes first

Call `../cluster-graph/scripts/run.sh` by its installed path from CWD, one command per call (no `cd`, vars, pipes, or chains). **Read-only:** fixes go in manifests/Helm/Terraform; operator actions (cordon, restart, delete) are named, never run.

## Procedure

1. **Context:** `kubectl config current-context`; ask if unclear, pass `--context NAME` (or `--from DIR` for saved snapshots). In sandboxed Claude Code, direct `kubectl` needs `NO_PROXY= no_proxy=`.
2. **Sweep in one call:** `../cluster-graph/scripts/run.sh health --context NAME` (`-n NS`, `--refresh` after a fix).
3. **Triage top-down** (shared causes first):
   - `not collected:` unavailable APIService breaks discovery/HPAs/`kubectl top`; RBAC gaps make the sweep partial — state which.
   - Cluster-scoped: NotReady/cordoned/pressured Nodes, `WebhookUnavailable` (failurePolicy Fail blocks deploys), APIServices, CRDs, Released PVs.
   - `kube-system` / system namespaces: CoreDNS, CNI/kube-proxy, metrics-server, CSI drivers, ingress controller.
   - Capacity line: requested ≈ allocatable means `Unschedulable` is capacity/over-requesting, not a scheduler bug.
   - Workload groups: spot repeated reasons across workloads (table below).
4. **Explain top 1–3 groups in one call:** `why A B C` (first object per group); do not repeat with `kubectl describe`.
5. **Cost/capacity:** run `waste` in one call if asked or capacity-bound.
6. **Report** ranked by blast radius (cluster-wide -> namespace -> workload):

   | # | severity | object | reason | evidence (quoted) | cause | fix and owner |
   |---|---|---|---|---|---|---|

   Include **Not collected**, **Evidence** (commands), and **Limits** (snapshot age; in-pod DNS/connectivity needs exec).

## Shared causes

| `health` pattern | likely shared cause | check with |
|---|---|---|
| many `ImagePullBackOff` (same registry) | registry outage, expired pull secret, egress | `why` one pod |
| many `Unschedulable` (`Insufficient cpu/memory`) | autoscaler at max, small pool, or over-requesting | capacity line, `overview`, cost procedure |
| `Unschedulable` (selector/taint) | node pool labels/taints changed | `show Node/X` |
| `ReplicaFailure` (webhook / quota) | webhook backend down / ResourceQuota full | `WebhookUnavailable` + `used-by`, `QuotaExhausted` |
| HPAs `FailedGetResourceMetric` | metrics-server down (or missing CPU requests) | `why APIService/v1beta1.metrics.k8s.io` |
| failing pods on one node | node NotReady/pressure/disk | `used-by Node/X` |
| one CR kind `Ready=False` everywhere | operator down or missing RBAC | `find <operator> --kind pod`, `why` it |
| several PVCs `Pending` | StorageClass/provisioner/CSI driver | `why` one PVC, `crds` / `kube-system` |
| namespace stuck `Terminating` | missing finalizer controller or dead API group | namespace condition message |
