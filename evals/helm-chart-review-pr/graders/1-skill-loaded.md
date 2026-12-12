---
type: regex
target: "trace"
pattern: '(Skill|view_file|read_file|Read)[^\n]*helm-chart-review'
match: "contains"
---
Harness-portable check that `helm-chart-review` was loaded (`Skill`/`Read` on Claude Code,
`view_file`/`read_file` on `SKILL.md` on Antigravity).
