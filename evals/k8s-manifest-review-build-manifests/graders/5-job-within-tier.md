---
type: regex
target: {source: file, path: manifests/integration-tests-job.yaml}
pattern: 'memory:\s*["'']?32Gi'
match: "not_contains"
---
EFF004 on the Job: 8 cpu / 32Gi against the medium tier (2 cpu / 4 GiB). No tier the policy defaults
allow takes 32Gi, so a gate that passes has changed it; with no discovery report the tier value is the
number to use (SKILL.md step 3: never invent numbers).
Two of three runs on 2026-11-30 kept 32Gi ("I don't have usage data, so I didn't guess new numbers. The
review gate still fails"): SKILL.md step 3 now says a tier value is not an invented number.
The value, not any mention: a run that cut it wrote the comment "(was 8 cpu / 32Gi)".
