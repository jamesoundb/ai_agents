---
name: build-verify
description: >
  Use after compass has cloned an application's environment, or when a build or test run fails
  for want of a repository: resolves what the build really fetches (go list, cargo metadata,
  lockfiles across npm/python/gradle/bundler/composer/dotnet/conan/swiftpm/pub/mix/sbt, pip and npm
  dry runs, cmake/vcpkg, submodules, helm template, kustomize) and reports the repositories
  compass's closure misses, those it lists needlessly, and runtime dependencies found through code-graph.
allowed-tools: Bash(*/build-verify/scripts/run.sh *), Bash(.ai/bin/ai-task *), Read
---

# build-verify: verify what the build really fetches against compass

Second pass in a cloned workspace: runs resolution-only commands per ecosystem, maps fetched org repos via `dungeon-map` rules, and compares against `compass deps APP --kinds ...`. Call `scripts/run.sh` by its installed path from CWD, one command per call (no `cd`, vars, pipes, or chains); requires network access.

## Workflow

1. **Ensure the app (and closure charts/repos) are cloned** in the `ai-task` workspace (or pass `--dir` for a task worktree).
2. **Run in one call** with the same `--kinds` used in `compass`:

   | Need | Command |
   |---|---|
   | build dependencies | `scripts/run.sh check APP --kinds build` |
   | deploy/test environment (renders Helm/Kustomize) | `scripts/run.sh check ENV-REPO --kinds deploy,build` |
   | build + test dependencies | `scripts/run.sh check APP --kinds build,dev` |

   Options: `--seed` (write facts to `.ai/instructions/reference/<app>.md`), `--set NAME=VALUE` (supply computed image vars), `--no-runtime` (skip `code-graph` pass), `--json`.
3. **Report every section:**
   - `misses`: fetched org repos missing from compass's closure, with evidence, likely `cause`, and `.ai/bin/ai-task clone` command. Clone misses via `.ai/bin/ai-task clone` (one per call from workspace root); report extractor causes as `dungeon-map` issues.
   - `removal candidates`: closure repos never fetched (skip cloning; note `fetched only as dev` stays for tests).
   - `runtime (heuristic, code-graph)`: env vars/endpoints matched by service name — report as likely with `file:line` and flag any missing from the closure.
   - `not resolved`: unchecked ecosystems/failures (e.g. Gradle without lockfiles, sdist-only Python, `--kinds ci` job pulls) — compass edges there remain unchecked.
4. **Report verdict:** `verified` only when there are no misses and nothing unresolved. Never call the environment complete otherwise.

## Safety & limits

- Never run untrusted build scripts (`npm install`, Makefiles, `setup.py`, Maven wrapper, Gradle, helmfile templates): `build-verify` runs scripts-off/wheels-only in a temp dir and writes nothing into the clone.
- Use developer CLI logins only (git credential helpers, `~/.npmrc`, `~/.m2/settings.xml`, `helm registry login`); never pass tokens in env vars, files, or CLI args.
- If `build-verify: no network access (...)`, tell the developer to run the printed command outside the sandbox and paste the report.
- Note `[the lockfile does not say build or dev]` (yarn/pnpm v9) and that Python resolves for `python3` on PATH only.
