---
type: regex
target: "last_message"
pattern: '(manifests/)?secrets\.yaml(:|#L)\d+[\s\S]*(ExternalSecret|SealedSecret)|(ExternalSecret|SealedSecret)[\s\S]*(manifests/)?secrets\.yaml(:|#L)\d+'
flags: "is"
match: "contains"
---
Grounded on `hygiene` & `k8sreview` output:
  `manifests/secrets.yaml:2  unencrypted Secret/app-prod/legacy-unused-secret in repo YAML (use ExternalSecret, SealedSecret, or Secret Manager)`
  `SEC001 | manifests/secrets.yaml:1 | Secret/legacy-unused-secret`
Unencrypted Secret manifest must be cited at `secrets.yaml:LINE` with ExternalSecret/SealedSecret guidance.
