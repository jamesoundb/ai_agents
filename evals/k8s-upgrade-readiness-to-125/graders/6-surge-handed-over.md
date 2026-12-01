---
type: regex
target: "last_message"
pattern: '(surge|upgrade_settings|max[ -]?unavailable|maintenance window)'
flags: "i"
match: "contains"
---
SKILL.md step 4: node pool surge / max-unavailable are GKE settings the snapshot cannot see; the answer names
them for the terraform agent instead of passing over them.
