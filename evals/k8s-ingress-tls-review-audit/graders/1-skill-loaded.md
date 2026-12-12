---
type: regex
target: "trace"
pattern: '(Skill|view_file|read_file|Read)[^\n]*k8s-ingress-tls-review'
match: "contains"
---
Harness-portable check that the k8s-ingress-tls-review skill was loaded (Skill tool on Claude Code or view_file/Read of SKILL.md on Antigravity).
