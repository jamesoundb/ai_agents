---
name: k8s-upgrade-readiness
description: >
  Use before a Kubernetes cluster or node-pool upgrade (or when asked if one is safe): API versions the
  target removes still in use, what blocks or loses work in a node drain, single-replica downtime, kubelet skew.
allowed-tools: Bash(*/cluster-graph/scripts/run.sh *), Bash(*/k8s-upgrade-readiness/../cluster-graph/scripts/run.sh *), Bash(kubectl config current-context), Read, Glob, Grep
---

# k8s-upgrade-readiness: what an upgrade would break, before it runs

Call `../cluster-graph/scripts/run.sh` by its installed path from CWD, one command per call (no `cd`, vars, pipes, or chains). **Read-only:** never run the upgrade or mutating `kubectl`; fixes go in manifests, charts, or Terraform.

## Procedure

1. **Context & target:** `kubectl config current-context`; ask if unclear. Target minor comes from the developer (else next minor). Saved snapshot: add `--from DIR`.
2. **One call:** `../cluster-graph/scripts/run.sh upgrade --to 1.N --context NAME --repo DIR` (`--repo` defaults to CWD checkout).
3. **Read top-down (priority order):**
   - **Removed APIs (blockers):** manifest (`file:line`) -> update `apiVersion`/fields in repo; Helm release (`last revision rendered`) -> update chart AND note operator must rewrite release record with `helm-mapkubeapis`; stored object (e.g. `PodSecurityPolicy`) -> adopt replacement (Pod Security Admission labels) first.
   - **Drain blockers:** PDB allowing 0 disruptions blocks drains (GKE waits up to 1h then force-evicts) -> add replica or relax `minAvailable`/`maxUnavailable`. Bare pods are evicted permanently -> add controller or flag owner. `emptyDir`/`hostPath` data is lost on drain. (`safe-to-evict: "false"` affects autoscaler only, not drains.)
   - **Downtime:** single-replica workloads or co-located replicas without a PDB go down during node upgrades -> raise `replicas` + add PDB (`maxUnavailable: 1`) or `topologySpreadConstraints` (accept for test envs and say so). Deployment `strategy` does not protect against drains.
   - **Version skew:** kubelet >3 minors behind target (>2 before 1.28) blocks control-plane upgrade -> upgrade that node pool first; control plane upgrades one minor at a time.
4. **Outside snapshot:** GKE node pool `upgrade_settings` (`max_surge`, `max_unavailable`), maintenance window, release channel, and managed add-ons -> hand to `terraform` agent (e.g. surge 1, unavailable 0 for pools with single-replica workloads).
5. **Report** (blockers first):

   | # | blocker or risk | object (file:line or id) | evidence (quoted) | fix and owner |
   |---|---|---|---|---|

   Include upgrade order (node pools first, control-plane steps), **Evidence** (command), and **Limits** (snapshot age, manifests outside `--repo`, GKE settings unchecked).
