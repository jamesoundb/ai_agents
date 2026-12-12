---
name: install-agents
description: >
  Use when a developer asks to install, update or remove this repository's agents and skills in
  their coding tool (Claude Code, Codex, Gemini CLI, Antigravity, Copilot), or on a first session
  here.
allowed-tools: Bash(*/install-agents/scripts/install.sh *), Bash(*/install.sh *), Bash(ls *), Bash(cat *), Read, Glob
---

# install-agents

Install, update, or remove this repo's agents and skills via `scripts/install.sh`. Never hand-copy files or edit harness settings yourself.

## 1. Parameters (ask only for what you cannot infer)

- **Harness**: install for the current harness only (`claude`, `codex`, `gemini`, `antigravity`, `copilot`); use a comma list or `all` only if asked. Antigravity (IDE or `agy` CLI) is `antigravity` (`--scope user` writes `~/.gemini/config/{agents,skills}`), NOT `gemini` (Gemini CLI only, no agents). For IntelliJ's Antigravity agent (or if the installer prints the IntelliJ note), add `--agents-as-skills`.
- **Scope**: default `user` (global). Use `project` + `--target /abs/path` (default CWD) only when asked for a single repo.
- **Link/copy**: symlinks default; use `--copy` on Windows without developer mode, CI images, or disposable clones.
- **Subset**: all by default; narrow with `--agents a,b` / `--skills x,y`.
- **Loose vs `--plugin`**: loose default (required for IntelliJ Antigravity). Add `--plugin` only if asked; do not install both ways (uninstall first to switch). Gemini CLI plugins are user scope only.

## 2. Run

```bash
scripts/install.sh --harness <claude|codex|gemini|antigravity|copilot|all> --scope user [--copy] [--agents ...] [--skills ...]
scripts/install.sh --harness <...> --scope project --target /abs/path [--copy] [--agents ...] [--skills ...]
scripts/install.sh --update [--target DIR]     # refresh existing installs after git pull
scripts/install.sh --status [--target DIR]     # read-only: show installed clones and update commands
```

Always pass `--scope` explicitly (`install.sh` defaults to project). Add `--uninstall` to remove; re-running is idempotent. If `--update` prints `keep ... no installer marker`, ask before adding `--force`.

## 3. Verify (mandatory)

- Confirm created paths exist (e.g. `ls -la ~/.gemini/config/agents ~/.gemini/config/skills` + `agy agents` for Antigravity; `ls -la ~/.claude/skills ~/.claude/agents` for Claude; project scope: `AGENTS.md` contains the managed block; `.ast-graph/` ignores itself).
- With `--plugin`: `agy plugin validate ~/.gemini/config/plugins/ai-agents`, `claude plugin list`, `gemini extensions list`; for Copilot/Codex pass on the installer's `next` line.
- Remind the developer to keep the clone in place (symlinks) and pass on the `update later:` line.

## 4. Test the engine (mandatory on a new machine)

Requires Python 3.10+ (venv built under `~/.cache/astgraph` on first use or by `install.sh`; if sandboxed/`warn`, tell the developer to run the `update later:` command in a regular terminal once).

```bash
uname -sm; bash --version | head -1; python3 -V
<repo>/skills/code-graph/tests/run_tests.sh
<repo>/skills/code-graph/scripts/run.sh build --root <repo>
<repo>/skills/code-graph/scripts/run.sh query --root <repo> stats
<repo>/skills/code-graph/scripts/run.sh skeleton <repo>/skills/code-graph/scripts/astgraph.py
```

Confirm `query stats` lists expected languages and `skeleton` prints line ranges. **If `uname -s` is not `Linux`, say so prominently** and report the version lines, suite pass/fail count, and `query stats` to the platform team whether it passes or fails. Never fall back to grep or skip this step.

## 5. How to invoke

| harness | agents | skills |
|---|---|---|
| Claude Code | auto by description, or name subagent | `/skill-name` or auto |
| Codex | `$agent-name` (persona skill) | `$skill-name` |
| Gemini CLI | `/agent-name` persona skill or auto | auto by description |
| Antigravity | `/agents`, `agy --agent <name>`, `invoke_subagent` | auto by description |
| GitHub Copilot | custom agent picker (`.github/agents/*.agent.md`) | auto by description |

End with the exact install command run and Step 4 results. For Claude Code, note that `.claude/settings.json` can allow `Bash(*/code-graph/scripts/run.sh *)` to avoid per-call prompts (do not edit settings yourself). Installing both Codex and Antigravity in one project creates both a persona skill and native agent (harmless; mention it).
