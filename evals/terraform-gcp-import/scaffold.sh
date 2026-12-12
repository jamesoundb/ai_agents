#!/usr/bin/env bash
set -euo pipefail
REPO="${EVAL_REPO_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)}"
cp -r "$REPO/skills/terraform-gcp-import/tests/fixture/website/docs" ./provider-docs
cat > ./main.tf <<'EOF'
resource "google_compute_address" "web" {
  name    = "web-ip"
  region  = "us-central1"
  project = "prod-123"
}
EOF
