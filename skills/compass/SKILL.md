---
name: compass
description: >
  Use when a problem needs repositories the workspace does not have yet, to set up or verify the
  build / test environment of an application (every repository it needs, at any depth), or to find
  which repositories in the org do X, depend on Y or are used by Z: queries the dungeon map and
  hands off to ai-task clone / start.
allowed-tools: Bash(*/compass/scripts/run.sh *), Bash(.ai/bin/ai-task *), Read
---

# compass: find required repositories and hand off to ai-task

Queries the local `dungeon-map` cache (`~/.cache/dungeon-map/`, no API calls) and knows the current `ai-task` workspace (`$AI_WORKSPACE` or nearest `.ai/ai_work_logs/`). Call `scripts/run.sh` by its installed path from CWD, one command per call (no `cd`, vars, pipes, or chains).

## Workflow

1. **Query in one call** (put `--from DIR` before the subcommand to replay a saved snapshot without a writable cache):

   | Need | Command |
   |---|---|
   | repos for a problem + next commands | `plan "problem words"` (`--slug S`, `--max N`) |
   | search by keyword/topic/language | `find WORDS` (`--topic T`, `--language L`) |
   | repo metadata, toolchain pins, deps, dependents | `show REPO...` |
   | full build/dev/CI/deploy environment closure | `deps APP [--kinds build,dev,ci,deploy] [--handoff --slug S] [--check]` |
   | clone/start commands for chosen repos | `handoff REPO... --slug S` |
   | cached maps and age | `status` |

2. **Judge `plan` proposals.** `plan` proposes up to 3 matching repos and lists direct deps/dependents as `related` (with `file:line`). Include a `related` repo **only** when the change crosses into it (interface, shared type, version bump); otherwise leave it out. If nothing matches, try `find` or ask — never clone by guessing.
3. **Environment closures (`deps`, not `plan`).** Pick `--kinds`:
   - `build`: packages, submodules, Terraform modules, base images (local build).
   - `dev`: Compose, devcontainers, Skaffold, Tilt, Earthly, Nix, script clones, Testcontainers (local stack: `--kinds build,dev`).
   - `ci`: includes, components, actions, job images/services/checkouts (CI-like run: `--kinds build,dev,ci`).
   - `deploy`: K8s images, Helm charts/values, helmfile, Kustomize bases, ArgoCD/Flux, Terraform images/`helm_release` (GitOps/test env: `--kinds deploy`, add `build` for image/chart sources).
   - Omit `--kinds` for all. Polyglot repos follow only the entering ecosystem + language-neutral edges (`--all-ecosystems` for all).
   - Edge confidence tags: `, via REGISTRY` / `, provenance:` (strongest); `, image path match` / `, name only` (state this caveat when reporting); `, heuristic` (regex/name match — report as likely and verify at `file:line`).
   - **Always report `verdict: incomplete`:** name every gap (incomplete scans, unresolved internal refs, runtime `${VAR}` names to check at `file:line`, missing org groups with their `dungeon-map build` command, archived deps, `--depth` cut-offs, stale maps). Never call an environment complete while `verdict: incomplete`.
   - `--check` exits 1 listing missing closure repos in an existing workspace.
4. **Hand off.** Run the printed `next` commands one per call from the workspace root:
   - `.ai/bin/ai-task clone <spec>` (never plain `git clone`)
   - `scripts/run.sh seed REPO...` (writes map facts to `.ai/instructions/reference/<repo>.md`)
   - `.ai/bin/ai-task start <slug> <repos...>` (ensure `.ai/instructions/<slug>.md` exists first)
5. **Verify a cloned environment** with the `build-verify` skill (`check APP --kinds ...`, the same kinds): it resolves what the build really fetches and names what the closure missed.

## Reading output

- `have` (cloned), `missing` (to clone), `CLASH` (same basename holds another repo — tell the developer, do not clone over it).
- Report `[archived]`, `[fork]`, `[not scanned]`, `[read incompletely]`, `gap:`, and `internal references with no repository in the map` from `show`.
- `no dungeon map` or `stale:`: build/refresh via `dungeon-map` before trusting results.
