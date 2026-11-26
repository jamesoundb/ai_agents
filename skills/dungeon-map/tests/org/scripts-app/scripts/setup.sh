#!/bin/sh
set -e
go install {HOST}/{ORG}/go-tools/cmd/lint@latest
pip install git+http://{HOST}/{ORG}/py-sdk.git
curl -sSL http://{HOST}/{ORG}/ci-actions/raw/branch/main/go-test/action.yml -o /tmp/action.yml
