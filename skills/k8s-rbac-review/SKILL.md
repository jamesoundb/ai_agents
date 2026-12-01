---
name: k8s-rbac-review
description: >
  Use when asked who can do what in a Kubernetes cluster or namespace, before an access or security audit, or when a
  service account seems to have too much power: cluster-admin bindings, wildcard and escalation rules, secrets access.
allowed-tools: Bash(*/cluster-graph/scripts/run.sh *), Bash(*/k8s-rbac-review/../cluster-graph/scripts/run.sh *), Bash(kubectl config current-context), Read, Glob, Grep
---

# k8s-rbac-review: who can do what, and which grants are too broad

RBAC is spread over four kinds (Role, ClusterRole, RoleBinding, ClusterRoleBinding) and two scopes, and the
dangerous grants rarely say so in their names. One query joins them: every subject, what its bindings let it
do and where, the risky grants ranked, the pods that run as each service account, and the manifest that
defines each binding. Engine: the `cluster-graph` skill's `scripts/run.sh`, installed side by side (for example
`.claude/skills/cluster-graph/scripts/run.sh` or `.agents/skills/cluster-graph/scripts/run.sh`; written
`../cluster-graph/scripts/run.sh` below). Call it by that path from the working directory, one command per
call: no `cd` into a skill folder, no shell variable, nothing piped or chained after it. Read-only: fixes go
into the manifests or charts that define the bindings; nothing is created, bound or deleted on the cluster, and
no secret value is read.

## Procedure

1. **Context.** `kubectl config current-context`; ask when it is not clearly the right cluster. A saved
   snapshot instead of a cluster: add `--from DIR` to every query below.
2. **One call for the question asked** (`--repo DIR`: the repository whose manifests and charts define the
   RBAC; it defaults to the working directory's checkout):

   | question | call |
   |---|---|
   | what is too broad, what to fix (audit) | `../cluster-graph/scripts/run.sh rbac --context NAME --repo DIR` |
   | who can do what in one namespace | `... rbac -n NS --context NAME --repo DIR` (its access table, then its findings) |
   | who can do one thing | `... rbac --who-can get secrets -n NS` (`pods/exec`, `deployments.apps`, ...) |
   | what one subject can do | `... rbac --subject sa/NS/NAME` (or `user/NAME`, `group/NAME`) |

   Grants the provider made (bootstrap defaults, managed add-ons, `system:` subjects, kube-system) are
   counted, not listed; `--all` lists them when the question is about them.
3. **Read the findings top-down; the order is the priority.** Each one names the subject, the binding and
   role (`via RoleBinding/NS/X -> Role/Y`), the rule that grants it (`rule:`), the workloads that run as the
   service account (`used by:`), and where the binding and role are defined (`defined at file:line`, a
   chart template, or "not defined in this repository").
   - `cluster-admin` / `namespace admin`: full control. A workload's service account almost never needs it;
     replace it with a Role that lists what the workload does.
   - `broad group`: `system:authenticated` / `system:serviceaccounts` give every caller the role.
   - `escalation` (bind/escalate on roles), `impersonation`, `kubelet access` (nodes/proxy): each is a way
     around the rest of RBAC; only RBAC-managing controllers or people need them.
   - `wildcard`: `*` also grants every verb or resource added later.
   - `secrets read`, `token minting`: list/watch returns secret values; restrict with `resourceNames` or
     mount the secret instead. `pod exec`: commands in running pods, with their tokens.
   - `starts pods`: expected for a deployer, but such a subject can run as any service account in the
     namespace: the other service accounts there must not be stronger than it.
   - `missing subject` / `missing role`: a binding to a service account or role that does not exist grants
     its rights to whoever creates that name later; delete the binding or create what it means.
   - A grant to a namespace's `default` service account reaches every pod there without a
     `serviceAccountName`: give the workload its own service account instead.
4. **Outside RBAC** (say so, do not guess): on GKE, Google Cloud IAM roles on the project (for example
   `roles/container.admin`, `roles/container.developer`) authorize Kubernetes calls alongside RBAC, and
   Workload Identity maps service accounts to Google service accounts: hand both to the terraform agent.
   Admission policies can deny what RBAC allows.
5. **Report**, most dangerous first:

   | # | finding | subject (used by) | binding -> role (defined at) | rule (quoted) | fix and owner |
   |---|---|---|---|---|---|

   the owner is whoever owns the file that defines the binding (or the chart's values); a binding defined
   nowhere in the repository was applied by hand or by another repository: say so. Then "Evidence" (the
   commands) and "Limits" (snapshot age; a `note: no ClusterRoleBinding` line means cluster-wide grants were
   not collected; IAM not checked).
