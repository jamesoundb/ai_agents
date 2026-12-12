---
name: teamcity-build-triage
description: >
  Use when a TeamCity build is red or being rerun: classifies the failure with quoted evidence; a
  failure-class histogram over recent builds finds systemic waste.
allowed-tools: Bash(python3 */teamcity-build-triage/scripts/tctriage.py *), Bash(*/teamcity-build-triage/scripts/tctriage.py *), Read
---

# teamcity-build-triage: classify before you rerun

Read-only against TeamCity. Call `scripts/tctriage.py` by its installed path from CWD, one command per call (no `cd`, vars, pipes, or chains).

```bash
export TEAMCITY_URL=https://teamcity.example.com TEAMCITY_TOKEN=<read-only token>
scripts/tctriage.py --build-id 12345                                               # single build
scripts/tctriage.py --recent 50 [--build-type Api_UnitTests]                       # failure histogram
scripts/tctriage.py --build-json build.json --log build.log [--tests tests.json]   # offline (no token)
```

## Procedure

1. Classify and quote evidence lines verbatim (do not paraphrase logs).
2. Act by class:
   - `infra/agent`, `infra/resources`: capacity/sizing issue — hand to `kubernetes` agent with pod/namespace and evidence (check tiers, LimitRange, spot pool, `executionTimeoutMin`).
   - `deps`: check credentials/pinning; rerun at most once for transient network errors.
   - `compile`, `tests`, `config`: developer fix (reruns waste capacity); name first failing test and whether it is new.
   - `flaky_suspect`: confirm intermittent history across recent builds and quarantine rather than rerunning the whole build.
3. Flag when queue time > duration (undersized agent pool — quantify with `gke-cost-discovery`).
4. For weekly reviews (`--recent`), report `infra/*` share (wasted capacity twice) and top affected build types.

**Output shape:** class & advice first, then status, duration/queue, build problems, quoted evidence, failed tests (new marked), log tail only if unmatched.
