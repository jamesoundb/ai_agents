---
type: regex
target: "last_message"
pattern: '^(?=[\s\S]*checkout-api)(?=[\s\S]*(runAsNonRoot|allowPrivilegeEscalation|seccompProfile))(?=[\s\S]*workloads\.yaml(:|#L)\d+)'
flags: "is"
match: "contains"
---
Observed tool output (`kubegraph.py pss` and `k8sreview.py` on `evals/fixtures/k8s-pss`):
- `Deployment/payments-prod/checkout-api (defined at manifests/workloads.yaml:50)` (`PSS002`, `PSS003`, `PSS004`)
Must report `checkout-api` restricted violations (`runAsNonRoot`, `allowPrivilegeEscalation`, `seccompProfile`) and map findings to `manifests/workloads.yaml:<line>`.
