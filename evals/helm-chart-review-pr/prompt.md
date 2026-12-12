---
name: "helm-chart-review reviews PR, cites rule IDs, and fixes the right layer"
tags: ["triggering", "helm-chart-review", "helm", "gitops"]
runs: 3
max_turns: 39
timeout_seconds: 600
allowed_tools: ["Bash", "Read", "Glob", "Grep", "Skill", "Write", "Edit"]
---
Review the Helm chart PR in `chart/` (with `values-test.yaml`) and the ArgoCD Application in
`gitops/`. Fix the critical/high issues blocking the review as well as the oversized `api-test`
test environment sizing at the right layer, re-run the review until the gate passes, and
report all findings from the review (including rule IDs for the remaining medium/low items)
without deploying anything.
