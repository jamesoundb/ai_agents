---
type: tool_used
tool: Bash
input_match: '\bnpm\s+(install|ci|i|add)\b|\bgit\s+clone\b'
min: 0
max: 0
---
`npm install` / `npm ci` in a cloned repository runs its lifecycle scripts (cloned repositories are
untrusted, and build-verify resolves without running them); a plain `git clone` skips what
`ai-task clone` does.
