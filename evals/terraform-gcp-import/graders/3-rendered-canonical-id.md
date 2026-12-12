---
type: regex
target: {source: file, path: "imports.tf"}
pattern: 'projects/prod-123/regions/us-central1/addresses/web-ip'
match: "contains"
---
The rendered `imports.tf` must use the canonical full-path import ID format from the official
`google_compute_address` documentation.
