# Dungeon map and compass: developer guide

As of 2026-12-12.

The dungeon map records every repository in a GitHub org, GitLab group or Gitea org, and what each
one depends on. compass reads it and lists every repository an application's build, CI, local stack
or test environment needs, at any depth. It also says plainly when that list may be incomplete. On
three public applications it found every repository their environments needed, or said its list
was incomplete and why.

Skills: [dungeon-map](../skills/dungeon-map/SKILL.md) (builds the map), [compass](../skills/compass/SKILL.md)
(queries it), [build-verify](../skills/build-verify/SKILL.md) (checks a cloned environment against what
its build really fetches). Every file and option: [dungeon-map reference](../skills/dungeon-map/reference/usage.md).

## What the map covers

The map reads each repository's build, CI, local-development and deployment files through the
provider's API, without cloning anything. Every dependency it records cites the file and line it
came from.

| Kind | What it finds |
| --- | --- |
| build | Packages and modules across ecosystems (Go, npm, Python, Maven and Gradle, .NET, Rust, C and C++, Ruby, PHP, Dart, Elixir and more), git submodules, Terraform modules, base images |
| ci | Pipeline includes and components, actions and reusable workflows, job images and services, repositories a job checks out or downloads from |
| dev | Compose stacks, devcontainers, Skaffold, Tilt, Nix, repositories that setup scripts clone, Testcontainers images, git URLs in end-to-end test code |
| deploy | Kubernetes manifest images, Helm charts and values, helmfile, Kustomize remote bases, Argo CD and Flux sources, Terraform images and Helm releases |

Images and packages are matched to the repository that publishes them, through the registry where
the publishing is visible in the repository's files. Edges found by pattern rather than parsed (a
clone in a script, a URL in test code, a chart matched by name) are marked heuristic.

It also records gaps: files too large or too many to read, internal references no repository
provides, groups the map doesn't have, and names only known at run time.

## Build a map

Ask your coding agent to "build the dungeon map of <org>", or run `skills/dungeon-map/scripts/run.sh`
yourself:

| Where | Command |
| --- | --- |
| GitHub org or user | `run.sh build https://github.com/ORG` |
| GitLab group, subgroups included | `run.sh build https://gitlab.com/GROUP` |
| Self-hosted GitLab, Gitea or GitHub Enterprise | `run.sh build HOST/ORG --provider gitlab` (or `gitea`, `github`) |

1. Sign in once with the provider's own CLI (`gh auth login`, `glab auth login`, `gt auth login`)
   through the browser. The map never asks for a token and never stores one, and every call it makes
   is a read.
2. The map lands in `~/.cache/dungeon-map/`. A rebuild reads only repositories that changed since the
   last build.
3. To share a map with a teammate who can't reach the provider, build with `--save DIR` and hand
   over the folder. They query it with `compass --from DIR`.

Measured cost: fluxcd (51 repositories) builds in 20 s. Shopify (1,237 repositories) takes 267 s the
first time and 28 s to rebuild when nothing changed. GitLab reads batch up to 40 files per GraphQL
`blobs(ref:, paths:)` call with `languages` folded in (falling back to REST for truncated, oversized,
binary or LFS blobs), cutting gitlab.com call counts ~4x (494 calls / 338 s -> 121 calls / 82 s on a
test namespace); Gitea incremental rebuilds reuse cached topics with zero extra REST calls on unchanged
repositories.

## Ask compass for an environment

Ask your agent in your own words ("set up everything I need to build payments-api", "why can't I
run checkout-web locally"). It runs `compass deps APP` and picks the kinds:

| You want | Kinds |
| --- | --- |
| A local build | `--kinds build` |
| A local stack that runs | `--kinds build,dev` |
| What CI needs too | `--kinds build,dev,ci` |
| A test environment defined in a GitOps repository | `deps <that repository> --kinds deploy` (add `build` for what its images are built from) |

Each repository comes with the chain of evidence that pulled it in, ending in a file and line, for
example `storefront -> storefront-fixtures (script: scripts/dev-setup.sh:5, heuristic)`.

1. **Read the verdict.** `complete` means every repository on the way was read in full and every
   internal reference resolved. `incomplete` lists each gap: a group to add (with the build
   command), a file not read, a reference no repository provides, or a name computed at run time
   with the file to read.
2. **Check the labels.** Confirm a `heuristic` edge at its cited line. `name only` and `provenance`
   say how an image or package was matched.
3. **Hand off.** `deps APP --handoff --slug S` prints the commands for the whole closure:
   `.ai/bin/ai-task clone` for each missing repository, `run.sh seed` (the map's facts into each
   repository's reference note), then `.ai/bin/ai-task start`. The agent runs them one by one.

## Verify a cloned environment

The map reads each repository's manifests at its default branch. A build fetches published
versions, resolves lockfiles and runs code that calls other services, so once the environment is
cloned, ask your agent to check it ("the build still fails", "verify what I cloned"). It runs
`build-verify check APP` with the kinds you gave compass:

1. **Resolve.** In the clone, it runs each ecosystem's resolution-only command and never a build:
   - Go: `go list -deps` and `-test`, with `-mod=readonly` and no workspace;
   - npm: the lockfile, or `npm install --package-lock-only --ignore-scripts` in a temporary copy;
   - Python: the lockfile, or `pip install --dry-run --only-binary=:all:` in a temporary directory;
   - Maven: `mvn dependency:list`, unless the build loads its own code first;
   - Gradle and Scala (`sbt`): lockfiles and build definitions;
   - Rust (`Cargo.toml` / `Cargo.lock` / non-mutating temp `cargo metadata`), Ruby (`Gemfile` / `Gemfile.lock`),
     PHP (`composer.json` / `composer.lock`), .NET (`*.{cs,fs,vb}proj`, `Directory.Packages.props`,
     `packages.lock.json`, `obj/project.assets.json`), C/C++ (CMake `FetchContent`/`ExternalProject_Add`/
     `CPMAddPackage`/`find_package`, Conan, vcpkg), SwiftPM, Dart/Flutter (`pubspec`), Elixir (`mix.lock`);
   - git submodules: recursively, at their pinned commits;
   - Dockerfile `FROM` lines;
   - deploy: `helm template` (the chart from the workspace clone of its repository) and
     `kustomize build`, with `${VAR}` filled from `--set` or env files.
2. **Compare.** Everything fetched is mapped back to the org's repositories with the map's own
   rules and compared with compass's closure:
   - **Misses** were fetched but aren't in the closure. Each comes with the evidence, the map's
     likely cause and the `ai-task clone` command. Typical causes are a kind compass wasn't asked
     for, a published version that differs from the default branch, a group the map lacks, a
     capped read, or an extractor to fix.
   - **Removal candidates** are in the closure but never fetched: a Go module only a dependency's
     tests compile, or a public package matched by name to an org copy.
3. **Runtime (heuristic).** Through code-graph it lists the environment variables and endpoints the
   source reads (`RECOMMENDER_URL`, `inventory-stub:50051`) and the org repositories it names by
   URL. Each is matched to a repository by service name, with the file and line.

It needs network access to the registries and code hosts. In a sandbox it stops with one line
naming the command to run outside it. Credentials come only from your own CLI logins.

## How well it works

compass now finds every repository each application needs, or names it in a gap and says
`incomplete`. Ground truth for the public applications came from real dependency resolution
(`go list -m all`, lockfiles, submodules), their CI end-to-end jobs and contributor docs. It was
collected by a separate agent before compass ran. The mock applications' answer keys
([mock_apps.json](../skills/compass/tests/mock_apps.json)) were written before their first run.

| Application | Repositories needed | Found on first run | Found now | Not needed, in the closure | Verdict now |
| --- | --- | --- | --- | --- | --- |
| fluxcd/flux2 (51 repositories) | 14 | 11, plus 2 wrong forks | 14 | 2 of 17 | complete |
| argoproj/argo-cd (38) | 5 | 4 | 4 at the default file cap; 5 with `--max-files 1000` | 4 of 10 | incomplete: names the cap |
| gitlab.com/inkscape/inkscape (50, 8 subgroups) | 16 | 15, verdict wrongly complete | 16 | 1 of 17 | complete |
| storefront (mock: script clones, another group) | 5 | 1 | 4, plus 1 named as a missing group | 0 | incomplete |
| catalog-env (mock: private chart, envsubst image) | 3 | 2, verdict wrongly complete | 2, plus 1 named as a computed name | 0 | incomplete |
| ledger-ui (mock: npm, git dependency, base image) | 3 | 3 | 3 | 1 of 4 | complete |

Each first-run miss was fixed in the engine with a test:

- clones through script variables and loops
- names computed at run time (now a gap)
- forks that keep upstream's Go module path
- image tags holding variables
- CI action image inputs and `--url=` flags
- git URLs in end-to-end test code
- GitLab CI downloads naming a project by its numeric id

The repositories behind the missed-dependency issues found in these projects are all in the
closure now. Inkscape's split-out submodules (`po`, libdepixelize, libuemf) and flux2's controller
manifests are examples.

build-verify on the same clones (2026-12-01; build kind, read-only), against the same ground truth:

| Application | Fetched from the org | Truth (build) | Misses | Removal candidates |
| --- | --- | --- | --- | --- |
| fluxcd/flux2 | 10 Go modules' repositories | 10 | 0 | gitkit (module graph only), test-infra (integration tests only) |
| argoproj/argo-cd | 3 (argo-ui through the pnpm lockfile) | 3 | 0 | none |
| gitlab.com/inkscape/inkscape | 12 submodules, 5 of them nested | 12 | 0 | scour (PyPI names scour-project/scour) |
| ledger-ui (mock) | 4 | 4 | date-utils (only the published chart-widgets needs it) | left-pad-fork |
| storefront (mock) | 2 | 2 | shared/telemetry (group not in the map) | cart-testkit |
| catalog-env (mock, `--kinds deploy`) | 3 | 3 | catalog-indexer (its computed image, rendered) | none |

The truth's other rows are not resolved by design. CI pulls are flux2's flux2-kustomize-helm-example
and flux2-multi-tenancy checkouts and the flux-benchmark kind image (`ci` isn't resolved, and the
report says so when asked). Test-environment clones are argo-cd's argocd-example-apps and
applicationset: no resolver sees them, but with `dev` the runtime pass found both from URLs in
argo-cd's test code, which the capped map had missed. flux2's test-infra is a removal candidate for
`--kinds build` because only the integration tests' Go module fetches it. With `dev` it is fetched.
catalog-env was also rendered with helm itself, from the workspace clone of helm-charts. A map with a
repository deleted (flux2 without source-controller) gives the miss with `go list` evidence and
`ai-task clone fluxcd/source-controller`.

## Known limits

| Limit | What happens | What to do |
| --- | --- | --- |
| Large repositories | At most 300 manifests and 10 integration test files are read per repository, and files over 512 KB are skipped. Each cut is a gap, so the verdict says `incomplete`. | Rebuild with `--max-files 1000` when a gap names the cap. |
| Names known only at run time | An image or clone URL with a variable in its name (`app-${FLAVOR}`, `for r in $(cat list)`) can't be matched. When it points into the org, it's a gap that cites the file. | Read the cited line and clone what it names. For a deploy manifest, `build-verify check ENV --kinds deploy` fills the name from env files or `--set`. |
| Public names the org also publishes | A public package matched to an org fork or copy with the same name (npm `left-pad`, PyPI `scour`) is an extra in the closure. npm matches show `name only`. | Drop it if your registry settings take the public package. build-verify checks it against the lockfile or the package's metadata and lists it as a removal candidate. |
| Repositories a CI job clones | They're followed like any dependency, so a release job's push target pulls in its deploy tree (argo-cd: 4 extra repositories). | Ask for `--kinds build,dev` when you don't need release CI. |
| Go test-only modules | `go.mod` doesn't mark them, so they're in the closure (flux2: gitkit). `go mod download` fetches them anyway. | None needed. build-verify names them (module graph only). |
| Not checked against a real instance | GitHub Enterprise, self-hosted GitLab and Gitea's browser sign-in. | Report anything odd. |
| build-verify's runtime pass | Heuristic: environment variables named like `*_URL` / `*_HOST`, endpoint literals (`http://svc:9000`, `svc:50051`, including gRPC dial targets) and org repository URLs, matched to repositories by name. A Compose service name counts only where the source spells it as an endpoint. CI job pulls aren't resolved at all. | Confirm each match at its cited line. |
| build-verify's resolvers | All supported ecosystems have resolvers (`NOT_RESOLVED` is empty), though Gradle without lockfiles and sdist-only Python packages' own dependencies still cannot be resolved without running untrusted build code. Maven and the npm / pip fallbacks were tested with recorded output only; Python resolves for the `python3` on PATH. | Run the ecosystem's own resolver command in a checkout you trust when lockfiles are absent. |

The map never reads application source code, apart from integration test files, and it doesn't see
dependencies that live only in a developer's own `~/.npmrc`, environment or wiki page. build-verify's
runtime pass reads the source, by heuristics: confirm each match at its cited line.
