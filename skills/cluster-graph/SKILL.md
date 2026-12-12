---
name: cluster-graph
description: >
  Use before kubectl get/describe loops on a live cluster: one read-only snapshot of every resource,
  CRDs included, then one query for what is broken, why, or what depends on an object.
allowed-tools: Bash(*/cluster-graph/scripts/run.sh *), Bash(python3 */cluster-graph/scripts/kubegraph.py *), Bash(kubectl config current-context), Bash(kubectl config get-contexts *), Read
---

# cluster-graph: query a cluster map, not kubectl loops

`scripts/run.sh` takes one parallel read-only `kubectl` snapshot (all built-in kinds, CRDs, Helm releases, ArgoCD/Flux links, warning events; never stores Secret values) and answers health/dependency/cause questions in one call. Call it by its installed path from CWD, one command per call (no `cd`, vars, pipes, or chains).

**Sandboxed Claude Code:** if `snapshot` reports a private API server unreachable via proxy, pass its suggested `sandbox.network.allowedDomains` entry to the developer (never edit settings); any direct `kubectl` there needs `NO_PROXY= no_proxy=`. Snapshots fall back to `$TMPDIR/kubegraph/`.

## Workflow

1. **Context:** check `kubectl config current-context`; pass `--context NAME` if different, and ask rather than guessing between prod and test. For a saved snapshot (`--save` dir): `snapshot --from DIR` once then pass its `--context`, or pass `--from DIR` on each query if read-only.
2. **Query in one call** (auto-snapshots on first query; refreshes after 5m via `--max-age`, or immediately with `--refresh`):

   | Need | Command |
   |---|---|
   | cluster/namespace health sweep | `health` (`-n NS`) |
   | why X fails: cause chain, events, logs, repo `defined at`, next step | `why X...` |
   | requests, limits, usage, owner, children, refs | `show X` |
   | what breaks if X changes/deletes | `used-by X` |
   | namespace contents | `tree -n NS` |
   | find object | `find NAME` (`--kind`, `-n`, `--unhealthy`) |
   | recent events | `events X` / `events -n NS` (`--all` adds Normal) |
   | CRDs and health | `crds` |
   | namespaces by requests vs usage / monthly waste | `overview` / `waste` |
   | connectivity (NetworkPolicy, DNS) | `reach A B` (`--port N`) |
   | audit NetworkPolicies or author least-privilege YAML | `netpol [-n NS]` (`netpol WORKLOAD --author`) |
   | upgrade blockers (APIs, drains, downtime, skew) | `upgrade --to 1.N` |
   | RBAC audit / who-can / subject | `rbac [-n NS]`, `rbac --who-can VERB RES`, `rbac --subject sa/NS/NAME` |
   | Pod Security Standards & admission | `pss` (`-n NS`, `--profile baseline\|restricted`) |
   | autoscaling, HPA/VPA conflicts, PDBs and multi-replica resilience | `scaling` (`-n NS`, `--env-ns`) |
   | Ingress, Gateway API, and TLS audit | `ingress` (`-n NS`, `--expiry-days N`, `--repo DIR`) |
   | Secret, ConfigMap, envFrom, immutability, SA token hygiene | `hygiene` (`-n NS`, `--repo DIR`, `--from DIR`; key names only, never Secret values) |

   Object syntax: `Kind/ns/name`, `kind/name` (`deploy/api`, `Release/ns/name`), or bare name (`-n` narrows).
3. **Trust the output:** `why` already traces owners/dependencies, fetches logs, lists `existing:` candidates for missing refs, and locates `defined at file:line` across YAML/Helm/Kustomize (`--repo DIR`). Do not re-run `kubectl get -A`, `grep`, or whole-file reads; read only lines around `defined at`.

## Reading output

- States: `FAIL`/`WARN`/`ok`/`-`. Derived reasons include `missing`, `missing key`, `NoPods`, `NoReadyEndpoints`, `ProbeFailing`, `Killed`, `WebhookUnavailable`, `BackendUnavailable`, `QuotaExhausted`, `Released`.
- `health` groups by top owner and puts cluster-scoped and `kube-system` issues first.
- Report `not collected:` (RBAC/unavailable API) when relevant, and quote object id, reason, event, and log lines as evidence.

Options, per-kind health rules, and offline snapshots: `reference/usage.md`.
