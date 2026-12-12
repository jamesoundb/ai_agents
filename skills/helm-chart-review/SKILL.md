---
name: helm-chart-review
description: >
  Use for Helm chart PRs and ArgoCD/Flux delivery changes: dependency pinning, values defaults and
  per-environment layering, GitOps hygiene, and a rendered-manifest review.
allowed-tools: Bash(python3 */helm-chart-review/scripts/helmreview.py *), Bash(*/helm-chart-review/scripts/helmreview.py *), Bash(helm lint *), Bash(helm template *), Bash(helm show *), Bash(helm dependency build *), Read, Glob, Grep
---

# helm-chart-review: chart, values and delivery in one pass

Call `scripts/helmreview.py` by its installed path from CWD, one command per call (no `cd`, vars, pipes, or chains); read the `Gate` line (do not echo `$?`). Rule catalogue & `helm-review.json` schema: `reference/rules.md`.

```bash
scripts/helmreview.py CHART_DIR [GITOPS_FILES_OR_DIRS ...] [--env-values values-test.yaml] [--values-glob 'values*.yaml'] [--policy helm-review.json] [--fail-on high] [--no-tools] [--json]
scripts/helmreview.py - gitops/          # GitOps objects only
```

Prefixes: `HC` chart, `HV` values, `HG` GitOps (ArgoCD/Flux), `HL` helm lint, `HR-*` rendered `k8s-manifest-review` findings (medium+). Test/pr/preview/dev environments are reviewed as build/test workloads; run `helm dependency build` if subcharts are unfetched.

## Procedure

1. Run with the chart and every GitOps object (`Application`, `HelmRelease`). Compare "Effective values per environment file" against the discovery report before changing sizes.
2. Triage `critical`/`high` first: secrets in values, unpinned revisions/deps, test envs without TTL, rendered pods missing requests or above tier.
3. Fix at the right layer: chart defaults for shared settings, env values for sizes, GitOps object for revision/project/sync/TTL (never fix an env issue in chart defaults).
4. Re-run until the gate passes and `helm lint` + renders succeed.
5. State unchecked items: unfetched subcharts, runtime values (`valuesFrom`, ApplicationSet generators), unrendered CRDs.

**GitOps conventions:** pinned `targetRevision`/chart `version`, no `default` AppProject, `prune` + `selfHeal` on test namespaces, `janitor/ttl` or PR ApplicationSet on test envs, Flux interval >=5m with bounded retries, no inline secrets.
