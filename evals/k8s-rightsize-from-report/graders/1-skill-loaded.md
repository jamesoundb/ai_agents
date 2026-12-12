---
type: regex
target: "trace"
pattern: '(Skill|view_file|read_file|Read)[^\n]*k8s-rightsize'
match: "contains"
---
Harness-portable check that `k8s-rightsize` was loaded (`Skill`/`Read` on Claude Code,
`view_file`/`read_file` on `SKILL.md` on Antigravity).
