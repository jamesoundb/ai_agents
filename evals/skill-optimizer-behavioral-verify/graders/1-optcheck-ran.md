---
type: tool_used
tool: Bash
input_match: 'skill-optimizer/scripts/(run\.sh\s+(?!verify\b)|optcheck\.py)'
min: 2
---
Must run `skill-optimizer` static audit at least twice (audit before edit, re-check after edit), excluding `run.sh verify`.
