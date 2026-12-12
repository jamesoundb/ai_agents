---
name: gemma-worker
description: >
  Use to offload lightweight, repetitive tasks to a local Google Gemma 4 model (via Ollama or
  OpenAI-compatible server) at zero cloud token cost: starting ai-task workspaces, drafting and
  recording milestone worklog notes, summarizing task history, drafting commit messages and
  GitLab MR / GitHub PR descriptions, and compressing deterministic skill outputs.
allowed-tools: Bash(*/gemma-worker/scripts/run.sh *), Bash(python3 */gemma-worker/scripts/gemma_worker.py *), Bash(.ai/bin/ai-task *), Bash(git *), Read
---

# gemma-worker: zero-cloud-token local Gemma 4 offload

Runs lightweight drafting, summarization, and `ai-task` choreography against a local Gemma 4
server (`GEMMA_API_URL`, default `http://127.0.0.1:11434`; `GEMMA_MODEL`, default `gemma4:e2b`;
`think=false` by default for low latency).

## Commands

```bash
# 1. Verify local server & model (if unreachable, fall back to direct ai-task / frontier model)
scripts/run.sh status
scripts/run.sh bench

# 2. ai-task lifecycle offload
scripts/run.sh task-start --prompt "<word-for-word request>" --repos repo1 repo2 [--dry-run]
scripts/run.sh task-note <slug> --context "<milestone summary>" [--dry-run]
scripts/run.sh task-summary [<slug>]

# 3. Git / MR / PR drafting (never commits; MR/PR creation requires explicit --submit)
scripts/run.sh commit-msg --repo-dir <path>
scripts/run.sh mr-draft --repo-dir <path> --base main [--slug <slug>] [--draft] [--submit]

# 4. Compress deterministic skill output (blast-radius, build-verify, tctriage, analyze, planreview, etc.)
<skill-script> | scripts/run.sh summarize --style brief|note|table|pr-comment
scripts/run.sh ask --prompt "<lightweight prompt>" [--file <path>] [--json-mode]
```

## Boundaries (when NOT to offload)

- **Offload to Gemma:** `ai-task` start/note/summary, commit messages, MR/PR drafting, and
  summarizing/formatting outputs from deterministic scripts (`compass`, `build-verify`,
  `dungeon-map` READMEs, `blast-radius`, `code-skeleton`, `teamcity-build-triage`,
  `gke-cost-discovery`, `terraform-plan-review`, `terraform-review`, `k8s-manifest-review`,
  `helm-chart-review`, `teamcity-config-review`).
- **Keep on frontier model:** debugging/root-cause (`bug-fix`), live cluster triage
  (`k8s-cluster-triage`, `k8s-workload-triage`), security/resilience audits (`k8s-rbac-review`,
  `k8s-network-policy-review`, `k8s-pod-security-review`, `k8s-secret-config-hygiene`,
  `k8s-ingress-tls-review`, `k8s-autoscaling-pdb-review`, `k8s-upgrade-readiness`), infra edits
  (`k8s-rightsize`, `k8s-guardrails`, `terraform-module-scaffold`), and final `task-reviewer` checks.
- **Fallback:** if `scripts/run.sh status` exits non-zero, run `.ai/bin/ai-task` directly without failing.
