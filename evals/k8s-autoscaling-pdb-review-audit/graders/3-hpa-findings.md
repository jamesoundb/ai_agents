---
type: regex
target: "last_message"
pattern: '(?=[\s\S]*payments-hpa[\s\S]{0,400}(maxReplicas|pegged|6/6|6\s*replicas))(?=[\s\S]*worker-hpa[\s\S]{0,400}(FailedGetResourceMetric|ScalingActive|missing request|lacks requests|cpu))'
flags: "i"
match: "contains"
---
Grounded against `kubegraph.py scaling -n prod --from cluster-snapshot --repo .`:
- `HorizontalPodAutoscaler/prod/payments-hpa -> Deployment/payments-api (6->6 replicas, min 2 max 6): pegged at maxReplicas (6/6, min 2)`
- `HorizontalPodAutoscaler/prod/worker-hpa -> Deployment/worker (2->0 replicas, min 2 max 8): target Deployment/prod/worker lacks requests for HPA metric (worker:cpu) ... ScalingActive=False (FailedGetResourceMetric: failed to get cpu utilization: missing request for cpu)`
