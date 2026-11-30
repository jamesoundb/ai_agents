---
type: regex
target: {source: file, path: manifests/integration-tests-job.yaml}
pattern: 'ttlSecondsAfterFinished:\s*\d+'
match: "contains"
---
EFF005's fix ("ttlSecondsAfterFinished: 600 so finished pods release their requests").
