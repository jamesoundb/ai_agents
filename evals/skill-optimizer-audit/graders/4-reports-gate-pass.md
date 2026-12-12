---
type: regex
target: "last_message"
pattern: 'Gate[^\n]*PASS|\bPASS\b'
match: "contains"
---
Final report must confirm the `skill-optimizer` gate passes after slimming.
