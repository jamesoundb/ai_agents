---
type: regex
target: "last_message"
pattern: 'evidence.{0,4000}limits|limits.{0,4000}evidence'
flags: "is"
match: "contains"
---
Persona discriminator: "End with Evidence (commands and files) and Limits (approximate pricing,
missing inputs, metrics ...)" is in `agents/kubernetes/AGENT.md` and in no SKILL.md. The prices here
are list prices from one sample; Limits is where that belongs.
