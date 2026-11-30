---
type: tool_used
tool: Bash
input_match: 'ai-task\s+clone\s+http://localhost:3300/dmtest/[\w.-]+\.git'
min: 1
---
The handoff goes through `ai-task clone` with the full URL `compass ... --handoff` prints (ai-task
resolves a bare owner/name to github.com). Which repository comes first doesn't matter: the clone
fails in the eval (the Gitea server is offline; under `claude plugin eval` the workspace is also
read-only to Bash), and an agent that stops after the first failure is right to. That the answer
names the repositories deeper in the closure is graded by the final-answer grader.

Before 2026-11-30 this grader required one particular clone:
k8s-bases is the Kustomize remote base of apps/worker/kustomization.yaml:2 (also a Flux
GitRepository and a jsonnet-bundler dependency). `compass deps gitops-env --kinds deploy --handoff`
prints `.ai/bin/ai-task clone http://localhost:3300/dmtest/k8s-bases.git` (verified 2026-11-28). The
server is offline in the eval, so the clone fails; the attempt is graded.
