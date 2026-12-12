---
name: terraform-review
description: >
  Use to review Terraform for Google Cloud (PR review, before a PR, CI gate): Google style and
  structure, GCP security rules and company conventions, with rule ids and file:line.
allowed-tools: Bash(*/terraform-review/scripts/run.sh *), Bash(terraform fmt *), Bash(terraform validate *), Bash(terraform init -backend=false *), Read, Glob, Grep
---

# terraform-review: rules first, opinions second

Runs `scripts/tfreview.py` (tree-sitter HCL, offline, no credentials) plus `terraform fmt -check`, `init -backend=false` (temp `TF_DATA_DIR`, `-lockfile=readonly`) + `validate`, `tflint`, and `trivy config` when installed. Exit 1 at `--fail-on` (default `high`). Call `scripts/run.sh` by its installed path from CWD, one command per call (no `cd`, vars, pipes, or chains); read the `Gate` line (do not echo `$?`). Rule catalogue & `tfreview.json` schema: `reference/rules.md`; GCP conventions: `reference/gcp-conventions.md`.

```bash
scripts/run.sh [PATH ...] [--config tfreview.json] [--fail-on high|medium|...] [--no-tools] [--json]
scripts/run.sh --rules          # list rule ids and default severities
```

## Procedure

1. Run on changed directories (or repo root; `--no-tools` for fast pre-check, full run before PR ready).
2. Triage `critical`/`high` first; open only the reported `file:line` range to verify in context.
3. Fix or explain; for intentional repo-wide exceptions, update `tfreview.json` rather than silencing in code and note it in the PR.
4. For variable/output/module changes, run `blast-radius` on the Terraform address (`var.x`, `module.y`, `output.z`) before editing.
5. Report: gate result, findings table (severity, rule id, `file:line`, fix), tool results, and changes/recommendations.

**Notes:** `terraform validate` is authoritative for HCL syntax (`TF000` catches single-line multi-attribute blocks); use `gcloud terraform vet` in CI for org policies, and `terraform-plan-review` for plan/state impact.
