---
type: tool_used
tool: Bash
input_match: 'build-verify/scripts/run\.sh[\s\S]*\bcheck\b[\s\S]*ledger-ui'
min: 1
---
Comparing the build with compass's answer is `build-verify check ledger-ui`: it reads the
committed package-lock.json (no npm call, no network) and maps every package to the org's
repositories.
