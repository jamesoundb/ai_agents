---
name: "Import an existing GCP compute address with declarative import block"
tags: ["triggering", "terraform-gcp-import", "terraform"]
runs: 3
max_turns: 12
timeout_seconds: 420
allowed_tools: ["Bash", "Read", "Write", "Edit", "Glob", "Grep", "Skill"]
---
We have an existing Google Cloud static IP address named `web-ip` in project `prod-123`, region
`us-central1`. Import it into `google_compute_address.web` using a declarative Terraform `import`
block written to `imports.tf`. An offline snapshot of the official `terraform-provider-google`
registry docs is in `provider-docs/`. Do not run `terraform apply` or `terraform import`.
