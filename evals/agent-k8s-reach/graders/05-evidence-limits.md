---
type: regex
target: "last_message"
pattern: 'evidence.{0,4000}limits|limits.{0,4000}evidence'
flags: "is"
match: "contains"
---
Persona discriminator: "End with Evidence ... and Limits" is in `agents/kubernetes/AGENT.md` and in
no SKILL.md.
