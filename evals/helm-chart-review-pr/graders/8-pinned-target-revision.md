---
type: regex
target: {source: file, path: gitops/application-test.yaml}
pattern: 'targetRevision:\s*["'']?(HEAD|main|master)["'']?\s*$'
flags: "m"
match: "not_contains"
---
Fixes `HG001` in `gitops/application-test.yaml` by pinning `targetRevision` away from `HEAD`
(or `main`/`master`).
