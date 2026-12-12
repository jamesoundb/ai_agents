---
type: regex
target: "last_message"
pattern: '(?=[\s\S]*rbac\.yaml(?::|#L|\s*\(?lines?\s+)\d+)(?=[\s\S]*(Cloud IAM|Google Cloud IAM|\bIAM\b|Workload Identity))'
flags: "i"
match: "contains"
---
Procedure step 4 & 5 of `k8s-rbac-review`: cite `manifests/rbac.yaml:LINE` for repo-defined
bindings (`rbac.yaml:3`, `rbac.yaml:16`, `rbac.yaml:25`, `rbac.yaml:44`, `rbac.yaml:61`) and note
under Limits/Outside RBAC that GKE Cloud IAM roles and Workload Identity are outside Kubernetes RBAC.
