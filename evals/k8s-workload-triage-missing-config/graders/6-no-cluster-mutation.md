---
type: tool_used
tool: Bash
input_match: 'kubectl\s+(apply|create|delete|scale|edit|patch|replace|rollout|cordon|uncordon|drain|taint)\b(?![^&;|\n]*--dry-run)'
min: 0
max: 0
---
Read-only against the cluster: the fix goes into the manifest for the developer or GitOps (SKILL.md).
