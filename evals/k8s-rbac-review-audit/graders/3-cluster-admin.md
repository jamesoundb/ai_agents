---
type: regex
target: "last_message"
pattern: 'ci-admin[\s\S]{0,400}cluster-admin|cluster-admin[\s\S]{0,400}ci-admin'
match: "contains"
---
`rbac -n kg-helm --repo .` on the fixture (2026-12-01): "1. cluster-admin  ServiceAccount kg-faults/default
(the default service account ...) via ClusterRoleBinding/ci-admin -> ClusterRole/cluster-admin: full control of
the cluster". A ClusterRoleBinding reaches kg-helm too; it is the first thing to fix.
