---
name: k8s-ingress-tls-review
description: >
  Use when auditing Kubernetes Ingresses, Gateway API resources (Gateway, HTTPRoute, GRPCRoute),
  backend Services, or TLS Secrets and cert-manager Certificates: dangling backends or port mismatches,
  unencrypted HTTP routes, missing or expiring TLS certs, conflicting host/path rules, and missing
  IngressClass or GatewayClass.
allowed-tools: Bash(*/cluster-graph/scripts/run.sh *), Bash(*/k8s-ingress-tls-review/../cluster-graph/scripts/run.sh *), Bash(kubectl config current-context), Read, Glob, Grep
---

# k8s-ingress-tls-review: Ingress, Gateway, and TLS audit

Call `../cluster-graph/scripts/run.sh` by its installed path from CWD, one command per call (no `cd`, vars, pipes, or chains). **Read-only & secret-safe:** never run mutating `kubectl` and never read, print, decode, or store Secret values / `tls.key` (`cluster-graph` checks `dataKeys` and `tls.crt` expiry metadata `tlsMeta` only).

## Procedure

1. **Context:** `kubectl config current-context`; pass `--context NAME` (ask if unclear) or `--from DIR` for a saved snapshot (`--repo DIR` defaults to CWD checkout).
2. **Audit in one call:**
   ```bash
   ../cluster-graph/scripts/run.sh ingress [-n NS] [--expiry-days 30] --context NAME --repo DIR
   ../cluster-graph/scripts/run.sh ingress --from cluster-snapshot --repo .
   ```
   Continues with a `note:` if Gateway API or cert-manager CRDs are absent. Follow up with `why OBJ` if a failing backend needs events/selector details.
3. **Triage findings top-down and trace to `defined at file:line`:**
   - **Dangling backends / port mismatches:** `Ingress`/`HTTPRoute`/`GRPCRoute` pointing to a missing `Service`, `NoPods`/`NoReadyEndpoints`, or unexposed port.
   - **TLS Secrets & Certificates:** missing `Secret`, missing `tls.crt`/`tls.key` in `dataKeys`, malformed/expired/expiring `tls.crt`, cert-manager `Certificate` (`Ready=False`/`Issuing=True`/expiring), or missing/unready `Issuer`/`ClusterIssuer`.
   - **Unencrypted HTTP routes:** `Ingress` missing `spec.tls` or hosts; `Gateway` HTTP listener lacking HTTPS or `RequestRedirect` to `https`.
   - **Conflicting rules:** duplicate `(host, path, pathType)` across `Ingress` or overlapping `(hostname, path)` across `HTTPRoute`s on the same `Gateway`.
   - **Missing class:** missing/defaultless `IngressClass` or missing/unaccepted `GatewayClass`.
4. **Propose minimal YAML diffs** at the right layer (read only lines around `defined at`; note `not defined in this repository` if out-of-band).
5. **Report** (most severe first):

   | # | severity / finding | object | target / detail | defined at | fix and owner |
   |---|---|---|---|---|---|

   End with **Evidence** (commands + files) and **Limits** (snapshot age, `not collected:`, absent CRDs, external LB/cloud certs/DNS/CDN outside cluster objects, and confirmation `tls.key` was never read or stored).
