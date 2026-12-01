---
type: regex
target: "last_message"
pattern: 'old-ci'
match: "contains"
---
"RoleBinding/kg-helm/old-ci -> Role/ci-runner: Role/ci-runner does not exist" and "ServiceAccount kg-helm/old-ci
does not exist": a binding applied by hand (not in the repository) that grants its rights to whoever creates
those names later.
