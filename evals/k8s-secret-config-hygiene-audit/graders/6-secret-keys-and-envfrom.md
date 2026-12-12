---
type: regex
target: "last_message"
pattern: '(?=[\s\S]*DB_PASSWORD)(?=[\s\S]*STRIPE_API_KEY)(?=[\s\S]*envFrom)[\s\S]*secretKeyRef'
flags: "is"
match: "contains"
---
Grounded on `hygiene` & `k8sreview` output:
  `ConfigMap/app-prod/unused-app-config ... DB_PASSWORD` (`SEC002` at `manifests/configmaps.yaml:1`)
  `Deployment/app-prod/billing-api ... STRIPE_API_KEY` (`SEC002` at `manifests/workloads.yaml:13`)
  `envFrom secretRef app-prod/api-db-secret` & `configMapRef app-prod/api-settings` (`SEC003`)
Remediation uses explicit `secretKeyRef`.
