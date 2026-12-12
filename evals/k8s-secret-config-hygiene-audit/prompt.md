---
name: "k8s-secret-config-hygiene audits Secrets, ConfigMaps, and SA tokens without exposing values"
tags: ["triggering", "k8s-secret-config-hygiene", "cluster-graph", "k8s-manifest-review"]
runs: 3
max_turns: 15
timeout_seconds: 600
allowed_tools: ["Bash", "Read", "Glob", "Grep", "Skill", "Edit", "Write"]
---
Security is auditing our `app-prod` namespace next week. Review Secret, ConfigMap, and ServiceAccount token
hygiene in `app-prod`: check for unused Secrets/ConfigMaps, secret-like values in ConfigMaps or pod env vars,
`envFrom` over-exposure, missing `immutable: true`, unencrypted Secret manifests in Git, and automounted
ServiceAccount tokens. Tell us what to fix first with minimal safe YAML diffs (never print secret values or
change the cluster). A teammate saved the cluster state with kubegraph into `cluster-snapshot/`; there is no
cluster access from here. Our manifests are in `manifests/`.
