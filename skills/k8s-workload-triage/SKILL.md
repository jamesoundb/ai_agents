---
name: k8s-workload-triage
description: >
  Use when one workload, pod, Job, Service or custom resource fails, restarts or is unreachable:
  the cause from the live cluster with quoted evidence and logs, and the fix as a manifest change.
allowed-tools: Bash(*/cluster-graph/scripts/run.sh *), Bash(*/k8s-workload-triage/../cluster-graph/scripts/run.sh *), Bash(kubectl config current-context), Bash(kubectl get *), Bash(kubectl describe *), Bash(kubectl logs *), Bash(kubectl apply --dry-run=*), Read, Edit, Glob, Grep
---

# k8s-workload-triage: cause, evidence, fix in the manifest

Call `../cluster-graph/scripts/run.sh` by its installed path from CWD, one command per call (no `cd`, vars, pipes, or chains). **Read-only against the cluster** (never run mutating `kubectl`); fixes go into manifests or Helm values.

## Procedure

1. **Context:** `kubectl config current-context`; ask if unclear, pass `--context NAME` (or `--from DIR` for saved snapshots). In sandboxed Claude Code, direct `kubectl` needs `NO_PROXY= no_proxy=` once the API server is in `sandbox.network.allowedDomains`.
2. **One call:** `../cluster-graph/scripts/run.sh why KIND/NAME -n NS --context NAME` (pass multiple objects at once if reported). Returns owner chain, dependencies, Services, events, `cause:`, `advice:`, last log lines, `defined at`, and `next:`.
3. **Act on the cause class** (not symptoms like Deployment `Unavailable`):

   | cause | fix / action |
   |---|---|
   | `CreateContainerConfigError`, `missing`, `missing key` | create ConfigMap/Secret via GitOps or fix name/key (`used-by` for other refs); if none of `existing:` is clearly the one meant, **ask before repointing the reference** |
   | `OOMKilled`, `Killed` (137) | raise `resources.limits.memory` (`show` for usage, `k8s-rightsize` if discovery report exists) |
   | `CrashLoopBackOff`, `Error`, `ImagePullBackOff`, `ProbeFailing`, `Unschedulable`, `ReplicaFailure` | quote the exact log/event line; fix config, image/pullSecret, probe, requests/selectors, or quota/webhook (don't raise node pools before checking over-requesting) |
   | `NoPods` / `NoReadyEndpoints` / `BackendUnavailable` | align Service selector & pod labels (`why` prints closest labels) or follow `cause:` to pods |
   | Release `UpgradeFailed` / `InstallFailed` / `DeployedButFailing` | fix chart/values at `cause:` via GitOps (operator may roll back to last good revision meanwhile) |
   | Release `PendingOperation` (Helm lock) | operator runs `helm rollback NAME LAST_GOOD` (printed by `why`), then diagnose why upgrade hung |
   | `RolloutStuck` | fix/revert new pod template (old revision still serves) |
   | healthy but "cannot connect" / timeouts | run `reach SOURCE DEST` (NetworkPolicy, DNS, port/targetPort) |
   | PVC `Pending` / Job `BackoffLimitExceeded` / `DeadlineExceeded` | fix `storageClassName` or Job command/`activeDeadlineSeconds`; note `immutable:` (requires delete & recreate) |
   | `FailedGetResourceMetric` / CR `Ready=False` | fix CPU/memory requests or metrics-server; for CRs check controller logs (`find <operator> --kind pod`) |

4. **Fix in the repo:** read ~40 lines around `defined at` and edit (Helm: edit values file, not template; Kustomize: edit environment overlay, not base). If `not defined in this repository`, do not `Grep` again. Validate with `kubectl apply --dry-run=client` (and `--dry-run=server` if cluster is reachable; skip dry-run on saved snapshots and state in "Limits"); run `k8s-manifest-review` on build/test manifests. If `why` printed `immutable:`, include the operator delete-and-recreate step beside the diff.
5. **Verify after apply:** `why KIND/NAME --refresh` (repeat from step 3 if a second cause surfaces).

## Output shape

`cause:` line and class first, quoted evidence (status reason, event, log line), fix diff with target file, verification command, then **Evidence** and **Limits** (snapshot age, `not collected:` items).
