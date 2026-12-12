---
name: k8s-workload-triage
description: >
  Use when one workload, pod, Job, Service or custom resource fails, restarts or is unreachable:
  the cause from the live cluster with quoted evidence and logs, and the fix as a manifest change.
allowed-tools: Bash(*/cluster-graph/scripts/run.sh *), Bash(*/k8s-workload-triage/../cluster-graph/scripts/run.sh *), Bash(kubectl config current-context), Bash(kubectl get *), Bash(kubectl describe *), Bash(kubectl logs *), Bash(kubectl apply --dry-run=*), Read, Edit, Glob, Grep
---

# k8s-workload-triage: cause, evidence, fix in the manifest

Call `../cluster-graph/scripts/run.sh` by installed path from CWD, one command per call (no `cd`, vars, pipes, or chains). **Read-only against the cluster** (never mutating `kubectl`); fixes go into manifests or Helm values.

## Procedure

1. **Context:** `kubectl config current-context`; ask if unclear, pass `--context NAME` (or `--from DIR` for snapshots). Sandboxed Claude Code: prefix direct `kubectl` with `NO_PROXY= no_proxy=`.
2. **One call:** `../cluster-graph/scripts/run.sh why KIND/NAME -n NS --context NAME` (pass multiple objects at once). Returns owner chain, deps, Services, events, `cause:`, `advice:`, logs, `defined at`, `next:`.
3. **Act on the cause class** (not symptoms like Deployment `Unavailable`):

   | cause | action |
   |---|---|
   | `CreateContainerConfigError`, `missing`, `missing key` | create ConfigMap/Secret via GitOps or fix name/key (`used-by` for other refs); **ask before repointing** if no `existing:` is clearly intended |
   | `OOMKilled` / `Killed` (137) | raise `limits.memory` (`show` / `k8s-rightsize`) |
   | `CrashLoopBackOff`, `Error`, `ImagePullBackOff`, `ProbeFailing`, `Unschedulable`, `ReplicaFailure` | quote exact log/event; fix config, image/pullSecret, probe, requests/selectors, or quota/webhook (check over-requesting before node pools) |
   | `NoPods` / `NoReadyEndpoints` / `BackendUnavailable` | align Service selector & pod labels (`why` prints closest) or follow `cause:` |
   | Release `UpgradeFailed` / `InstallFailed` / `DeployedButFailing` / `PendingOperation` | fix chart/values via GitOps; for `PendingOperation` lock, operator runs `helm rollback NAME LAST_GOOD` (printed by `why`) |
   | `RolloutStuck` / healthy but cannot connect | fix/revert new pod template / run `reach SOURCE DEST` (NetPol, DNS, port) |
   | PVC `Pending` / Job `BackoffLimitExceeded`, `DeadlineExceeded` | fix `storageClassName` or Job cmd/`activeDeadlineSeconds`; note `immutable:` (delete & recreate) |
   | `FailedGetResourceMetric` / CR `Ready=False` | fix requests or metrics-server / check operator pod logs (`find <op> --kind pod`) |

4. **Fix in repo:** read ~40 lines around `defined at` (Helm: values file; Kustomize: overlay). If `not defined in this repository`, do not `Grep`. Validate with `kubectl apply --dry-run=client` (and `--dry-run=server` if reachable; skip on saved snapshots and note in **Limits**); run `k8s-manifest-review` on build/test manifests. If `why` printed `immutable:`, include the operator delete-and-recreate step beside the diff.
5. **Verify post-apply:** `why KIND/NAME --refresh` (repeat from step 3 if another cause surfaces).

## Output shape

`cause:` + class first, quoted evidence (status, event, log), fix diff + file, verification command, **Evidence**, and **Limits** (snapshot age, `not collected:`).
