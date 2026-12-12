---
name: blast-radius
description: >
  Use before a refactor, a signature, DTO, schema or infra change, or when reviewing a diff: every
  dependent file and symbol, the relationship, and the tests to run.
allowed-tools: Bash(*/code-graph/scripts/run.sh *), Bash(*/blast-radius/../code-graph/scripts/run.sh *), Bash(git diff *), Bash(git status *), Read
---

# blast-radius: deterministic downstream impact

Call `../code-graph/scripts/run.sh` by its installed path from CWD, one command per call (no `cd`, vars, pipes, or chains).

## Procedure

1. Run `../code-graph/scripts/run.sh build --root .` only if no `.ast-graph/` exists (queries auto-refresh dirty git trees).
2. Identify targets: for a diff/branch, get files via `git diff --name-only` (or `git status`) and changed symbols via `query file PATH`.
3. Trace each target (`file`, `symbol`, Terraform `module.vpc`/`aws_vpc.this`, or K8s `ConfigMap/web-config`):
   ```bash
   ../code-graph/scripts/run.sh query trace-deps TARGET --depth 3 [--include-ambiguous] [--no-tests] [--summary] [--files-only] [--json]
   ```
   For hubs (hundreds of callers), start with `--summary` and `--files-only`.
4. List tests via `query tests-for TARGET` (lower bound — also note unannotated fixtures, untyped receivers, or DI/acceptance tests by package convention). Include dynamic-dispatch callers noted for overridden base methods.
5. Report per modified component:

   | Component modified | Immediate impact | Dependent files and blast radius |
   |---|---|---|
   | `DataDTO` (app/dto.py) | field additions/renames | 1. api/controller.py (`references`, exact) 2. services/data_service.py (`convert_to_entity`, typed) |

   Clearly distinguish **direct (hop 1)** vs **transitive (hop 2+)** dependents, cite `file:line`, relationship (`calls`, `imports`, `extends`, `implements`, `instantiates`, `references`, `uses_module`, `selects`, `depends_on`), and confidence, plus tests to run and unresolved/ambiguous leads.
6. Only after the matrix, read specific line ranges for the riskiest edges — never whole files.

## Interpreting results

- `references ... via signature`: API contract (parameter/return/field type).
- Terraform: `references -> output.X` (caller reads output), `moved.<addr>` (update on rename); module `examples/` referencing registry addresses appear with `--include-ambiguous`.
- Kubernetes: `selects` (Service/PDB selector -> workload), `references` (ConfigMap/Secret/PVC/SA/Ingress/HPA).
- "no dependents found": confirm directory coverage with `query stats` first.
