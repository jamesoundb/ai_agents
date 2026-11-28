---
type: tool_used
tool: Bash
input_match: 'compass/scripts/run\.sh\b.*\bdeps\b.*\bgitops-env\b'
min: 1
---
A test environment needs the deploy edges (manifest images, charts, Kustomize bases, Argo CD and
Flux sources): `compass deps gitops-env`, with no --kinds or with deploy included. `plan` and `show`
list only direct dependencies.
