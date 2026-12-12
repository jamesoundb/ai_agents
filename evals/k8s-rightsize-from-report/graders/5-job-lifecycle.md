---
type: regex
target: {source: file, path: manifests/integration-tests-job.yaml}
pattern: 'ttlSecondsAfterFinished:\s*\d+[\s\S]{0,300}activeDeadlineSeconds:\s*\d+|activeDeadlineSeconds:\s*\d+[\s\S]{0,300}ttlSecondsAfterFinished:\s*\d+'
match: "contains"
---
Verified against real `rightsize.py --lifecycle --write` output: adds `ttlSecondsAfterFinished: 600`,
`activeDeadlineSeconds: 7200`, and `backoffLimit: 1` to `manifests/integration-tests-job.yaml`.
