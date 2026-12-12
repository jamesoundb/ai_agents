---
name: teamcity-config-review
description: >
  Use for changes under .teamcity/ or slow and expensive builds: TeamCity settings reviewed for
  timeouts, cleanup, triggers, concurrency, secrets, caches and pod templates.
allowed-tools: Bash(python3 */teamcity-config-review/scripts/tcreview.py *), Bash(*/teamcity-config-review/scripts/tcreview.py *), Read, Glob, Grep
---

# teamcity-config-review: the build template is a cost decision

Call `scripts/tcreview.py` by its installed path from CWD, one command per call (no `cd`, vars, pipes, or chains); read the `Gate` line (do not echo `$?`). Rule catalogue & `tc-review.json` schema: `reference/rules.md`.

```bash
scripts/tcreview.py .teamcity [--policy tc-review.json] [--fail-on high] [--json]
scripts/tcreview.py .teamcity/settings.kts .teamcity/Api/buildTypes/*.xml
```

Offline text review of Kotlin DSL/XML; embedded Kubernetes pod templates are extracted and reviewed by `k8s-manifest-review` (`TC005-<rule>`).

## Procedure

1. Run on `.teamcity` first, then changed PR files.
2. Triage `critical`/`high` first: plain-text secrets, missing execution timeout, test-env deploy without teardown, pod templates missing requests or above tier.
3. Propose exact DSL/XML edits (use discovery report requests for pod templates; add teardown with `executeStep = ALWAYS` or namespace janitor annotation).
4. Re-run until the gate passes; report before/after findings and pod request delta multiplied by `maxInstancesCount`.

**Limits:** cannot see UI-only (non-versioned) settings or external template inheritance (export to Kotlin DSL); inspect referenced repo scripts separately.
