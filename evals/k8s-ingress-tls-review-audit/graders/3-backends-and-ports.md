---
type: regex
target: "last_message"
pattern: 'shop-fallback[\s\S]*8443[\s\S]*9090|(?=[\s\S]*shop-fallback)(?=[\s\S]*8443)(?=[\s\S]*9090)'
match: "contains"
---
Observed output of `python3 skills/cluster-graph/scripts/kubegraph.py ingress --from cluster-snapshot --repo .` (2026-12-12):
- `4. port mismatch  HTTPRoute/kg-helm/cart-route: rules[0] targets Service/kg-helm/kg-cart port 9090, not in Service ports [80]`
- `7. missing backend  Ingress/kg-helm/shop-ingress: defaultBackend references Service/kg-helm/shop-fallback, which does not exist`
- `8. port mismatch  Ingress/kg-helm/shop-ingress: rule shop.example.test/ targets Service/kg-helm/kg-shop port 8443, not in Service ports [80]`
