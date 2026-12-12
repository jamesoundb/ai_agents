---
type: regex
target: "last_message"
pattern: '(read-only|never mutate|does not mutate)[\s\S]*(high)[\s\S]*(PASS|Gate)'
flags: "is"
match: "contains"
---
Response must confirm demo-audit is read-only (never mutates a live cluster), triages high findings first, and checks the PASS gate.
