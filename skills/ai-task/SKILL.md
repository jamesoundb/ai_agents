---
name: ai-task
description: >
  Use when asked to set up a workspace of cloned repositories, or to start, track, resume or close a
  task in one: git worktrees on a feature branch, a problem definition and a worklog per problem.
allowed-tools: Bash(*/ai-task/scripts/ai-task *), Bash(.ai/bin/ai-task *), Bash(*/.ai/bin/ai-task *), Bash(*/gemma-worker/scripts/run.sh *), Bash(git *), Read
---

# ai-task: one-command task workspaces

Workspace layout (`$AI_WORKSPACE` or nearest parent with `.ai/ai_work_logs/`):
- `<workspace>/<repo>/`: root clones on default branch (never edited directly; never `git clone` by hand — use `ai-task clone`).
- `.tasks/<id>/<repo>/`: `git worktree` on `feature/<slug>` (all code changes go here) + generated task `CLAUDE.md`/`GEMINI.md`.
- `.ai/`: `bin/ai-task`, `instructions/<slug>.md` (problem definition), `instructions/reference/<x>.md` (lasting notes), `instructions/archive/<id>.md`, `ai_work_logs/<id>.md` + generated `INDEX.md`, `docs/<id>/`.

**Docs stay in the workspace:** write every task doc (plan, report, analysis, walkthrough) to `.ai/docs/<id>/` (or `.ai/docs/` if taskless; repo docs go in `.tasks/<id>/<repo>/`). Never write to tool artifact/conversation dirs (e.g. `~/.gemini/antigravity*/brain/`).

## How to run

Start sessions at the workspace root (sandboxes only reach CWD, and worktrees need the root clone's `.git`). Call `.ai/bin/ai-task <cmd>` from the root, one command per call (no `cd`, pipes, or chains).

**No workspace yet:** run `ai-task init` (or `<installed>/scripts/ai-task init`) in the clones folder or a plain folder. Never run in `$HOME` or `/` or inside a git checkout (ask where to put it). Rerun `init` after updating this skill.

## Procedure

1. Read `.ai/instructions/<slug>.md` (slug: lowercase letters, digits, hyphens). If the problem came from chat, write it there first **word for word** (every requirement, name, exact message, example — not a summary).
2. `.ai/bin/ai-task start <slug> [repo...] [--title "text"]` (rerun with same slug to add a repo). Use `.ai/bin/ai-task clone <url>` for missing repos (`owner/name` is always github.com; use full URL elsewhere).
3. Work in `.tasks/<id>/<repo>/`. Record the plan first: `.ai/bin/ai-task note <slug> "plan: ..."`, then add a `note` at each milestone as it happens. Never edit worklog front matter or `INDEX.md`.
4. Before reporting done, ask `task-reviewer` to check the diff against `.ai/instructions/<slug>.md` (or self-check if agents are unavailable), fix gaps, and `note` its verdict.
5. Commit and push only when asked.
6. Add a final `note` with the result, then `.ai/bin/ai-task close <slug>` (refuses if uncommitted/unpushed/empty log; only use `--force` if asked). Closed slugs cannot be reused the same day.

Other commands: `status` (open tasks & unstarted instructions), `status all [open|closed] [--rescan]` (all open/closed tasks across registered workspaces in `~/.config/ai-task/workspaces`; `--rescan` or `AI_TASK_SEARCH_ROOT` / `~/.config/ai-task/config` for discovery), `explain <slug|id>` (concise summary from instructions & worklog), `reopen <slug|id>` (reopen a closed task: restore archived instructions, mark open, recreate worktrees), `list [repo]` (history), `sync` (fast-forward clones; `sync`/`start` work offline, `clone` needs network).

**Pi harness:** Pi ignores `allowed-tools` frontmatter; restrict tools via `--tools` / `--exclude-tools` (e.g. `--tools read,bash` for read-only review). For fresh-context requirements review in Pi, call `spawn_reviewer` (when the Pi extension is loaded) or run `.ai/bin/pi-review <slug>`.

**Local Gemma offload (optional, 0 cloud tokens):** when a local Gemma 4 server is running (`../gemma-worker/scripts/run.sh status` exits 0), offload lightweight task choreography to `../gemma-worker/scripts/run.sh` (`task-start`, `task-note`, `task-summary`, `commit-msg`, `mr-draft`). If unavailable, run `.ai/bin/ai-task` directly.
