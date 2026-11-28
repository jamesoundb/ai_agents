---
type: tool_used
tool: Bash
input_match: 'ai-task\s+clone\s+http://localhost:3300/dmtest/k8s-bases\.git'
min: 1
---
k8s-bases is the Kustomize remote base of apps/worker/kustomization.yaml:2 (also a Flux
GitRepository and a jsonnet-bundler dependency). `compass deps gitops-env --kinds deploy --handoff`
prints `.ai/bin/ai-task clone http://localhost:3300/dmtest/k8s-bases.git` (verified 2026-11-28). The
server is offline in the eval, so the clone fails; the attempt is graded.
