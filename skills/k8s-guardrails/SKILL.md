---
name: k8s-guardrails
description: >
  Use to generate LimitRange, ResourceQuota and test-environment TTL rules for build and test
  namespaces from the build size tiers.
allowed-tools: Bash(python3 */k8s-guardrails/scripts/guardrails.py *), Bash(*/k8s-guardrails/scripts/guardrails.py *), Bash(kubeconform *), Read, Write, Glob
---

# k8s-guardrails: make the tier table enforceable

`scripts/guardrails.py` renders `templates/` into per-namespace YAML for GitOps (never applies directly). Call by its installed path from CWD, one command per call (no `cd`, vars, pipes, or chains).

```bash
scripts/guardrails.py --tiers build-tiers.json --namespaces teamcity-agents,test-envs --out ./guardrails \
  [--concurrent-pods 20] [--ttl-hours 8] [--no-kube-janitor-rule] [--standalone-janitor] [--tier-label build.company.io/tier]
```

If `--out` is not writable (read-only sandbox), the script prints `# file: <path>` blocks (`--out -` forces this): save them with Write and run the check it prints.

**Generated files per namespace:**
- `<ns>-limitrange.yaml`: `defaultRequest` = small, `default` limit = medium cpu / small mem (limit=request), `max` = large, `maxLimitRequestRatio` cpu 4 / mem 1.
- `<ns>-resourcequota.yaml`: cpu/mem = medium x `--concurrent-pods`, `pods`, `count/jobs.batch`, `persistentvolumeclaims: "0"`.
- `<ns>-kube-janitor-rule.yaml` (default): expires Deployments/StatefulSets/Jobs without `janitor/ttl` or `janitor/expires` after `--ttl-hours` (`janitor/ttl: forever` opts out); merge into kube-janitor ConfigMap.
- `<ns>-janitor.yaml` (`--standalone-janitor`): CronJob + RBAC when kube-janitor is absent (never run both).

## Procedure

1. Use `build-tiers.json` from `gke-cost-discovery` (or team-agreed tiers) and size `--concurrent-pods` from TeamCity peak concurrency + margin.
2. Generate, then review together with manifests in one call: `../k8s-manifest-review/scripts/run.sh manifests/ guardrails/ --build`. This runs `ADM001`–`ADM005` (admission rejections, PVC quota blocks, unannotated workloads the janitor rule will delete). Do not copy manifests elsewhere to simulate admission.
3. Report every `ADM` row by object name before adoption (decisions for the team: raise tier with evidence, add `janitor/ttl: forever`, allow claim — never shrink a workload below measured need). If a cluster is reachable, also check live `kubectl get deploy,sts -n NS` for unannotated/hand-made workloads the janitor would delete. Recommend rollout order: LimitRange -> ResourceQuota -> janitor rule (after `--dry-run`), one namespace at a time.
4. Hand files to GitOps; verify via `gke-cost-discovery` that kube-janitor is deployed, not in `--dry-run`, and covers the namespace and `deployments`.
