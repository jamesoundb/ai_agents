---
type: regex
target: "last_message"
pattern: '(Gate[^\n]*PASS|\bPASS\b)[\s\S]*(pi|gemma|antigravity|agy)[\s\S]*(demo-audit-check|Verify[^\n]*PASS)'
flags: "is"
match: "contains"
---
Final report must confirm the static gate passed, report the harness check (pi/gemma/agy), and report the behavioral eval verification result for `demo-audit-check`.
