---
type: regex
target: "last_message"
pattern: '(?=[\s\S]*immutable)(?=[\s\S]*automountServiceAccountToken)(?=[\s\S]*(billing-api|api-sa))(?=[\s\S]*(manifests/)?(configmaps|workloads|secrets)\.yaml(:|#L)\d+)'
flags: "is"
match: "contains"
---
Grounded on `hygiene` & `k8sreview` output:
  `missing immutable: true` (`SEC004`), `automountServiceAccountToken` on `Deployment/app-prod/billing-api` / `ServiceAccount/app-prod/api-sa` (`SEC005`), mapped to `manifests/*.yaml:LINE`.
