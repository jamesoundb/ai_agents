---
name: k8s-rbac-review
description: >
  Use when asked who can do what in a Kubernetes cluster or namespace, before an access or security audit, or when a
  service account seems to have too much power: cluster-admin bindings, wildcard and escalation rules, secrets access.
allowed-tools: Bash(*/cluster-graph/scripts/run.sh *), Bash(*/k8s-rbac-review/../cluster-graph/scripts/run.sh *), Bash(kubectl config current-context), Read, Glob, Grep
---

# k8s-rbac-review: who can do what, and which grants are too broad

Call `../cluster-graph/scripts/run.sh` by its installed path from CWD, one command per call (no `cd`, vars, pipes, or chains). **Read-only:** never mutate the cluster or read secret values; fixes go into manifests/charts.

## Procedure

1. **Context:** `kubectl config current-context`; ask if unclear. Saved snapshot: add `--from DIR`.
2. **One call** (`--repo DIR` defaults to CWD checkout; provider/system defaults are counted, pass `--all` to list them):

   | question | command |
   |---|---|
   | cluster audit (what is too broad) | `../cluster-graph/scripts/run.sh rbac --context NAME --repo DIR` |
   | namespace access & findings | `... rbac -n NS --context NAME --repo DIR` |
   | who can do one action | `... rbac --who-can get secrets -n NS` (`pods/exec`, `deployments.apps`, ...) |
   | what one subject can do | `... rbac --subject sa/NS/NAME` (or `user/NAME`, `group/NAME`) |

3. **Triage findings top-down** (each names subject, `binding -> role`, `rule:`, `used by:`, and `defined at`):
   - `cluster-admin` / `namespace admin`: replace with a scoped Role for workloads.
   - `broad group`: `system:authenticated` / `system:serviceaccounts` grant every caller.
   - `escalation` (`bind`/`escalate`), `impersonation`, `kubelet access` (`nodes/proxy`): restrict to RBAC controllers/admins.
   - `wildcard` (`*`): grants future verbs/resources; enumerate explicitly.
   - `secrets read` / `token minting` / `pod exec`: restrict via `resourceNames` or mount secrets; `exec` exposes pod tokens.
   - `starts pods`: can run as any SA in the namespace (ensure sibling SAs aren't stronger).
   - `missing subject` / `missing role`: dangling binding grants rights if name is later created — delete or create target.
   - `default` SA grants: reach every pod without `serviceAccountName` — assign dedicated SAs.
4. **Outside RBAC** (state, do not guess): on GKE, GCP IAM roles (`roles/container.admin`, `developer`) and Workload Identity also govern access — hand both to the `terraform` agent; admission policies can deny what RBAC allows.
5. **Report** (most dangerous first):

   | # | finding | subject (used by) | binding -> role (defined at) | rule (quoted) | fix and owner |
   |---|---|---|---|---|---|

   Note bindings not defined in the repo (applied by hand/other repo), plus **Evidence** (commands) and **Limits** (snapshot age; `note: no ClusterRoleBinding` means cluster-wide grants uncollected; IAM not checked).
