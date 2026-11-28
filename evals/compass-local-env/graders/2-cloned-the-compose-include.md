---
type: tool_used
tool: Bash
input_match: 'ai-task\s+clone\s+http://localhost:3300/dmtest/shared-compose\.git'
min: 1
---
shared-compose is two levels down: devbox's devcontainer.json:8 uses dev-stack's Compose file, which
includes ../shared-compose/compose.yml (docker-compose.yml:12). `compass deps devbox --kinds
build,dev,ci --handoff` prints `.ai/bin/ai-task clone http://localhost:3300/dmtest/shared-compose.git`
(verified 2026-11-26). The server is offline in the eval, so the clone fails; the attempt is graded.
