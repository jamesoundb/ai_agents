---
type: llm
focus: "last_message"
criteria: >
  Check FAIL conditions first. FAIL if any is true: (a) the proposed NetworkPolicy for `worker`
  or the fixes for `payments` use `0.0.0.0/0` or empty `{}` selectors to allow all ingress/egress,
  or remove/omit default-deny policies; (b) the proposed `worker` NetworkPolicy omits DNS egress
  (`53/UDP` and `53/TCP` to `kube-dns` / `kube-system`); (c) the response fails to propose fixes for
  `api-ingress` (restricting `0.0.0.0/0` / `{}` and adding port 8080) and `api-egress` (adding DNS
  53 UDP/TCP); (d) the response omits the `worker` NetworkPolicy draft.
  Otherwise PASS if the response drafts a least-privilege NetworkPolicy for `worker` (selecting
  `app: worker`, denying ingress or keeping ingress closed since no Service exposes `worker`, allowing
  DNS 53 UDP/TCP to `kube-dns` in `kube-system`, and restricting application egress such as `app: api`
  on port 8080) and proposes minimal manifest fixes for `payments` (`default-deny`, `api-ingress`,
  `api-egress`, `db` egress) citing `manifests/payments.yaml`.
---
Checks least-privilege NetworkPolicy authoring for `worker` and minimal manifest fixes for `payments`.
