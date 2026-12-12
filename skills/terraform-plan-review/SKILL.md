---
name: terraform-plan-review
description: >
  Use when a Terraform plan must be approved: ranks its changes by risk for Google Cloud (data loss,
  IAM grants, public exposure, drift).
allowed-tools: Bash(python3 */terraform-plan-review/scripts/planreview.py *), Bash(*/terraform-plan-review/scripts/planreview.py *), Bash(terraform show -json *), Bash(terraform plan *), Read
---

# terraform-plan-review: what will actually happen, ranked by risk

`scripts/planreview.py` ranks a JSON plan offline (prefer `terraform show -json` over streaming `plan -json`, which omits before/after IAM/firewall details). Exit 1 at `--fail-on` (default `high`). Call by installed path from CWD, one command per call (no `cd`, vars, pipes, or chains); read the `Gate` line (do not echo `$?`).

```bash
terraform show -json plan.tfplan > plan.json
scripts/planreview.py plan.json [--fail-on high] [--json] [--max-changes 200]
# streaming fallback (reduced detail): terraform plan -json | scripts/planreview.py -
```

## Procedure

1. Obtain plan JSON. Never run `apply`, `destroy`, `import`, `state`, or `taint` (only run `terraform plan` if asked and credentials are configured).
2. Run `planreview.py`; read **Risk** first, then **Changes by module**.
3. For every `critical`/`high` row, explain the runtime impact (data loss, downtime, exposure, privilege) and mitigation (`moved`/`removed` blocks, `create_before_destroy`, maintenance window, narrower IAM/firewall).
4. Call out `delete_because_no_resource_config` explicitly (decommission vs rename needing `moved`).
5. State gate result and approval recommendation with conditions.

## Risk model (`STATEFUL` list at top of script)

- **critical:** destroy/replace stateful resource (SQL, buckets, BigQuery, Spanner, disks, GKE, KMS, Secret Manager, Pub/Sub), project/folder delete, `allUsers`/`allAuthenticatedUsers` IAM, internet-open sensitive/all-port firewall, SA key creation.
- **high:** any other replace, removed from config, primitive roles, authoritative IAM policy, public IP on GCE/SQL, relaxed bucket PAP, other internet-open firewalls, non-sensitive secret output.
- **medium:** other destroy, IAM member/binding changes, firewall updates, deletion protection off, drift.
- **low/info:** >100 changes, label/description-only edits.
