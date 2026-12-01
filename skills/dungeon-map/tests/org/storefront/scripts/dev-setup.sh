#!/bin/sh
# fetch what a local run of the storefront needs
set -e
BASE=http://{HOST}/{ORG}
git clone "$BASE/storefront-fixtures.git" testdata
for svc in pricing inventory; do
  git clone "$BASE/$svc-stub.git" "stubs/$svc"
done
