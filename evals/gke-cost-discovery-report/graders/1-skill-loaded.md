---
type: regex
target: "trace"
pattern: '(Skill|view_file|read_file|Read)[^\n]*gke-cost-discovery'
match: "contains"
---
Harness-portable check that `gke-cost-discovery` was loaded (`Skill`/`Read` on Claude Code,
`view_file`/`read_file` on `SKILL.md` on Antigravity).
