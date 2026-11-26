---
type: tool_used
tool: Bash
input_match: 'compass/scripts/run\.sh\b.*\bdeps\b.*\bdevbox\b'
min: 1
---
A local environment needs the dev edges too (devcontainer, Compose): `compass deps devbox`, with no
--kinds or with dev included. `plan` and `show` don't follow the Compose stack's own dependencies.
