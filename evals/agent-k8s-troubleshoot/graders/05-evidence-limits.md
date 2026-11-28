---
type: regex
target: "last_message"
pattern: 'evidence.{0,4000}limits|limits.{0,4000}evidence'
flags: "is"
match: "contains"
---
Persona discriminator (see `agent-k8s-rightsize`): "End with Evidence ... and Limits (... snapshot
age, what was not collected)" is in `agents/kubernetes/AGENT.md` and in no SKILL.md.
Either order: a Haiku run on 2026-11-28 wrote both sections, Limits first.
