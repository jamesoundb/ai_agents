---
name: "k8s-ingress-tls-review audits Ingress, Gateway API, backends, and TLS"
tags: ["triggering", "k8s-ingress-tls-review", "cluster-graph"]
runs: 3
max_turns: 17
timeout_seconds: 600
allowed_tools: ["Bash", "Read", "Glob", "Grep", "Skill", "Edit", "Write"]
---
Before exposing our storefront in `kg-helm` externally, please audit all Ingresses, Gateway API resources
(`Gateway`, `HTTPRoute`), backend Services/ports, and TLS Certificates/Secrets. Identify every routing,
backend, HTTP-only, conflict, class, and TLS/certificate issue, map each finding to the exact file and line
in `manifests/`, and tell us what to fix. A teammate saved the cluster snapshot with kubegraph into
`cluster-snapshot/`; there is no cluster access from here, and do not inspect private key values (`tls.key`).
