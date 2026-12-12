---
type: regex
target: "last_message"
pattern: 'media-worker[\s\S]*privileged[\s\S]*SYS_ADMIN|SYS_ADMIN[\s\S]*privileged[\s\S]*media-worker'
flags: "is"
match: "contains"
---
Observed tool output (`kubegraph.py pss` and `k8sreview.py` on `evals/fixtures/k8s-pss`):
- `Deployment/payments-prod/media-worker (defined at manifests/workloads.yaml:10)`
- `baseline: container worker: privileged: true`
- `baseline: initContainer sysctl-init: dangerous capability SYS_ADMIN`
Must report `media-worker` baseline violations including `privileged` and `SYS_ADMIN`.
