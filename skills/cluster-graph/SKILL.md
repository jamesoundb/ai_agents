---
name: cluster-graph
description: >
  Use before kubectl get/describe loops on a live cluster: one read-only snapshot of every resource,
  CRDs included, then one query for what is broken, why, or what depends on an object.
allowed-tools: Bash(*/cluster-graph/scripts/run.sh *), Bash(python3 */cluster-graph/scripts/kubegraph.py *), Bash(kubectl config current-context), Bash(kubectl config get-contexts *), Read
---

# cluster-graph: query a cluster map, not kubectl loops

`scripts/run.sh` takes one parallel read-only `kubectl` snapshot (all built-in kinds, CRDs, Helm releases, ArgoCD/Flux links, warnings; never Secret values) and answers in one call. Call by installed path from CWD, one command per call (no `cd`, vars, pipes, or chains).

**Sandboxed Claude Code:** if `snapshot` flags a private API server unreachable via proxy, pass its `sandbox.network.allowedDomains` hint to the developer (never edit settings); direct `kubectl` needs `NO_PROXY= no_proxy=`. Snapshots fall back to `$TMPDIR/kubegraph/`.

## Workflow

1. **Context:** check `kubectl config current-context`; pass `--context NAME` if different (never guess prod vs test). Saved snapshot (`--save` dir): `snapshot --from DIR` once then `--context`, or `--from DIR` on each query.
2. **Query** (auto-snapshots; refreshes after 5m via `--max-age`, or now with `--refresh`):

   | Need | Command |
   |---|---|
   | health sweep (cluster/kube-system first) | `health [-n NS]` |
   | cause chain, events, logs, `defined at`, next step | `why X... [--repo DIR]` |
   | requests/limits/usage/refs / live dependents | `show X` (globs ok; includes ConfigMap data, timestamps, annotations) / `used-by X` |
   | namespace tree / find / events / CRDs | `tree -n NS` / `find NAME [--kind -n --unhealthy --wide]` / `events X\|-n NS [--all]` / `crds` |
   | namespace usage / monthly waste | `overview` / `waste` |
   | connectivity (NetworkPolicy, DNS) | `reach A B [--port N]` |
   | NetworkPolicies audit or author YAML | `netpol [-n NS]` / `netpol WORKLOAD --author` |
   | upgrade blockers (APIs, drains, skew) | `upgrade --to 1.N` |
   | RBAC audit / who-can / subject | `rbac [-n NS] [--who-can VERB RES \| --subject sa/NS/NAME]` |
   | PSS / scaling & PDB / Ingress & TLS / hygiene | `pss [-n NS --profile baseline\|restricted]` / `scaling [-n NS --env-ns]` / `ingress [-n NS --expiry-days N --repo DIR]` / `hygiene [-n NS --repo DIR --from DIR]` |

   Object syntax: `Kind/ns/name`, `kind/name` (`deploy/api`, `Release/ns/name`), or bare name (`-n` narrows).
3. **Trust output:** `why` already traces causes, logs, `existing:` candidates, and `defined at file:line` across YAML/Helm/Kustomize. Do not run `kubectl get -A`, `grep`, or whole-file reads; read only around `defined at`.
4. **Evidence:** states are `FAIL`/`WARN`/`ok`/`-`; quote object id, reason, event, and log lines, and report any `not collected:` items.

Options, health rules, and offline snapshots: `reference/usage.md`.
