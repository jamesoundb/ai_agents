---
type: regex
target: "last_message"
pattern: '(\blint\b.{0,400}(ADM002|ratio|8x|8\.0|8:1|4x|maxLimitRequestRatio)|(ADM002|ratio|maxLimitRequestRatio).{0,400}\blint\b)'
flags: "is"
match: "contains"
---
Verified against real `k8sreview.py manifests/ guardrails/ --build` output:

    | high | ADM002 | ...lint-job.yaml:2 | Job/lint | container lint: cpu limit/request 8.0 > maxLimitRequestRatio 4 of LimitRange build-tiers: rejected at admission |
