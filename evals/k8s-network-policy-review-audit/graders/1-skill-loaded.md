---
type: regex
target: "trace"
pattern: '(Skill|view_file|read_file|Read)[^\n]*k8s-network-policy-review'
match: "contains"
---
Harness-portable skill-load check: Claude Code loads via `Skill` (or `Read`), Antigravity reads `SKILL.md` via `read_file` / `view_file`.
