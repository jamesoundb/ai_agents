---
name: bug-fix
description: >
  Use when fixing a reported bug, failing test or wrong behaviour, before changing code: a checklist
  of the report's cases, a failing test per case, then the cause fixed and each case proven.
---

# bug-fix: every reported case, proven

A fix is done only when every reported case is proven by a test that failed before the fix and passes after it, without refactoring unrelated code.

## Procedure

1. **Checklist from the report:** before reading code, write a numbered list of every required behavior: each failing variant, each "must keep working" constraint, and exact expected values. Keep this list as the definition of done.
2. **Locate the cause via `code-graph`** (call `<installed>/code-graph/scripts/run.sh` from CWD, one command per call, no `cd`; `build --root .` once if no `.ast-graph/`). Run `query source X` on the reported entry point (gives code, callers, callees in one call) and `query tests-for X` for existing tests. If the report names a working counterpart path, compare both.
3. **One failing test per checklist item** in the existing test file, using the report's example and asserting exact expected values (not just "does not raise"). Use discriminating data (multiple parents, excluded rows, boundary values) and test the form closest to what the code treats as normal (equality where it joins on equal keys, subclass where it checks base type, default value) so a wrong fix cannot pass. Run them: every bug item must fail for the reported reason; already-passing items guard "must keep working" constraints.
4. **One hypothesis explaining every failing item:** if it explains only some, keep investigating. Check sibling sites (other branches, overloads, duplicated logic, `query callers`) — a cause in two places needs two fixes.
5. **Fix the cause completely and nothing else:** no refactoring, renaming, or hardening of untouched code.
6. **Prove it:** run the checklist tests (all pass), then the changed package/module's tests once. Tick every checklist item against test output; do not run wider suites or repeat passing checks.
7. **Report** the cause (`file:line`), the fix, and one line per checklist item naming the test proving it.
