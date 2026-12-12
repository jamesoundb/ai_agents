# skill-optimizer rule catalogue

Severities: `high` > `medium` > `low` > `info`. Default CI gate: `--fail-on high` (exit 1 on failure).
Token counts use the `~4 chars/token` estimate (`len(text) // 4`).

| id | sev | rule |
|---|---|---|
| OPT001 | high | Missing or empty YAML frontmatter `name` or `description` |
| OPT002 | high / medium | Tier-1 `description` > `--max-desc-tokens` (default 100: `high`) or > `--warn-desc-tokens` (default 85: `medium`) |
| OPT003 | high / medium | Tier-2 body > `--max-skill-tokens` (1000: `high`) / `--warn-skill-tokens` (800: `medium`), or for `AGENT.md` > `--max-agent-tokens` (1800: `high`) / `--warn-agent-tokens` (1600: `medium`) |
| OPT004 | high / medium | Tier-2 body > `--max-lines` (100: `high`) or > `--warn-lines` (60: `medium`) |
| OPT005 | medium | Repeated verbose script-invocation boilerplate ("Run the scripts by their installed path...", "Base directory for this skill", "Antigravity denies a chain...") |
| OPT006 | medium | Inline `json`/`yaml`/`yml` fenced block ≥ 8 lines in `SKILL.md`/`AGENT.md` — offload to `reference/` |
| OPT007 | low | Historical date stamp (`As of YYYY-MM-DD`, `since YYYY-MM-DD`) or `"described in the source article"` debris |
| OPT008 | low | Aspirational filler phrases (`world-class`, `best-in-class`, `exceptionally accurate`, `cutting-edge`, `make sure you write clean`) |
| OPT009 | low | Duplicate markdown section heading (case-insensitive) |
| OPT010 | info | Large fenced block (≥ 15 lines) in `SKILL.md` with no `reference/` pointer |

## Progressive-disclosure targets (Uber Agent Skills principles)

1. **Tier 1 (always loaded):** `name` + `description` ≤ 85–100 tokens. Used only for semantic routing — preserve trigger keywords.
2. **Tier 2 (`SKILL.md` / `AGENT.md` body):** concise, action-oriented rules; target ≤ 60 lines and ≤ 800 tokens for skills (≤ 1,600 tokens for agents).
3. **Tier 3 (`reference/` on demand):** static JSON/YAML schemas, full rule tables, extractor catalogues, and long examples.

## Behavioral eval verification (`scripts/run.sh verify`)

After static checks pass, `scripts/run.sh verify PATH...` probes available harnesses and runs matching `evals/` cases:

- **Harness auto-selection order:** `pi` (`PI_BIN` or `PATH`) → local `gemma` (`GEMMA_API_URL`, default `http://127.0.0.1:11434`, model `GEMMA_MODEL`, default `gemma4:e2b`) → `antigravity` (`agy`) → `claude`.
- **Default lowest-cost cloud model:** `gemini-4-hydrogen-low` (override via `--model` or `SKILL_OPTIMIZER_EVAL_MODEL`).
- **Options:** `--harness auto|pi|gemma|antigravity|claude`, `--model MODEL`, `--evals-dir DIR`, `--runs N` (default `1`), `--check-only` / `--dry-run`, `--json`.
- **Case discovery:** matches `evals/<slug>`, `evals/<slug>-*`, `evals/agent-<slug>*`, `prompt.md` `tags:` containing `<slug>`, or `case.yaml` `agent: <slug>`. Prints `Verify (<harness>, <model>): PASS|FAIL|SKIP|DRY-RUN`.
