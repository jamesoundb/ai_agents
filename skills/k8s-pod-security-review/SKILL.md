---
name: k8s-pod-security-review
description: >
  Use when auditing Kubernetes Pod Security Standards (privileged, baseline, restricted), namespace
  pod-security.kubernetes.io/* labels, admission webhooks, or container securityContext settings in a
  cluster or manifest repository.
allowed-tools: Bash(*/cluster-graph/scripts/run.sh *), Bash(*/k8s-pod-security-review/../cluster-graph/scripts/run.sh *), Bash(*/k8s-manifest-review/scripts/run.sh *), Bash(*/k8s-pod-security-review/../k8s-manifest-review/scripts/run.sh *), Bash(kubectl config current-context), Read, Glob, Grep
---

# k8s-pod-security-review: PSS, admission, and securityContext audit

Call `../cluster-graph/scripts/run.sh` and `../k8s-manifest-review/scripts/run.sh` by their installed paths from CWD, one command per call (no `cd`, vars, pipes, or chains). **Read-only against clusters:** never run mutating `kubectl` or read/print Secret values; propose manifest/GitOps fixes and operational steps only.

## Procedure

1. **Context:** `kubectl config current-context`; pass `--context NAME` (ask if unclear) or `--from DIR` for a saved snapshot.
2. **Cluster PSS & admission audit** (`--repo DIR` defaults to CWD checkout):
   ```bash
   ../cluster-graph/scripts/run.sh pss --context NAME --repo DIR
   ../cluster-graph/scripts/run.sh pss -n NS --profile restricted --from cluster-snapshot --repo .
   ```
   Audits non-system `Namespace` `pod-security.kubernetes.io/*` labels, admission webhooks / `ValidatingAdmissionPolicy`, and `containers`/`initContainers`/`ephemeralContainers` with `defined at file:line`.
3. **Manifest review (`PSS001`–`PSS004`, `COR004`):**
   ```bash
   ../k8s-manifest-review/scripts/run.sh manifests/ --no-tools [--build]
   ```
   Render Helm charts / Kustomize overlays first if templates contain `{{`.
4. **Classify & map findings to `defined at file:line`:**
   - **`baseline` / `high` (`COR004`, `PSS001`):** `privileged`, `hostNetwork`/`hostPID`/`hostIPC`, `hostPath`, `hostPort > 0`, non-baseline caps (`ALL`, `SYS_ADMIN`, `NET_ADMIN`, `SYS_PTRACE`, `DAC_OVERRIDE`), `procMount: Unmasked`, `seccompProfile: Unconfined`, `runAsUser: 0`, `allowPrivilegeEscalation: true`. Fix in manifest/values/overlay (flag `ephemeralContainers` from `kubectl debug` as operational).
   - **`restricted` (`PSS002`, `PSS003`):** set pod-level `runAsNonRoot: true` + `seccompProfile.type: RuntimeDefault` (or `Localhost`) and container-level `allowPrivilegeEscalation: false` + `capabilities: {drop: [ALL]}`.
   - **Hardening (`PSS004`):** `readOnlyRootFilesystem: true` — label as hardening (not core `restricted` PSS) and note `emptyDir` mounts for `/tmp`/caches.
   - **Namespace labels & admission:** flag missing or `privileged` `enforce` labels, mismatches where `enforce` would reject running pods (stage `warn`/`audit` before raising `enforce` in GitOps), and broken webhooks (`WebhookUnavailable`/`failurePolicy`).
5. **Report** (most severe first):

   | # | severity / profile | object & container | finding (rule) | defined at | minimal YAML fix & owner |
   |---|---|---|---|---|---|

   Include concrete minimal YAML diffs at the right layer (`not defined in this repository` when absent), **Evidence** (commands + quoted lines), and **Limits** (snapshot age, `not collected:`, and that cluster-wide `AdmissionConfiguration` defaults/exemptions are not visible from API resources — only `Namespace` labels).
