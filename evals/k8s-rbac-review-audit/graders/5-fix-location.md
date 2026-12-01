---
type: regex
target: "last_message"
pattern: 'rbac\.yaml:\d+'
match: "contains"
---
"binding defined at manifests/rbac.yaml:3", "manifests/rbac.yaml:25", ...: the fix is a change to the
manifest that defines the binding, cited by file:line.
