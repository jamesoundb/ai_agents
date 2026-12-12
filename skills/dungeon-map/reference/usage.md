# dungeon-map usage reference

## Build

```bash
scripts/run.sh build TARGET [--provider github|gitlab|gitea] [--full] [--no-subgroups]
                            [--jobs 8] [--max-files 300] [--max-tree-entries 20000]
                            [--internal NS:PREFIX ...] [--timeout 60] [--save DIR] [--from DIR]
scripts/run.sh maps
scripts/run.sh gaps [GRAPH|REPO ...]
```

All commands take `--cache DIR` before the command name (default `~/.cache/dungeon-map`,
`DUNGEONMAP_DIR`).

- TARGET: `https://github.com/ORG`, `github.com/ORG`, `ORG` (github.com), `gitlab.com/GROUP/SUB`,
  `HOST/ORG`. github.com and gitlab.com need no `--provider`, any other host does (Gitea, a
  self-hosted GitLab, GitHub Enterprise; gitea.com is assumed Gitea).
- GitHub: an org, else the user account of that name. GitLab: the group, then each subgroup as
  its own graph (`--no-subgroups` builds only the named group); a user namespace works too. Gitea:
  an org, else a user.
- Repositories are scanned 8 at a time (`--jobs`). Per repository: the recursive tree (one call on
  GitHub; GitLab pages of 100 entries and Gitea pages of the server's size, up to
  `--max-tree-entries`, 20,000), the root README, and up to 300 manifest files (`--max-files`,
  one call each). Files over 512 KB are not read. GitLab costs one more call per repository for its
  languages. Older Gitea leaves topics out of the listing: one call per repository then.
- Under the cap, manifests are chosen by kind, not by depth alone. The first manifest of each kind
  in a directory comes before a second one of that kind there, and the kinds take turns, so 700
  `build.gradle` files can't crowd out a repository's Dockerfiles and workflows.
- Cost of the cap, measured on open-telemetry's 113 repositories (2026-11-24, from the saved trees):

  | `--max-files` | repositories over it | manifest reads |
  |---|---|---|
  | 80 (before) | 13 | 3,022 |
  | 300 (default) | 3 (707, 409, 308 manifests) | 4,032 |
  | 500 | 1 | 4,349 |
  | unlimited | 0 | ~4,560 |

  A full read costs about as many calls as GitHub allows in an hour (5,000), so the default stops
  at 300 and reports the rest.
- Gaps: every limit that leaves a scan incomplete is stored per repository and listed by `gaps`,
  `maps` (counts) and compass `show`:

  | kind | when |
  |---|---|
  | `manifest-cap` | more manifests than `--max-files` (found and read counts) |
  | `tree-truncated` | GitHub truncated the recursive tree (over 100,000 entries or 7 MB), or the GitLab / Gitea listing reached `--max-tree-entries` |
  | `file-too-large` | manifests over 512 KB, by path |
  | `scan-failed` | the repository's scan failed (also `note: error ...`) |

- Internal references with no repository are computed when the map loads, across every cached
  graph. A reference counts as the org's own when it is under one of these, taken from what the
  org's non-fork repositories provide (a fork carries its upstream's names):
  - a graph's `host/org/` path (`git`, `go`);
  - the org path as an image path (`acme/...`);
  - a Go vanity domain (`go.acme.dev/`);
  - an npm scope (`@acme/`);
  - a Maven groupId and its children (`com.acme`, `com.acme.billing`);
  - a Terraform registry namespace;
  - a NuGet ID prefix that is the org's name (`Acme.*` for the `acme` org; NuGet reserves
    prefixes for their owners);
  - a Gradle plugin id under one of the org's Maven groups (`com.acme.conventions`).

  A shared leading name is not a namespace. On PyPI and unscoped npm anyone can publish
  `opentelemetry-instrumentation-foo`, and Traceloop publishes 34 such packages that
  open-telemetry's own repositories depend on, so it's only suggested. When two or more of the
  org's packages start with the org's name, `gaps` prints `note: ... rebuild with --internal
  pypi:opentelemetry-`. `--internal NS:PREFIX` adds a namespace (NS: git, go, npm, pypi, maven,
  image, tfreg, helm, nuget, gradle-plugin, crates, cmake, conan, vcpkg, cocoapods, bazel,
  gems, composer, pub, hex, jsr). The list is stored in the map, later builds keep it, and passing
  `--internal` again replaces it. Public packages outside these namespaces are never reported.
  A Composer vendor (`acme/`) and a jsr scope are namespaces too: Packagist and jsr reserve them
  for their owners. Gems, pub and Hex names are suggested like PyPI's.
- Incremental: a repository whose last activity (GitHub `pushed_at`, GitLab `last_activity_at`,
  Gitea `updated_at`) and default branch match the previous build keeps its rows. Repositories
  that failed last time are always rescanned. `--full` rescans everything. So does a build whose
  scanner version (`SCANNER` in `dungeonmap.py`, `meta.scanner`), `--max-files` or
  `--max-tree-entries` differs from the last build's, which prints the reason. **Bump `SCANNER`
  whenever an extractor or the file selection changes**, or the fix never reaches repositories
  that have not changed. Gitea sets `updated_at`
  a few seconds after a push (asynchronously), so a push made while a build is listing the org is
  picked up by the next build.
- The graph is written to a temporary file and renamed into place, so a failed build leaves the
  previous graph intact.
- `--save DIR` writes every API response to `DIR/responses.json`, and what they are of to
  `DIR/snapshot.json` (target, provider), for tests or to share an org's map with someone without
  access. `--from DIR` builds from such a directory without any API call. Where no cache can be
  written (a sandbox), `compass run.sh --from DIR deps|show|find ...` replays it into a temporary
  map for that one call (`--from-target HOST/ORG --from-provider P` for a save without
  snapshot.json). A cache that can't be written is a clean error naming that alternative.
- GitHub and GitLab read files through GraphQL, 40 to a query (`GRAPHQL_BATCH`):
  - GitHub uses GraphQL's own 5,000-point hourly budget: a repository costs about 1 REST call (its
    tree) plus one query per 40 files. Measured 2026-11-30: fluxcd (51 repositories) 1,239 calls
    before, 114 after, the same map; Shopify (1,237 repositories) first build 267 s with 1,248 REST
    calls and 41 GraphQL points, 11 MB, and an incremental rebuild in 28 s and 16 calls.
  - GitLab batches `project(fullPath:) { repository { blobs(ref:, paths:) { nodes { path rawSize
    rawTextBlob } } } }`, 40 paths a query (complexity ~100 against GitLab's 250 authenticated /
    200 unauthenticated cap, well under the 100-node connection page limit). Measured 2026-12-12 on
    `gitlab.com/jamesoundb` (3 repositories, 536 references): 494 calls (384 raw REST reads) in
    337.8 s before vs 121 calls (11 GraphQL, 0 raw REST reads) in 82.1 s after, with an identical
    map.
  - Files GraphQL truncates, omits or returns `null` for (oversized/binary/LFS), and every file of
    a query that fails, are read one by one over REST. Gitea has no GraphQL API or multi-file
    contents endpoint, so it reads one file per REST call.

- Rate limits: an answer of HTTP 429, or a 403 that says "rate limit" (GitHub's secondary limits),
  pauses every thread for 15, 30, 60, 60, 60 s in turn (`rate limited by HOST; waiting Ns` on
  stderr) and then the call is retried; after the last wait the call fails. gitlab.com's free plan
  allows about 100 calls a minute per user, so large groups still hit per-minute pauses on tree
  listing and languages, while GraphQL batching eliminates most per-file calls; incremental rebuilds
  cost far less.

Exit codes: 0 built, 2 API error or org not found, 3 not logged in (the message names the login
command).

## Transport

| provider | command | raw files |
|---|---|---|
| GitHub | `gh api [--hostname H] ENDPOINT` | `-H "Accept: application/vnd.github.raw"` on `repos/O/R/contents/PATH?ref=B` |
| GitLab | `glab api [--hostname H] ENDPOINT` | `projects/ID/repository/files/PATH/raw?ref=B` |
| Gitea | `gt --no-input --host H api ENDPOINT` | `repos/O/R/raw/PATH?ref=B` |

Query parameters are part of the endpoint and pages are requested with `page=` (not the CLIs'
`--paginate`, whose output differs per CLI; `glab api -F` would turn the request into a POST).
A page shorter than `per_page` ends the list only once a full page proved the server honours
`per_page`, so a server whose page cap is lower (Gitea `MAX_RESPONSE_ITEMS`) is still read to the end.

## What is read, what it means

| file | provides | requires (via) |
|---|---|---|
| every repository | `git` host/path of its clone URL | |
| `.gitmodules` (root) | | `git` each `url =`, relative URLs resolved against the repository (submodule) |
| `package.json` (every workspace package is read as its own manifest) | `npm` name | `npm` each dependency (all four sections, `npm:` aliases by their real name, `workspace:` ones resolve inside the repository); `git` for git / `github:` / `gitlab:` versions and a `file:` / `link:` / `portal:` path leaving the repository (the sibling repository) |
| `package-lock.json`, `yarn.lock`, `pnpm-lock.yaml` | | `npm` scoped packages (`@types/` left out) as `npm-lock`; at load an edge only when an org repository provides the package and nothing else links the two repositories; unresolved rows are dropped, and a lockfile over 512 KB is skipped without a gap |
| `.npmrc` | | `registry` `registry=` and `@scope:registry=` (never the auth lines) |
| `deno.json[c]` | `jsr` name | `npm` / `jsr` import specifiers (deno) |
| `go.mod`, `go.work` | `go` module path (a fork provides only a path under its own repository: one that kept upstream's path is fetched from upstream) | `go` each `require` and a `replace` target module; `git` for a `replace` to, or a `go.work use` of, a path leaving the repository |
| `pyproject.toml`, `setup.cfg`, `setup.py` (read as text), `requirements*.txt`, `constraints*.txt`, `Pipfile`, `environment.yml` (pip list) | `pypi` name (PEP 503 normalized) | `pypi` each dependency: PEP 621, PEP 735 groups, Poetry main / dev / groups, PDM dev groups, Hatch envs, Pipfile packages, setup.py `install_requires` / `extras_require` lists; `git` for `x @ git+...`, `git+` URLs, Poetry / Pipfile `git =`, uv sources, and path entries leaving the repository (python); `registry` Poetry / uv / PDM / Pipfile sources and `--index-url` / `--extra-index-url` |
| `Gemfile`, `gems.rb`, `*.gemspec`, `Gemfile.lock` | `gems` gemspec name | `gems` each gem and `add_*dependency`; `git` for `git:` / `github:`, a `path:` leaving the repository, Gemfile.lock GIT remotes; `registry` `source` |
| `composer.json` | `composer` name | `composer` require / require-dev (platform packages skipped); `git` for vcs / git repositories and a path repository leaving the repository; `registry` composer repositories |
| `pubspec.yaml` | `pub` name | `pub` dependencies / dev_dependencies / dependency_overrides from pub.dev or `hosted:`; `git` for `git:` entries and a `path:` leaving the repository; `registry` hosted URLs |
| `mix.exs` | `hex` the project's `app:` | `hex` each Hex dependency (`organization:` ones too); `git` for `git:` / `github:` and a `path:` leaving the repository (mix) |
| `DESCRIPTION` (R, root), `cpanfile` | | `git` for R `Remotes` (github::, gitlab::, git::, bare org/repo) and cpanfile `git =>` sources |
| `docker-compose*.yml`, `compose*.yaml` | | `image` service images; `git` for build contexts that are git URLs or leave the repository, and for `extends.file`, `include` and `env_file` outside it (compose) |
| `devcontainer.json`, `.devcontainer.json`, `devcontainer-feature.json` | `image` the repository's path, for a features repository | `image` the image and each feature reference; `git` for `dockerComposeFile` and `build.dockerfile` / `context` outside the repository (devcontainer) |
| `skaffold.yaml`, `Tiltfile`, `Earthfile` | `image` Skaffold artifact images, Tilt `docker_build` images | `git` for Skaffold `requires` (git, or a path outside the repository), Tilt build contexts / `k8s_yaml` / `include` outside it and extension repositories, Earthly remote targets (`BUILD host/org/repo+target`) |
| `flake.nix`, `flake.lock` | | `git` for flake inputs (`github:`, `gitlab:`, `git+...`) (nix); flake.lock locked inputs as `nix-lock`, kept only when they resolve, like npm lockfiles |
| `Makefile`, `Taskfile.yml`, `justfile`, `*.sh` in the root or `scripts/`, `hack/`, `bin/`, `tools/`; Tilt `local_resource` | | **heuristic**: `git` for `git clone` / `git submodule add`, npm / yarn / pnpm and pip installs of git URLs, `curl` / `wget` of raw / archive / release URLs on a code host; `go` for `go install | get module@version` (script). Variables the file sets literally (`BASE=https://host/org`) and the words of literal `for r in a b c` loops are expanded; a repository handed to a tool by flag (`--url=https://github.com/o/r`, `--repo-url git@host:o/r.git`) counts like a clone; a clone URL that still holds a variable (`for r in $(cat list)`) is a **computed** gap when it points into the org |
| `.gitlab-ci.yml`, `.gitlab/**/*.yml` | | as above, plus `image` job / default images and services (ci-image); `git` for `needs: project:` (ci-needs) and, heuristic, `git clone` in scripts with `CI_SERVER_*` expanded and `CI_JOB_TOKEN` credentials dropped (ci-script); API URLs that name another project (`$CI_API_V4_URL/projects/46863172/packages/generic/...`, `projects/group%2Frepo/jobs/artifacts/...`): by encoded path as `git`, by id as `gitlab-project` (ci-script), which every GitLab repository provides for its own id; an id no repository of the map has is a gap |
| `.github/workflows/*`, `.gitea/workflows/*` | | as above, plus `image` job `container:` and `services:` images (ci-image); `git` for `actions/checkout` with `repository:` (ci-checkout) |
| `Jenkinsfile*`, `azure-pipelines.yml`, `.azure-pipelines/*.yml`, `.circleci/config.yml`, `bitbucket-pipelines.yml` | | `image` agent / job / service images (ci-image); `git` for Jenkins `git url:` / userRemoteConfigs and Azure `resources.repositories` on GitHub or Bitbucket (ci-checkout) |
| integration test code (`*IT.java`, `*Integration*`, `*Container*`, `*e2e*`, ... in test directories, at most 10 per repository; more is a `testcode-cap` gap, shown by compass for the `dev` kind) | | **heuristic**: `image` images a file that mentions testcontainers starts (testcontainers); `git` for git URLs in string literals (`RepoURL: "https://github.com/acme/example-apps.git"`): `.git` / ssh URLs and owner/repo on a code host or the repository's own host (test-git). compass includes such a repository but not its own dependencies: the test only reads its files |
| `.tool-versions`, `mise.toml`, `.nvmrc`, `.node-version`, `.python-version`, `.ruby-version`, `.go-version`, `.java-version`, `.terraform-version`, `rust-toolchain[.toml]`, `.sdkmanrc` | | toolchain pins as metadata (`toolpin`, never an edge); compass `show` lists them |
| `pom.xml` (every one in the repository, read together) | `maven` groupId:artifactId of each module, `${property}` resolved through the parent chain inside the repository | `maven` the parent, each dependency (managed ones and `<scope>import</scope>` BOMs marked), plugins and extensions; `registry` repository / distributionManagement URLs |
| `*.gradle[.kts]`, `gradle.properties`, `gradle/*.versions.toml` (read together) | `maven` group:artifact per project; `gradle-plugin` ids of `gradlePlugin { }` and precompiled script plugins | `maven` dependency strings, map notation, `platform()`, catalog accessors (`libs.x.y`, bundles) and catalog entries no read script references (gradle); `gradle-plugin` applied plugin ids with a dot, catalog plugin aliases; `git` for `includeBuild` outside the repository and `sourceControl` repositories (gradle-build) |
| `*.sbt`, `project/*.scala` | `maven` organization:name for each name / project | `maven` `"g" %% "a" % v` and `addSbtPlugin` (sbt, Scala suffix dropped); `git` for `RootProject` / `ProjectRef` URIs |
| `deps.edn`, `project.clj` | `maven` defproject group/artifact | `maven` `:mvn/version` and project.clj dependencies; `git` for `:git/url`, and `io.github.ORG/REPO` with only a sha (clojure) |
| `*.csproj`, `*.fsproj`, `*.vbproj`, `Directory.Build.props/.targets`, `Directory.Packages.props` | `nuget` PackageId, else AssemblyName, else the project file name | `nuget` each PackageReference and GlobalPackageReference (central PackageVersion entries are versions, not dependencies); `git` for a ProjectReference that leaves the repository, as the sibling repository (dotnet-project) |
| `packages.config`, `paket.dependencies`, `paket.references`, `nuget.config` | | `nuget` each package; `git` for paket `github` / `git` lines (paket); `registry` paket `source` and nuget.config package sources |
| `CMakeLists.txt`, `*.cmake`, `*Config.cmake[.in]` | `cmake` the `project()` name, `install(EXPORT XTargets)`, a `XConfig.cmake` file | `git` for FetchContent_Declare / ExternalProject_Add `GIT_REPOSITORY` or a source-archive `URL`, CPMAddPackage (`gh:` / `gl:` / `bb:`, `GITHUB_REPOSITORY`; cmake-fetch), `${VAR}` from literal `set()`; `cmake` each find_package |
| `conanfile.txt`, `conanfile.py` | `conan` name | `conan` requires, tool / build / test requires |
| `vcpkg.json`, `vcpkg-configuration.json` | `vcpkg` name | `vcpkg` dependencies; `git` for git registries; `registry` artifact registries |
| `subprojects/*.wrap` (Meson) | | `git` for `[wrap-git] url` and a `[wrap-file] source_url` archive on a code host (meson) |
| `Cargo.toml`, `.cargo/config[.toml]` | `crates` package name (`-` and `_` equal) | `crates` each dependency (every section, target tables, workspace.dependencies, `[dependencies.x]` tables, `package =` renames); `git` for `git =`, a `path =` leaving the repository as the sibling repository, and `[patch]` git sources (cargo); `registry` registries index |
| `Package.swift` | | `git` for `.package(url:)` and a `.package(path:)` leaving the repository (swiftpm) |
| `Podfile`, `*.podspec`, `Cartfile[.private]` | `cocoapods` podspec name | `cocoapods` each pod, `git` for `:git =>` (cocoapods); `git` for Carthage `github` / `git` lines (carthage) |
| `MODULE.bazel`, `WORKSPACE[.bazel]`, `*deps*.bzl`, `*repositories*.bzl` | `bazel` module / workspace name | `bazel` each bazel_dep; `git` for git_override / git_repository / new_git_repository remotes and archive_override / http_archive URLs on a code host (bazel) |
| `cabal.project*`, `build.zig.zon`, `mix.exs`, `rebar.config` | | `git` for source-repository-package locations (cabal), dependency URLs (zig), `git:` / `github:` deps (mix), `{git, URL}` deps (rebar) |
| `Chart.yaml` | `helm` chart name | `helm` each dependency not from `file://`; `image` the OCI path of an `oci://` dependency |
| `*.tf` | `tfreg` owner/name/provider for a repository named `terraform-<provider>-<name>` | `git` for git / `github.com/...` sources, `tfreg` for registry sources (terraform); `image` literal images in `google_cloud_run_service`, `google_cloud_run_v2_service` / `_job`, `aws_ecs_task_definition` and `kubernetes_deployment` / `stateful_set` / `daemon_set` / `cron_job` / `job` / `pod` (terraform-image); `helm` a `helm_release` chart, and `image` its OCI path when the repository is `oci://` (terraform-helm) |
| Kubernetes YAML: any document with `apiVersion` and `kind` in a deploy YAML file (below); `kind: List` items | | `image` every `image:` outside `metadata` (containers, init and ephemeral containers of workloads, CronJobs, Jobs, Argo Workflows / Rollouts / Events and other custom resources with pod templates) and `*Image` / `image:` blocks with `repository` (k8s). A Helm template (`{{ }}`) gives only its literal images. An image whose name holds a variable after a literal host/org/ prefix (`registry/org/app-${FLAVOR}`, rendered by envsubst) is a **computed** gap when it points into the org or a registry the org publishes to; one that starts with a variable (`${IMAGE}`) names nothing and stays out. **Heuristic**: `git` for git repository URLs inside values (`--git-url=git@github.com:o/r`, an Argo CD repository Secret's `url:`, a git-sync `GIT_SYNC_REPO`): `git@` / `ssh://` URLs, `.git` URLs, and host/owner/repo on a code host or the repository's own host (manifest-git) |
| `values*.yaml` | | `image` `image: repo:tag` scalars and image blocks: `repository`, with `registry` or `global.imageRegistry` in front (helm-values) |
| `kustomization.yaml` / `.yml`, `Kustomization` | | `git` for remote `resources` / `components` / `bases` / `crds` and remote `patches` paths (`github.com/o/r//path?ref=`, `https://.../r.git//path`, `git@`, raw file URLs on a code host); `image` `images[].newName` (else `name`); `helm` `helmCharts[].name`, with the OCI path of an `oci://` repo (kustomize). Local paths and plain file URLs stay out |
| `helmfile*.yaml`, `helmfile.d/*.yaml` | | `helm` each release `chart` (`repo/chart`, `oci://`), the OCI path when the repository is `oci: true`; `git` for `bases` / `helmfiles` git URLs and a chart path leaving the repository (helmfile) |
| Argo CD `Application`, `ApplicationSet`, `AppProject` | | `git` for `source(s).repoURL` with its `path`, generators' `repoURL` and `sourceRepos` without wildcards; `helm` a `chart` with its `repoURL`, and the OCI path when the repoURL is a registry (argocd). Templated URLs (`{{url}}`) stay out |
| Flux `GitRepository`, `OCIRepository`, `HelmRelease`, `HelmChart` | | `git` for a GitRepository `url`; `image` for an OCIRepository `url`; `helm` a HelmRelease / HelmChart chart from a HelmRepository, looked up in every file of the repository (its OCI path when the HelmRepository is `type: oci`; `chart-name`, heuristic, when it is in none); `image` the images in a HelmRelease's `values` (flux). A `Kustomization`'s `sourceRef` names a source whose URL is already the edge |
| `jsonnetfile.json` | | `git` each `source.git.remote` (jsonnet-bundler, Tanka; jsonnet) |
| `.gitlab-ci.yml`, `.gitlab/**/*.yml` | | `git` for `include: project:` and `remote: .../-/raw/...` (ci-include), `trigger:` (ci-trigger), `component:` (ci-component); `$CI_PROJECT_NAMESPACE`, `$CI_SERVER_HOST`/`FQDN` expanded, other variables skipped |
| `.github/workflows/*`, `.gitea/workflows/*`, `action.yml` | | `git` for `uses: o/r/.github/workflows/x.yml@v` (workflow) and `uses: o/r[/path]@v` (action), on the repository's own host; full URLs as written; `docker://` as `image`; an action's `with:` input named `image` or `*_image` (`node_image` of helm/kind-action) as `image` (ci-image) |
| `Dockerfile*`, `*.dockerfile`, `Containerfile` | `image` the repository's path | `image` each `FROM` without registry host and tag; `ARG` defaults substituted; stage aliases, `scratch` and unresolved variables skipped |

Gradle coordinates are worked out the way Gradle evaluates them. The group comes from
`gradle.properties`, then each ancestor's `allprojects` / `subprojects` block (root first), then
an applied convention plugin, then the project's own script. A `group = ` inside any other block,
such as `tasks.register { group = "publishing" }`, is not the project's. The artifact is the
project's own `archivesName`, else an ancestor's `subprojects` template
(`"opentelemetry-sdk-${proj.name}"`), else the convention plugin's template, else the project
name. A publication's `groupId` / `artifactId` wins. Maven artifactIds drop a Scala suffix
(`_2.13`, `_3`). Registry URLs are stored without credentials or query. `global.json` and the
Gradle wrapper aren't read. Not covered: Garden, Bazel / Pants dev tooling, scripts outside the root and `scripts/`-like
directories, unit tests that start containers through helpers testcontainers isn't named in, Lua rockspecs, conda package names (only an environment's pip list), PyPI and
Poetry lockfiles, R `Imports` and Perl module names; Buck2, Pants and Please, whose external
repository declarations need a build tool to evaluate; Bazel `http_archive` URLs that aren't
source archives on a code host (zlib.net, a mirror); a CMake `add_subdirectory` into a submodule
(that's the submodule edge).

Deploy YAML: besides the files named above, a YAML file is read as deploy YAML when it is under a
deployment directory (`k8s`, `kubernetes`, `deploy`, `manifests`, `kustomize`, `overlays`, `base`,
`components`, `argocd`, `flux`, `gitops`, `clusters`, `apps`, `environments`, `envs`, `helm`,
`charts`, `releases`, `infra`, `platform`, `tanka`, ...) or named like one (`*deployment*.yaml`,
`*cronjob*`, `*application*`, `*helmrelease*`, `*k8s*`, ...). In a GitOps repository, one with a
kustomization, a helmfile or an `argocd` / `flux` directory, every YAML file is. Left out: Helm chart
`templates/` (their images come from values), `crds/`, Flux's `gotk-components.yaml` install bundle,
dot-directories (`.github` is read as CI) and tool configs (`mkdocs.yml`, `.golangci.yml`,
`.pre-commit-config.yaml`, ...). Not covered: Pulumi programs (their package dependencies are read
as code), Helm `values` set inline in Argo CD Applications, Jsonnet / Tanka `import` paths, cdk8s,
and images assembled from variables.

Identities are lowercase and carry no port (`localhost:3300/acme/x` and `git@localhost:acme/x`
are the same repository). Skipped directories: `node_modules`, `vendor`, `third_party`,
`.terraform`, `testdata`, `fixtures`, `__fixtures__`, example and sample code (`example`, `examples`,
`_example`, `_examples`, `sample`, `samples`) and test source sets (`src/test`, `src/it`, `src/intTest`, ...), whose
dependencies are not the repository's own.

## Matching (at load, across every cached graph)

- Exact identity first.
- `git`, `go` and `image` then try the longest path prefix (a Go package inside a module, a
  GitLab image `group/project/sub`, a GitHub URL with extra path); a `go` requirement also matches
  a repository's `git` identity. These edges are marked `prefix` (compass: `name match`).
- A renamed repository has a new identity: references to its old path (a `FROM` image, a
  submodule URL) stop matching until their files are changed, even where the provider redirects.
- When one identity is provided by several repositories, archived repositories and forks are
  dropped from the match, unless only they provide it. An old home that is now archived
  (open-telemetry's `opentelemetry-js-api` still declares `@opentelemetry/api`), or a mirror,
  would otherwise pull its stale tree into every closure.
- An edge to the repository itself is dropped; each (from, to, via) appears once, with the first
  file:line that produced it.
- Package-name matches (`npm`, `pypi`, `maven`, `helm`, `tfreg`) are by name only: a public package
  of the same name as an org repository's package would match. The detail column keeps the
  version / repository URL so this can be checked.
- A Helm chart from another owner's chart repository gives no `helm` name to match: another
  owner's GitHub Pages site (`https://stefanprodan.github.io/podinfo`), an OCI path under another
  owner (`oci://ghcr.io/stefanprodan/charts`), or a public chart host (`charts.bitnami.com`,
  `charts.jetstack.io`, ...). fluxcd/flagger carries a test copy of the podinfo chart, and argo-cd one
  of `redis-ha`; without this rule every podinfo release would point at flagger. A Flux HelmRelease
  whose HelmRepository is in no file of the repository, and a helmfile release from a repository the
  helmfile doesn't declare, give the chart's name alone, as the heuristic `chart-name`.
- Each edge has a kind, the environment it is needed in (`VIA_KIND`; compass `deps --kinds`):
  `build` (submodule, npm, go, python, maven, gradle, terraform, image), `ci` (ci-include,
  ci-component, ci-trigger, workflow, action), `deploy` (helm, k8s, helm-values, helmfile,
  kustomize, argocd, flux, terraform-image, terraform-helm, jsonnet). `runtime` is reserved
  for later extractors. A new via must be added to `VIA_KIND` and to compass's `VIA_TEXT`; a test
  checks both.
- `dev` edges (compose, devcontainer, skaffold, tilt, earthly, nix, nix-lock, script,
  testcontainers) and the CI job edges (ci-image, ci-needs, ci-checkout, ci-script) are
  language-neutral, so compass follows them from any repository.
- The deploy edges are language-neutral too.
- Registries (below) come first. An image that no repository is seen publishing then matches by
  its path, whatever the registry: `ghcr.io/acme/web:1` and `registry.acme.example/acme/web` both
  give `acme/web`, the path of a repository with a Dockerfile (quality `image-path`, compass
  `, image path match`). An image whose path differs from its repository's and whose publishing
  isn't in the repository's files (`quay.io/argoproj/argocd`, pushed by argo-cd's release
  workflow with a variable) is no edge.
- Heuristic edges (`HEURISTIC_VIAS`: script, ci-script, testcontainers, chart-name) come from
  regexes over scripts and test code, or from a chart name with no known chart repository. They carry `heuristic` in the map, and compass prints `, heuristic` after
  their evidence. Treat them as leads to confirm in the file cited.
- References into groups / orgs that are not in the map (`Map.outside`, listed by `gaps` with the
  `build` command that adds them): a `git` or `go` reference that resolves to nothing, on a
  self-hosted host that has a graph in the map, outside every built graph. github.com, gitlab.com
  and the other shared hosts are left out, because a reference to another owner there is usually a
  public dependency; use `--internal git:github.com/sister-org/` for a sister org. So is a short
  `uses: owner/repo@v`, which Gitea fetches from its `DEFAULT_ACTIONS_URL` (github.com unless
  configured).

## Registries

Builds consume artifacts by registry name. A repository provides what its own files say it
publishes, and consumers match it through the registry. Nothing is pushed or fetched: only
repository files are read.

What a repository publishes (`oci` images and OCI charts, `pubreg` package registries):

| Evidence | Read from |
|---|---|
| `docker` / `podman` / `nerdctl` / `buildah` `build -t` / `bud -t`, `push`, `tag`, `buildx build --tag`; kaniko `--destination`; `crane push` / `copy`; `helm push ... oci://` (a prefix: charts land under it) | CI files (GitLab, Actions, Jenkins, Azure, CircleCI, Bitbucket, Cloud Build), Makefiles, Taskfiles, justfiles, `*.sh` |
| `docker/build-push-action` `tags`, `docker/metadata-action` `images` | workflows |
| `images:` and `-t` | `cloudbuild*.yaml` |
| `dockers[].image_templates`, `kos[].repository` | `.goreleaser.yml` |
| Jib `to.image` | `pom.xml`, `*.gradle[.kts]` |
| `KO_DOCKER_REPO` (a prefix) | CI files |
| artifact `image:` with a registry host (otherwise Skaffold's `--default-repo` decides) | `skaffold.yaml` |
| npm `publishConfig.registry`; the `.npmrc` registry of the package's own scope; `npm publish --registry` | `package.json`, `.npmrc`, CI |
| `.pypirc` `repository`; `twine --repository-url`, `uv publish --publish-url`, `poetry config repositories.X` | `.pypirc`, CI, scripts |
| Maven `distributionManagement`; Gradle `publishing { repositories { maven { url } } }` | `pom.xml`, `*.gradle[.kts]` |
| `dotnet nuget push` / `nuget push --source` | CI, scripts |
| Cargo `publish = ["reg"]` / `cargo publish --registry reg`, with `[registries.reg] index` | `Cargo.toml`, `.cargo/config[.toml]`, CI |
| chart-releaser (`helm/chart-releaser-action`, `cr upload`): `https://OWNER.github.io/REPO` | workflows |

Variables are expanded where the same file defines them literally (GitLab `variables:`, Actions
`env:`, shell and make assignments), plus `$CI_REGISTRY_IMAGE` on gitlab.com. A tag may stay a
variable; a repository part that does is skipped.

Identities, one per kind:

| Registry | Image identity (host + path, no tag, digest or port) | Registry root (what an org owns) |
|---|---|---|
| Google Artifact Registry | `LOCATION-docker.pkg.dev/PROJECT/REPO/IMAGE` | `.../PROJECT/REPO` |
| Google Container Registry | `gcr.io/PROJECT/IMAGE` (also `us.` / `eu.` / `asia.gcr.io`) | `gcr.io/PROJECT` |
| AWS ECR | `ACCOUNT.dkr.ecr.REGION.amazonaws.com/REPO` | the account's host (pull-through namespaces such as `docker-hub/` excepted) |
| AWS ECR Public | `public.ecr.aws/ALIAS/REPO` | `public.ecr.aws/ALIAS` |
| Azure Container Registry | `NAME.azurecr.io/REPO` | the host |
| GitHub | `ghcr.io/OWNER/IMAGE` | `ghcr.io/OWNER` |
| GitLab | `registry.gitlab.com/GROUP/PROJECT[/IMAGE]` | `registry.gitlab.com/GROUP` |
| Docker Hub | `docker.io/NAMESPACE/IMAGE` (`nginx` is `docker.io/library/nginx`) | `docker.io/NAMESPACE` (`library` is nobody's) |
| JFrog Artifactory | `HOST/REPO-KEY/IMAGE`, or `HOST/IMAGE` on a per-repository subdomain | `HOST/REPO-KEY`, or that subdomain |
| Quay | `quay.io/ORG/IMAGE` | `quay.io/ORG` |
| Cloudsmith | `docker.cloudsmith.io/ORG/REPO/IMAGE` | `docker.cloudsmith.io/ORG/REPO` |
| Harbor, Nexus, other self-hosted | `HOST/PATH` | `HOST/first segment`, or the host for a one-segment path |

Package registries are one identity per URL: no scheme, credentials, query or `sparse+`, and no
trailing `/simple`, `/upload` or `/index.json`, so an upload URL and its index are the same
registry. This covers Artifact Registry (npm, Maven, Python), CodeArtifact, Artifactory
(`/artifactory/api/<type>/<repo>`), Azure Artifacts, GitHub Packages, GitLab package registries,
Nexus and Cloudsmith.

Matching, strongest first (the edge's `quality`; compass prints it after the evidence):

1. `registry`: the image (or a published prefix of it: a ko repository, a `helm push` target)
   is what a repository publishes, or a package's publisher publishes to a registry the consumer
   resolves the name from (`, via REGISTRY`).
2. The path convention for images (`image-path`), and the package name as before (`exact`) when
   the publisher's registry is unknown.
3. `name-only`, weaker (`, name only`):
   - an image under a registry root the org publishes to, that nothing publishes: the repository
     named like the image;
   - a package whose publisher's registry is known, and the consumer configures no registry for it,
     or a different one.

- **Public namesakes never match.** A package resolved from public registries only (the
  consumer's `.npmrc` names only registry.npmjs.org, pip only pypi.org, ...) never matches an org
  repository that publishes the same name to a private registry. Docker Hub `library` images
  never match an org repository either, and an image in another account's registry
  (`999999999999.dkr.ecr...`) isn't under an org root.
- **Gaps.** `gaps` lists an image under an org registry root that no repository publishes, and an
  npm package whose scope resolves from a registry the org publishes to.
- **Virtual and remote registries.** An Artifactory virtual repository, a Nexus group or a
  CodeArtifact upstream aggregates local ones, which repository files can't show. Configure them
  per map; the file holds registry URLs and paths only, and the command refuses credentials:

  ```bash
  run.sh registries github.com/acme --virtual acme.jfrog.io/docker-virtual=acme.jfrog.io/docker-local
  run.sh registries github.com/acme --virtual https://acme.jfrog.io/artifactory/api/npm/npm-virtual=https://acme.jfrog.io/artifactory/api/npm/npm-local
  run.sh registries github.com/acme --org nexus.acme.example   # an org registry no file publishes to
  run.sh registries github.com/acme                            # show
  ```

  This writes `registries.json` next to the map's `map.db`, and the next load uses it (no rebuild).

Not read: images a release workflow tags only through variables computed at run time, registry
names set in CI/CD variables of the provider, and `settings.xml` mirrors.

## Provenance (live registry lookups)

Some publishing never shows in repository files: central pipelines, tags computed at run time,
images copied between registries. The registry often records where an artifact came from.
`run.sh provenance [HOST/ORG...]` asks it. The command is optional and read-only, and uses only the
developer's own CLI logins; it never reads, pipes or stores a token.

| What | Asked through | Evidence recorded |
|---|---|---|
| any image (OCI) | `crane digest` / `config` / `manifest`, or `oras resolve` / `manifest fetch-config` / `manifest fetch`; auth is docker's credential helpers | label `org.opencontainers.image.source` (or `org.label-schema.vcs-url`, `io.artifacthub.package.source`), `.revision`, then manifest annotations; the digest |
| Artifact Registry | `gcloud artifacts docker images describe REF --show-provenance` | the git source in the build provenance materials |
| ECR | `aws ecr batch-get-image` (aws signs the request) | manifest annotations; labels through crane with `docker-credential-ecr-login` |
| Artifactory | `jf rt curl` the manifest's `build.name` / `build.number`, then the build info | `vcs[].url`, `.revision` |
| npm | `npm view NAME repository --registry URL` | the package's `repository` URL |

- **What is looked up:** unresolved image references, unresolved npm packages whose scope
  resolves from an org registry, and image edges matched only by name. `--all-images` also checks
  image edges matched by path. `--max-lookups` caps a run (default 200).
- **Results:** stored in `provenance.json` next to `map.db`, so a rebuild keeps them. They're
  keyed by reference, with the digest; `--refresh` asks again.
- **At load:** a traced reference becomes an edge with the consumer's own via (so `--kinds` still
  applies) and quality `provenance`. compass prints `, provenance: label ... on sha256:...`. A
  name-only or path-matched image edge is confirmed, or moved to the repository the registry
  names.
- **When a lookup can't run, it's a gap, not an error.**
  - Not logged in (401 / 403 / denied): the gap names the login command for that registry.
  - No CLI: the gap names the CLI to install.
  - `run.sh gaps` lists both.
- **Rate limits** (429, TOOMANYREQUESTS) are waited out: 15, 30, then 60 s.

Logins (each opens the browser or uses SSO; nothing is exported):

| Registry | Login |
|---|---|
| Artifact Registry, gcr.io | `gcloud auth login`, then `gcloud auth configure-docker HOST` |
| ECR | `aws sso login`, with `docker-credential-ecr-login` as the credHelper for the registry host in `~/.docker/config.json` |
| Artifactory | `jf login` (or `docker login HOST`) |
| Azure Container Registry | `az login`, then `az acr login --name NAME` |
| others (ghcr.io, Quay, Harbor, Nexus, ...) | `docker login HOST` with a credential helper (`credsStore` / `credHelpers`), so the password isn't stored in `config.json` |

## Cache layout

```
~/.cache/dungeon-map/
  github.com/acme/map.db
  gitlab.example.com/platform/map.db              # group
  gitlab.example.com/platform/ci/map.db           # subgroup: meta.parent = platform
  localhost_3300/dmtest/map.db                    # ':' in a host becomes '_'
  github.com/acme/registries.json                 # optional: run.sh registries (virtual registries)
  github.com/acme/provenance.json                 # optional: run.sh provenance (registry lookups, gaps)
```

Tables: `meta` (provider, host, org, parent, built_at, api_calls, schema, scanner, max_files,
max_tree_entries, internal), `repos`, `provides` (repo, ns, ident), `requires` (repo, via, ns,
ident, file, line, detail), `gaps` (repo, kind, found, read, detail), `subgroups`. Each user
builds their own copy; nothing in it is a secret, but it can describe private repositories.

## Tests

```bash
python3 skills/dungeon-map/tests/test_dungeonmap.py   # offline: Gitea replay + GitHub/GitLab API shapes
python3 skills/compass/tests/test_compass.py          # offline: compass on the same fixture
DM_GITEA_TREE_PAGE=5 skills/dungeon-map/tests/gitea.sh up  # live: throwaway Gitea in Docker, org dmtest
skills/dungeon-map/tests/gitea.sh relogin read:repository,read:user,read:organization  # the documented scopes only
skills/dungeon-map/scripts/run.sh build localhost:3300/dmtest --provider gitea --save DIR
skills/dungeon-map/tests/gitea.sh down                # logs gt out, removes the container
```

`tests/org/` is the test org: 15 repositories with one planted edge of each kind and decoys that
must not match (public packages, public base images, a public registry module). It also holds four
internal references with no repository (an npm scope, a `dmtest-*` PyPI name, a Go module under
host/org, a Terraform namespace) and their look-alike decoys. `design-tokens` adds depth and a cycle
(`checkout-web -> ui-kit -> design-tokens -> ci-actions`, and `design-tokens -> ui-kit`), and a
submodule in the `brand` group, which is not built. `dmtest-metrics` is reported only
with `--internal pypi:dmtest-`. `big-monorepo` hits every limit:
6 npm and 2 PyPI manifests (`--max-files 4`), a 21-entry tree (`--max-tree-entries 5`), and a
600 KB `package.json` that `seed_gitea.py` generates (`oversized` in `repos.json`). `gitea.sh up`
pipes an admin token from `gitea admin` straight into `gt auth login --with-token`; it is never in
an environment variable or a file. `tests/fixture/gitea/responses.json` is a `--save` of that org
with the default limits, recorded with `DM_GITEA_TREE_PAGE=5` so trees take several pages.
`DM_GITEA_MAX_ITEMS=5 DM_GITEA_TREE_PAGE=3 tests/gitea.sh up` lowers the server's page caps so the
listings and trees of the small org need several pages; `DM_GITEA_IMAGE=gitea/gitea:1.20` (the oldest
the seeder supports) leaves topics out of the listing, which exercises the per-repository topics call.
