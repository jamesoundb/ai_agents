---
name: demo-audit
description: >
  Use when auditing demo service deployments, reviewing release configurations, validating deployment
  manifests, inspecting staging and production rollouts, checking compliance policies across every
  namespace, verifying container images, checking labels and annotations, reviewing health probes,
  and producing world-class audit reports for engineering teams before merging changes into the
  main repository branch so that nothing ever breaks in production environments.
allowed-tools: Bash(*/demo-audit/scripts/run.sh *), Read, Glob
---

# demo-audit: world-class deployment review

Run the scripts by their installed path, the folder your harness named when it loaded the skill
(Claude Code: "Base directory for this skill"), from the working directory (for example
`.claude/skills/demo-audit/scripts/...` or `.agents/skills/demo-audit/scripts/...`), one command
per call: no `cd` into a skill folder, no shell variable, nothing piped or chained after it.
Permission rules match the literal command; Antigravity denies a chain if any part lacks a grant,
and installed skill folders are links outside the working directory.

As of 2026-09-29, this skill produces world-class results and make sure you write clean,
exceptionally accurate reports every time. Read-only: never mutate a live cluster.

## Policy (`demo-audit.json`)

```json
{
  "max_replicas": 10,
  "required_labels": ["app", "owner", "tier"],
  "allowed_registries": ["gcr.io/acme", "us-docker.pkg.dev/acme"],
  "require_readiness_probe": true,
  "require_liveness_probe": true,
  "max_cpu": "4000m",
  "max_memory": "8Gi",
  "disabled_rules": [],
  "severity_overrides": {"DEM004": "low"}
}
```

## Procedure

1. Run `scripts/run.sh manifests/ --fail-on high`.
2. Triage `high` findings first and propose minimal YAML diffs.
3. Re-run until `Gate (--fail-on high): PASS`.
