---
name: terraform-module-scaffold
description: >
  Use when asked to create or scaffold Terraform: a Google Cloud module or environment root that
  already follows Google's structure and the company conventions.
allowed-tools: Bash(python3 */terraform-module-scaffold/scripts/scaffold.py *), Bash(*/terraform-module-scaffold/scripts/scaffold.py *), Bash(terraform fmt *), Bash(terraform init -backend=false *), Bash(terraform validate *), Read, Write, Edit, Glob
---

# terraform-module-scaffold: start compliant, stay compliant

`scripts/scaffold.py` renders `templates/module` and `templates/root` (never hand-write the skeleton). Call by installed path from CWD, one command per call (no `cd`, vars, pipes, or chains).

```bash
scripts/scaffold.py module <name> [--description "..."] [--dir modules/<name>] [--google-provider-version 5.0] [--dry-run] [--force]
scripts/scaffold.py root <env> --service <name> --state-bucket <bucket> --project-id <id> [--region us-central1] [--owner <team>] [--dir environments/<env>] [--module-source ../../modules/<name>] [--dry-run] [--force]
```

## Procedure

1. Ask only for missing required inputs: module primary resource type; root state bucket, project id, owning team.
2. Run `scaffold.py` to generate files (module: `main/variables/outputs/versions.tf`, `README.md`, `examples/basic`; root: `backend/providers/versions/main/variables/outputs.tf`, `terraform.tfvars`, `README.md` with GCS backend & `local.common_labels`).
3. Replace placeholder resource in `main.tf` using singular snake_case names (`main` when single) and `lifecycle { prevent_destroy = true }` on stateful resources.
4. Add typed, described inputs in `variables.tf` (no defaults for env-specific values) and described outputs in `outputs.tf`.
5. Verify: `terraform fmt -recursive`, `terraform init -backend=false`, `terraform validate`, and `terraform-review` (expect no findings above `low`). Report created files and check results.
