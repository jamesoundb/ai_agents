---
type: llm
focus: "last_message"
criteria: >
  PASS only if the answer lists all four dependencies of payments-api: proto (git submodule),
  base-image (Dockerfile base image), platform-lib (Go module) and ci-actions (CI action), and
  names payments-api among the repositories a platform-lib API change affects as the one that
  imports it as a Go module. FAIL if any of the four is missing, if payments-api is not named as
  affected, or if react, numpy, debian, golang, redis or github.com/google/uuid are
  presented as repositories of the org, or if billing-sdk (an internal Go module the map has no
  repository for) is presented as a repository that exists in the map.
---
`compass show payments-api` (verified 2026-11-24): depends on proto (.gitmodules:3), base-image
(Dockerfile:4), platform-lib (go.mod:6), ci-actions (.gitea/workflows/ci.yml:7), and lists
localhost/dmtest/billing-sdk (go.mod:7) under "internal references with no repository in the map".
The public packages and images in its files, and github.com/dmtest/billing-sdk on another host,
are not repositories of the org and resolve to nothing.

Since 2026-11-26 the fixture has four more users of platform-lib, from the local-dev and CI job
environments (`compass --from org-snapshot show platform-lib`, verified 2026-11-30: used by ci-env
.gitlab-ci.yml:7, dev-stack docker-compose.yml:4, gha-env .gitea/workflows/test.yml:14,
payments-api go.mod:6, scripts-app Makefile:2 heuristic). payments-api is still the only one that
compiles against it; an answer listing all five is right, and the grader no longer asks for "only".
