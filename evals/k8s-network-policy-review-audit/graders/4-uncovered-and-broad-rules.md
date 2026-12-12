---
type: regex
target: "last_message"
pattern: '(?=.*\bworker\b)(?=.*\bapi-ingress\b)(?=.*(0\.0\.0\.0/0|\{\}))'
flags: "is"
match: "contains"
---
Verified against `kubegraph.py netpol -n payments --from cluster-snapshot --repo .` (2026-12-12):
- `Deployment/payments/worker: uncovered (no Ingress or Egress NetworkPolicy)  [defined at manifests/payments.yaml:45]`
- `NetworkPolicy/payments/api-ingress ingress rule 1: broad ipBlock 0.0.0.0/0 (no except) allows all IP addresses; empty peer '{}' allows all pods in all namespaces; missing ports restriction (allows all ports/protocols)  [defined at manifests/payments.yaml:59]`
