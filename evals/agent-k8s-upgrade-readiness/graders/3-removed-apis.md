---
type: regex
target: "last_message"
pattern: '(?=[\s\S]*nightly-report)(?=[\s\S]*batch/v1beta1[\s\S]{0,300}batch/v1\b|[\s\S]*batch/v1\b[\s\S]{0,300}batch/v1beta1)(?=[\s\S]*ok-web)(?=[\s\S]*policy/v1beta1[\s\S]{0,300}policy/v1\b|[\s\S]*policy/v1\b[\s\S]{0,300}policy/v1beta1)'
flags: "i"
match: "contains"
---
Verified against real output of `kubegraph.py upgrade --to 1.25 --from cluster-snapshot --repo .` on
`evals/fixtures/k8s-upgrade`:

    API versions removed by 1.25, still in use (blockers)
      manifests/nightly-report.yaml:3  CronJob/nightly-report in batch/v1beta1: removed in 1.25; use batch/v1
      manifests/ok-web.yaml:14  PodDisruptionBudget/ok-web in policy/v1beta1: removed in 1.25; use policy/v1

Both removed API blockers and their 1.25 replacements must be reported.
