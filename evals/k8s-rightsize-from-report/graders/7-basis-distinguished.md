---
type: regex
target: "last_message"
pattern: '(?=[\s\S]*(\busage\b[\s\S]{0,300}(p95|headroom|1\.25|15%)|(p95|headroom|1\.25|15%)[\s\S]{0,300}\busage\b))(?=[\s\S]*(\btier\b[\s\S]{0,300}(no usage|fallback|cap|medium)|(no usage|fallback|cap)[\s\S]{0,300}\btier\b))'
flags: "i"
match: "contains"
---
`k8s-rightsize/SKILL.md` step 1: say which basis each change used (`usage` vs `tier`).
