---
name: code-graph
description: >
  Use instead of grep and reading files whenever you need who calls or uses a symbol, what it calls,
  how A reaches B, what a class contains or what a change breaks: one query on the repo's tree-
  sitter code graph.
allowed-tools: Bash(*/code-graph/scripts/run.sh *), Bash(python3 */code-graph/scripts/astgraph.py *), Read, Glob, Grep
---

# code-graph: query the code graph, do not grep/dump files

Tree-sitter indexes symbols into `.ast-graph/graph.db` (add `.ast-graph/` to `.gitignore`). Call `scripts/run.sh` (Python 3.10+, auto-installs venv under `~/.cache/astgraph`) by its installed path from CWD, one command per call (no `cd`, vars, pipes, or chains).

## Workflow

1. **Build once** per repo: `scripts/run.sh build --root .` (skip if a "Code graph(s): being built in the background" note appeared — the first query waits for it). Never rebuild after edits: every `query` auto-refreshes changed git trees. With multiple repos, pass `--root <repo>` right after `query`.
2. **Ask in one call** (`symbol`, `source`, `callers`, `callees` accept multiple names; `--no-tests` excludes tests):

   | Need | Command |
   |---|---|
   | who calls / uses X | `query callers X` (`--depth N`, `--context 3` for lines around call sites) |
   | X's code, callers, callees | `query source X` (150-line budget; large classes print member ranges) |
   | what X calls | `query callees X` |
   | tests exercising X | `query tests-for X` |
   | class members & dependents | `query symbol X` (`--calls` adds member calls) |
   | what breaks if X changes | `query trace-deps X` (see `blast-radius`) |
   | file contents & dependents | `query file PATH --no-calls --used-by` |
   | find a name / unknown repo / path | `query find NAME` / `query overview --top 15 --no-tests` / `query path A B` |

3. **Trust the graph:** `source` already prints the code and rows give exact `file:line`. Do not follow with `Read` or `grep` on the same code; read only unprinted ranges. Use `grep` only for string literals, config keys, error messages, or unresolved names.

## Reading output

- Confidences: `exact`, `typed`, `same_file`, `package`, `import`, `unique` are facts; `ambiguous` (name-only) is hidden in `callers`/`trace-deps` with a hidden count — pass `--include-ambiguous` when needed (`source` marks them `?`).
- `callers` also reports overload types (`[typed: ...]`), Java/Kotlin type checks (`is`/`instanceof`/`case`), subtype override bindings (`calls bound to overrides`), and `other calls named <name>`.
- Large outputs auto-summarize (`--summary`, `--files-only`, `--max-rows N`, `--limit N`, `--all`).
- Cite `file:line`, edge type, and confidence. Missing symbol? Run `query stats` (excluded dirs like `build`/`dist`/`vendor` need `--keep-dir`).

Flags, naming rules, schema, and linker details: `reference/usage.md`, `reference/graph-schema.md`, `reference/languages.md`, `reference/linker.md`.
