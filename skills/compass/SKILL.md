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

Queries `~/.cache/dungeon-map/` (offline, no API calls) against the current `ai-task` workspace (`$AI_WORKSPACE` or nearest `.ai/ai_work_logs/`). Call `scripts/run.sh` by its installed path from CWD, one command per call (no `cd`, vars, pipes, or chains). Put `--from DIR` before the subcommand to replay a saved snapshot.

## Commands

| Need | Command |
|---|---|
| repos for a problem + next commands | `plan "problem words"` (`--slug S`, `--max N`) |
| search by keyword / topic / language | `find WORDS` (`--topic T`, `--language L`) |
| metadata, toolchain pins, deps, dependents | `show REPO...` |
| full build/dev/CI/deploy closure | `deps APP [--kinds build,dev,ci,deploy] [--handoff --slug S] [--check]` |
| clone/start commands for chosen repos | `handoff REPO... --slug S` |
| cached maps and age | `status` |

## Rules

1. **`plan`:** proposes up to 3 repos + `related` deps/dependents (`file:line`). Include a `related` repo **only** when the change crosses into it (interface, shared type, version bump). If nothing matches, try `find` or ask — never guess-clone.
2. **Environment closures (`deps`, not `plan`):** choose `--kinds`: `build` (packages, submodules, TF modules, base images), `dev` (Compose, devcontainer, Skaffold/Tilt/Earthly/Nix, Testcontainers), `ci` (CI includes/actions/job images), `deploy` (K8s images, Helm/helmfile, Kustomize, ArgoCD/Flux, TF `helm_release`; add `build` for image/chart sources). Omit `--kinds` for all; `--all-ecosystems` for polyglot repos; `--check` exits 1 listing missing repos.
3. **Confidence & gaps:**
   - `, via REGISTRY` / `, provenance:` = strongest; `, image path match` / `, name only` = state caveat; `, heuristic` = report as likely and verify at `file:line`.
   - **Always report `verdict: incomplete`** with every gap (incomplete scans, unresolved internal refs, runtime `${VAR}` at `file:line`, missing org groups + `dungeon-map build` cmd, archived deps, `--depth` cut-offs, stale maps). Never call an environment complete while `verdict: incomplete`.
   - Report `CLASH` (do not clone over it), `[archived]`, `[fork]`, `[not scanned]`, `[read incompletely]`, `gap:`, and `no dungeon map`/`stale:` (refresh via `dungeon-map`).
4. **Hand off** (one printed `next` command per call from workspace root): `.ai/bin/ai-task clone <spec>` (**never** plain `git clone`), `scripts/run.sh seed REPO...` (writes `.ai/instructions/reference/<repo>.md`), `.ai/bin/ai-task start <slug> <repos...>` (after `.ai/instructions/<slug>.md` exists).
5. **Verify:** run `build-verify` (`check APP --kinds ...`) on a cloned environment to catch what the closure missed.
