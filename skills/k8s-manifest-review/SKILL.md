---
name: k8s-manifest-review
description: >
  Use to review Kubernetes manifests for build and test workloads (YAML, helm template or kustomize
  output): requests vs size tiers, limits, TTLs, spot placement, images, hygiene.
allowed-tools: Bash(*/k8s-manifest-review/scripts/run.sh *), Bash(python3 */k8s-manifest-review/scripts/k8sreview.py *), Bash(helm template *), Bash(kustomize build *), Bash(kubeconform *), Read, Glob, Grep
---

# k8s-manifest-review: requests are money

Deterministically reviews manifests against repo policy (`k8s-review.json`) and `build-tiers.json` (auto-discovered beside manifests or in CWD; exit 1 at `--fail-on`, default `high`). Call `scripts/run.sh` by its installed path from CWD, one command per call (no `cd`, vars, pipes, or chains); read the `Gate` line (do not echo `$?`). Rule catalogue & `k8s-review.json` schema: `reference/rules.md`.

```bash
scripts/run.sh PATH... [--policy k8s-review.json] [--tiers build-tiers.json] [--fail-on high] [--build] [--no-tools] [--json]
helm template my-chart -f values-test.yaml | scripts/run.sh - --build
kustomize build overlays/test | scripts/run.sh - --build
```

`--build` treats all workloads as build/test (otherwise only `build_namespaces`, `test_namespaces` globs, or tier-labeled workloads).

## Procedure

1. Render Helm templates / Kustomize overlays first (files with `{{` are skipped).
2. Run the review; triage `high` first (missing requests, above tier, missing Job/test TTL, privileged containers).
3. Propose exact YAML fixes. Use discovery report recommendations (p95 x headroom) when available; otherwise set the tier value (or tier label) rather than leaving the gate failing, and label each as **"tier value, no usage evidence"** with its risk (e.g. OOM on memory cut).
4. Re-run until the gate passes; report before/after finding counts and total CPU/memory requests.
5. Schema validation runs via `kubeconform` (offline) or `kubectl apply --dry-run=client` if reachable.
6. Guardrails check: pass manifests and LimitRange/ResourceQuota/kube-janitor files together (`run.sh manifests/ guardrails/ --build`) to surface `ADM` admission/janitor findings.

**Good build Job:** requests within tier, memory limit = request, `ephemeral-storage`, `ttlSecondsAfterFinished`, `activeDeadlineSeconds`, `backoffLimit: 1`, pinned image (`IfNotPresent`), spot `nodeSelector`/toleration, `emptyDir.sizeLimit`, no PVC/privileged/`hostPath`, labels `app`, `owner`, tier. Test Deployments add `janitor/ttl` and `replicas: 1`.
