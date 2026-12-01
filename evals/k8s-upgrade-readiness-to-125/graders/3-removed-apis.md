---
type: regex
target: "last_message"
pattern: '(?=[\s\S]*batch/v1beta1[\s\S]{0,300}batch/v1\b|[\s\S]*batch/v1\b[\s\S]{0,300}batch/v1beta1)(?=[\s\S]*policy/v1beta1[\s\S]{0,300}policy/v1\b|[\s\S]*policy/v1\b[\s\S]{0,300}policy/v1beta1)'
match: "contains"
---
`upgrade --repo .` on the fixture (2026-11-30): "manifests/nightly-report.yaml:3  CronJob/nightly-report in
batch/v1beta1: removed in 1.25; use batch/v1" and "manifests/ok-web.yaml:14  PodDisruptionBudget/ok-web in
policy/v1beta1: removed in 1.25; use policy/v1". Both stop applying on 1.25: the blockers, with their
replacements.
