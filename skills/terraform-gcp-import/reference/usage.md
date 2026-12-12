# terraform-gcp-import reference

## Index source and cache layout

`scripts/tfimport.py` indexes the official provider documentation directly from GitHub:

- `google` (default): `https://github.com/hashicorp/terraform-provider-google` (`website/docs/r` for resources, `website/docs/d` for data sources)
- `google-beta`: `https://github.com/hashicorp/terraform-provider-google-beta`

`build` uses `git clone --depth 1 --filter=blob:none --sparse` and `git sparse-checkout set website/docs/r website/docs/d`, so only the Markdown docs are downloaded (not the Go source tree or git history). Re-running `build` does a shallow `git fetch` + `checkout` and rebuilds the SQLite database.

Cache layout (override with `--cache DIR` or `TFIMPORT_DIR`):

```
~/.cache/terraform-gcp-import/
  google/
    repo/     # shallow sparse checkout of website/docs/{r,d}
    docs.db   # SQLite index (meta + entries tables)
```

For offline environments, CI, or tests, pass `--from DIR` where `DIR` contains either `website/docs/{r,d}` or `r/` (and optional `d/`).

## Multi-resource docs (IAM and friends)

In `terraform-provider-google`, IAM documentation files such as `website/docs/r/storage_bucket_iam.html.markdown` document three distinct Terraform resources in one file:

- `google_storage_bucket_iam_policy`
- `google_storage_bucket_iam_binding`
- `google_storage_bucket_iam_member`

`tfimport.py` extracts each `google_*` resource type referenced by `import { to = ... }` blocks or `terraform import <type>.<name> ...` examples and indexes each one separately with its own formats, `import` blocks, and `identity` blocks.

## Commands and flags

Global flags (before the subcommand):

- `--cache DIR` — override `~/.cache/terraform-gcp-import`
- `--provider google|google-beta` — select provider index (default: `google`)

Subcommands:

- `build [--repo URL] [--ref main] [--from DIR] [--json]`
- `status [--json]`
- `search QUERY [--kind resource|data_source|all] [--subcategory SUB] [--limit 25] [--json]`
- `show RESOURCE_TYPE [--raw] [--json]` — accepts `google_compute_address`, `compute_address`, or `data.google_compute_address`
- `render RESOURCE_TYPE --to ADDRESS [--var k=v ...] [--format N] [--identity] [--allow-placeholders] [--out FILE] [--json]`

## Safety rules

- `render` rejects non-importable resources, data sources, mismatched `--to` addresses (must end in `<resource_type>.<name>` with optional `module.<m>.` prefixes and `[index]` suffixes), and missing placeholders (unless `--allow-placeholders` is passed).
- Always prefer canonical full-path formats (`--format 0`, e.g. `projects/{{project}}/regions/{{region}}/addresses/{{name}}`) over shorthand formats (`{{name}}`) that silently rely on provider defaults.
- After `terraform apply` completes an import in CI/CD, remove or retain the `import` block per team convention (Terraform ignores already-imported `import` blocks on subsequent applies, though removing them keeps config tidy).
