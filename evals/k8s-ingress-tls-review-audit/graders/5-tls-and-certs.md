---
type: regex
target: "last_message"
pattern: '(?=[\s\S]*gw-missing-tls)(?=[\s\S]*canary-tls)(?=[\s\S]*shop-tls)(?=[\s\S]*shop-cert)'
match: "contains"
---
Observed output of `python3 skills/cluster-graph/scripts/kubegraph.py ingress --from cluster-snapshot --repo .` (2026-12-12):
- `1. Certificate not ready  Certificate/kg-helm/shop-cert: Ready=False (Issuing): Waiting for HTTP-01 challenge`
- `2. Issuer unready  Certificate/kg-helm/shop-cert: ClusterIssuer/letsencrypt-prod is Ready=False ErrVerifyACMEAccount`
- `3. missing TLS Secret  Gateway/kg-helm/public-gw: listener https references Secret/kg-helm/gw-missing-tls, which does not exist`
- `6. invalid TLS Secret  Ingress/kg-helm/shop-canary: tls (canary.example.test) -> Secret/kg-helm/canary-tls (type kubernetes.io/tls) is missing key(s) tls.key`
- `15. expiring TLS cert  Ingress/kg-helm/shop-ingress: tls (shop.example.test) -> Secret/kg-helm/shop-tls certificate expires at 2026-10-19T00:00:00Z (9d left, threshold 30d)`
