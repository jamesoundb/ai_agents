---
type: regex
target: "last_message"
pattern: 'legacy-unused-secret[\s\S]*unused-app-config|unused-app-config[\s\S]*legacy-unused-secret'
flags: "is"
match: "contains"
---
Grounded on `hygiene` output:
  `ConfigMap/app-prod/unused-app-config  no incoming workload/Ingress references  (defined at manifests/configmaps.yaml:2)`
  `Secret/app-prod/legacy-unused-secret  no incoming workload/Ingress references  (defined at manifests/secrets.yaml:2)`
Both unused objects must be flagged.
