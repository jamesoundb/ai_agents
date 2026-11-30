---
name: code-graph
description: >
  Use instead of grep and reading files whenever you need who calls or uses a symbol, what it calls,
  how A reaches B, what a class contains or what a change breaks: one query on the repo's tree-
  sitter code graph.
allowed-tools: Bash(*/code-graph/scripts/run.sh *), Bash(python3 */code-graph/scripts/astgraph.py *), Read, Glob, Grep
---


# code-graph: query a map of the code, do not dump the code

Tree-sitter parses every supported file and links the symbols into a graph at `.ast-graph/graph.db`
(the only thing written into the repo; add `.ast-graph/` to `.gitignore`). Ask the graph instead of
grepping, and let one query replace the grep + read round trips: every tool call re-sends the whole
conversation, so **fewer calls** matters more than smaller output.

Engine: `scripts/run.sh` (installs tree-sitter into a private venv under `~/.cache/astgraph` on
first use, or ahead of time with `run.sh --setup`, which install.sh runs; Python 3.10+). Call it by its full path from the working directory, one command per
call, not through a shell variable, piped or chained after other commands, and never after `cd` into
a skill folder: permission rules match the literal command.

## Workflow

1. **Build once** per repo, from its root: `scripts/run.sh build --root .` (seconds on most repos;
   a TensorFlow-size repo takes ~75s, so give it a 10-minute timeout and wait rather than grep).
   Do **not** rebuild before each question or after your edits: every `query` notices a changed git
   working tree and refreshes the graph itself. Queries work from any subdirectory. If the session
   started with a "Code graph(s): being built in the background" note, skip `build`: the first query
   waits for that build. In a directory holding several repositories, each has its own graph: put
   `--root <repository>` right after `query` (`query --root api callers X`).

2. **Ask the question in one call**, several names at once where you need several symbols:

   | You need | One call |
   |---|---|
   | who calls / uses X | `query callers X` (direct callers; `--depth N` for chains) |
   | the code around each call of X (to change the callers) | `query callers X --context 3` (N lines per call site, call line marked `>`) |
   | X's code, to read or change it | `query source X` — location, callers, callees and the exact lines |
   | what X calls | `query callees X` |
   | which tests exercise X (to read or run) | `query tests-for X` |
   | members and dependents of a class | `query symbol X` (`--calls` adds each member's calls) |
   | what breaks if X changes | `query trace-deps X` (see the blast-radius skill) |
   | what is in a file and what matters | `query file PATH --no-calls --used-by` |
   | find a name | `query find NAME` (`--kind`, `--lang`, `--no-tests`) |
   | where to start in an unknown repo | `query overview --top 15 --no-tests` |
   | how A reaches B | `query path A B` |

   `symbol`, `source`, `callers` and `callees` take several names: `query source Query.build_filter
   Query.build_lookup` answers both in one call (bodies share a 150-line budget per call; a longer
   class prints its members with ranges). `--no-tests` leaves test files out of `callers`,
   `callees`, `trace-deps` and `source`.

3. **The graph's answer is the answer.** `source` already printed the code and a card or caller row
   gives exact `file:line`: do not follow a query with a Read or grep of the same code, and do not
   re-confirm a graph answer with grep or a script. Read only a range the graph gave you but did not
   print. Grep is for string literals, config keys, error messages and names the graph reports as
   unresolved, not for checking that `callers` found every call (it counts the calls it hid).

## Reading the output

- Edges carry a confidence: `exact`, `typed`, `same_file`, `package`, `import`, `unique` are facts;
  `ambiguous` means the receiver's type is unknown and only the name matched. `callers` and
  `trace-deps` hide ambiguous edges and **say how many** they hid; add `--include-ambiguous` when
  that number matters (e.g. `self.query.setup_joins(...)` style calls). `source` lists them marked `?`.
- A `callers` row on an overload names the type that picked it (`[typed: receiver c.op: Op<String>]`,
  `[typed: argument VertexFilter fits CoordinateFilter]`): that is the check a grep would make.
- `callers` of a Kotlin/Java type also lists the code that branches on it (`[references, import: type test: is Ev.Click]`,
  `instanceof T`, `case T ->`): where a `when`/`if` handles that type.
- Large results degrade to a summary by themselves (`--summary`, `--files-only`, `--max-rows N`);
  cards cap each section (`--limit N`, `--all`) and fold usage from test files into one count line.
- An override note on `callers`/`trace-deps` means callers of the base method reach this one by
  dynamic dispatch; `symbol` lists `Overrides` / `Overridden by` (`--all` for the full list).
  `callers` of a Java/Kotlin base method also lists, per override, the calls a subtype receiver binds
  to it (`calls bound to overrides`): together with the direct rows, every call of that contract.
- `callers` of a function also lists the `other calls named <name>`, by the definition each resolved
  to (other overloads, other functions, ambiguous, no repo target): with the rows, every call of the
  name in the repo, so a grep for the name adds nothing.
- Quote graph output (file:line, edge type, confidence) as evidence in your answer.
- A missing symbol: check `query stats` (file count, languages); the file may be excluded by default
  (`build`, `dist`, `vendor` ... use `--keep-dir`) or in an unsupported language.

Build options, platform notes, naming rules (`file:name`, `name@line`, Terraform and Kubernetes
addresses), what each confidence means and the Python/C++ bridge: `reference/usage.md`.
Schema, per-language coverage and linker rules: `reference/graph-schema.md`,
`reference/languages.md`, `reference/linker.md`.
