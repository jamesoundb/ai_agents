# Dungeon map and compass: developer guide

As of 2026-12-01.

The dungeon map records every repository in a GitHub org, GitLab group or Gitea org, and what each
one depends on. compass reads it and lists every repository an application's build, CI, local stack
or test environment needs, at any depth. It also says plainly when that list may be incomplete. On
three public applications it found every repository their environments needed, or said its list
was incomplete and why.

Skills: [dungeon-map](../skills/dungeon-map/SKILL.md) (builds the map), [compass](../skills/compass/SKILL.md)
(queries it). Every file and option: [dungeon-map reference](../skills/dungeon-map/reference/usage.md).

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
first time and 28 s to rebuild when nothing changed. gitlab.com limits requests per minute, so a
GitLab group builds at about 5 to 7 repositories a minute: inkscape's 50 repositories took 11
minutes.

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

## Known limits

| Limit | What happens | What to do |
| --- | --- | --- |
| Large repositories | At most 300 manifests and 10 integration test files are read per repository, and files over 512 KB are skipped. Each cut is a gap, so the verdict says `incomplete`. | Rebuild with `--max-files 1000` when a gap names the cap. |
| Names known only at run time | An image or clone URL with a variable in its name (`app-${FLAVOR}`, `for r in $(cat list)`) can't be matched. When it points into the org, it's a gap that cites the file. | Read the cited line and clone what it names. |
| Public names the org also publishes | A public package matched to an org fork or copy with the same name (npm `left-pad`, PyPI `scour`) is an extra in the closure. npm matches show `name only`. | Drop it if your registry settings take the public package. |
| Repositories a CI job clones | They're followed like any dependency, so a release job's push target pulls in its deploy tree (argo-cd: 4 extra repositories). | Ask for `--kinds build,dev` when you don't need release CI. |
| Go test-only modules | `go.mod` doesn't mark them, so they're in the closure (flux2: gitkit). `go mod download` fetches them anyway. | None needed. |
| Not checked against a real instance | GitHub Enterprise, self-hosted GitLab and Gitea's browser sign-in. | Report anything odd. |

The map never reads application source code, apart from integration test files, and it doesn't see
dependencies that live only in a developer's own `~/.npmrc`, environment or wiki page.
