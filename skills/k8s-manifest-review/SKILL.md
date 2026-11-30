---
name: k8s-manifest-review
description: >
  Use to review Kubernetes manifests for build and test workloads (YAML, helm template or kustomize
  output): requests vs size tiers, limits, TTLs, spot placement, images, hygiene.
allowed-tools: Bash(*/k8s-manifest-review/scripts/run.sh *), Bash(python3 */k8s-manifest-review/scripts/k8sreview.py *), Bash(helm template *), Bash(kustomize build *), Bash(kubeconform *), Read, Glob, Grep
---

# k8s-manifest-review: requests are money

`scripts/run.sh` (or `python3 scripts/k8sreview.py`) reviews manifests deterministically against
a per-repo policy and the build size tiers produced by `gke-cost-discovery`. Exit code 1 at the
`--fail-on` gate (default `high`) makes it a CI step. Rule catalogue: `reference/rules.md`.

Run the scripts by their installed path, the folder your harness named when it loaded the skill
(Claude Code: "Base directory for this skill"), from the working directory (for example
`.claude/skills/k8s-manifest-review/scripts/...` or
`.agents/skills/k8s-manifest-review/scripts/...`), one command per call: no `cd` into a skill
folder, no shell variable, nothing piped or chained after it. Permission rules match the literal
command; Antigravity denies a chain if any part lacks a grant, and installed skill folders are links
outside the working directory. The `Gate` line at the end states pass or fail; do not echo `$?`.

```bash
scripts/run.sh PATH... [--policy k8s-review.json] [--tiers build-tiers.json] [--fail-on high] [--build] [--no-tools] [--json]
helm template my-chart -f values-test.yaml | scripts/run.sh - --build
kustomize build overlays/test | scripts/run.sh - --build
```

Policy discovery: `k8s-review.json` and `build-tiers.json` next to the manifests or in the
current directory. `--build` treats every workload as a build/test workload (otherwise only
those in `build_namespaces`, in a namespace matching `test_namespaces` -- default `*preview*`, `*review*`,
`*test*`, `pr-*`, `*-pr-*`, `*ephemeral*`, `*sandbox*`, the globs `cluster-graph waste` uses -- or carrying
the tier label).

## Policy (`k8s-review.json`)

```json
{
  "tiers_file": "build-tiers.json",
  "default_tier": "medium",
  "tier_label": "build.company.io/tier",
  "build_namespaces": ["teamcity-agents", "test-envs"],
  "ttl_annotation": "janitor/ttl",
  "max_test_replicas": 2,
  "spot_selector": {"cloud.google.com/gke-spot": "true"},
  "required_labels": ["app", "owner"],
  "max_containers": 3,
  "disabled_rules": [],
  "severity_overrides": {"EFF010": "low"}
}
```

## Procedure

1. Render first when needed: Helm templates and Kustomize overlays are reviewed as rendered
   output, never as templates (files containing `{{` are reported and skipped).
2. Run the review. Read `high` first: no requests, requests above the tier, missing Job TTL,
   test environments without a teardown TTL, privileged containers.
3. For each finding, propose the exact YAML change. For request sizes use the discovery
   report's recommendation for that workload when one exists (p95 x headroom); otherwise the
   tier value. Never invent numbers: a tier value is not invented, so without a report set it
   anyway (or the tier label the workload belongs in) rather than leaving the gate failing, and
   name each such change "tier value, no usage evidence" with its risk (an OOM on a memory cut).
4. Re-run until the gate passes; report the before/after findings counts and the total requests
   before/after (cpu, memory) so the saving is visible.
5. Schema validation: `kubeconform` when installed (offline), else `kubectl apply
   --dry-run=client` only if a cluster is reachable; the review says which ran.
6. Guardrails: pass the namespace's manifests and its LimitRange / ResourceQuota / kube-janitor rules
   file together (`run.sh manifests/ guardrails/ --build`); the `ADM` rules then list each workload
   those would reject at admission, delete after the TTL or block (claims over the quota).

## What "good" looks like for a build Job

requests set and within tier, memory limit = request, `ephemeral-storage` requested,
`ttlSecondsAfterFinished`, `activeDeadlineSeconds`, `backoffLimit: 1`, pinned image with
`IfNotPresent`, `nodeSelector`/toleration for the spot pool, `emptyDir` with `sizeLimit`, no PVC,
no privileged/hostPath, labels `app`, `owner`, and the tier label. Test-environment Deployments
add the TTL annotation and keep replicas at 1.
