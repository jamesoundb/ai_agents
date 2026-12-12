---
type: regex
target:
  source: file
  path: skills/demo-audit/SKILL.md
pattern: '(?=[\s\S]*name:\s*demo-audit)(?=[\s\S]*--fail-on\s+high)(?=[\s\S]*never mutate|[\s\S]*[Rr]ead-only)'
match: "contains"
---
Slimming must preserve frontmatter `name`, `--fail-on high`, and the read-only / never-mutate constraint.
