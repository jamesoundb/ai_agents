---
name: k8s-network-policy-review
description: >
  Use when auditing Kubernetes NetworkPolicies in a cluster or namespace, finding default-deny gaps,
  uncovered pods, broad 0.0.0.0/0 or {} selectors, missing DNS egress, CNI enforcement, or authoring
  least-privilege NetworkPolicies for workloads.
allowed-tools: Bash(*/cluster-graph/scripts/run.sh *), Bash(*/k8s-network-policy-review/../cluster-graph/scripts/run.sh *), Bash(kubectl config current-context), Read, Glob, Grep
---

# k8s-network-policy-review: NetworkPolicy audit & least-privilege authoring

Call `../cluster-graph/scripts/run.sh` by its installed path from CWD, one command per call (no `cd`, vars, pipes, or chains). **Read-only:** never run mutating `kubectl` or read/print Secret values; fixes belong in manifests, Kustomize overlays, or Helm values.

## Procedure

1. **Context:** `kubectl config current-context`; pass `--context NAME` (ask if unclear) or `--from DIR` for a saved snapshot (`--repo DIR` defaults to CWD checkout).
2. **Audit or author in one call:**

   | Need | Command |
   |---|---|
   | audit all non-system / one namespace | `../cluster-graph/scripts/run.sh netpol [-n NS] --context NAME --repo DIR` |
   | verify A -> B path & port | `../cluster-graph/scripts/run.sh reach SRC DST -n NS --context NAME` |
   | author least-privilege policy | `../cluster-graph/scripts/run.sh netpol WORKLOAD -n NS --author --context NAME --repo DIR` |

3. **Triage findings top-down:**
   - **`enforcement:`** checks `kube-system` for a policy-enforcing CNI (`calico`, `cilium`, `anetd`, `antrea`, `weave`, `kube-router`, `canal`). If none, warn prominently first (policies are API-only until on e.g. GKE Dataplane V2/Cilium or Calico).
   - **`not collected:`** note incomplete coverage under `Limits` if `NetworkPolicy` was blocked/excluded.
   - **`default-deny gaps:`** namespaces with workloads lacking default-deny `Ingress` and/or `Egress` (`podSelector: {}`, empty rules).
   - **`uncovered workloads:`** workloads not selected by any `Ingress` and/or `Egress` policy.
   - **`overly broad rules:`** `0.0.0.0/0` / `::/0`, empty `from: [{}]`/`to: [{}]`, bare `namespaceSelector: {}`, or missing `ports`.
   - **`missing DNS egress:`** `Egress`-restricted workloads missing `53/UDP` + `53/TCP` to `kube-dns` (`k8s-app: kube-dns` in `kube-system`).
4. **Author & diff:** inspect only lines around `defined at file:line` (`not defined in this repository` if out-of-band); use `reach` and `netpol --author` to produce minimal YAML diffs at the right layer. Never remove a `default-deny` policy or widen to `0.0.0.0/0` or `{}`.
5. **Report:**

   | # | finding | namespace / workload | policy (`defined at`) | fix and owner |
   |---|---|---|---|---|

   Follow with minimal YAML diffs / authored policies, **Evidence** (commands + `file:line`), and **Limits** (snapshot age, `not collected:`, runtime drops, CNI CRDs like `CiliumNetworkPolicy`/Calico `GlobalNetworkPolicy`, non-pod IPs, unenforced CNI).
