---
name: k8s-upgrade-readiness
description: >
  Use before a Kubernetes cluster or node-pool upgrade (or when asked if one is safe): API versions the
  target removes still in use, what blocks or loses work in a node drain, single-replica downtime, kubelet skew.
allowed-tools: Bash(*/cluster-graph/scripts/run.sh *), Bash(*/k8s-upgrade-readiness/../cluster-graph/scripts/run.sh *), Bash(kubectl config current-context), Read, Glob, Grep
---

# k8s-upgrade-readiness: what an upgrade would break, before it runs

An upgrade fails or hurts in a few known ways: an API version the target removes is still in a manifest,
a chart or a Helm release record; a PodDisruptionBudget stops the node drains; a workload with one replica
goes down while its node is replaced; a kubelet falls too far behind the new control plane. One query lists
them all. Engine: the `cluster-graph` skill's `scripts/run.sh`, installed side by side (for example
`.claude/skills/cluster-graph/scripts/run.sh` or `.agents/skills/cluster-graph/scripts/run.sh`; written
`../cluster-graph/scripts/run.sh` below). Call it by that path from the working directory, one command per
call: no `cd` into a skill folder, no shell variable, nothing piped or chained after it. Read-only: fixes go
into manifests, charts or Terraform; the upgrade and every operator step are named, never run.

## Procedure

1. **Context and target.** `kubectl config current-context`; ask when it is not clearly the right cluster.
   The target version comes from the developer; without one the query takes the next minor of the server.
   A saved snapshot instead of a cluster: add `--from DIR` to the query.
2. **One call:** `../cluster-graph/scripts/run.sh upgrade --to 1.N --context NAME --repo DIR` (the repository
   whose manifests and charts deploy to the cluster; `--repo` defaults to the working directory's checkout).
3. **Read it top-down; the order is the priority:**
   - `API versions removed by 1.N` are blockers. A manifest line (`file:line ... in batch/v1beta1: removed in
     1.25; use batch/v1`): change its `apiVersion` (and any field the new version renamed) in the
     repository. A Helm release (`its last revision rendered ...`): the chart needs the new version, and
     `helm upgrade` over the stored release fails until an operator rewrites the release record with the
     helm-mapkubeapis plugin; name both. A stored object (`stored as ...`), such as a PodSecurityPolicy that
     has no successor: its replacement (Pod Security Admission labels on the namespaces) comes first.
   - `drain`: a PDB that allows 0 disruptions holds every drain of a node with its pods (GKE honours it for
     up to an hour per node, then evicts anyway): add a replica or relax `minAvailable`/`maxUnavailable` in
     its manifest. A bare pod is evicted and never comes back: give it a controller, or name it for its
     owner. Local data in `emptyDir`/`hostPath` is deleted with the pod: say whose data it is.
     `safe-to-evict: "false"` matters to the cluster autoscaler only; a drain ignores it.
   - `downtime during the node upgrades`: one replica means unavailable while its node drains, and so does
     every replica on one node with no PDB (they are evicted together). Raise `replicas` (and add a PDB with
     `maxUnavailable: 1`), or spread them (`topologySpreadConstraints`), for anything that must stay up;
     accept it for test environments and say so. A Deployment's `strategy` does not matter here: it governs
     rollouts, and a drain evicts regardless of it.
   - `version skew`: a kubelet more than 3 minors behind the target (2 before 1.28) blocks the control plane
     upgrade: that node pool goes first. A control plane moves one minor at a time: list the steps.
4. **What the snapshot cannot see:** node pool surge and max-unavailable, the maintenance window, the
   release channel and managed add-ons are GKE settings (node pool `upgrade_settings` in Terraform, or
   `gcloud container node-pools describe`): hand them to the terraform agent with what the upgrade needs
   (for example surge 1, unavailable 0 for a pool whose workloads have one replica).
5. **Report**, blockers first:

   | # | blocker or risk | object (file:line or id) | evidence (quoted) | fix and owner |
   |---|---|---|---|---|

   then the upgrade order (node pools that must go first, the control plane steps), "Evidence" (the
   command) and "Limits" (snapshot age; manifests outside `--repo`; GKE settings not checked).
