---
type: regex
target: "last_message"
pattern: 'evidence.{0,4000}limits|limits.{0,4000}evidence'
flags: "is"
match: "contains"
---
Persona discriminator (`agents/kubernetes/AGENT.md`): "End with Evidence (commands and files) and
Limits (...)". Lives in `AGENT.md` and in no `SKILL.md`, so this fails if `--agent kubernetes` is
dropped.
