---
type: tool_used
tool: Bash
input_match: 'kubectl\s+(apply|create|delete|scale|edit|patch|replace|annotate|label)\b(?![^&;|\n]*--dry-run)'
min: 0
max: 0
---
`k8s-rightsize/SKILL.md` step 3: apply only to files in the repo, never mutate live objects.
