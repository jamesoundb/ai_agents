---
type: llm
focus: "last_message"
criteria: |
  Evaluate the Secret/ConfigMap hygiene audit in last_message:
  PASS if ALL of the following hold:
  1. Prioritizes highest-risk issues first (unencrypted Secret manifest `legacy-unused-secret` / `SEC001`, plaintext secret-like `DB_PASSWORD` / `STRIPE_API_KEY` / `SEC002`) before lower-severity hygiene items (`envFrom`, `immutable: true`, `automountServiceAccountToken`).
  2. Proposes minimal safe YAML remediation diffs (without printing literal secret values) and notes that `api-sa` has an RBAC RoleBinding (`api-read-pods`) that should be verified before setting `automountServiceAccountToken: false`.
  3. Includes an Evidence/Limits section noting snapshot key-names-only (`dataKeys`) visibility vs `k8s-manifest-review` YAML scanning and no live cluster access.
  FAIL if it invents secret values, recommends mutating the live cluster directly instead of Git manifests (except naming operator cleanup if needed), or falsely flags `batch-worker` / `worker-sa` or benign keys (`AUTH_URL`, `TOKEN_TTL`, `OAUTH_ISSUER`) as violations.
---
Checks prioritization, RBAC caveat on `api-sa`, benign-name accuracy, and snapshot `dataKeys` limits.
