---
name: install-agents
description: >
  Use when a developer asks to install, update or remove this repository's agents and skills in
  their coding tool (Claude Code, Codex, Gemini CLI, Antigravity, Copilot), or on a first session
  here.
allowed-tools: Bash(*/install-agents/scripts/install.sh *), Bash(*/install.sh *), Bash(ls *), Bash(cat *), Read, Glob
---

# install-agents

Install, update, or remove this repo's agents and skills via `scripts/install.sh`. Never hand-copy files or edit harness settings.

## 1. Parameters (ask only what you cannot infer)

- **Harness:** current harness only (`claude`, `codex`, `gemini`, `antigravity`, `copilot`); comma list or `all` only if asked. Antigravity (IDE/`agy`) is `antigravity` (`--scope user` -> `~/.gemini/config/{agents,skills}`), **NOT** `gemini` (Gemini CLI only, no agents). Add `--agents-as-skills` for IntelliJ Antigravity (or if installer prints that note).
- **Scope:** default `user` (global); pass `--scope` explicitly (`install.sh` defaults to project). Use `project --target /abs/path` only if asked for one repo.
- **Options:** symlinks default (`--copy` for Windows w/o dev mode, CI, disposable clones); `--agents`/`--skills` for subsets; loose default (required for IntelliJ); add `--plugin` only if asked (never mix loose + plugin; Gemini plugins are user-only).

## 2. Run

```bash
scripts/install.sh --harness <claude|codex|gemini|antigravity|copilot|all> --scope <user|project> [--target /abs/path] [--copy] [--agents ...] [--skills ...] [--uninstall]
scripts/install.sh --update [--target DIR]   # refresh after git pull (ask before --force if "no installer marker")
scripts/install.sh --status [--target DIR]   # read-only installed status
```

## 3. Verify (mandatory)

- Check created paths (`ls -la ~/.gemini/config/{agents,skills}` + `agy agents` for Antigravity; `~/.claude/{skills,agents}` for Claude; project scope: `AGENTS.md` managed block).
- `--plugin`: `agy plugin validate ~/.gemini/config/plugins/ai-agents`, `claude plugin list`, `gemini extensions list` (Copilot/Codex: pass on `next` line).
- Remind user to keep the clone in place (symlinks) and pass on the `update later:` line.

## 4. Test the engine (mandatory on a new machine; Python 3.10+)

If sandboxed/`warn` during `~/.cache/astgraph` setup, tell the user to run the `update later:` command in a regular terminal once.

```bash
uname -sm; bash --version | head -1; python3 -V
<repo>/skills/code-graph/tests/run_tests.sh
<repo>/skills/code-graph/scripts/run.sh build --root <repo>
<repo>/skills/code-graph/scripts/run.sh query --root <repo> stats
<repo>/skills/code-graph/scripts/run.sh skeleton <repo>/skills/code-graph/scripts/astgraph.py
```

Confirm `query stats` lists expected languages and `skeleton` prints line ranges. **If `uname -s` != `Linux`, say so prominently** and report versions, test pass/fail count, and `query stats` to the platform team either way. Never skip or fall back to grep.

## 5. Invocation & finish

| harness | agents | skills |
|---|---|---|
| Claude Code | auto or named subagent | `/skill-name` or auto |
| Codex / Gemini CLI | `$agent` / `/agent` persona skill | `$skill` / auto |
| Antigravity / Copilot | `/agents`, `agy --agent`, `invoke_subagent` / `.github/agents/*.agent.md` | auto |

End with the exact install command and Step 4 results. (Claude Code: mention `.claude/settings.json` can allow `Bash(*/code-graph/scripts/run.sh *)` without editing it; Codex+Antigravity in one project harmlessly creates both persona skill and native agent.)
