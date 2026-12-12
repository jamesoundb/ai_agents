---
name: skill-optimizer
description: >
  Use when creating, reviewing, or slimming SKILL.md or AGENT.md files to enforce progressive-disclosure
  token budgets, remove prompt debris/boilerplate, offload static reference schemas, and verify triggers
  and effectiveness remain intact.
allowed-tools: Bash(*/skill-optimizer/scripts/run.sh *), Bash(python3 */skill-optimizer/scripts/optcheck.py *), Read, Edit, Write, Glob
---

# skill-optimizer: keep skills and agents lean and effective

Audits `SKILL.md` and `AGENT.md` files against Uber's progressive-disclosure convention (Tier-1 metadata ≤ 100 tok, Tier-2 body lean, Tier-3 schemas/catalogues in `reference/`). Call `scripts/run.sh` by its installed path from CWD, one command per call (no `cd`, vars, pipes, or chains); read the `Gate` line (do not echo `$?`). Rule catalogue & thresholds: `reference/rules.md`.

```bash
scripts/run.sh PATH... [--fail-on high|medium|low] [--json] [--rules]
scripts/run.sh skills/ agents/ --fail-on high
scripts/run.sh verify PATH... [--harness auto|pi|gemma|antigravity] [--model gemini-4-hydrogen-low] [--check-only]
```

## Procedure

1. **Audit first:** run `scripts/run.sh PATH...` on the new or modified `SKILL.md` / `AGENT.md` files (or the whole `skills/` and `agents/` trees).
2. **Protect load-bearing content before cutting:**
   - Keep `name`, `allowed-tools`, and every semantic routing trigger keyword in `description` intact (only trim filler if `OPT002` fires).
   - Check any existing `evals/` graders for the skill/agent so no eval-tested flag, safety guard, or output contract is dropped.
3. **Fix findings top-down (`high` → `medium` → `low`):**
   - `OPT002`: tighten Tier-1 `description` under 85–100 tokens without losing triggers.
   - `OPT003`/`OPT004`: cut redundant prose, benchmark tables, and repeated rules; compress boilerplate (`OPT005`) to 1–2 lines.
   - `OPT006`/`OPT010`: move inline JSON/YAML schemas and long examples into `reference/` with a 1-line pointer.
   - `OPT007`–`OPT009`: remove dated commentary, aspirational fluff, and duplicate headings.
4. **Re-run static checks until `Gate` passes:** confirm `scripts/run.sh PATH...` prints `Gate (--fail-on ...): PASS`. If `description` changed, re-sync `AGENTS.md` and run `tools/ci/check_repo.py` and `evals/validate.py`.
5. **Run behavioral eval verification:** run `scripts/run.sh verify PATH...` to check whether `pi` or local `gemma` is available (falling back to `agy` with lowest-cost default model `gemini-4-hydrogen-low`) and run matching `evals/` case(s) to confirm triggers and behavior still pass.
6. **Report:** before/after lines and estimated tokens per file, what was offloaded to `reference/`, the final `Gate` line, and the `Verify` line (harness, model, matched evals, PASS/SKIP).
