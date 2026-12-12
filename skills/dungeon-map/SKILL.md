---
name: dungeon-map
description: >
  Use to build or refresh a map of every repository in a GitHub org, GitLab group or Gitea org
  (metadata, README summary, cross-repository dependencies) through gh / glab / gt, without
  cloning; compass reads it to pick the repositories a problem needs.
allowed-tools: Bash(*/dungeon-map/scripts/run.sh *), Bash(gh auth status*), Bash(glab auth status*), Bash(gt auth status*), Read
---

# dungeon-map: cross-repository org graph without cloning

`scripts/run.sh` scans orgs via `gh`/`glab`/`gt` APIs (no cloning, no tokens stored) and caches one SQLite graph per org/subgroup under `~/.cache/dungeon-map/<host>/<org>/map.db` (metadata, README summary, toolchain pins, and `file:line` build/dev/CI/deploy dependency edges across all major ecosystems — full list in `reference/usage.md`).

Call `scripts/run.sh` by its installed path from CWD, one command per call (no `cd`, vars, pipes, or chains).

## Workflow

1. **Check login:** `gh auth status`, `glab auth status`, or `gt auth status`. If not logged in, ask the developer to run the browser login (never ask for or export a token):
   - GitHub: `gh auth login` (`--hostname HOST` for GHE)
   - GitLab: `glab auth login` (`--hostname HOST` for self-hosted)
   - Gitea: `gt auth login --host HOST --oauth --scopes read:repository,read:user,read:organization`
   - Note: `GITHUB_TOKEN`/`GH_TOKEN`/`GITLAB_TOKEN` env vars override stored CLI logins and can cause 401/403.
2. **Build or refresh:**

   | Target | Command |
   |---|---|
   | GitHub org/user | `scripts/run.sh build https://github.com/ORG` |
   | GitLab group (+ subgroups) | `scripts/run.sh build https://gitlab.com/GROUP` |
   | Self-hosted / Gitea / GHE | `scripts/run.sh build HOST/ORG --provider gitlab\|gitea\|github` |
   | Saved snapshot (`--save DIR`) | `scripts/run.sh build HOST/ORG --provider P --from DIR` (or query via `compass --from DIR`) |

   Incremental by default (`--full` rescans all; scanner upgrades auto-rescan). Let `rate limited by HOST; waiting Ns` finish.
3. **Check & hand off:** Run `scripts/run.sh maps` for repos, edges, age, and gaps. If gaps exist, run `scripts/run.sh gaps [GRAPH|REPO...]` and report them to the developer, then hand off to `compass`.

## Reading output & gaps

- `N repos (S scanned, U unchanged, F failed, I incomplete)`: rebuild retries failed repos.
- `gaps` lists incomplete scans (`--max-files` default 300, >512 KB manifests, truncated trees, failed scans) and unresolved internal references (missing/private/unbuilt orgs). Add non-inferred namespaces with `build --internal NS:PREFIX` (ask before adding shared public prefixes like `opentelemetry-*`).
- Virtual/remote registries (Artifactory virtual, Nexus group): map with `scripts/run.sh registries HOST/ORG --virtual VIRTUAL=LOCAL` (see `reference/usage.md`).
- Unresolved registry images/packages: run read-only `scripts/run.sh provenance` (uses developer's own `gcloud`/`aws`/`jf`/`az`/`docker` logins; ask developer to run any login command it reports, never export credentials).

Full extractor list, matching rules, flags, cache layout, and test setup: `reference/usage.md`.
