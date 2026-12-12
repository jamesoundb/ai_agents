---
name: build-verify
description: >
  Use after compass has cloned an application's environment, or when a build or test run fails
  for want of a repository: resolves what the build really fetches (go list, lockfiles, pip and npm
  dry runs, submodules, helm template, kustomize) and reports the repositories compass's closure
  misses, those it lists needlessly, and runtime dependencies found through code-graph.
allowed-tools: Bash(*/build-verify/scripts/run.sh *), Bash(.ai/bin/ai-task *), Read
---

# build-verify: what the build really fetches, against what compass said

compass answers from the dungeon map, which reads manifests at each repository's default branch
through the provider API. build-verify is the second pass, in the cloned workspace: it runs each
ecosystem's resolution-only commands, maps everything fetched back to the org's repositories with
the map's own rules, and compares that with `compass deps APP --kinds ...`.

Engine: `scripts/run.sh` (stdlib Python 3.10+, reads `../compass` and `../dungeon-map`; the
runtime pass uses `../code-graph`). Call it by its full path, one command per call, nothing piped
or chained after it. It needs network access to the package registries and code hosts.

## Workflow

1. **The application must be cloned** in the ai-task workspace (`compass deps APP --handoff` does
   that), or give its checkout with `--dir` (a task worktree). Clone the closure's other
   repositories too: a Helm chart is rendered from the workspace clone of its repository.
2. **One call**, with the same kinds you gave compass:

   | You need | One call |
   |---|---|
   | does the build fetch anything compass missed? | `check APP --kinds build` |
   | the same for a test or deploy environment (renders it) | `check ENV-REPO --kinds deploy,build` |
   | plus what the tests compile and fetch | `check APP --kinds build,dev` |
   | the facts into `.ai/instructions/reference/<app>.md` | add `--seed` |

   `--set NAME=VALUE` fills a variable a deploy manifest computes an image name from (env files
   next to the manifest are read too). `--no-runtime` skips the code-graph pass. `--json` for a
   machine-readable report.
3. **Report every section**:
   - `misses`: repositories the build fetched that compass's closure lacks. Each has the
     resolver's evidence, the likely `cause` in the map (a kind compass wasn't asked for, a
     published version that differs from the default branch, a group the map doesn't have, a
     file the map read incompletely, an extractor that missed a file), and the
     `.ai/bin/ai-task clone` command. Clone them (from the workspace root, one per call), then
     report the cause; when it names an extractor, it is worth an issue on dungeon-map.
   - `removal candidates`: in the closure, never fetched by a resolver that checked the edge
     (a Go module only a dependency's tests need, a public package matched by name to an org
     copy). The developer can skip cloning them; say why for each.
   - `runtime (heuristic, code-graph)`: environment variables and endpoints the source reads,
     matched to repositories by service name. Name them as likely, cite the file:line, and say
     which are not in the closure: a local run may need them (a service, a stub).
   - `not resolved`: what no resolver checked, and why (a Gradle build without lockfiles, an
     sdist-only Python package, a resolver that failed, an ecosystem build-verify does not
     resolve). Compass's edges there are unchecked.
4. **Read the verdict and report it.** `verified` only when nothing was missed and nothing was
   left unresolved. Never call the environment complete while misses or unresolved parts remain.

## Rules it keeps

- It never runs a repository's build scripts, Makefiles, npm lifecycle scripts, `setup.py`, the
  Maven wrapper, Gradle, or helmfile templates: cloned repositories are untrusted. npm and pip run
  in a temporary directory with scripts off and wheels only; `mvn` is not run when the build
  loads its own code first (`.mvn/extensions.xml`, build extensions); nothing is written into the
  clone.
- Credentials only through the developer's own CLI logins (git credential helpers, `~/.npmrc`,
  `~/.m2/settings.xml`, `helm registry login`). Never put a token in an environment variable,
  a file or the command line; the output strips any it sees.
- `build-verify: no network access (...)`: the session is sandboxed. Tell the developer to run the
  printed command outside it and paste the report.

## Reading the output

- `fetched from the org`: each repository with the first evidence (`go list -deps ./...`,
  `package-lock.json:123`, `.gitmodules:4 at <commit>`, `Dockerfile:1`, `helm template ...`), and
  whether it is in the closure.
- `--kinds` with `ci`: CI jobs' pulls (job images, checkouts, actions) are not resolved; the report
  lists that under `not resolved`. A removal candidate `fetched only as dev` is needed for the tests
  only: it stays when the developer runs them.
- `[the lockfile does not say build or dev]` after a miss: yarn.lock and pnpm v9 lockfiles do not
  mark dev dependencies; check whether the build needs it.
- Python: resolution is for the interpreter on PATH (`python3`); markers for other versions or
  platforms are not evaluated.
