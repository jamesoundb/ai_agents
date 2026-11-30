---
name: k8s-workload-triage
description: >
  Use when one workload, pod, Job, Service or custom resource fails, restarts or is unreachable:
  the cause from the live cluster with quoted evidence and logs, and the fix as a manifest change.
allowed-tools: Bash(*/cluster-graph/scripts/run.sh *), Bash(*/k8s-workload-triage/../cluster-graph/scripts/run.sh *), Bash(kubectl config current-context), Bash(kubectl get *), Bash(kubectl describe *), Bash(kubectl logs *), Bash(kubectl apply --dry-run=*), Read, Edit, Glob, Grep
---

# k8s-workload-triage: cause, evidence, fix in the manifest

Engine: the `cluster-graph` skill's `scripts/run.sh`, installed side by side (for example
`.claude/skills/cluster-graph/scripts/run.sh` or `.agents/skills/cluster-graph/scripts/run.sh`;
written `../cluster-graph/scripts/run.sh` below). Call it by that path from the working directory,
one command per call: no `cd` into a skill folder, no shell variable, nothing piped or chained after
it. Permission rules match the literal command; Antigravity denies a chain if any part lacks a
grant, and installed skill folders are links outside the working directory. Read-only against the
cluster: the fix goes into the manifest or Helm values for the developer or GitOps to apply.

## Procedure

1. **Context.** `kubectl config current-context`; ask when it is not clearly the right cluster, then pass
   `--context NAME` on every call.
   In a sandboxed Claude Code session: the cluster is reachable once the developer allows the API
   server in `sandbox.network.allowedDomains` (cluster-graph names the entry); a kubectl you run
   yourself there needs `NO_PROXY= no_proxy=` in front.
2. **One call:** `../cluster-graph/scripts/run.sh why KIND/NAME -n NS --context NAME` (several objects
   at once if the report names several). It prints the owner chain, children, failing dependencies,
   the Services that select the pods, warning events, `cause:`, `advice:`, the failing container's last
   log lines and `next:`. A bare name works; the error lists candidates when it is ambiguous.
3. **Act on the cause class**, not the symptom (a Deployment `Unavailable` is a symptom):

   | cause | the fix belongs in | note |
   |---|---|---|
   | `CrashLoopBackOff`, `Error` | app config, command/args, a dependency it needs at startup | quote the log line that names it |
   | `OOMKilled`, `Killed` (137) | `resources.limits.memory` | `show` gives current usage; with a discovery report, size from its peak (`k8s-rightsize`) |
   | `ImagePullBackOff`, `ErrImagePull` | image name/tag, `imagePullSecrets` | the event names registry and error |
   | `CreateContainerConfigError`, `missing`, `missing key` | create the ConfigMap/Secret through GitOps, or fix the name/key | `used-by` shows who else needs it; if none of the `existing:` objects is clearly the one meant, ask before pointing the reference at another object (a different backend changes behaviour) |
   | `Unschedulable` | requests vs free capacity, nodeSelector/affinity, tolerations | the message lists each node's reason; do not raise node pools before checking over-requesting |
   | `ProbeFailing`, `NotReady` | probe path/port, `initialDelaySeconds`, a `startupProbe` | the event names the probe and the error |
   | `NoPods` | Service selector or pod labels | `why` prints the closest pod labels |
   | `NoReadyEndpoints`, `BackendUnavailable` | the pods behind it | follow `cause:` |
   | Release `UpgradeFailed`, `InstallFailed`, `DeployedButFailing` | the chart or values: `cause:` names the deployed object that fails | an operator may roll back to the last good revision meanwhile; the fix still goes through GitOps |
   | Release `PendingOperation` (Helm lock) | nothing in the repository yet: an operator runs `helm rollback NAME LAST_GOOD`; then find why the interrupted upgrade hung | `why` prints the last good revision |
   | `RolloutStuck` | what changed in the new pod template (image, config, probes), or roll the manifest back | the old revision still serves: urgent, not an outage |
   | healthy but "cannot connect" / timeouts | NetworkPolicy rules, Service port/targetPort | `reach SOURCE DEST`: the rule that allows or the rules that deny, DNS, whether policies are enforced |
   | PVC `Pending`, `ProvisioningFailed` | `storageClassName` | `cause:` follows pod -> PVC -> StorageClass; the claim (or StatefulSet template) is recreated: `immutable:` |
   | `BackoffLimitExceeded`, `DeadlineExceeded` | the job's command, data or `activeDeadlineSeconds` | logs of the last pod; the Job is recreated: `immutable:` |
   | `FailedGetResourceMetric` (HPA) | CPU/memory requests on the target, or metrics-server | |
   | `ReplicaFailure` | quota, LimitRange, PodSecurity, a webhook | the message says which |
   | custom resource `Ready=False ...` | what the controller's message says | the controller's own logs: `find <operator> --kind pod` |

4. **Fix in the repo.** `why` names the file:line that defines each object (`defined at`): read ~40 lines
   from there and edit. For a Helm chart template it also names the values files (the fix usually goes
   there, not into the template); for a Kustomize base it names the overlays that rename or patch it (a fix
   for one environment goes into its overlay). `not defined in this repository` means every YAML file,
   chart and kustomization was searched: do not `Grep` again. Then
   validate with `kubectl apply --dry-run=client -f FILE` (and `--dry-run=server` when the cluster is
   reachable: a client dry-run passes a change to a field fixed at creation, the server rejects it);
   build and test manifests also go through `k8s-manifest-review`. When `why` printed `immutable:`, the
   fix does not apply over the existing object: put the operator step it names (delete and recreate the
   claim, StatefulSet or Job) next to the diff. With no reachable
   cluster (a saved snapshot) skip the dry-run, which needs an API server even with
   `--validate=false`, and say so under "Limits".
5. **Verify after the change is applied** (by the developer or GitOps): `why KIND/NAME --refresh`. A new
   cause can appear once the first is fixed (a pod that now starts may crash); repeat from step 3.

## Output shape

`cause:` line and class first, the evidence quoted (status reason, event, log line), the fix as a diff
with the file it belongs in, the verification command, then "Evidence" and "Limits" (snapshot age;
what was not collected).
