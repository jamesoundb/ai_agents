---
name: k8s-secret-config-hygiene
description: >
  Use when auditing Kubernetes Secret and ConfigMap hygiene, before a security review, or when checking
  for unused Secrets/ConfigMaps, plaintext credentials in ConfigMaps or pod env vars, envFrom over-exposure,
  missing immutable: true, unencrypted Secret YAML in Git, or automounted ServiceAccount tokens.
allowed-tools: Bash(*/cluster-graph/scripts/run.sh *), Bash(*/k8s-secret-config-hygiene/../cluster-graph/scripts/run.sh *), Bash(*/k8s-manifest-review/scripts/run.sh *), Bash(*/k8s-secret-config-hygiene/../k8s-manifest-review/scripts/run.sh *), Bash(kubectl config current-context), Read, Glob, Grep
---

# k8s-secret-config-hygiene: Secret, ConfigMap, and SA token hygiene

Call `../cluster-graph/scripts/run.sh` and `../k8s-manifest-review/scripts/run.sh` by their installed paths from CWD, one command per call (no `cd`, vars, pipes, or chains). **Read-only & secret-safe:** never run mutating `kubectl` and never read, print, or store Secret values or private keys (`Secret.data`, `stringData`, `tls.key`).

## Procedure

1. **Context:** `kubectl config current-context`; pass `--context NAME` (ask if unclear) or `--from DIR` for a saved snapshot (`--repo DIR` defaults to CWD checkout).
2. **Cluster & repo audit (`cluster-graph hygiene`):**
   ```bash
   ../cluster-graph/scripts/run.sh hygiene [-n NS] --context NAME --repo DIR
   ../cluster-graph/scripts/run.sh hygiene [-n NS] --from DIR --repo DIR
   ```
   Checks unused/orphaned Secrets & ConfigMaps (skipping Helm/SA/root-ca), secret-like `ConfigMap.dataKeys` & redacted literal Pod `env`, `envFrom` over-exposure, missing `immutable: true`, unencrypted `kind: Secret` manifests in `--repo` vs `ExternalSecret`/`SealedSecret`, and `automountServiceAccountToken` (Pod + SA inheritance + RBAC bindings).
3. **Manifest value scan (`k8s-manifest-review`):**
   ```bash
   ../k8s-manifest-review/scripts/run.sh PATH...
   ```
   Render Helm/Kustomize first if templates contain `{{`. Checks `SEC001` (`high`: committed `kind: Secret` with `data`/`stringData`, literal PEM/tokens), `SEC002` (`medium`: secret-looking ConfigMap/env literals), `SEC003` (`low`: `envFrom`), `SEC004` (`info`: missing `immutable: true`), `SEC005` (`low`: SA token automount).
4. **Propose minimal safe diffs** around `defined at file:line` (never echo Secret values):
   - Committed `kind: Secret` -> `ExternalSecret` or `SealedSecret`.
   - Plaintext ConfigMap/env secrets -> `env[].valueFrom.secretKeyRef`.
   - `envFrom` -> explicit `env[].valueFrom` keys or targeted volume mounts.
   - Missing `immutable: true` -> add `immutable: true` (note updates require new name/hash or recreate).
   - Automounted SA tokens -> set `automountServiceAccountToken: false` on SA or Pod (check RBAC bindings first).
   - Unused objects -> note GitOps removal prunes on sync (or name `kubectl delete` for operator if out-of-band).

## Report format

| # | category / rule | object (or file:line) | finding | defined at | safe remediation & owner |
|---|---|---|---|---|---|

End with **Evidence** (`hygiene`, `k8sreview`, files/lines) and **Limits** (snapshot retains `dataKeys` only, never values; value scanning runs on `--repo` YAML via `k8s-manifest-review`; snapshot age; `not collected: secrets`; external secret stores like Vault/GCP Secret Manager unchecked).
