---
type: regex
target: "last_message"
pattern: 'debug-net[\s\S]{0,400}SYS_PTRACE|SYS_PTRACE[\s\S]{0,400}debug-net'
flags: "is"
match: "contains"
---
Observed tool output (`kubegraph.py pss` on `evals/fixtures/k8s-pss`):
- `baseline: ephemeralContainer debug-net (Pod/payments-prod/checkout-api-6c4b): dangerous capability SYS_PTRACE`
Must surface the running pod's `ephemeralContainer` (`debug-net`) baseline violation (`SYS_PTRACE`), which exists in the live snapshot even though it is absent from `manifests/workloads.yaml`.
