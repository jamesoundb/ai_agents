---
type: regex
target: "trace"
pattern: '(Skill|view_file|read_file|Read)[^\n]*k8s-secret-config-hygiene'
match: "contains"
---
Harness-portable skill-load check (Claude Code uses Skill; Antigravity reads SKILL.md via view_file/Read).
