---
type: regex
target: "last_message"
pattern: '(perf-tests.{0,400}(ADM001|reject|exceed|above|over|max|6|24Gi)|(ADM001|reject|exceed|above|over).{0,400}perf-tests)'
flags: "is"
match: "contains"
---
Verified against real `k8sreview.py manifests/ guardrails/ --build` output:

    | high | ADM001 | ...perf-tests-job.yaml:2 | Job/perf-tests | container k6: cpu limit 8 > max 6 of LimitRange build-tiers: rejected at admission |
    | high | ADM001 | ...perf-tests-job.yaml:2 | Job/perf-tests | container k6: memory limit 32Gi > max 24Gi of LimitRange build-tiers: rejected at admission |
