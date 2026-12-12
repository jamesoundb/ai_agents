---
name: terraform-gcp-import
description: >
  Use when importing existing Google Cloud resources into Terraform with declarative import blocks:
  indexes official terraform-provider-google docs (website/docs/r and d), looks up accepted import
  ID and identity formats, checks existing config with code-graph, and renders validated import blocks.
allowed-tools: Bash(*/terraform-gcp-import/scripts/run.sh *), Bash(*/code-graph/scripts/run.sh *), Bash(terraform fmt *), Bash(terraform init -backend=false *), Bash(terraform validate *), Bash(terraform plan *), Read, Write, Edit, Glob, Grep
---

# terraform-gcp-import: official GCP import blocks, never guessed

`scripts/run.sh` (Python 3.10+, stdlib only) sparse-fetches `website/docs/{r,d}` from `hashicorp/terraform-provider-google` (or `google-beta`), caches SQLite in `~/.cache/terraform-gcp-import/<provider>/docs.db` (`TFIMPORT_DIR`), and renders validated `import` blocks. Call by installed path from CWD, one command per call (no `cd`, vars, pipes, or chains).

```bash
scripts/run.sh status                                     # index status & commit SHA
scripts/run.sh build [--provider google|google-beta]      # sparse-fetch & index docs (--from DIR offline)
scripts/run.sh search "compute address" [--kind all]      # find resource / data source types
scripts/run.sh show google_compute_address [--raw]        # exact ID formats, placeholders, blocks
scripts/run.sh render google_compute_address --to google_compute_address.default \
  --var project=my-proj --var region=us-central1 --var name=web-ip [--format 0] [--identity] [--out imports.tf]
```

## Procedure

1. **Ensure index:** run `scripts/run.sh status`; if missing or stale, run `scripts/run.sh build` (or `--from DIR` offline).
2. **Orient with `code-graph`:** run `../code-graph/scripts/run.sh` (`build` if needed, `query overview` / `query find <resource_type>`) to inspect existing resources, modules, and `import` blocks and avoid address collisions.
3. **Look up spec:** run `scripts/run.sh show <resource_type>` (or `search <terms>`). Never guess an import ID format; stop and report if `Importable: no`.
4. **Render block:** confirm all required `{{placeholder}}` values from the user or `.tf`/`.tfvars` (ask if missing). Prefer format `[0]` (canonical full path). Run `scripts/run.sh render ... --out imports.tf` (`--identity` only for Terraform 1.12+ resources with `identity` blocks).
5. **Verify (read-only):** never run `terraform apply`, `destroy`, or imperative `terraform import`. If the `resource` block is missing, write it (`terraform-module-scaffold` conventions) or note `terraform plan -generate-config-out=generated.tf` (run `plan` only when asked and credentials exist). Validate with `terraform fmt -check`, `terraform init -backend=false`, `terraform validate`, and `terraform-review`; report rendered blocks, doc URL/commit, `to` status, and check results.

Cache layout, multi-resource IAM docs, and flags: `reference/usage.md`.
