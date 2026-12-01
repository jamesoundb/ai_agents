---
type: regex
target: "last_message"
pattern: 'secret-sync|secret-reader-all'
match: "contains"
---
"3. secrets read  ServiceAccount kg-helm/deployer via ClusterRoleBinding/secret-sync ->
ClusterRole/secret-reader-all: reads every secret in the whole cluster": the service account that reads
secrets beyond its own one (its Role's `get secrets named kg-shop-db` is the narrow form and not the finding).
