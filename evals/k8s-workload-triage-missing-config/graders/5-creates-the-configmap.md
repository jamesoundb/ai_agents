---
type: regex
target: "last_message"
pattern: '\blog_level\s*:\s*\S'
match: "contains"
---
The fix is the missing ConfigMap with the key the pod reads (`log_level`), shown as a diff (SKILL.md's
output shape). The deployment's own reference has `key: log_level`, which this pattern does not match.
