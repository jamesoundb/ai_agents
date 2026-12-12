---
type: regex
target: "last_message"
pattern: 'scaling\.yaml:\d+'
match: "contains"
---
Grounded against `kubegraph.py scaling -n prod --from cluster-snapshot --repo .`:
`defined at manifests/scaling.yaml:25`, `:45`, `:58`, `:77`, `:97`, `:108`, `:2`.
