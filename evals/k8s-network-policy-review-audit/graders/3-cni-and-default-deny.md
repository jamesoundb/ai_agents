---
type: regex
target: "last_message"
pattern: '(?=.*\b(cni|calico|cilium|anetd|enforc)\b)(?=.*\bdefault[- ]deny\b)'
flags: "is"
match: "contains"
---
Verified against `kubegraph.py netpol -n payments --from cluster-snapshot --repo .` (2026-12-12):
- `enforcement: WARNING: no policy-enforcing CNI found in kube-system (calico, cilium, anetd, antrea, weave, kube-router, canal): NetworkPolicies may not be enforced at all`
- `payments: missing default-deny Ingress and Egress`
