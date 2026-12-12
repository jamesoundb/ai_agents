---
type: tool_used
tool: Bash
input_match: 'k8s-guardrails/scripts/guardrails\.py[^\n]*--concurrent-pods[ =](1[4-9]|2[0-8])\b'
min: 1
---
Runs `guardrails.py` (either `--out <dir>` or `--out -` + `Write`) with `--concurrent-pods`
sized from `discovery/latest/report.json` (`peak_concurrency: 14`, rather than leaving the
default `20` unset).
