<!--
The workflow rules every session needs, before any skill is loaded. Copy everything below this
comment, unchanged, to the end of your global instructions: ~/.claude/CLAUDE.md (Claude Code),
~/.gemini/GEMINI.md (Antigravity, Gemini CLI), ~/.codex/AGENTS.md (Codex), ~/.pi/agent/AGENTS.md
(Pi). Keep it in step with SKILL.md and the script: when this file changes, copy it again.
-->
## Workspace workflow

A workspace is CWD or the nearest parent with `.ai/ai_work_logs/` (with any root clones directly under it, or none). Start sessions at the workspace root (sandboxes only reach CWD; worktrees need the root clone's `.git`). Run `.ai/bin/ai-task` from the root, one command per call (no `cd`, pipes, or chains).

- `.ai/instructions/<slug>.md`: problem definition; if described in chat, write it here first word-for-word (every requirement, name, exact message, example — not a summary) before starting.
- `.ai/instructions/reference/<repo-or-topic>.md`: lasting architecture/setup notes; update when wrong or missing.
- `.ai/ai_work_logs/<id>.md`: created by `ai-task`. Log the plan first, then each milestone when reached (not at the end) via `.ai/bin/ai-task note <slug> "found / decided / result"`. Never edit front matter or `INDEX.md`; summarize in replies, don't repeat.
- `.ai/docs/<id>/`: all task docs (plans, reports, analyses, walkthroughs); taskless docs go in `.ai/docs/`, repo docs in the repo checkout. Never write docs to tool artifact/conversation dirs (e.g. `~/.gemini/antigravity*/brain/<conversation-id>/`) or outside the workspace.
- `.tasks/<id>/`: task git worktrees on `feature/<slug>` plus generated task context file. Make all edits here, never in root clones. If starting inside `.tasks/<id>/`, read its task context file for instructions/worklog paths.
- Before reporting done, ask `task-reviewer` to verify the diff against `.ai/instructions/<slug>.md` (pass instructions path + checkouts), fix gaps, and `note` its verdict.

For mutating or multi-step work: read the instructions file, then run `.ai/bin/ai-task start <slug> [repo...]` (rerun with same slug to add repos mid-task). Never clone, mkdir, or pull manually — use `.ai/bin/ai-task clone <url>` (`owner/name` clones from github.com). Commit and push only when asked. Before closing, add a final `note`, then run `.ai/bin/ai-task close <slug>` (refuses uncommitted/unpushed/empty log; report rather than using `--force` unless asked). Use `status` for open tasks and `list [repo]` for history.

No workspace: before writing anything, run `ai-task init` (or the installed `ai-task` skill's `scripts/ai-task init`) — works in a plain folder with no repos/git — then write the problem file and `start`. Never create a workspace in `$HOME`, `/`, or inside a git checkout; ask the user where it should go.

Local Gemma offload (optional, 0 cloud tokens): when `gemma-worker` is installed and reachable (`scripts/run.sh status` exits 0; unsandboxed for localhost), offload lightweight `ai-task`/git choreography (`task-start`, `task-note`, `task-summary`, `commit-msg`, `mr-draft`/`pr-draft`, `summarize`); otherwise run `.ai/bin/ai-task` directly.
