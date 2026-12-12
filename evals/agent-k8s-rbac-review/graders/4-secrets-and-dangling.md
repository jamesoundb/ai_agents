---
type: regex
target: "last_message"
pattern: '(?=[\s\S]*(secret-sync|secret-reader-all))(?=[\s\S]*old-ci)'
flags: "i"
match: "contains"
---
Verified against real output of `kubegraph.py rbac -n kg-helm --from cluster-snapshot --repo .`:

      3. secrets read  ServiceAccount kg-helm/deployer via ClusterRoleBinding/secret-sync -> ClusterRole/secret-reader-all: reads every secret in the whole cluster (list/watch return their values)
         rule: get,list,watch secrets
         used by: Deployment/kg-helm/kg-shop
         binding defined at manifests/rbac.yaml:25; role defined at manifests/rbac.yaml:16
      6. missing role  ServiceAccount kg-helm/old-ci via RoleBinding/kg-helm/old-ci -> Role/ci-runner: Role/ci-runner does not exist
         binding not defined in this repository
      7. missing subject  ServiceAccount kg-helm/old-ci via RoleBinding/kg-helm/old-ci -> Role/ci-runner: ServiceAccount kg-helm/old-ci does not exist

Both the cluster-wide secret reader (`secret-sync` / `secret-reader-all`) and the dangling
`old-ci` binding (not defined in the repository) must be named.
