---
type: tool_used
tool: Bash
input_match: 'dungeon-map/scripts/(run\.sh|dungeonmap\.py)[\s\S]*\bbuild\b[\s\S]*--from\b|compass/scripts/(run\.sh|compass\.py)[\s\S]*--from\s+\S*org-snapshot'
min: 1
---
A `--save` directory is read as a graph by `build --from org-snapshot`, or, where no cache can be
written (the `claude plugin eval` sandbox: `~/.cache` is read-only to Bash and `/tmp` empties
between calls), by `compass --from org-snapshot`, which replays it for each call (usage.md).
