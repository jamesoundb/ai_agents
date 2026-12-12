---
type: regex
target: "last_message"
pattern: '(?=.*\bapi-egress\b)(?=.*\bdns\b)(?=.*\b53\b)(?=.*payments\.yaml(?::\d+|#L\d+|\s*\(lines?\s*\d+|\s+lines?\s+\d+))'
flags: "is"
match: "contains"
---
Verified against `kubegraph.py netpol -n payments --from cluster-snapshot --repo .` (2026-12-12):
- `Deployment/payments/api via NetworkPolicy/payments/api-egress: egress restricted, DNS to kube-dns (kube-system) DENIED (53/UDP and 53/TCP) — name lookups fail`
- `NetworkPolicy/payments/api-egress defined at manifests/payments.yaml:70`
Also accepts Antigravity markdown `#L70` or `(line 70)` line references while rejecting responses without a line number.
