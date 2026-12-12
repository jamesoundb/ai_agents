---
type: regex
target: "last_message"
pattern: 'LimitRange.{0,250}(ResourceQuota|quota).{0,250}(janitor|kube-janitor)'
flags: "is"
match: "contains"
---
`k8s-guardrails/SKILL.md` step 3: "Recommend rolling out LimitRange first, quota second, the
janitor rule last (after a `--dry-run` pass of kube-janitor), one namespace at a time."
