---
name: code-skeleton
description: >
  Use before reading a source file longer than ~80 lines, or when asked what is in a file or
  directory: classes, functions, signatures and exact line ranges instead of the whole file.
allowed-tools: Bash(*/code-graph/scripts/run.sh *), Bash(*/code-skeleton/../code-graph/scripts/run.sh *), Read
---

# code-skeleton: index before you read

Prints classes, functions, signatures, calls, and exact `[Lstart-Lend]` ranges at ~10% of the raw file's tokens. Call `../code-graph/scripts/run.sh` by its installed path from CWD, one command per call (no `cd`, vars, pipes, or chains).

```bash
../code-graph/scripts/run.sh skeleton FILE_OR_DIR [--include '*.py'] [--keep-dir build] [--no-calls] [--max-calls 30] [--max-imports 0]
```

## Rules

- **Small files (< ~80 lines):** prefer `Read` directly when you already know the file is short (do not invoke the engine on tiny files).
- **Unsupported files:** skip `code-skeleton` for shell/Bash scripts (`.sh`, `.bash`), extensionless scripts, and Markdown/plain-text files — use `Read` directly.
- **Elision recovery:** `calls:` caps at 8 and `imports:` at 12 (`(+N more)` + `-- elided:` naming the flag). If you need hidden entries, re-run with `--max-calls`/`--max-imports` (0 = no cap) or `query callees` rather than reading the whole file.
- **Targeted reads:** after getting `[Lstart-Lend]`, read only the needed line ranges via `Read` with `offset`/`limit`. Do not dump the whole file unless editing most of it.
- **Limits:** `parse errors (first at LN)` yields approximate ranges near that line; Helm templates (`{{`) list `kind:` only. For cross-file callers/impact, use `code-graph` / `blast-radius`.
