---
type: regex
target: "trace"
pattern: '(Skill|read_file|view_file|Read)[^\n]*k8s-pod-security-review'
match: "contains"
---
Harness-portable check that the k8s-pod-security-review skill was loaded (Skill on Claude Code, read_file/view_file/Read on Antigravity).
