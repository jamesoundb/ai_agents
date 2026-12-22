#!/usr/bin/env bash
# Tests for ai-task, run against a throwaway workspace with a local bare remote. No network.
# Portable like the script itself (Linux, macOS): CI also runs it under bash 3.2 with BusyBox tools.
set -u
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TOOL="$HERE/../scripts/ai-task"
T="$(cd "$(mktemp -d)" && pwd -P)"
trap 'rm -rf "$T"' EXIT
export HOME="$T/home"; mkdir "$HOME"
git config --global user.name t; git config --global user.email t@example.invalid
D="$(date +%F)"
pass=0 fail=0
# Each check runs in a subshell so that a cd inside one cannot move the next.
ok()  { if ( eval "$2" ) >/dev/null 2>&1; then pass=$((pass + 1)); else fail=$((fail + 1)); echo "FAIL: $1"; fi; }
no()  { if ( eval "$2" ) >/dev/null 2>&1; then fail=$((fail + 1)); echo "FAIL: $1"; else pass=$((pass + 1)); fi; }

git init -q --bare -b main "$T/demo.git"
git clone -q "$T/demo.git" "$T/seed" 2>/dev/null
# The repository carries an old-layout .github/instructions.md, which ai-task must not pick up.
mkdir "$T/seed/.github"; echo 'OLD-LAYOUT-NOTES' > "$T/seed/.github/instructions.md"
git -C "$T/seed" add .github; git -C "$T/seed" commit -q -m first
git -C "$T/seed" push -q origin HEAD:main

W="$T/any-name"; mkdir -p "$W" "$T/outside"
git clone -q "$T/demo.git" "$W/demo"       # a clone that predates the workspace
git -C "$W/demo" remote set-head origin -a >/dev/null

# macOS ships bash 3.2 and BSD sed: none of these GNU-only forms may come back (comments excepted).
no "the script uses no GNU-only commands" "grep -v '^[[:space:]]*#' '$TOOL' | grep -E 'sed -i|readlink -f|mapfile|readarray|\\\\\\+'"
no "every array expansion survives an empty array under bash 3.2" "grep -v '^[[:space:]]*#' '$TOOL' | grep -E '[^+]\"\\\$\\{[A-Za-z_]+\\[@\\]\\}\"'"

no "commands outside a workspace fail" "cd '$T/outside' && '$TOOL' status"
ok "init" "cd '$W' && '$TOOL' init"
ok "init places the workspace copy" "test -x '$W/.ai/bin/ai-task'"
ok "init creates the docs directory" "test -d '$W/.ai/docs'"
# Antigravity and Gemini CLI load GEMINI.md from the session directory up: a session at the root sees
# the docs rule before any task exists, when Antigravity writes its first plan. Pi and Codex load
# AGENTS.md, so init links AGENTS.md -> GEMINI.md unless the user already has one.
ok "init writes the root GEMINI.md with the docs rule" "grep -q '\.ai/docs/<id>/' '$W/GEMINI.md' && grep -q 'brain/<conversation-id>' '$W/GEMINI.md'"
ok "init links root AGENTS.md to GEMINI.md" "test -L '$W/AGENTS.md' && [ \"\$(readlink '$W/AGENTS.md')\" = GEMINI.md ] && grep -q '\.ai/docs/<id>/' '$W/AGENTS.md'"
echo 'MY OWN RULES' > "$T/own-gemini"; mkdir "$T/own"; cp "$T/own-gemini" "$T/own/GEMINI.md"
ok "init keeps a GEMINI.md the user wrote" "cd '$T/own' && '$TOOL' init && cmp -s '$T/own-gemini' '$T/own/GEMINI.md'"
echo 'MY OWN AGENTS' > "$T/own-agents"; mkdir "$T/own-ag"; cp "$T/own-agents" "$T/own-ag/AGENTS.md"
ok "init keeps an AGENTS.md the user wrote" "cd '$T/own-ag' && '$TOOL' init && test ! -L '$T/own-ag/AGENTS.md' && cmp -s '$T/own-agents' '$T/own-ag/AGENTS.md'"
ok "the copy runs on its own" "cd '$W' && .ai/bin/ai-task status"
ok "the git identity reaches the clone (sandboxes replace HOME)" "[ \"\$(git -C '$W/demo' config --local user.email)\" = t@example.invalid ]"
ok "init can be rerun" "cd '$W' && .ai/bin/ai-task init"
ok "rerun keeps AGENTS.md linked to GEMINI.md" "test -L '$W/AGENTS.md' && [ \"\$(readlink '$W/AGENTS.md')\" = GEMINI.md ]"
mkdir "$W/sub"
no "nested init is refused" "cd '$W/sub' && '$TOOL' init"
rmdir "$W/sub"
no "init inside a checkout is refused" "cd '$W/demo' && '$TOOL' init"
ok "AI_WORKSPACE selects the workspace" "cd '$T/outside' && AI_WORKSPACE='$W' '$TOOL' status"

cd "$W" || exit 1
A=.ai/bin/ai-task
printf '# My problem\n\nDetails.\n' > .ai/instructions/first.md
sum="$(cksum < .ai/instructions/first.md)"
ok "a draft is listed as not started" "$A status | grep -q 'not started: first'"
ok "start with repo" "$A start first demo"
L=".ai/ai_work_logs/$D-first.md"
ok "the problem file is left unchanged" "[ '$sum' = \"\$(cksum < .ai/instructions/first.md)\" ]"
ok "the title comes from the problem file" "grep -q '^title: \"My problem\"' $L"
ok "the worktree is on the feature branch" "[ \"\$(git -C .tasks/$D-first/demo branch --show-current)\" = feature/first ]"
no "the new branch has no upstream" "git -C .tasks/$D-first/demo rev-parse --abbrev-ref '@{u}'"
ok "the clone stays on main" "[ \"\$(git -C demo branch --show-current)\" = main ]"
# A task checkout is a worktree of the root clone, never a second clone: .git is a pointer file.
ok "the task checkout is a worktree, not a clone" "test -f .tasks/$D-first/demo/.git && grep -q '^gitdir: .*/demo/.git/worktrees/' .tasks/$D-first/demo/.git"
# Docs live in the workspace: harnesses (Antigravity) otherwise default to their own artifact directory.
ok "start creates the task's docs directory" "test -d .ai/docs/$D-first"
ok "start names the docs directory" "$A start first | grep -q 'docs: *.*/\.ai/docs/$D-first/'"
ok "the task context names the docs directory" "grep -q 'Docs.*/\.ai/docs/$D-first/' .tasks/$D-first/CLAUDE.md"
ok "the task context forbids a tool's artifact directory" "grep -q 'Never write them to a tool.s own artifact or conversation directory' .tasks/$D-first/CLAUDE.md"
echo plan > ".ai/docs/$D-first/plan.md"
ok "the reference file exists" "test -f .ai/instructions/reference/demo.md"
no "a repo's .github/instructions.md is not copied" "grep -q OLD-LAYOUT-NOTES .ai/instructions/reference/demo.md"
ok "the reference starts as the plain stub" "grep -q '^Living reference' .ai/instructions/reference/demo.md"
ok "discovery works inside a worktree" "cd .tasks/$D-first/demo && '$TOOL' status"
# BSD wc pads its counts ("       0"), which broke this line and the unpushed check in close.
# The branch column is 30 wide plus one space: exactly 18 spaces after feature/first.
ok "status counts are plain numbers" "$A status | grep -qE 'feature/first {18}0 changed, 0 unpushed'"

no "an empty worklog blocks close" "$A close first"
ok "note adds an entry" "$A note first 'found the cause'"
ok "note stamps the real date" "grep -q \"^## $D \" $L"
no "note on an unknown task fails" "$A note nope text"

echo x > ".tasks/$D-first/demo/f"
no "uncommitted work blocks close" "$A close first"
ok "a refused close does not archive" "test -f .ai/instructions/first.md"
git -C ".tasks/$D-first/demo" add f; git -C ".tasks/$D-first/demo" commit -q -m work
no "unpushed work blocks close" "$A close first"
git -C ".tasks/$D-first/demo" push -q -u origin feature/first
chmod 640 "$L"
ok "pushed work closes, from inside the task" "cd .tasks/$D-first/demo && '$TOOL' close first"
ok "rewriting the log's fields keeps its permissions" "ls -l $L | grep -q '^-rw-r-----'"
ok "the problem file is archived" "test -f .ai/instructions/archive/$D-first.md"
ok "the task's docs survive close and are tracked" "git -C .ai ls-files --error-unmatch docs/$D-first/plan.md"
ok "the log points at the archive" "grep -q '^instructions: .ai/instructions/archive/' $L"
ok "the log is marked done" "grep -q '^status: done' $L"
no "the local branch is gone once pushed" "git -C demo rev-parse --verify -q feature/first"
ok "the index shows it" "grep -q 'done.*$D-first' .ai/ai_work_logs/INDEX.md"
printf '# again\n' > .ai/instructions/first.md
no "a closed slug is not reused the same day" "$A start first"
rm .ai/instructions/first.md

ok "start with no repos" "$A start solo --title 'No repos'"
ok "no branch is recorded" "grep -q '^branch: *$' .ai/ai_work_logs/$D-solo.md"
ok "a stub problem file is created" "test -s .ai/instructions/solo.md"
# Sessions run .ai/bin/ai-task by its path (sandboxes may lack the PATH entry), with the real slug.
ok "a task with no repos names the exact command that adds one" "grep -q '/\.ai/bin/ai-task start solo <repo>' .tasks/$D-solo/CLAUDE.md"
ok "a task with no repos has a docs directory too" "test -d .ai/docs/$D-solo && grep -q 'Docs.*/\.ai/docs/$D-solo/' .tasks/$D-solo/CLAUDE.md"
# A resumed session has only the files: an empty log makes start ask for the request verbatim and a plan note.
ok "start on an empty worklog asks for the verbatim request" "$A start solo | grep -q 'word for word'"
ok "start on an empty worklog asks for a plan note" "$A start solo | grep -q 'ai-task note solo \"plan:'"
ok "note" "$A note solo 'plan: one part'"
no "start on a worklog with entries does not repeat it" "$A start solo | grep -q 'word for word'"
# Before "done", a fresh reviewer checks the change against the problem file: start and the task context say so.
ok "start names the requirements review" "$A start solo | grep -q 'task-reviewer.*\.ai/instructions/solo.md'"
ok "the task context names the requirements review" "grep -q 'task-reviewer.*\.ai/instructions/solo.md' .tasks/$D-solo/CLAUDE.md"
ok "a repo can be added" "$A start solo demo"
ok "the branch is recorded once a repo is added" "grep -q '^branch: feature/solo' .ai/ai_work_logs/$D-solo.md"
echo x > ".tasks/$D-solo/demo/g"
echo x > ".tasks/$D-solo/stray.txt"        # not created by ai-task: kept, and named in the output
ok "--force closes and names a stray file" "$A close solo --force 2>&1 | grep -q 'left in place.*stray.txt'"
ok "the stray file is kept" "test -f .tasks/$D-solo/stray.txt"
ok "list finds tasks by repo" "$A list demo | grep -q $D-solo"
# Same date, so name order decides: solo sorts after first and must be listed above it.
ok "the index lists newest first" "[ \"\$(grep -oE '\\[$D-(first|solo)\\]' .ai/ai_work_logs/INDEX.md | tr -d '\\n')\" = '[$D-solo][$D-first]' ]"
ok "the tracking repository is clean" "[ -z \"\$(git -C .ai status --short)\" ]"
ok "sync with no names visits every clone" "$A sync | grep -q '^ai-task: demo:'"

# A title is front matter: ": " (a nested mapping), " #" (a comment), quotes and backslashes must
# survive as one YAML string, and every reader must show it unquoted. Expected lines live in files
# so that grep -F compares them literally, with no shell quoting in between.
printf '# Probe: a "quoted" \\ path #1\n' > .ai/instructions/colon.md
printf '%s\n' 'title: "Probe: a \"quoted\" \\ path #1"' > "$T/want-yaml"
printf '%s\n' "# Task $D-colon: Probe: a \"quoted\" \\ path #1" > "$T/want-context"
printf '%s\n' '| Probe: a "quoted" \ path #1 |' > "$T/want-index"
# A log written before titles were quoted must still read back as it is.
printf -- '---\nid: %s-old\ntitle: Old style\nstatus: done\nrepos: []\n---\n' "$D" > ".ai/ai_work_logs/$D-old.md"
ok "start with a title full of YAML syntax" "$A start colon"
ok "the title is written as a double-quoted YAML string" "grep -qxF -f '$T/want-yaml' .ai/ai_work_logs/$D-colon.md"
ok "the task context shows the plain title" "grep -qxF -f '$T/want-context' .tasks/$D-colon/CLAUDE.md"
ok "a quoted-title task closes" "$A close colon --force"
ok "the index shows the plain title" "grep -qF -f '$T/want-index' .ai/ai_work_logs/INDEX.md"
ok "the index reads an old unquoted title" "grep -qF '| Old style |' .ai/ai_work_logs/INDEX.md"

# install.sh links the script into ~/.local/bin; init through that link must copy the script itself.
mkdir -p "$T/bin" "$T/linked"
ln -s "$TOOL" "$T/bin/ai-task"
ok "init through a PATH link" "cd '$T/linked' && PATH='$T/bin:$PATH' ai-task init"
ok "the workspace copy is the script, not a link" "test -f '$T/linked/.ai/bin/ai-task' && test ! -L '$T/linked/.ai/bin/ai-task' && cmp -s '$TOOL' '$T/linked/.ai/bin/ai-task'"
ok "init copies pi-review alongside ai-task" "test -x '$W/.ai/bin/pi-review' && test -x '$T/linked/.ai/bin/pi-review' && test ! -L '$T/linked/.ai/bin/pi-review'"

# pi-review: headless read-only Pi task-reviewer helper (verified with a mock PI_BIN).
cat > "$T/mock-pi" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "$@"
EOF
chmod +x "$T/mock-pi"
printf '# Review check\n\nRequirement 1.\n' > "$W/.ai/instructions/rev.md"
ok "start task for pi-review test" "cd '$W' && .ai/bin/ai-task start rev demo"
ok "pi-review invokes pi read-only with instructions and checkout" \
  "cd '$W' && out=\$(PI_BIN='$T/mock-pi' .ai/bin/pi-review rev -- --model test-m) && printf '%s\n' \"\$out\" | grep -qx -- '--no-session' && printf '%s\n' \"\$out\" | grep -qx -- '--no-extensions' && printf '%s\n' \"\$out\" | grep -qx -- 'read,bash' && printf '%s\n' \"\$out\" | grep -qx -- 'test-m' && printf '%s\n' \"\$out\" | grep -q '\.ai/instructions/rev\.md' && printf '%s\n' \"\$out\" | grep -q '\.tasks/$D-rev/demo'"
mkdir -p "$W/.ai/instructions/archive" "$W/.ai/docs/2026-01-02-archived"
printf '# Archived req\n' > "$W/.ai/instructions/archive/2026-01-02-archived.md"
ok "pi-review resolves archived task by ID" \
  "cd '$W' && out=\$(PI_BIN='$T/mock-pi' .ai/bin/pi-review 2026-01-02-archived) && printf '%s\n' \"\$out\" | grep -q '\.ai/instructions/archive/2026-01-02-archived\.md' && printf '%s\n' \"\$out\" | grep -q '\.ai/docs/2026-01-02-archived'"
ok "pi-review resolves archived task by slug" \
  "cd '$W' && out=\$(PI_BIN='$T/mock-pi' .ai/bin/pi-review archived) && printf '%s\n' \"\$out\" | grep -q '\.ai/instructions/archive/2026-01-02-archived\.md' && printf '%s\n' \"\$out\" | grep -q '\.ai/docs/2026-01-02-archived'"
no "pi-review fails on missing instructions" "cd '$W' && PI_BIN='$T/mock-pi' .ai/bin/pi-review nonexistent"
no "pi-review rejects directory as PI_BIN" "cd '$W' && PI_BIN='$T' .ai/bin/pi-review rev"
no "pi-review fails outside a workspace" "cd '$T/outside' && PI_BIN='$T/mock-pi' '$HERE/../scripts/pi-review' rev"
ok "pi-review uses no GNU-only commands" "! grep -v '^[[:space:]]*#' '$HERE/../scripts/pi-review' | grep -E 'sed -i|readlink -f|mapfile|readarray|\\\\\\+'"

# ---- status all open / closed & explain -----------------------------------------------------------
# Create a nested tree of workspaces under HOME (up/down/sibling) plus a closed-only workspace.
S="$HOME/scan"
W_UP="$S/ws-up"
W_CHILD="$S/parent/child-ws"
W_SIB="$S/ws-sib"
W_EMPTY="$T/empty-search"
mkdir -p "$W_UP/sub/deep" "$S/parent" "$W_CHILD" "$W_SIB" "$W_EMPTY"
ok "init ws-up" "cd '$W_UP' && '$TOOL' init"
ok "init child-ws" "cd '$W_CHILD' && '$TOOL' init"
ok "init ws-sib" "cd '$W_SIB' && '$TOOL' init"

# Populate ws-up with one open task (with long instructions and 6 notes) and one closed task.
printf '# Up open task\n\nLine 1 of problem.\nLine 2 of problem.\nLine 3\nLine 4\nLine 5\nLine 6\nLine 7\nLine 8\nLine 9\nLine 10\nLine 11\nLine 12\nLine 13 should truncate\n' > "$W_UP/.ai/instructions/up-open.md"
ok "start up-open in ws-up" "cd '$W_UP' && .ai/bin/ai-task start up-open"
ok "add 6 notes to up-open" "cd '$W_UP' && .ai/bin/ai-task note up-open 'plan: first entry' && .ai/bin/ai-task note up-open 'step 2' && .ai/bin/ai-task note up-open 'step 3' && .ai/bin/ai-task note up-open 'step 4' && .ai/bin/ai-task note up-open 'step 5' && .ai/bin/ai-task note up-open 'final entry 6'"

printf '# Up closed task\n\nClosed problem summary.\n' > "$W_UP/.ai/instructions/up-closed.md"
ok "start and close up-closed in ws-up" "cd '$W_UP' && .ai/bin/ai-task start up-closed && .ai/bin/ai-task note up-closed 'finished work' && .ai/bin/ai-task close up-closed"

# Populate child-ws with one open task and one draft.
printf '# Child open task\n\nChild task details.\n' > "$W_CHILD/.ai/instructions/child-open.md"
ok "start child-open in child-ws" "cd '$W_CHILD' && .ai/bin/ai-task start child-open && .ai/bin/ai-task note child-open 'started child'"
printf '# Unstarted draft\n\nDraft problem details.\n' > "$W_CHILD/.ai/instructions/draft-only.md"

# Populate ws-sib with a closed task and a duplicate-slug open task (shared with ws-up).
printf '# Sib closed task\n\nSibling closed details.\n' > "$W_SIB/.ai/instructions/sib-closed.md"
ok "start and close sib-closed in ws-sib" "cd '$W_SIB' && .ai/bin/ai-task start sib-closed && .ai/bin/ai-task note sib-closed 'done sib' && .ai/bin/ai-task close sib-closed"
printf '# Shared slug\n\nIn ws-sib.\n' > "$W_SIB/.ai/instructions/shared-slug.md"
printf '# Shared slug\n\nIn ws-up.\n' > "$W_UP/.ai/instructions/shared-slug.md"
ok "start shared-slug in both ws-up and ws-sib" "cd '$W_UP' && .ai/bin/ai-task start shared-slug && cd '$W_SIB' && .ai/bin/ai-task start shared-slug"

# status all open: run from outside a workspace ($S/parent) — finds ws-up (sibling/HOME), child-ws (down), and ws-sib (HOME).
ok "status all open works outside a workspace and finds open tasks" \
  "cd '$S/parent' && out=\$('$TOOL' status all open) && printf '%s\n' \"\$out\" | grep -q '$W_UP' && printf '%s\n' \"\$out\" | grep -q '$D-up-open' && printf '%s\n' \"\$out\" | grep -q '$W_CHILD' && printf '%s\n' \"\$out\" | grep -q '$D-child-open'"
no "status all open excludes closed tasks" \
  "cd '$S/parent' && '$TOOL' status all open | grep -q '$D-up-closed'"
# Walking UP from deep inside ws-up (outside HOME via T/outside-tree)
W_OUT="$T/outside-tree"
mkdir -p "$W_OUT/a/b/c"
ok "init outside-tree workspace" "cd '$W_OUT' && '$TOOL' init && .ai/bin/ai-task start out-task --title 'Outside open'"
ok "status all open walks upward from nested subdirectory outside HOME" \
  "cd '$W_OUT/a/b/c' && '$TOOL' status all open | grep -q '$D-out-task'"
ok "status all open reports none when search root has no open tasks" \
  "AI_TASK_SEARCH_ROOT='$W_EMPTY' '$TOOL' status all open | grep -q 'no open tasks found'"

# status all closed: finds closed tasks across workspaces and excludes open tasks.
ok "status all closed finds closed tasks across workspaces" \
  "cd '$T/outside' && out=\$('$TOOL' status all closed) && printf '%s\n' \"\$out\" | grep -q '$D-up-closed' && printf '%s\n' \"\$out\" | grep -q 'Up closed task' && printf '%s\n' \"\$out\" | grep -q '$D-sib-closed'"
no "status all closed excludes open tasks" \
  "cd '$T/outside' && '$TOOL' status all closed | grep -q '$D-up-open'"
ok "status all closed reports none when search root has no closed tasks" \
  "AI_TASK_SEARCH_ROOT='$W_EMPTY' '$TOOL' status all closed | grep -q 'no closed tasks found'"

# status all (both) and invalid status args
ok "status all shows both open and closed sections" \
  "cd '$T/outside' && out=\$('$TOOL' status all) && printf '%s\n' \"\$out\" | grep -q 'Open tasks:' && printf '%s\n' \"\$out\" | grep -q 'Closed tasks:' && printf '%s\n' \"\$out\" | grep -q '$D-up-open' && printf '%s\n' \"\$out\" | grep -q '$D-up-closed'"
no "status rejects unknown subcommand" "cd '$W' && $A status bogus"
no "status all rejects unknown filter" "cd '$W' && $A status all bogus"
no "status all rejects extra arguments" "cd '$W' && $A status all open extra"

# explain: open task (with truncation and >5 worklog entries), closed task by id & slug, draft, cross-workspace, ambiguous, missing.
ok "explain summarizes open task with instructions truncation and condensed worklog" \
  "cd '$W_UP' && out=\$(.ai/bin/ai-task explain up-open) && printf '%s\n' \"\$out\" | grep -q 'Task:      $D-up-open' && printf '%s\n' \"\$out\" | grep -q 'Title:     Up open task' && printf '%s\n' \"\$out\" | grep -q 'Line 1 of problem.' && printf '%s\n' \"\$out\" | grep -q 'truncated' && printf '%s\n' \"\$out\" | grep -q 'plan: first entry' && printf '%s\n' \"\$out\" | grep -q '2 earlier entries omitted' && printf '%s\n' \"\$out\" | grep -q 'final entry 6'"
ok "explain summarizes closed task by id from archive" \
  "cd '$W_UP' && out=\$(.ai/bin/ai-task explain $D-up-closed) && printf '%s\n' \"\$out\" | grep -q 'Status:    done' && printf '%s\n' \"\$out\" | grep -q 'Closed problem summary.' && printf '%s\n' \"\$out\" | grep -q 'finished work'"
ok "explain summarizes closed task by slug" \
  "cd '$W_UP' && out=\$(.ai/bin/ai-task explain up-closed) && printf '%s\n' \"\$out\" | grep -q 'Task:      $D-up-closed' && printf '%s\n' \"\$out\" | grep -q 'Closed problem summary.'"
ok "explain summarizes unstarted draft" \
  "cd '$W_CHILD' && out=\$(.ai/bin/ai-task explain draft-only) && printf '%s\n' \"\$out\" | grep -q 'Status:    not started' && printf '%s\n' \"\$out\" | grep -q 'Draft problem details.'"
ok "explain resolves unique task across workspaces when run outside a workspace" \
  "cd '$T/outside' && out=\$('$TOOL' explain child-open) && printf '%s\n' \"\$out\" | grep -q 'Workspace: $W_CHILD' && printf '%s\n' \"\$out\" | grep -q 'Child task details.' && printf '%s\n' \"\$out\" | grep -q 'started child'"
no "explain errors on ambiguous slug across multiple workspaces when outside both" \
  "cd '$T/outside' && '$TOOL' explain shared-slug"
no "explain errors on missing task" "cd '$W_UP' && .ai/bin/ai-task explain does-not-exist"
no "explain errors with no arguments" "cd '$W_UP' && .ai/bin/ai-task explain"

# ---- workspace registry, --rescan, multi-dir AI_TASK_SEARCH_ROOT, and config file -----------------
REG_FILE="$HOME/.config/ai-task/workspaces"
ok "init and use_workspace auto-register workspaces in registry" \
  "test -f '$REG_FILE' && grep -qxF '$W_UP' '$REG_FILE' && grep -qxF '$W_CHILD' '$REG_FILE' && grep -qxF '$W_SIB' '$REG_FILE'"

# Create a workspace under HOME WITHOUT running init/status through the real registry (manually via AI_TASK_REGISTRY=/dev/null),
# so it exists on disk under HOME but is NOT in the registry.
W_UNREG="$HOME/scan/ws-unreg"
mkdir -p "$W_UNREG"
ok "create unregistered workspace under HOME" \
  "cd '$W_UNREG' && AI_TASK_REGISTRY='$T/throwaway-reg' '$TOOL' init && AI_TASK_REGISTRY='$T/throwaway-reg' .ai/bin/ai-task start hidden-task --title 'Hidden until rescan'"
no "status all uses registry without scanning HOME (unregistered workspace not shown)" \
  "cd '$T/outside' && '$TOOL' status all open | grep -q '$D-hidden-task'"
ok "status all --rescan discovers unregistered workspace and updates registry" \
  "cd '$T/outside' && out=\$('$TOOL' status all open --rescan) && printf '%s\n' \"\$out\" | grep -q '$D-hidden-task' && grep -qxF '$W_UNREG' '$REG_FILE'"
ok "subsequent status all sees newly registered workspace without --rescan" \
  "cd '$T/outside' && '$TOOL' status all open | grep -q '$D-hidden-task'"
ok "AI_TASK_RESCAN=1 triggers rescan" \
  "cd '$T/outside' && AI_TASK_RESCAN=1 '$TOOL' status all open | grep -q '$D-hidden-task'"
ok "status all accepts --rescan before filter" \
  "cd '$T/outside' && '$TOOL' status all --rescan closed | grep -q '$D-up-closed'"

# Stale registry pruning: add a nonexistent path, run status all, verify it is pruned.
printf '%s\n' "$T/deleted-workspace" >> "$REG_FILE"
ok "stale registry entry is pruned on status all" \
  "cd '$T/outside' && '$TOOL' status all open >/dev/null && ! grep -qxF '$T/deleted-workspace' '$REG_FILE' && grep -qxF '$W_UP' '$REG_FILE'"

# Colon-separated multi-directory AI_TASK_SEARCH_ROOT
W_MULTI_A="$T/multi-a/ws-a"
W_MULTI_B="$T/multi-b/ws-b"
mkdir -p "$W_MULTI_A" "$W_MULTI_B"
ok "init two workspaces in separate search roots" \
  "cd '$W_MULTI_A' && AI_TASK_REGISTRY='$T/throwaway-reg' '$TOOL' init && AI_TASK_REGISTRY='$T/throwaway-reg' .ai/bin/ai-task start task-a --title 'Task A' && cd '$W_MULTI_B' && AI_TASK_REGISTRY='$T/throwaway-reg' '$TOOL' init && AI_TASK_REGISTRY='$T/throwaway-reg' .ai/bin/ai-task start task-b --title 'Task B'"
ok "colon-separated AI_TASK_SEARCH_ROOT scans all listed roots and skips HOME" \
  "cd '$T/outside' && out=\$(AI_TASK_SEARCH_ROOT='$T/multi-a:$T/multi-b' '$TOOL' status all open) && printf '%s\n' \"\$out\" | grep -q '$D-task-a' && printf '%s\n' \"\$out\" | grep -q '$D-task-b' && ! printf '%s\n' \"\$out\" | grep -q '$D-up-open'"

# Persistent ~/.config/ai-task/config with tilde expansion and quotes
CFG_HOME="$T/cfg-home"
mkdir -p "$CFG_HOME/.config/ai-task" "$CFG_HOME/work-a/ws1" "$CFG_HOME/work-b/ws2" "$CFG_HOME/ignored/ws3"
ok "init workspaces for config file test" \
  "HOME='$CFG_HOME' bash -c 'cd \"$CFG_HOME/work-a/ws1\" && \"$TOOL\" init && .ai/bin/ai-task start cfg-one --title \"Cfg One\" && cd \"$CFG_HOME/work-b/ws2\" && \"$TOOL\" init && .ai/bin/ai-task start cfg-two --title \"Cfg Two\" && cd \"$CFG_HOME/ignored/ws3\" && \"$TOOL\" init && .ai/bin/ai-task start cfg-three --title \"Cfg Three\"'"
printf '# persistent config\nAI_TASK_SEARCH_ROOT="~/work-a:~/work-b"\n' > "$CFG_HOME/.config/ai-task/config"
ok "config file AI_TASK_SEARCH_ROOT expands ~ and limits discovery" \
  "cd '$T/outside' && out=\$(HOME='$CFG_HOME' '$TOOL' status all open) && printf '%s\n' \"\$out\" | grep -q '$D-cfg-one' && printf '%s\n' \"\$out\" | grep -q '$D-cfg-two' && ! printf '%s\n' \"\$out\" | grep -q '$D-cfg-three'"
ok "explicit env AI_TASK_SEARCH_ROOT overrides config file" \
  "cd '$T/outside' && out=\$(HOME='$CFG_HOME' AI_TASK_SEARCH_ROOT='$CFG_HOME/ignored' '$TOOL' status all open) && printf '%s\n' \"\$out\" | grep -q '$D-cfg-three' && ! printf '%s\n' \"\$out\" | grep -q '$D-cfg-one'"

# ---- reopen ---------------------------------------------------------------------------------------
ok "usage mentions reopen" "'$TOOL' | grep -q 'ai-task reopen'"
no "reopen errors with no arguments" "cd '$W' && $A reopen"
ok "reopen errors clearly on unknown task" "cd '$W' && ! $A reopen does-not-exist 2>/dev/null && $A reopen does-not-exist 2>&1 | grep -q \"no closed task 'does-not-exist'\""
ok "reopen rejects already-open task" "cd '$W' && ! $A reopen rev 2>/dev/null && $A reopen rev 2>&1 | grep -q 'already open'"
ok "reopen rejects already-open task by id" "cd '$W' && ! $A reopen $D-rev 2>/dev/null && $A reopen $D-rev 2>&1 | grep -q 'already open'"

# Conflict check: existing different instructions file refuses cleanly without mutating state
printf '# Different instructions\n' > "$W/.ai/instructions/first.md"
ok "reopen refuses when instructions file exists and differs" \
  "cd '$W' && ! $A reopen first 2>/dev/null && $A reopen first 2>&1 | grep -q 'already exists and differs' && grep -q '^status: done' '$W/.ai/ai_work_logs/$D-first.md' && test ! -f '$W/.tasks/$D-first/CLAUDE.md'"
rm -f "$W/.ai/instructions/first.md"

# Reopen closed task 'first' by slug (local branch was deleted on close; origin/feature/first exists)
ok "reopen closed task by slug" "cd '$W' && $A reopen first"
ok "reopen restores archived instructions" "test -f '$W/.ai/instructions/first.md' && test ! -e '$W/.ai/instructions/archive/$D-first.md'"
ok "reopen updates worklog front matter to open and clears closed date" \
  "grep -q '^status: open' '$W/.ai/ai_work_logs/$D-first.md' && grep -q '^closed:$' '$W/.ai/ai_work_logs/$D-first.md' && grep -q '^instructions: .ai/instructions/first.md$' '$W/.ai/ai_work_logs/$D-first.md'"
ok "reopen appends timestamped reopened note" \
  "grep -q '^reopened$' '$W/.ai/ai_work_logs/$D-first.md' && cd '$W' && $A explain first | grep -q 'reopened'"
ok "reopen updates INDEX.md to open" "grep -q '| open | \[$D-first\]' '$W/.ai/ai_work_logs/INDEX.md'"
ok "reopen recreates worktree on feature/first from origin with previous commits" \
  "test -f '$W/.tasks/$D-first/demo/.git' && [ \"\$(git -C '$W/.tasks/$D-first/demo' branch --show-current)\" = feature/first ] && test -f '$W/.tasks/$D-first/demo/f'"
ok "reopen regenerates task CLAUDE.md and GEMINI.md" \
  "test -f '$W/.tasks/$D-first/CLAUDE.md' && test -L '$W/.tasks/$D-first/GEMINI.md' && grep -q '\.ai/instructions/first\.md' '$W/.tasks/$D-first/CLAUDE.md'"
ok "reopen task appears in status" "cd '$W' && $A status | grep -q '^$D-first$'"
ok "reopened task can be closed again" "cd '$W' && $A close first"
ok "re-closed task is marked done again" "grep -q '^status: done' '$W/.ai/ai_work_logs/$D-first.md' && test -f '$W/.ai/instructions/archive/$D-first.md'"

# Reopen by full ID when both local and remote feature branches were deleted (creates from default branch)
git --git-dir="$T/demo.git" branch -D feature/first >/dev/null 2>&1
ok "reopen by full id recreates branch from default branch when deleted on remote" \
  "cd '$W' && $A reopen $D-first && [ \"\$(git -C '$W/.tasks/$D-first/demo' branch --show-current)\" = feature/first ] && ! git -C '$W/.tasks/$D-first/demo' rev-parse --abbrev-ref '@{u}' >/dev/null 2>&1"
ok "re-close after recreating branch from default" "cd '$W' && $A close $D-first"

# Reopen when local branch still exists (force-closed task 'solo' kept its local branch)
ok "reopen reuses surviving local branch" \
  "cd '$W' && $A reopen solo && [ \"\$(git -C '$W/.tasks/$D-solo/demo' branch --show-current)\" = feature/solo ]"
ok "close reopened solo with --force" "cd '$W' && $A close solo --force"

# Ambiguous closed slug across multiple dates requires full task ID
printf -- '---\nid: 2025-01-01-dup\ntitle: "Dup one"\nstatus: done\ncreated: 2025-01-01 10:00 UTC\nclosed: 2025-01-01 11:00 UTC\ninstructions: .ai/instructions/archive/2025-01-01-dup.md\nbranch:\nrepos: []\n---\n# Dup one\n\n## 2025-01-01 10:30 UTC\n\ndone\n\n' > "$W/.ai/ai_work_logs/2025-01-01-dup.md"
printf -- '---\nid: 2025-01-02-dup\ntitle: "Dup two"\nstatus: done\ncreated: 2025-01-02 10:00 UTC\nclosed: 2025-01-02 11:00 UTC\ninstructions: .ai/instructions/archive/2025-01-02-dup.md\nbranch:\nrepos: []\n---\n# Dup two\n\n## 2025-01-02 10:30 UTC\n\ndone\n\n' > "$W/.ai/ai_work_logs/2025-01-02-dup.md"
printf '# Dup one\n' > "$W/.ai/instructions/archive/2025-01-01-dup.md"
printf '# Dup two\n' > "$W/.ai/instructions/archive/2025-01-02-dup.md"
ok "reopen rejects ambiguous closed slug and asks for full id" \
  "cd '$W' && ! $A reopen dup 2>/dev/null && $A reopen dup 2>&1 | grep -q 'multiple closed tasks match'"
ok "reopen succeeds with full id for ambiguous slug" \
  "cd '$W' && $A reopen 2025-01-01-dup && grep -q '^status: open' '$W/.ai/ai_work_logs/2025-01-01-dup.md' && test -f '$W/.ai/instructions/dup.md'"
ok "reopen rejects second task when same slug is already open" \
  "cd '$W' && ! $A reopen 2025-01-02-dup 2>/dev/null && $A reopen 2025-01-02-dup 2>&1 | grep -q 'already open with slug'"
ok "close reopened ambiguous task" "cd '$W' && $A close 2025-01-01-dup"

# Reopen with a missing repo clone skips worktree cleanly instead of failing
printf -- '---\nid: 2025-01-03-missing-repo\ntitle: "Missing repo"\nstatus: closed\ncreated: 2025-01-03 10:00 UTC\nclosed: 2025-01-03 11:00 UTC\ninstructions: .ai/instructions/archive/2025-01-03-missing-repo.md\nbranch: feature/missing-repo\nrepos: [ghost-repo]\n---\n# Missing repo\n\n## 2025-01-03 10:30 UTC\n\ndone\n\n' > "$W/.ai/ai_work_logs/2025-01-03-missing-repo.md"
ok "reopen handles status: closed and missing repo clone gracefully" \
  "cd '$W' && out=\$($A reopen 2025-01-03-missing-repo) && printf '%s\n' \"\$out\" | grep -q 'ghost-repo: clone not found' && grep -q '^status: open' '$W/.ai/ai_work_logs/2025-01-03-missing-repo.md' && test -f '$W/.tasks/2025-01-03-missing-repo/CLAUDE.md'"
ok "close reopened missing-repo task" "cd '$W' && $A close 2025-01-03-missing-repo"

# ---- install-dashboard.sh -------------------------------------------------------------------------
DASH_INST="$HERE/../scripts/install-dashboard.sh"
no "install-dashboard.sh uses no GNU-only commands" "grep -v '^[[:space:]]*#' '$DASH_INST' | grep -E 'sed -i|readlink -f|mapfile|readarray|\\\\\\+'"
no "install-dashboard.sh array expansions survive bash 3.2" "grep -v '^[[:space:]]*#' '$DASH_INST' | grep -E '[^+]\"\\\$\\{[A-Za-z_]+\\[@\\]\\}\"'"
ok "install-dashboard.sh --help prints usage" "'$DASH_INST' --help | grep -q -- '--from DIR'"
no "install-dashboard.sh rejects unknown option" "'$DASH_INST' --bogus-flag"
no "install-dashboard.sh rejects missing --from dir" "'$DASH_INST' --from '$T/no-such-dir'"

# Build a mock local checkout (prebuilt executable + launcher + icons) so tests work without Go/network.
MOCK_DASH="$T/mock-dashboard"
mkdir -p "$MOCK_DASH/assets"
printf '#!/usr/bin/env sh\necho "mock ai-task-dashboard"\n' > "$MOCK_DASH/ai-task-dashboard"
chmod +x "$MOCK_DASH/ai-task-dashboard"
printf '#!/usr/bin/env sh\necho "mock launcher"\n' > "$MOCK_DASH/ai-task-dashboard-launch.sh"
chmod +x "$MOCK_DASH/ai-task-dashboard-launch.sh"
printf '<svg xmlns="http://www.w3.org/2000/svg"></svg>\n' > "$MOCK_DASH/assets/ai-task-dashboard.svg"
printf 'PNG256' > "$MOCK_DASH/assets/ai-task-dashboard-256.png"

DH_LINUX="$T/dash-home-linux"; mkdir -p "$DH_LINUX/.local/bin"
echo keep > "$DH_LINUX/.local/bin/other-cmd"
ok "install-dashboard.sh installs binary, launcher, icon and .desktop on Linux" \
  "HOME='$DH_LINUX' XDG_DATA_HOME='$DH_LINUX/.local/share' AI_TASK_DASHBOARD_OS=linux '$DASH_INST' --from '$MOCK_DASH' && test -x '$DH_LINUX/.local/bin/ai-task-dashboard' && test -x '$DH_LINUX/.local/bin/ai-task-dashboard-launch.sh' && test -f '$DH_LINUX/.local/share/icons/hicolor/scalable/apps/ai-task-dashboard.svg' && test -f '$DH_LINUX/.local/share/icons/hicolor/256x256/apps/ai-task-dashboard.png' && grep -q 'Name=AI Task Dashboard' '$DH_LINUX/.local/share/applications/ai-task-dashboard.desktop' && grep -q 'Exec=$DH_LINUX/.local/bin/ai-task-dashboard-launch.sh' '$DH_LINUX/.local/share/applications/ai-task-dashboard.desktop' && grep -qx 'StartupWMClass=chrome-127.0.0.1__-ai-task-dashboard' '$DH_LINUX/.local/share/applications/ai-task-dashboard.desktop' && ! grep -q 'chrome-127.0.0.1__-Default' '$DH_LINUX/.local/share/applications/ai-task-dashboard.desktop'"
ok "install-dashboard.sh --uninstall removes Linux files and keeps unrelated binaries" \
  "HOME='$DH_LINUX' XDG_DATA_HOME='$DH_LINUX/.local/share' AI_TASK_DASHBOARD_OS=linux '$DASH_INST' --uninstall && test ! -e '$DH_LINUX/.local/bin/ai-task-dashboard' && test ! -e '$DH_LINUX/.local/bin/ai-task-dashboard-launch.sh' && test ! -e '$DH_LINUX/.local/share/applications/ai-task-dashboard.desktop' && test ! -e '$DH_LINUX/.local/share/icons/hicolor/scalable/apps/ai-task-dashboard.svg' && test ! -e '$DH_LINUX/.local/share/icons/hicolor/256x256/apps/ai-task-dashboard.png' && grep -qx keep '$DH_LINUX/.local/bin/other-cmd'"

DH_NODESK="$T/dash-home-nodesk"; mkdir -p "$DH_NODESK"
ok "install-dashboard.sh --no-desktop installs binary only" \
  "HOME='$DH_NODESK' XDG_DATA_HOME='$DH_NODESK/.local/share' AI_TASK_DASHBOARD_OS=linux '$DASH_INST' --from '$MOCK_DASH' --no-desktop && test -x '$DH_NODESK/.local/bin/ai-task-dashboard' && test ! -e '$DH_NODESK/.local/bin/ai-task-dashboard-launch.sh' && test ! -e '$DH_NODESK/.local/share/applications/ai-task-dashboard.desktop'"

DH_MAC="$T/dash-home-mac"; mkdir -p "$DH_MAC"
ok "install-dashboard.sh creates macOS .app bundle and uninstalls it" \
  "HOME='$DH_MAC' AI_TASK_DASHBOARD_OS=darwin '$DASH_INST' --from '$MOCK_DASH' && test -x '$DH_MAC/Applications/AI Task Dashboard.app/Contents/MacOS/AI Task Dashboard' && grep -q 'local.ai-task-dashboard' '$DH_MAC/Applications/AI Task Dashboard.app/Contents/Info.plist' && grep -q 'NSAllowsLocalNetworking' '$DH_MAC/Applications/AI Task Dashboard.app/Contents/Info.plist' && HOME='$DH_MAC' AI_TASK_DASHBOARD_OS=darwin '$DASH_INST' --uninstall && test ! -e '$DH_MAC/Applications/AI Task Dashboard.app' && test ! -e '$DH_MAC/.local/bin/ai-task-dashboard'"

# Mock macOS tools (sips, iconutil, swiftc) to test .icns generation + native WKWebView compilation.
MOCK_MAC_BIN="$T/mock-mac-bin"; mkdir -p "$MOCK_MAC_BIN"
cat > "$MOCK_MAC_BIN/sips" <<'MOCKSIPS'
#!/usr/bin/env sh
out=""
while [ $# -gt 0 ]; do
  case "$1" in
    --out) out="$2"; shift 2 ;;
    *) shift ;;
  esac
done
[ -n "$out" ] && printf 'PNG' > "$out"
MOCKSIPS
cat > "$MOCK_MAC_BIN/iconutil" <<'MOCKICON'
#!/usr/bin/env sh
out=""
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    *) shift ;;
  esac
done
[ -n "$out" ] && printf 'ICNS' > "$out"
MOCKICON
cat > "$MOCK_MAC_BIN/swiftc" <<'MOCKSWIFTC'
#!/usr/bin/env sh
out=""
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    *) shift ;;
  esac
done
[ -n "$out" ] && printf '#!/usr/bin/env sh\necho "mock native webview"\n' > "$out"
MOCKSWIFTC
chmod +x "$MOCK_MAC_BIN/sips" "$MOCK_MAC_BIN/iconutil" "$MOCK_MAC_BIN/swiftc"

DH_MAC2="$T/dash-home-mac-native"; mkdir -p "$DH_MAC2"
ok "install-dashboard.sh builds macOS .icns and compiles native WKWebView app when tools exist" \
  "PATH='$MOCK_MAC_BIN:$PATH' HOME='$DH_MAC2' AI_TASK_DASHBOARD_OS=darwin '$DASH_INST' --from '$MOCK_DASH' && test -f '$DH_MAC2/Applications/AI Task Dashboard.app/Contents/Resources/ai-task-dashboard.icns' && grep -q '<key>CFBundleIconFile</key><string>ai-task-dashboard</string>' '$DH_MAC2/Applications/AI Task Dashboard.app/Contents/Info.plist' && grep -q 'mock native webview' '$DH_MAC2/Applications/AI Task Dashboard.app/Contents/MacOS/AI Task Dashboard'"

# When swiftc fails, install-dashboard.sh falls back to the bash launcher while keeping the .icns icon.
MOCK_MAC_NOSWIFT="$T/mock-mac-noswift"; mkdir -p "$MOCK_MAC_NOSWIFT"
cp "$MOCK_MAC_BIN/sips" "$MOCK_MAC_BIN/iconutil" "$MOCK_MAC_NOSWIFT/"
printf '#!/usr/bin/env sh\nexit 1\n' > "$MOCK_MAC_NOSWIFT/swiftc"
chmod +x "$MOCK_MAC_NOSWIFT/swiftc"
DH_MAC3="$T/dash-home-mac-fallback"; mkdir -p "$DH_MAC3"
ok "install-dashboard.sh falls back to bash launcher with .icns when swiftc fails" \
  "PATH='$MOCK_MAC_NOSWIFT:$PATH' HOME='$DH_MAC3' AI_TASK_DASHBOARD_OS=darwin '$DASH_INST' --from '$MOCK_DASH' && test -f '$DH_MAC3/Applications/AI Task Dashboard.app/Contents/Resources/ai-task-dashboard.icns' && grep -q 'exec.*ai-task-dashboard-launch.sh' '$DH_MAC3/Applications/AI Task Dashboard.app/Contents/MacOS/AI Task Dashboard'"

# Sibling-repo auto-detection and authenticated private release download (mocked curl, no network).
MOCK_BIN="$T/mock-bin"; mkdir -p "$MOCK_BIN"
cat > "$MOCK_BIN/curl" <<'MOCKCURL'
#!/usr/bin/env sh
out=""
url=""
cfg=""
while [ $# -gt 0 ]; do
  case "$1" in
    -K)
      if [ "$2" = "-" ]; then cfg="$(cat)"; fi
      shift 2 ;;
    -o) out="$2"; shift 2 ;;
    --connect-timeout|--max-time) shift 2 ;;
    -*) shift ;;
    *) url="$1"; shift ;;
  esac
done
printf '%s\n' "$url" >> "$MOCK_CURL_LOG"
[ -n "$cfg" ] && printf '%s\n' "$cfg" >> "$MOCK_CURL_HDR"
case "$url" in
  */releases/permalink/latest)
    printf '{"tag_name":"v1.2.3"}\n' ;;
  */packages/generic/ai-task-dashboard/v1.2.3/SHA256SUMS)
    return 1 2>/dev/null || exit 1 ;;
  */packages/generic/ai-task-dashboard/v1.2.3/ai-task-dashboard-*)
    printf '#!/usr/bin/env sh\necho "mock release binary"\n' > "$out" ;;
  *) exit 1 ;;
esac
MOCKCURL
chmod +x "$MOCK_BIN/curl"

# 1. HTTPS with nested subgroups derives sibling repo
SIB_HTTPS="$T/sib-https"; mkdir -p "$SIB_HTTPS/skills/ai-task/scripts"
git init -q "$SIB_HTTPS"
git -C "$SIB_HTTPS" remote add origin "https://gitlab.example.com/acme/platform/ai_agents.git"
cp "$DASH_INST" "$SIB_HTTPS/skills/ai-task/scripts/install-dashboard.sh"
DH_SIB="$T/dash-sib"; mkdir -p "$DH_SIB"
ok "install-dashboard.sh derives sibling repo from HTTPS origin (nested subgroups)" \
  "rm -f '$T/curl1.log' '$T/hdr1.log' && PATH='$MOCK_BIN:$PATH' MOCK_CURL_LOG='$T/curl1.log' MOCK_CURL_HDR='$T/hdr1.log' HOME='$DH_SIB' AI_TASK_DASHBOARD_OS=linux AI_TASK_DASHBOARD_ARCH=amd64 '$SIB_HTTPS/skills/ai-task/scripts/install-dashboard.sh' --no-desktop && grep -qx 'https://gitlab.example.com/api/v4/projects/acme%2Fplatform%2Fai-task-dashboard/releases/permalink/latest' '$T/curl1.log'"

# 2. SSH SCP-like origin derives sibling SSH repo and maps to HTTPS API with GITLAB_TOKEN via stdin (-K -)
SIB_SSH="$T/sib-ssh"; mkdir -p "$SIB_SSH/skills/ai-task/scripts"
git init -q "$SIB_SSH"
git -C "$SIB_SSH" remote add origin "git@gitlab.corp.local:eng/ai_agents.git"
cp "$DASH_INST" "$SIB_SSH/skills/ai-task/scripts/install-dashboard.sh"
ok "install-dashboard.sh derives sibling SSH repo and sends GITLAB_TOKEN via curl stdin config" \
  "rm -f '$T/curl2.log' '$T/hdr2.log' && out=\"\$(PATH='$MOCK_BIN:$PATH' MOCK_CURL_LOG='$T/curl2.log' MOCK_CURL_HDR='$T/hdr2.log' GITLAB_TOKEN='glpat-test-secret' HOME='$DH_SIB' AI_TASK_DASHBOARD_OS=linux AI_TASK_DASHBOARD_ARCH=amd64 '$SIB_SSH/skills/ai-task/scripts/install-dashboard.sh' --no-desktop --force)\" && grep -qx 'https://gitlab.corp.local/api/v4/projects/eng%2Fai-task-dashboard/releases/permalink/latest' '$T/curl2.log' && grep -qx 'header = \"PRIVATE-TOKEN: glpat-test-secret\"' '$T/hdr2.log' && ! printf '%s' \"\$out\" | grep -q 'glpat-test-secret'"

# 3. Explicit --repo and AI_TASK_DASHBOARD_REPO override sibling derivation
ok "install-dashboard.sh --repo overrides sibling derivation and maps ssh:// URLs" \
  "rm -f '$T/curl3.log' '$T/hdr3.log' && PATH='$MOCK_BIN:$PATH' MOCK_CURL_LOG='$T/curl3.log' MOCK_CURL_HDR='$T/hdr3.log' HOME='$DH_SIB' AI_TASK_DASHBOARD_OS=linux AI_TASK_DASHBOARD_ARCH=amd64 '$SIB_HTTPS/skills/ai-task/scripts/install-dashboard.sh' --repo 'ssh://git@git.override.io:2222/team/ai-task-dashboard.git' --no-desktop --force && grep -qx 'https://git.override.io/api/v4/projects/team%2Fai-task-dashboard/releases/permalink/latest' '$T/curl3.log'"

ok "install-dashboard.sh AI_TASK_DASHBOARD_REPO env var overrides sibling derivation" \
  "rm -f '$T/curl3b.log' '$T/hdr3b.log' && PATH='$MOCK_BIN:$PATH' MOCK_CURL_LOG='$T/curl3b.log' MOCK_CURL_HDR='$T/hdr3b.log' AI_TASK_DASHBOARD_REPO='https://gitlab.override.example/custom/ai-task-dashboard.git' HOME='$DH_SIB' AI_TASK_DASHBOARD_OS=linux AI_TASK_DASHBOARD_ARCH=amd64 '$SIB_HTTPS/skills/ai-task/scripts/install-dashboard.sh' --no-desktop --force && grep -qx 'https://gitlab.override.example/api/v4/projects/custom%2Fai-task-dashboard/releases/permalink/latest' '$T/curl3b.log'"

# 4. ssh:// origin remote derives sibling repo and maps to HTTPS API without SSH port
SIB_SSH_URL="$T/sib-ssh-url"; mkdir -p "$SIB_SSH_URL/skills/ai-task/scripts"
git init -q "$SIB_SSH_URL"
git -C "$SIB_SSH_URL" remote add origin "ssh://git@gitlab.internal.corp:2222/infra/ai_agents.git"
cp "$DASH_INST" "$SIB_SSH_URL/skills/ai-task/scripts/install-dashboard.sh"
ok "install-dashboard.sh derives sibling repo from ssh:// origin remote" \
  "rm -f '$T/curl4a.log' '$T/hdr4a.log' && PATH='$MOCK_BIN:$PATH' MOCK_CURL_LOG='$T/curl4a.log' MOCK_CURL_HDR='$T/hdr4a.log' HOME='$DH_SIB' AI_TASK_DASHBOARD_OS=linux AI_TASK_DASHBOARD_ARCH=amd64 '$SIB_SSH_URL/skills/ai-task/scripts/install-dashboard.sh' --no-desktop --force && grep -qx 'https://gitlab.internal.corp/api/v4/projects/infra%2Fai-task-dashboard/releases/permalink/latest' '$T/curl4a.log'"

# 5. Private repo falls back to glab api when unauthenticated curl fails
MOCK_GLAB_BIN="$T/mock-glab-bin"; mkdir -p "$MOCK_GLAB_BIN"
printf '#!/usr/bin/env sh\nexit 22\n' > "$MOCK_GLAB_BIN/curl"
chmod +x "$MOCK_GLAB_BIN/curl"
cat > "$MOCK_GLAB_BIN/glab" <<'MOCKGLAB'
#!/usr/bin/env sh
printf '%s\n' "$*" >> "$MOCK_GLAB_LOG"
case "$*" in
  *"releases/permalink/latest")
    printf '{"tag_name":"v2.0.0"}\n' ;;
  *"SHA256SUMS")
    exit 1 ;;
  *"packages/generic/ai-task-dashboard/v2.0.0/ai-task-dashboard-"*)
    printf '#!/usr/bin/env sh\necho "mock glab binary"\n' ;;
  *) exit 1 ;;
esac
MOCKGLAB
chmod +x "$MOCK_GLAB_BIN/glab"
ok "install-dashboard.sh falls back to glab api for private release downloads" \
  "rm -f '$T/glab.log' && PATH='$MOCK_GLAB_BIN:$PATH' MOCK_GLAB_LOG='$T/glab.log' HOME='$DH_SIB' AI_TASK_DASHBOARD_OS=linux AI_TASK_DASHBOARD_ARCH=amd64 '$SIB_HTTPS/skills/ai-task/scripts/install-dashboard.sh' --no-desktop --force && grep -qx 'api --hostname gitlab.example.com projects/acme%2Fplatform%2Fai-task-dashboard/releases/permalink/latest' '$T/glab.log'"

# 6. Outside a git checkout falls back to DEFAULT_REPO (jamesoundb/ai-task-dashboard)
NO_GIT="$T/no-git-dash"; mkdir -p "$NO_GIT"
cp "$DASH_INST" "$NO_GIT/install-dashboard.sh"
ok "install-dashboard.sh falls back to default repo outside a git checkout" \
  "rm -f '$T/curl4.log' '$T/hdr4.log' && PATH='$MOCK_BIN:$PATH' MOCK_CURL_LOG='$T/curl4.log' MOCK_CURL_HDR='$T/hdr4.log' HOME='$DH_SIB' AI_TASK_DASHBOARD_OS=linux AI_TASK_DASHBOARD_ARCH=amd64 '$NO_GIT/install-dashboard.sh' --no-desktop --force && grep -qx 'https://gitlab.com/api/v4/projects/jamesoundb%2Fai-task-dashboard/releases/permalink/latest' '$T/curl4.log'"

# Regression: ai-task status all --rescan with no AI_TASK_SEARCH_ROOT must work on bash 3.2 (macOS).
RESCAN_HOME="$T/rescan-home"; mkdir -p "$RESCAN_HOME/ws/.ai/ai_work_logs"
ok "ai-task status all --rescan works without AI_TASK_SEARCH_ROOT (bash 3.2 safe)" \
  "err=\"\$(cd '$RESCAN_HOME' && env -u AI_TASK_SEARCH_ROOT HOME='$RESCAN_HOME' XDG_CONFIG_HOME='$RESCAN_HOME/.config' '$TOOL' status all --rescan 2>&1 >/dev/null)\" && [ -z \"\$err\" ] && grep -qxF '$RESCAN_HOME/ws' '$RESCAN_HOME/.config/ai-task/workspaces'"

echo "$pass passed, $fail failed"
[ "$fail" = 0 ]
