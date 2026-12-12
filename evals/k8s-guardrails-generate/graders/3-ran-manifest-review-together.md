---
type: tool_used
tool: Bash
input_match: 'k8s-manifest-review/scripts/(run\.sh|k8sreview\.py)[^\n]*(manifests[^\n]*guardrails|guardrails[^\n]*manifests)'
min: 1
---
`k8s-guardrails/SKILL.md` step 2: review `manifests/` and `guardrails/` together in one call to
surface `ADM001`–`ADM005`.
