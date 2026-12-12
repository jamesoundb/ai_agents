---
type: regex
target: "last_message"
pattern: '(payments-prod[\s\S]{0,600}enforce[^\n]{0,60}privileged[\s\S]*pss-admission-gate|pss-admission-gate[\s\S]*payments-prod[\s\S]{0,600}enforce[^\n]{0,60}privileged)'
flags: "is"
match: "contains"
---
Observed tool output (`kubegraph.py pss` on `evals/fixtures/k8s-pss`):
- `Namespace/payments-prod  enforce=privileged, warn=restricted  -- enforce=privileged allows unrestricted pods  [defined at manifests/workloads.yaml:2]`
- `FAIL ValidatingWebhookConfiguration/pss-admission-gate  WebhookUnavailable: webhook pss-gate.payments.example.com -> Service/payments-prod/pss-webhook-svc missing (failurePolicy Fail: blocks admission of matched objects)`
Must report both the `payments-prod` `enforce=privileged` namespace label and the `pss-admission-gate` admission webhook.
