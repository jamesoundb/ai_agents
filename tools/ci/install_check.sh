#!/usr/bin/env bash
# install_check.sh — install every agent and skill into throwaway locations and verify the result.
# Runs the two documented installs:
#   1. project scope into a temp git repo      (install.sh --harness all --target DIR)
#   2. user scope into a temp HOME              (install.sh --harness all --scope user)
# then uninstalls the project install and checks the repo is left clean. Never touches the real
# HOME or this checkout. Exit 0 = all checks passed.
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

fail=0
check() {  # check "description" test-args...
  local desc="$1"; shift
  if "$@"; then echo "  ok   $desc"; else echo "  FAIL $desc"; fail=1; fi
}
count() { find "$1" -mindepth 1 -maxdepth 1 2>/dev/null | wc -l | tr -d ' '; }
# The engines' set-up (venv, grammar downloads) is covered by setup_check.sh; every install here
# would otherwise repeat it in a fresh HOME.
export INSTALL_NO_SETUP=1

run_install() {  # run_install LOG args...: a failing install.sh prints its output and stops the check
  local log="$1"; shift
  if ! "$@" > "$log" 2>&1; then
    echo "  FAIL install.sh $* exited non-zero; output:"; sed 's/^/       /' "$log" | tail -n 20
    exit 1
  fi
}

# Expected counts come from the repo itself, so adding a skill or agent needs no edit here.
N_AGENTS="$(count "$REPO/agents")"
N_SKILLS="$(count "$REPO/skills")"
N_SKILLS_NO_BOOT=$((N_SKILLS - 1))  # install-agents is excluded from targets (committed bootstrap)
N_PI_EXTS="$(find "$REPO/extensions/pi" -maxdepth 1 -name '*.ts' | wc -l | tr -d ' ')"
echo "repo: $N_AGENTS agents, $N_SKILLS skills, $N_PI_EXTS pi extensions"
BEFORE="$(git -C "$REPO" status --porcelain)"   # compared at the end: installs must not touch the checkout

echo "== command line =="
"$REPO/install.sh" --help > "$WORK/help.txt"
check "--help lists the options"             grep -q '^  --target DIR' "$WORK/help.txt"
check "--help prints no script code"         test -z "$(grep -E 'set -euo|REPO=|^usage\(\)' "$WORK/help.txt")"
# shellcheck disable=SC2016  # single quotes are intended: $0/$1 expand inside bash -c
check "missing --target gives a clear error" bash -c '! "$0" --harness claude --target "$1/nope" 2>&1 | grep -q "No such file" && ! "$0" --harness claude --target "$1/nope" >/dev/null 2>&1' "$REPO/install.sh" "$WORK"
mkdir -p "$WORK/scope-test"
# shellcheck disable=SC2016  # single quotes are intended: $0/$1 expand inside bash -c
check "unknown --scope is rejected"          bash -c '! "$0" --harness claude --scope global --target "$1" >/dev/null 2>&1' "$REPO/install.sh" "$WORK/scope-test"
check "rejected --scope wrote nothing"       test -z "$(ls -A "$WORK/scope-test")"

echo "== project scope =="
PROJ="$WORK/project"
mkdir -p "$PROJ" && git -C "$PROJ" init -q
run_install "$WORK/project.log" "$REPO/install.sh" --harness all --target "$PROJ"
check "claude agents = $N_AGENTS"            test "$(count "$PROJ/.claude/agents")" -eq "$N_AGENTS"
check "claude skills = $N_SKILLS_NO_BOOT"    test "$(count "$PROJ/.claude/skills")" -eq "$N_SKILLS_NO_BOOT"
check "copilot agents = $N_AGENTS"           test "$(count "$PROJ/.github/agents")" -eq "$N_AGENTS"
check "antigravity agents = $N_AGENTS"       test "$(count "$PROJ/.agents/agents")" -eq "$N_AGENTS"
check "pi extensions = $N_PI_EXTS"           test "$(count "$PROJ/.pi/extensions")" -eq "$N_PI_EXTS"
check "pi extension symlinks resolve"        test -f "$PROJ/.pi/extensions/ollama-models.ts"
check "AGENTS.md has the managed block"      grep -q 'BEGIN managed by install.sh' "$PROJ/AGENTS.md"
check "CLAUDE.md imports AGENTS.md"          grep -qx '@AGENTS.md' "$PROJ/CLAUDE.md"
check "skill symlinks resolve"               test -f "$PROJ/.claude/skills/code-graph/SKILL.md"
check "project: graph hook in settings.local.json" grep -q "code-graph/scripts/autobuild.sh" "$PROJ/.claude/settings.local.json"
# A model name is per harness (model-<harness>, falling back to model): the navigator runs on the cheapest tier.
check "claude navigator runs on haiku"          grep -qx 'model: haiku' "$PROJ/.claude/agents/ast-treesitter.md"
check "antigravity navigator inherits (agy ignores agent models)" grep -qx 'model: inherit' "$PROJ/.agents/agents/ast-treesitter/agent.md"
check "copilot navigator keeps the session model" test -z "$(grep '^model:' "$PROJ/.github/agents/ast-treesitter.agent.md")"
check "claude kubernetes and helm agents run on sonnet" grep -qx 'model: sonnet' "$PROJ/.claude/agents/kubernetes.md" "$PROJ/.claude/agents/helm.md"
check "claude task reviewer runs on sonnet"      grep -qx 'model: sonnet' "$PROJ/.claude/agents/task-reviewer.md"
check "other claude agents keep the session model" test -z "$(grep '^model:' "$PROJ/.claude/agents/terraform.md")"
check "other antigravity agents inherit"        grep -qx 'model: inherit' "$PROJ/.agents/agents/terraform/agent.md"

run_install "$WORK/uninstall.log" "$REPO/install.sh" --harness all --target "$PROJ" --uninstall
check "uninstall leaves the project clean"   test -z "$(git -C "$PROJ" status --porcelain)"

echo "== user scope (temp HOME) =="
FAKE_HOME="$WORK/home"
mkdir -p "$FAKE_HOME"
HOME="$FAKE_HOME" run_install "$WORK/user.log" "$REPO/install.sh" --harness all --scope user
check "HOME/.claude/agents = $N_AGENTS"          test "$(count "$FAKE_HOME/.claude/agents")" -eq "$N_AGENTS"
check "HOME/.claude/skills = $N_SKILLS_NO_BOOT"  test "$(count "$FAKE_HOME/.claude/skills")" -eq "$N_SKILLS_NO_BOOT"
check "HOME/.copilot/agents = $N_AGENTS"         test "$(count "$FAKE_HOME/.copilot/agents")" -eq "$N_AGENTS"
check "HOME/.gemini/config/agents = $N_AGENTS"   test "$(count "$FAKE_HOME/.gemini/config/agents")" -eq "$N_AGENTS"
check "HOME/.pi/agent/extensions = $N_PI_EXTS"   test "$(count "$FAKE_HOME/.pi/agent/extensions")" -eq "$N_PI_EXTS"
check "no AGENTS.md written into HOME"        test ! -e "$FAKE_HOME/AGENTS.md"
check "rendered agents are non-empty"         test -s "$FAKE_HOME/.claude/agents/terraform.md"
check "user: graph hook in ~/.claude/settings.json" grep -q "code-graph/scripts/autobuild.sh" "$FAKE_HOME/.claude/settings.json"
check "user: graph hook in ~/.gemini/settings.json" grep -q "ai-agents-code-graph" "$FAKE_HOME/.gemini/settings.json"
check "user: antigravity graph hook in ~/.gemini/config/hooks.json" grep -q "autobuild.sh.* --antigravity" "$FAKE_HOME/.gemini/config/hooks.json"

echo "== a developer's own files are never destroyed =="
OWN="$WORK/own"
mkdir -p "$OWN/.claude/skills/code-graph" "$OWN/.claude/agents"
echo "THEIRS" > "$OWN/.claude/skills/code-graph/SKILL.md"
echo "THEIRS" > "$OWN/.claude/agents/terraform.md"
HOME="$OWN" "$REPO/install.sh" --harness claude --scope user > "$WORK/clash.log" 2>&1 && clash_rc=0 || clash_rc=$?
check "install refuses to replace a foreign skill"  test "$clash_rc" -ne 0
check "the refusal explains itself"                 grep -q 'refusing to replace' "$WORK/clash.log"
check "their skill is untouched"                    grep -qx THEIRS "$OWN/.claude/skills/code-graph/SKILL.md"
check "their agent is untouched"                    grep -qx THEIRS "$OWN/.claude/agents/terraform.md"
check "nothing was written before the refusal"      test "$(count "$OWN/.claude/skills")" -eq 1
HOME="$OWN" "$REPO/install.sh" --harness claude --scope user --force > "$WORK/force.log" 2>&1
check "--force replaces it"                         test -L "$OWN/.claude/skills/code-graph"
check "rendered agents carry the ownership marker"  grep -q 'installed by ai_agents install.sh' "$OWN/.claude/agents/terraform.md"
# put a foreign directory back where an installed skill was: uninstall must leave it alone
rm -rf "$OWN/.claude/skills/code-graph"; mkdir -p "$OWN/.claude/skills/code-graph"
echo "THEIRS" > "$OWN/.claude/skills/code-graph/SKILL.md"
HOME="$OWN" "$REPO/install.sh" --harness claude --scope user --uninstall > "$WORK/unin.log" 2>&1
check "uninstall keeps a foreign path"              grep -qx THEIRS "$OWN/.claude/skills/code-graph/SKILL.md"
check "uninstall says what it kept"                 grep -q 'kept .*not installed by this tool' "$WORK/unin.log"
check "uninstall removed its own skills"            test "$(count "$OWN/.claude/skills")" -eq 1

echo "== plugin bundles (--plugin) =="
N_SKILLS_PLUGIN=$((N_SKILLS_NO_BOOT + N_AGENTS))   # codex/gemini carry the personas as skills
PH="$WORK/plugin-home"
mkdir -p "$PH/.agents/plugins"
# a marketplace the developer already has: our entry must be added beside theirs and removed alone
printf '{"name": "mine", "plugins": [{"name": "theirs", "source": {"source": "local", "path": "./plugins/theirs"}}]}\n' \
  > "$PH/.agents/plugins/marketplace.json"
HOME="$PH" run_install "$WORK/plugin-user.log" "$REPO/install.sh" --harness all --scope user --plugin
check "claude plugin manifest"                  test -f "$PH/.claude/skills/ai-agents/.claude-plugin/plugin.json"
check "claude plugin agents = $N_AGENTS"        test "$(count "$PH/.claude/skills/ai-agents/agents")" -eq "$N_AGENTS"
check "claude plugin graph hook"                python3 -c 'import json,sys; h=json.load(open(sys.argv[1])); assert "autobuild.sh" in json.dumps(h["hooks"]["SessionStart"])' "$PH/.claude/skills/ai-agents/hooks/hooks.json"
check "gemini extension graph hook"             python3 -c 'import json,sys; h=json.load(open(sys.argv[1])); assert "extensionPath" in json.dumps(h["hooks"]["SessionStart"])' "$PH/.gemini/extensions/ai-agents/hooks/hooks.json"
check "antigravity plugin graph hook"           python3 -c 'import json,sys; h=json.load(open(sys.argv[1])); assert "--antigravity" in json.dumps(h["ai-agents-code-graph"]["SessionStart"])' "$PH/.gemini/config/plugins/ai-agents/hooks.json"
check "antigravity plugin manifest"             test -f "$PH/.gemini/config/plugins/ai-agents/plugin.json"
check "antigravity plugin skills = $N_SKILLS_NO_BOOT" test "$(count "$PH/.gemini/config/plugins/ai-agents/skills")" -eq "$N_SKILLS_NO_BOOT"
check "gemini extension skills = $N_SKILLS_PLUGIN"    test "$(count "$PH/.gemini/extensions/ai-agents/skills")" -eq "$N_SKILLS_PLUGIN"
check "copilot plugin agents = $N_AGENTS"       test "$(count "$PH/.copilot/plugins/ai-agents/agents")" -eq "$N_AGENTS"
check "codex plugin skills = $N_SKILLS_PLUGIN"  test "$(count "$PH/plugins/ai-agents/skills")" -eq "$N_SKILLS_PLUGIN"
check "plugin manifests are valid JSON"         python3 -c 'import json,sys; [json.load(open(p)) for p in sys.argv[1:]]' \
  "$PH/.claude/skills/ai-agents/.claude-plugin/plugin.json" "$PH/.gemini/config/plugins/ai-agents/plugin.json" \
  "$PH/.gemini/extensions/ai-agents/gemini-extension.json" "$PH/.copilot/plugins/ai-agents/plugin.json" \
  "$PH/plugins/ai-agents/.codex-plugin/plugin.json"
check "codex marketplace keeps their entry"     grep -q '"theirs"' "$PH/.agents/plugins/marketplace.json"
check "codex marketplace lists ai-agents"       grep -q '"ai-agents"' "$PH/.agents/plugins/marketplace.json"
check "no loose skills next to the plugins"     test ! -e "$PH/.claude/skills/code-graph"
check "user: pi skipped with --plugin"          grep -q 'skip   pi' "$WORK/plugin-user.log"
HOME="$PH" run_install "$WORK/plugin-unin.log" "$REPO/install.sh" --harness all --scope user --plugin --uninstall
check "plugin uninstall keeps their marketplace entry" grep -q '"theirs"' "$PH/.agents/plugins/marketplace.json"
check "plugin uninstall removes our entry"      test -z "$(grep '"ai-agents"' "$PH/.agents/plugins/marketplace.json")"
check "plugin uninstall leaves only their file" test "$(cd "$PH" && find . -type f)" = "./.agents/plugins/marketplace.json"

PP="$WORK/plugin-project"
mkdir -p "$PP" && git -C "$PP" init -q
run_install "$WORK/plugin-proj.log" "$REPO/install.sh" --harness all --target "$PP" --plugin
check "project: gemini skipped, not failed"     grep -q 'skip   gemini' "$WORK/plugin-proj.log"
check "project: pi skipped, not failed"         grep -q 'skip   pi' "$WORK/plugin-proj.log"
check "project: antigravity plugin"             test -f "$PP/.agents/plugins/ai-agents/plugin.json"
run_install "$WORK/plugin-proj-unin.log" "$REPO/install.sh" --harness all --target "$PP" --plugin --uninstall
check "project: plugin uninstall leaves it clean" test -z "$(git -C "$PP" status --porcelain)"
mkdir -p "$WORK/gem-proj"
# shellcheck disable=SC2016  # single quotes are intended: $0/$1 expand inside bash -c
check "gemini --plugin at project scope is rejected" bash -c '! "$0" --harness gemini --plugin --target "$1" >/dev/null 2>&1' "$REPO/install.sh" "$WORK/gem-proj"
check "the rejected gemini install wrote nothing"    test -z "$(ls -A "$WORK/gem-proj")"
mkdir -p "$WORK/pi-plug"
# shellcheck disable=SC2016  # single quotes are intended: $0/$1 expand inside bash -c
check "pi --plugin explicitly is rejected"           bash -c '! HOME="$1" "$0" --harness pi --scope user --plugin >/dev/null 2>&1' "$REPO/install.sh" "$WORK/pi-plug"
check "the rejected pi --plugin wrote nothing"       test -z "$(ls -A "$WORK/pi-plug")"

PO="$WORK/plugin-own"
mkdir -p "$PO/.gemini/config/plugins/ai-agents"
echo '{"name": "theirs"}' > "$PO/.gemini/config/plugins/ai-agents/plugin.json"
HOME="$PO" "$REPO/install.sh" --harness antigravity --scope user --plugin > "$WORK/plugin-clash.log" 2>&1 && prc=0 || prc=$?
check "plugin install refuses a foreign folder" test "$prc" -ne 0
check "their plugin is untouched"               grep -q theirs "$PO/.gemini/config/plugins/ai-agents/plugin.json"
HOME="$PO" "$REPO/install.sh" --harness antigravity --scope user --plugin --uninstall > "$WORK/plugin-keep.log" 2>&1
check "plugin uninstall keeps a foreign folder" grep -q theirs "$PO/.gemini/config/plugins/ai-agents/plugin.json"

echo "== --agents-as-skills and a developer's own ~/.agents/skills =="
# The layout seen on a developer Mac: their own skills (a directory and a symlink) in
# ~/.agents/skills, and ~/.gemini/config/skills a symlink to that folder.
DH="$WORK/dev-home"
mkdir -p "$DH/.agents/skills/my-own-skill" "$DH/elsewhere/linked-skill" "$DH/.gemini/config"
echo "MINE" > "$DH/.agents/skills/my-own-skill/SKILL.md"
echo "LINKED" > "$DH/elsewhere/linked-skill/SKILL.md"
ln -s "$DH/elsewhere/linked-skill" "$DH/.agents/skills/linked-skill"
ln -s "$DH/.agents/skills" "$DH/.gemini/config/skills"
HOME="$DH" run_install "$WORK/as-skills.log" "$REPO/install.sh" --harness antigravity --scope user --agents-as-skills
agent_skills() { for a in "$REPO"/agents/*/; do [ -f "$1/$(basename "$a")/SKILL.md" ] && echo x; done | wc -l | tr -d ' '; }
check "agents installed as skills = $N_AGENTS"      test "$(agent_skills "$DH/.agents/skills")" -eq "$N_AGENTS"
check "native agents still installed = $N_AGENTS"  test "$(count "$DH/.gemini/config/agents")" -eq "$N_AGENTS"
check "skills + agent skills + theirs + tool record" test "$(count "$DH/.agents/skills")" -eq $((N_SKILLS_NO_BOOT + N_AGENTS + 3))
check "the tool record names antigravity"          test "$(cat "$DH/.agents/skills/.ai-agents-harnesses")" = antigravity
check "their skill directory is untouched"         grep -qx MINE "$DH/.agents/skills/my-own-skill/SKILL.md"
check "their symlink is untouched"                 test "$(readlink "$DH/.agents/skills/linked-skill")" = "$DH/elsewhere/linked-skill"
check "HOME/.gemini/config/skills is still their link" test -L "$DH/.gemini/config/skills"
HOME="$DH" run_install "$WORK/as-skills-unin.log" "$REPO/install.sh" --harness antigravity --scope user --uninstall
check "uninstall removes the agent skills"         test ! -e "$DH/.agents/skills/terraform"
check "uninstall leaves only their two skills"     test "$(count "$DH/.agents/skills")" -eq 2
check "their skill survives uninstall"             grep -qx MINE "$DH/.agents/skills/my-own-skill/SKILL.md"
check "their symlink survives uninstall"           test -L "$DH/.agents/skills/linked-skill"
check "HOME/.gemini/config/skills link survives"      test -L "$DH/.gemini/config/skills"
# A codex uninstall that empties ~/.agents/skills must not remove it: a link may point at it.
EH="$WORK/empty-home"; mkdir -p "$EH"
HOME="$EH" run_install "$WORK/codex-in.log" "$REPO/install.sh" --harness codex --scope user
HOME="$EH" run_install "$WORK/codex-out.log" "$REPO/install.sh" --harness codex --scope user --uninstall
check "emptied HOME/.agents/skills is kept"           test -d "$EH/.agents/skills"

# Name clashes in ~/.agents/skills: theirs wins, and the run writes nothing at all.
for clash in dir link; do
  CH="$WORK/clash-$clash"; mkdir -p "$CH/.agents/skills" "$CH/.gemini/config" "$CH/theirs/terraform"
  ln -s "$CH/.agents/skills" "$CH/.gemini/config/skills"
  echo "THEIRS" > "$CH/theirs/terraform/SKILL.md"
  if [ "$clash" = dir ]; then cp -R "$CH/theirs/terraform" "$CH/.agents/skills/terraform"
  else ln -s "$CH/theirs/terraform" "$CH/.agents/skills/terraform"; fi
  HOME="$CH" "$REPO/install.sh" --harness antigravity --scope user --agents-as-skills > "$WORK/clash-$clash.log" 2>&1 && crc=0 || crc=$?
  check "clash with their $clash: install refuses"     test "$crc" -ne 0
  check "clash with their $clash: theirs untouched"    grep -qx THEIRS "$CH/.agents/skills/terraform/SKILL.md"
  check "clash with their $clash: no skill written"    test "$(count "$CH/.agents/skills")" -eq 1
  check "clash with their $clash: no agent written"    test ! -e "$CH/.gemini/config/agents"
done
mkdir -p "$WORK/combo"
# shellcheck disable=SC2016  # single quotes are intended: $0/$1 expand inside bash -c
check "--agents-as-skills with --plugin is rejected" bash -c '! HOME="$1" "$0" --harness antigravity --scope user --plugin --agents-as-skills >/dev/null 2>&1' "$REPO/install.sh" "$WORK/combo"
check "the rejected combination wrote nothing"       test -z "$(ls -A "$WORK/combo")"

echo "== IntelliJ's Antigravity agent detected =="
IH="$WORK/ij-home"; mkdir -p "$IH/.gemini/antigravity-acp"
HOME="$IH" run_install "$WORK/ij-loose.log" "$REPO/install.sh" --harness antigravity --scope user
check "regular install suggests --agents-as-skills"  grep -q 'note   IntelliJ.*not custom agents' "$WORK/ij-loose.log"
HOME="$IH" run_install "$WORK/ij-loose-out.log" "$REPO/install.sh" --harness antigravity --scope user --uninstall
HOME="$IH" run_install "$WORK/ij-plugin.log" "$REPO/install.sh" --harness antigravity --scope user --plugin
check "--plugin warns that IntelliJ loads no plugins" grep -q 'warn   IntelliJ.*neither plugins nor custom agents' "$WORK/ij-plugin.log"
check "no IntelliJ: no warning"                      test -z "$(grep 'IntelliJ' "$WORK/plugin-user.log")"

echo "== --update =="
# Upstream changes are simulated in a copy of the repo (tracked files + this working tree's
# install.sh), never in this checkout.
copy_repo() { mkdir -p "$1"; (cd "$REPO" && git ls-files -z | tar --null -T - -cf -) | (cd "$1" && tar -xf -); cp "$REPO/install.sh" "$1/install.sh"; }
UR="$WORK/upd-repo"; copy_repo "$UR"
UH="$WORK/upd-home"; mkdir -p "$UH/.agents/skills/my-own-skill" "$UH/elsewhere/linked" "$UH/.gemini/config"
echo MINE > "$UH/.agents/skills/my-own-skill/SKILL.md"; echo LINKED > "$UH/elsewhere/linked/SKILL.md"
ln -s "$UH/elsewhere/linked" "$UH/.agents/skills/linked"
ln -s "$UH/.agents/skills" "$UH/.gemini/config/skills"          # the developer layout from macOS
HOME="$UH" run_install "$WORK/u1.log" "$UR/install.sh" --harness claude --scope user
HOME="$UH" run_install "$WORK/u2.log" "$UR/install.sh" --harness antigravity --scope user --agents-as-skills
HOME="$UH" run_install "$WORK/u3.log" "$UR/install.sh" --harness gemini --scope user --plugin
HOME="$UH" run_install "$WORK/u4.log" "$UR/install.sh" --harness copilot --scope user --copy --agents terraform
echo "UPSTREAM-EDIT-7f3" >> "$UR/agents/ast-treesitter/AGENT.md"
rm -rf "$UR/agents/build-pipeline" "$UR/skills/teamcity-config-review"
mkdir -p "$UR/skills/zz-new-skill"; printf -- '---\nname: zz-new-skill\ndescription: test.\n---\nbody\n' > "$UR/skills/zz-new-skill/SKILL.md"
mkdir -p "$UR/agents/zz-new-agent"; printf -- '---\nname: zz-new-agent\ndescription: test.\ntools: [read]\nmodel: inherit\n---\nbody\n' > "$UR/agents/zz-new-agent/AGENT.md"
HOME="$UH" run_install "$WORK/upd.log" "$UR/install.sh" --update
for f in .claude/agents/ast-treesitter.md .gemini/config/agents/ast-treesitter/agent.md \
         .gemini/config/skills/ast-treesitter/SKILL.md .gemini/extensions/ai-agents/skills/ast-treesitter/SKILL.md; do
  check "update re-rendered $f"                  grep -q UPSTREAM-EDIT-7f3 "$UH/$f"
done
check "update keeps copilot as copies"           test -d "$UH/.copilot/skills/code-graph" -a ! -L "$UH/.copilot/skills/code-graph"
check "update keeps copilot narrowed to terraform" test "$(ls "$UH/.copilot/agents")" = "terraform.agent.md"
check "update keeps gemini a plugin"             test -f "$UH/.gemini/extensions/ai-agents/gemini-extension.json"
check "update adds no loose gemini install"      test ! -e "$UH/.gemini/skills"
check "update keeps agents-as-skills"            test -f "$UH/.gemini/config/skills/terraform/SKILL.md"
check "update prunes a deleted agent"            test ! -e "$UH/.claude/agents/build-pipeline.md" -a ! -e "$UH/.gemini/config/agents/build-pipeline"
check "update prunes a deleted skill (link)"     test ! -e "$UH/.claude/skills/teamcity-config-review" -a ! -L "$UH/.claude/skills/teamcity-config-review"
check "update prunes a deleted skill (copy)"     test ! -e "$UH/.copilot/skills/teamcity-config-review"
# claude was a full install (every agent): it gets the new skill. copilot was narrowed with
# --agents terraform: the new skill is only named.
check "full install gets the new skill"          test -L "$UH/.claude/skills/zz-new-skill"
check "full install gets it as a plugin too"     test -e "$UH/.gemini/extensions/ai-agents/skills/zz-new-skill"
check "narrowed install: new skill not added"    test ! -e "$UH/.copilot/skills/zz-new-skill"
check "narrowed install: new skill named"        grep -q 'not in this install: agents: .*skills: zz-new-skill' "$WORK/upd.log"
# An agent added upstream reaches every install made without --agents (each is marked "every agent"),
# loose, plugin and agents-as-skills alike; an install narrowed with --agents only names it.
check "full install gets the new agent"          test -f "$UH/.claude/agents/zz-new-agent.md"
check "full antigravity install gets it"         test -f "$UH/.gemini/config/agents/zz-new-agent/agent.md" -a -f "$UH/.gemini/config/skills/zz-new-agent/SKILL.md"
check "full plugin install gets it"              test -f "$UH/.gemini/extensions/ai-agents/skills/zz-new-agent/SKILL.md"
check "narrowed install: new agent not added"    test ! -e "$UH/.copilot/agents/zz-new-agent.agent.md"
check "narrowed install: new agent named"        grep -q 'not in this install: agents: .*zz-new-agent' "$WORK/upd.log"
# A full install made before the "every agent" mark holds every agent: --update marks it, so the
# next agent added upstream reaches it too.
UL="$WORK/upd-legacy"; mkdir -p "$UL"
HOME="$UL" run_install "$WORK/ul1.log" "$UR/install.sh" --harness claude --scope user
for f in "$UL"/.claude/agents/*.md; do grep -v 'ai_agents install: every agent' "$f" > "$f.tmp" && mv "$f.tmp" "$f"; done
check "legacy full install starts unmarked"      test -z "$(grep 'every agent' "$UL/.claude/agents/terraform.md")"
HOME="$UL" run_install "$WORK/ul2.log" "$UR/install.sh" --update
check "update marks a legacy full install"       grep -q 'ai_agents install: every agent' "$UL/.claude/agents/terraform.md"
# An install narrowed with --skills alone is narrowed too: --update adds no new agent and no new skill.
USR="$WORK/upd-repo-skills"; copy_repo "$USR"; USH="$WORK/upd-skills"; mkdir -p "$USH"
HOME="$USH" run_install "$WORK/us1.log" "$USR/install.sh" --harness claude --scope user --skills code-graph
mkdir -p "$USR/agents/zz-later-agent" "$USR/skills/zz-later-skill"
printf -- '---\nname: zz-later-agent\ndescription: test.\ntools: [read]\nmodel: inherit\n---\nbody\n' > "$USR/agents/zz-later-agent/AGENT.md"
printf -- '---\nname: zz-later-skill\ndescription: test.\n---\nbody\n' > "$USR/skills/zz-later-skill/SKILL.md"
HOME="$USH" run_install "$WORK/us2.log" "$USR/install.sh" --update
check "--skills install: new agent not added"    test ! -e "$USH/.claude/agents/zz-later-agent.md"
check "--skills install: new skill not added"    test ! -e "$USH/.claude/skills/zz-later-skill"
check "--skills install: no other skill added"   test ! -e "$USH/.claude/skills/dungeon-map"
check "--skills install: new ones named"         grep -q 'not in this install: agents: .*zz-later-agent.*skills: .*zz-later-skill' "$WORK/us2.log"
check "update keeps their skill"                 grep -qx MINE "$UH/.agents/skills/my-own-skill/SKILL.md"
check "update keeps their symlink"               test "$(readlink "$UH/.agents/skills/linked")" = "$UH/elsewhere/linked"
check "update keeps their config/skills link"    test -L "$UH/.gemini/config/skills"
# An install made from another clone is reported and left alone.
OR="$WORK/other-repo"; copy_repo "$OR"
HOME="$UH" run_install "$WORK/u-other.log" "$OR/install.sh" --update --harness claude
check "other clone: skipped with a reason"       grep -q 'skip   claude (loose): installed from another clone' "$WORK/u-other.log"
check "other clone: links not re-pointed"        test "$(resolve() { cd "$(dirname "$1")" && cd "$(readlink "$1")" && pwd; }; resolve "$UH/.claude/skills/code-graph")" = "$UR/skills/code-graph"
# Unmarked agent files (installs older than the marker): kept and named; --force takes them over.
UO="$WORK/upd-old"; mkdir -p "$UO"
HOME="$UO" run_install "$WORK/uo1.log" "$UR/install.sh" --harness claude --scope user
printf 'old copy without marker\n' > "$UO/.claude/agents/terraform.md"
HOME="$UO" run_install "$WORK/uo2.log" "$UR/install.sh" --update
check "unmarked agent: named, not updated"       grep -q 'keep   .*terraform.md: no installer marker' "$WORK/uo2.log"
check "unmarked agent: content untouched"        grep -qx 'old copy without marker' "$UO/.claude/agents/terraform.md"
HOME="$UO" run_install "$WORK/uo3.log" "$UR/install.sh" --update --force
check "unmarked agent: --force takes it over"    grep -q 'installed by ai_agents install.sh' "$UO/.claude/agents/terraform.md"
# Project scope through --target.
UP="$WORK/upd-proj"; mkdir -p "$UP" && git -C "$UP" init -q
run_install "$WORK/up1.log" "$UR/install.sh" --harness claude --target "$UP"
echo "UPSTREAM-EDIT-8a1" >> "$UR/agents/ast-treesitter/AGENT.md"
run_install "$WORK/up2.log" "$UR/install.sh" --update --target "$UP"
check "project update re-rendered the agent"     grep -q UPSTREAM-EDIT-8a1 "$UP/.claude/agents/ast-treesitter.md"
check "project update left HOME alone"           test -z "$(grep -F "$HOME" "$WORK/up2.log")"
# A harness installed both as a plugin and loose: --update refreshes both, not just the plugin.
UB="$WORK/upd-both"; mkdir -p "$UB"
HOME="$UB" run_install "$WORK/ub1.log" "$UR/install.sh" --harness antigravity --scope user --agents-as-skills
HOME="$UB" run_install "$WORK/ub2.log" "$UR/install.sh" --harness antigravity --scope user --plugin
echo "UPSTREAM-EDIT-9c2" >> "$UR/agents/ast-treesitter/AGENT.md"
HOME="$UB" run_install "$WORK/ub3.log" "$UR/install.sh" --update
check "plugin + loose: plugin agent updated"     grep -q UPSTREAM-EDIT-9c2 "$UB/.gemini/config/plugins/ai-agents/agents/ast-treesitter.md"
check "plugin + loose: loose agent updated"      grep -q UPSTREAM-EDIT-9c2 "$UB/.gemini/config/agents/ast-treesitter/agent.md"
check "plugin + loose: agent skill updated"      grep -q UPSTREAM-EDIT-9c2 "$UB/.gemini/config/skills/ast-treesitter/SKILL.md"
mkdir -p "$WORK/upd-none"
HOME="$WORK/upd-none" run_install "$WORK/un.log" "$UR/install.sh" --update
check "nothing installed: says so, exit 0"       grep -q 'nothing installed from this clone' "$WORK/un.log"
# shellcheck disable=SC2016  # single quotes are intended: $0 expands inside bash -c
check "--update rejects install options"         bash -c '! "$0" --update --plugin >/dev/null 2>&1' "$UR/install.sh"

echo "== gemini user scope shares ~/.agents/skills =="
# Gemini CLI reads ~/.gemini/skills and ~/.agents/skills (the latter wins, with a conflict warning
# per duplicate), so its user install goes to ~/.agents/skills: one copy shared with Codex.
# Other tools install there too (e.g. a vendor CLI's skills): those must never be touched.
GH="$WORK/gem-home"; mkdir -p "$GH/.agents/skills/vendor-skill" "$GH/vendor/linked"
echo VENDOR > "$GH/.agents/skills/vendor-skill/SKILL.md"; echo VLINK > "$GH/vendor/linked/SKILL.md"
ln -s "$GH/vendor/linked" "$GH/.agents/skills/vendor-linked"
HOME="$GH" run_install "$WORK/g1.log" "$REPO/install.sh" --harness gemini --scope user
check "gemini skills in ~/.agents/skills"        test -L "$GH/.agents/skills/code-graph" -a -f "$GH/.agents/skills/terraform/SKILL.md"
check "gemini writes nothing to ~/.gemini/skills" test ! -e "$GH/.gemini/skills"
check "gemini install keeps a vendor skill"       grep -qx VENDOR "$GH/.agents/skills/vendor-skill/SKILL.md"
check "gemini install keeps a vendor symlink"     test "$(readlink "$GH/.agents/skills/vendor-linked")" = "$GH/vendor/linked"
HOME="$GH" run_install "$WORK/g2.log" "$REPO/install.sh" --harness gemini --scope user --uninstall
check "gemini uninstall leaves only vendor items" test "$(count "$GH/.agents/skills")" -eq 2
check "gemini uninstall keeps the vendor skill"   grep -qx VENDOR "$GH/.agents/skills/vendor-skill/SKILL.md"
# An install made before the move (ours in ~/.gemini/skills) is moved; anything else there stays.
legacy_gemini() {  # legacy_gemini <home>: our old-layout Gemini install plus a foreign skill
  mkdir -p "$1/.gemini/skills/their-skill" "$1/.gemini/skills/terraform"
  echo THEIRS > "$1/.gemini/skills/their-skill/SKILL.md"
  for s in "$REPO"/skills/*/; do n="$(basename "$s")"; [ "$n" = install-agents ] || ln -s "$REPO/skills/$n" "$1/.gemini/skills/$n"; done
  { python3 "$REPO/tools/render.py" skill "$REPO/agents/terraform/AGENT.md"
    echo '<!-- installed by ai_agents install.sh; edit the repo and re-run the installer instead -->'; } > "$1/.gemini/skills/terraform/SKILL.md"
}
GL="$WORK/gem-legacy"; legacy_gemini "$GL"
HOME="$GL" run_install "$WORK/g3.log" "$REPO/install.sh" --harness gemini --scope user
check "move: our old links removed"               test ! -e "$GL/.gemini/skills/code-graph" -a ! -L "$GL/.gemini/skills/code-graph"
check "move: our old agent skill removed"         test ! -e "$GL/.gemini/skills/terraform"
check "move: their skill in ~/.gemini/skills kept" grep -qx THEIRS "$GL/.gemini/skills/their-skill/SKILL.md"
check "move: now installed in ~/.agents/skills"   test -L "$GL/.agents/skills/code-graph"
GU="$WORK/gem-legacy-upd"; legacy_gemini "$GU"
HOME="$GU" run_install "$WORK/g4.log" "$REPO/install.sh" --update
check "update finds an old-location gemini install" grep -q '^\[gemini\]' "$WORK/g4.log"
check "update moves it to ~/.agents/skills"       test -L "$GU/.agents/skills/code-graph" -a ! -e "$GU/.gemini/skills/code-graph"
check "update keeps their skill in ~/.gemini/skills" grep -qx THEIRS "$GU/.gemini/skills/their-skill/SKILL.md"

echo "== --update: tools sharing a skills folder, plugin beside loose, links from two clones =="
done_line() { grep '^done (update:' "$1"; }
# User scope: Codex and Gemini CLI both use ~/.agents/skills; only the tool that was installed is updated.
SC="$WORK/share-codex"; mkdir -p "$SC"
HOME="$SC" run_install "$WORK/s1.log" "$REPO/install.sh" --harness codex --scope user
HOME="$SC" run_install "$WORK/s2.log" "$REPO/install.sh" --update
check "codex only: update refreshes codex alone"     test "$(done_line "$WORK/s2.log")" = "done (update: codex:loose)"
check "codex only: no gemini hook written"           test ! -e "$SC/.gemini/settings.json"
SG="$WORK/share-gemini"; mkdir -p "$SG"
HOME="$SG" run_install "$WORK/s3.log" "$REPO/install.sh" --harness gemini --scope user
HOME="$SG" run_install "$WORK/s4.log" "$REPO/install.sh" --update
check "gemini only: update refreshes gemini alone"   test "$(done_line "$WORK/s4.log")" = "done (update: gemini:loose)"
SB="$WORK/share-both"; mkdir -p "$SB"
HOME="$SB" run_install "$WORK/s5.log" "$REPO/install.sh" --harness codex,gemini --scope user
HOME="$SB" run_install "$WORK/s6.log" "$REPO/install.sh" --update
check "codex + gemini: update refreshes both"        test "$(done_line "$WORK/s6.log")" = "done (update: codex:loose gemini:loose)"
# Installs made before the installer recorded the tool: told apart by what each tool leaves behind.
SLC="$WORK/share-legacy-codex"; mkdir -p "$SLC/.codex"
HOME="$SLC" run_install "$WORK/s7.log" "$REPO/install.sh" --harness codex --scope user
rm -f "$SLC/.agents/skills/.ai-agents-harnesses"
HOME="$SLC" run_install "$WORK/s8.log" "$REPO/install.sh" --update
check "older codex install: codex alone"             test "$(done_line "$WORK/s8.log")" = "done (update: codex:loose)"
SLG="$WORK/share-legacy-gemini"; mkdir -p "$SLG"
HOME="$SLG" run_install "$WORK/s9.log" "$REPO/install.sh" --harness gemini --scope user
rm -f "$SLG/.agents/skills/.ai-agents-harnesses"
HOME="$SLG" run_install "$WORK/s10.log" "$REPO/install.sh" --update
check "older gemini install: gemini alone"           test "$(done_line "$WORK/s10.log")" = "done (update: gemini:loose)"
# Project scope: Codex and Antigravity both use .agents/skills.
for c in "codex:codex:loose" "antigravity:antigravity:loose" "codex,antigravity:codex:loose antigravity:loose"; do
  hs="${c%%:*}"; want="${c#*:}"; P="$WORK/share-proj-${hs/,/-}"; mkdir -p "$P"
  run_install "$WORK/sp1.log" "$REPO/install.sh" --harness "$hs" --target "$P"
  run_install "$WORK/sp2.log" "$REPO/install.sh" --update --target "$P"
  check "project $hs: update refreshes $want"        test "$(done_line "$WORK/sp2.log")" = "done (update: $want)"
done
P="$WORK/share-proj-legacy"; mkdir -p "$P"
run_install "$WORK/sp3.log" "$REPO/install.sh" --harness codex --target "$P"
rm -f "$P/.agents/skills/.ai-agents-harnesses"
run_install "$WORK/sp4.log" "$REPO/install.sh" --update --target "$P"
check "older project codex install: codex alone"     test "$(done_line "$WORK/sp4.log")" = "done (update: codex:loose)"
# Claude's plugin folder sits inside its loose skills folder: updating the loose install keeps it.
CP="$WORK/claude-plugin-loose"; mkdir -p "$CP"
HOME="$CP" run_install "$WORK/c1.log" "$REPO/install.sh" --harness claude --scope user
HOME="$CP" run_install "$WORK/c2.log" "$REPO/install.sh" --harness claude --scope user --plugin
HOME="$CP" run_install "$WORK/c3.log" "$REPO/install.sh" --update
check "claude plugin + loose: plugin kept"           test -f "$CP/.claude/skills/ai-agents/.claude-plugin/plugin.json"
check "claude plugin + loose: both refreshed"        test "$(done_line "$WORK/c3.log")" = "done (update: claude:plugin claude:loose)"
CPO="$WORK/claude-plugin-only"; mkdir -p "$CPO"
HOME="$CPO" run_install "$WORK/c4.log" "$REPO/install.sh" --harness claude --scope user --plugin
HOME="$CPO" run_install "$WORK/c5.log" "$REPO/install.sh" --update
check "claude plugin only: refreshed, still there"   test "$(done_line "$WORK/c5.log")" = "done (update: claude:plugin)" -a -f "$CPO/.claude/skills/ai-agents/.claude-plugin/plugin.json"
# One install holding links from this clone and from another: the other clone's are named and left alone.
MX="$WORK/mixed-clones"; mkdir -p "$MX"
HOME="$MX" run_install "$WORK/m1.log" "$REPO/install.sh" --harness claude --scope user
rm "$MX/.claude/skills/code-graph"; ln -s "$OR/skills/code-graph" "$MX/.claude/skills/code-graph"
HOME="$MX" run_install "$WORK/m2.log" "$REPO/install.sh" --update
check "mixed clones: other clone's link named"       grep -q "skip   claude (loose): code-graph linked into another clone ($OR)" "$WORK/m2.log"
check "mixed clones: that link left alone"           test "$(readlink "$MX/.claude/skills/code-graph")" = "$OR/skills/code-graph"

echo "== --status: what is installed, from which clone =="
snapshot() { find "$1" -printf '%p %s %T@\n' | sort; }
before="$(snapshot "$UH")"
HOME="$UH" run_install "$WORK/st1.log" "$UR/install.sh" --status
check "status: regular install, links, its clone"    grep -qxF "  claude (regular, links): ~/.claude/skills -> $UR (this clone)" "$WORK/st1.log"
check "status: a --copy install"                     grep -qxF "  copilot (regular, copies): ~/.copilot/skills -> $UR (this clone)" "$WORK/st1.log"
check "status: a plugin"                             grep -qF "  gemini (plugin, " "$WORK/st1.log"
check "status: antigravity in a linked folder"       grep -qxF "  antigravity (regular, links): ~/.gemini/config/skills -> $UR (this clone)" "$WORK/st1.log"
check "status: shared folder not shown as codex"     test -z "$(grep '^  codex' "$WORK/st1.log")"
check "status: names the update command"             grep -qxF "update: cd $UR && git pull && ./install.sh --update" "$WORK/st1.log"
check "status: writes nothing"                       test "$(snapshot "$UH")" = "$before"
# Run from any clone: installs from another clone are shown with that clone and its update command.
HOME="$MX" run_install "$WORK/st2.log" "$OR/install.sh" --status
check "status from another clone: both clones named" grep -qxF "  claude (regular, links): ~/.claude/skills -> $REPO, $OR (this clone)" "$WORK/st2.log"
check "status: update command per clone"             grep -qxF "update: cd $REPO && git pull && ./install.sh --update" "$WORK/st2.log"
run_install "$WORK/st3.log" "$UR/install.sh" --status --target "$UP"
check "status of a project install"                  grep -qxF "  claude (regular, links): $UP/.claude/skills -> $UR (this clone)" "$WORK/st3.log"
check "status: project update command"               grep -qxF "update: cd $UR && git pull && ./install.sh --update --target $UP" "$WORK/st3.log"
HOME="$WORK/upd-none" run_install "$WORK/st4.log" "$UR/install.sh" --status
check "status: nothing installed says so"            grep -q 'nothing installed at scope=user' "$WORK/st4.log"
# shellcheck disable=SC2016  # single quotes are intended: $0 expands inside bash -c
check "--status rejects install options"             bash -c '! "$0" --status --copy >/dev/null 2>&1' "$UR/install.sh"
# The install itself ends with the command to update it later.
check "install names its update command"             grep -qxF "update later: cd $REPO && git pull && ./install.sh --update" "$WORK/m1.log"
# that install ran with the real HOME: a clone inside it is shown as ~/...
case "$REPO" in "$HOME"/*) REPO_SHOWN="~${REPO#"$HOME"}" ;; *) REPO_SHOWN="$REPO" ;; esac
check "project install names its update command"     grep -qxF "update later: cd $REPO_SHOWN && git pull && ./install.sh --update --target $P" "$WORK/sp3.log"

echo "== the ai-task command (~/.local/bin/ai-task) =="
AI_SRC="$REPO/skills/ai-task/scripts/ai-task"
links_to_src() { [ -L "$1" ] && [ "$(readlink "$1")" = "$AI_SRC" ]; }
runs_quietly() { "$@" > /dev/null; }
# the full user install above (FAKE_HOME), run with a PATH that does not hold ~/.local/bin
check "user install links the command"               links_to_src "$FAKE_HOME/.local/bin/ai-task"
check "the command runs"                             runs_quietly "$FAKE_HOME/.local/bin/ai-task"
check "a missing PATH entry is reported, not fixed"  grep -q 'is not on your PATH' "$WORK/user.log"
check "no shell file was written"                    test ! -e "$FAKE_HOME/.zshrc" -a ! -e "$FAKE_HOME/.bashrc" -a ! -e "$FAKE_HOME/.profile"
HOME="$FAKE_HOME" PATH="$FAKE_HOME/.local/bin:$PATH" run_install "$WORK/cmd-path.log" "$REPO/install.sh" --harness claude --scope user
check "no PATH note when it is on PATH"              test -z "$(grep 'is not on your PATH' "$WORK/cmd-path.log")"
HOME="$FAKE_HOME" run_install "$WORK/cmd-st.log" "$REPO/install.sh" --status
check "status names the command"                     grep -qF "  ai-task command: ~/.local/bin/ai-task -> " "$WORK/cmd-st.log"
# a project install never writes into HOME
CP="$WORK/cmd-proj"; CH="$WORK/cmd-proj-home"; mkdir -p "$CP" "$CH"; git -C "$CP" init -q
HOME="$CH" run_install "$WORK/cmd-p.log" "$REPO/install.sh" --harness all --target "$CP"
check "project install: no command in HOME"          test ! -e "$CH/.local"
# --copy installs exist to avoid links into the clone: no command for them
CC="$WORK/cmd-copy"; mkdir -p "$CC"
HOME="$CC" run_install "$WORK/cmd-c.log" "$REPO/install.sh" --harness claude --scope user --copy
check "--copy install: no command"                   test ! -e "$CC/.local/bin/ai-task"
# an existing ~/.local/bin/ai-task that is not ours is kept, by install and by uninstall
CF="$WORK/cmd-foreign"; mkdir -p "$CF/.local/bin"; printf '#!/bin/sh\necho THEIRS\n' > "$CF/.local/bin/ai-task"
HOME="$CF" run_install "$WORK/cmd-f1.log" "$REPO/install.sh" --harness antigravity --scope user
check "install keeps a foreign ai-task"              grep -qx 'echo THEIRS' "$CF/.local/bin/ai-task"
check "install says it kept it"                      grep -q 'kept   ~/.local/bin/ai-task (not installed by this tool)' "$WORK/cmd-f1.log"
check "the skills were still installed"              test -L "$CF/.gemini/config/skills/ai-task"
HOME="$CF" run_install "$WORK/cmd-f2.log" "$REPO/install.sh" --harness antigravity --scope user --uninstall
check "uninstall keeps a foreign ai-task"            grep -qx 'echo THEIRS' "$CF/.local/bin/ai-task"
HOME="$CF" run_install "$WORK/cmd-f3.log" "$REPO/install.sh" --harness antigravity --scope user --force
check "--force replaces it"                          links_to_src "$CF/.local/bin/ai-task"
# the link stays while any install still holds ai-task, and goes with the last one
CU="$WORK/cmd-unin"; mkdir -p "$CU/.local/bin"; echo keep > "$CU/.local/bin/other-tool"
HOME="$CU" run_install "$WORK/cmd-u1.log" "$REPO/install.sh" --harness claude,antigravity --scope user
HOME="$CU" run_install "$WORK/cmd-u2.log" "$REPO/install.sh" --harness claude --scope user --uninstall
check "uninstalling one tool keeps the command"      links_to_src "$CU/.local/bin/ai-task"
HOME="$CU" run_install "$WORK/cmd-u3.log" "$REPO/install.sh" --harness antigravity --scope user --uninstall
check "uninstalling the last removes the command"    test ! -e "$CU/.local/bin/ai-task" -a ! -L "$CU/.local/bin/ai-task"
check "other files in ~/.local/bin are untouched"    grep -qx keep "$CU/.local/bin/other-tool"
# installs made before the command existed get it from --update
HOME="$CU" run_install "$WORK/cmd-u4.log" "$REPO/install.sh" --harness antigravity --scope user
rm "$CU/.local/bin/ai-task"
HOME="$CU" run_install "$WORK/cmd-u5.log" "$REPO/install.sh" --update
check "--update adds the command to an older install" links_to_src "$CU/.local/bin/ai-task"

echo "== pi harness (skills, extensions, copy, force, status, update, uninstall) =="
PIH="$WORK/pi-home"; mkdir -p "$PIH"
HOME="$PIH" run_install "$WORK/pi-u1.log" "$REPO/install.sh" --harness pi --scope user
check "pi user: skills in ~/.agents/skills"          test -L "$PIH/.agents/skills/code-graph" -a -f "$PIH/.agents/skills/terraform/SKILL.md"
check "pi user: recorded in .ai-agents-harnesses"    grep -qx pi "$PIH/.agents/skills/.ai-agents-harnesses"
check "pi user: extensions linked"                   test -L "$PIH/.pi/agent/extensions/ollama-models.ts" -a -L "$PIH/.pi/agent/extensions/ai-task-bridge.ts"
check "pi user: ai-task command linked"              links_to_src "$PIH/.local/bin/ai-task"
HOME="$PIH" run_install "$WORK/pi-st.log" "$REPO/install.sh" --status
check "pi user: --status reports pi alone"           grep -qxF "  pi (regular, links): ~/.agents/skills -> $REPO (this clone)" "$WORK/pi-st.log"
check "pi user: --status does not claim codex"       test -z "$(grep '^  codex' "$WORK/pi-st.log")"
HOME="$PIH" run_install "$WORK/pi-upd.log" "$REPO/install.sh" --update
check "pi user: --update refreshes pi alone"         test "$(done_line "$WORK/pi-upd.log")" = "done (update: pi:loose)"
HOME="$PIH" run_install "$WORK/pi-un.log" "$REPO/install.sh" --harness pi --scope user --uninstall
check "pi user: uninstall removes extensions"        test ! -e "$PIH/.pi/agent/extensions"
check "pi user: uninstall removes ai-task command"   test ! -e "$PIH/.local/bin/ai-task" -a ! -L "$PIH/.local/bin/ai-task"
# Foreign extension file safety (--force and --uninstall)
PIF="$WORK/pi-foreign"; mkdir -p "$PIF/.pi/agent/extensions"
echo "// THEIRS" > "$PIF/.pi/agent/extensions/ollama-models.ts"
HOME="$PIF" "$REPO/install.sh" --harness pi --scope user > "$WORK/pi-f1.log" 2>&1 && pfrc=0 || pfrc=$?
check "pi: install refuses foreign extension"        test "$pfrc" -ne 0
check "pi: foreign extension untouched"              grep -qx '// THEIRS' "$PIF/.pi/agent/extensions/ollama-models.ts"
check "pi: pre-flight wrote no skills on refusal"    test ! -e "$PIF/.agents/skills/code-graph"
HOME="$PIF" run_install "$WORK/pi-f2.log" "$REPO/install.sh" --harness pi --scope user --force
check "pi: --force replaces foreign extension"       test -L "$PIF/.pi/agent/extensions/ollama-models.ts"
rm "$PIF/.pi/agent/extensions/ollama-models.ts"; echo "// THEIRS" > "$PIF/.pi/agent/extensions/ollama-models.ts"
HOME="$PIF" run_install "$WORK/pi-f3.log" "$REPO/install.sh" --harness pi --scope user --uninstall
check "pi: uninstall keeps foreign extension"        grep -qx '// THEIRS' "$PIF/.pi/agent/extensions/ollama-models.ts"
check "pi: uninstall removes our other extension"    test ! -e "$PIF/.pi/agent/extensions/ai-task-bridge.ts"
# --copy mode, marker, --update (with upstream add/delete), and --uninstall
PIR="$WORK/pi-upd-repo"; copy_repo "$PIR"
PIC="$WORK/pi-copy-home"; mkdir -p "$PIC"
HOME="$PIC" run_install "$WORK/pi-c1.log" "$PIR/install.sh" --harness pi --scope user --copy
check "pi --copy: extension is a regular file"       test -f "$PIC/.pi/agent/extensions/ai-task-bridge.ts" -a ! -L "$PIC/.pi/agent/extensions/ai-task-bridge.ts"
check "pi --copy: extension carries marker"          grep -qF "// installed by ai_agents install.sh: $PIR" "$PIC/.pi/agent/extensions/ai-task-bridge.ts"
check "pi --copy: no ai-task command"                test ! -e "$PIC/.local/bin/ai-task"
HOME="$PIC" run_install "$WORK/pi-c-st.log" "$PIR/install.sh" --status
check "pi --copy: --status shows copies"             grep -qxF "  pi (regular, copies): ~/.agents/skills -> $PIR (this clone)" "$WORK/pi-c-st.log"
echo "export default function zzNew() {}" > "$PIR/extensions/pi/zz-new-ext.ts"
HOME="$PIC" run_install "$WORK/pi-c-u1.log" "$PIR/install.sh" --update
check "pi --copy --update: new extension copied"     test -f "$PIC/.pi/agent/extensions/zz-new-ext.ts" -a ! -L "$PIC/.pi/agent/extensions/zz-new-ext.ts"
rm -f "$PIR/extensions/pi/zz-new-ext.ts"
HOME="$PIC" run_install "$WORK/pi-c-u2.log" "$PIR/install.sh" --update
check "pi --copy --update: deleted extension pruned" test ! -e "$PIC/.pi/agent/extensions/zz-new-ext.ts"
HOME="$PIC" run_install "$WORK/pi-c-un.log" "$PIR/install.sh" --harness pi --scope user --copy --uninstall
check "pi --copy: uninstall removes extensions"      test ! -e "$PIC/.pi/agent/extensions"
# Project scope install, status, update, uninstall
PIP="$WORK/pi-proj"; mkdir -p "$PIP" && git -C "$PIP" init -q
run_install "$WORK/pi-p1.log" "$REPO/install.sh" --harness pi --target "$PIP"
check "pi project: skills in .agents/skills"         test -L "$PIP/.agents/skills/code-graph"
check "pi project: extensions in .pi/extensions"     test -L "$PIP/.pi/extensions/ollama-models.ts"
run_install "$WORK/pi-p-st.log" "$REPO/install.sh" --status --target "$PIP"
check "pi project: --status reports pi"              grep -qxF "  pi (regular, links): $PIP/.agents/skills -> $REPO_SHOWN (this clone)" "$WORK/pi-p-st.log"
run_install "$WORK/pi-p-u.log" "$REPO/install.sh" --update --target "$PIP"
check "pi project: --update refreshes pi alone"      test "$(done_line "$WORK/pi-p-u.log")" = "done (update: pi:loose)"
run_install "$WORK/pi-p-un.log" "$REPO/install.sh" --harness pi --target "$PIP" --uninstall
check "pi project: uninstall leaves repo clean"      test -z "$(git -C "$PIP" status --porcelain)"

echo "== --dashboard (ai-task-dashboard) =="
check "--help documents --dashboard"                 grep -q '^  --dashboard ' "$WORK/help.txt"
check "--help documents --dashboard-from"            grep -q '^  --dashboard-from DIR' "$WORK/help.txt"
check "--help documents --no-desktop"                grep -q '^  --no-desktop ' "$WORK/help.txt"
MOCK_DASH="$WORK/mock-dashboard"
mkdir -p "$MOCK_DASH/assets"
printf '#!/usr/bin/env sh\necho "mock ai-task-dashboard"\n' > "$MOCK_DASH/ai-task-dashboard"
chmod +x "$MOCK_DASH/ai-task-dashboard"
printf '#!/usr/bin/env sh\necho "mock launcher"\n' > "$MOCK_DASH/ai-task-dashboard-launch.sh"
chmod +x "$MOCK_DASH/ai-task-dashboard-launch.sh"
printf '<svg xmlns="http://www.w3.org/2000/svg"></svg>\n' > "$MOCK_DASH/assets/ai-task-dashboard.svg"
DDH="$WORK/dash-home"; mkdir -p "$DDH"
HOME="$DDH" XDG_DATA_HOME="$DDH/.local/share" AI_TASK_DASHBOARD_OS=linux \
  run_install "$WORK/dash1.log" "$REPO/install.sh" --dashboard-from "$MOCK_DASH"
check "standalone --dashboard installs binary"       test -x "$DDH/.local/bin/ai-task-dashboard"
check "standalone --dashboard installs launcher"     test -x "$DDH/.local/bin/ai-task-dashboard-launch.sh"
check "standalone --dashboard installs .desktop"     test -f "$DDH/.local/share/applications/ai-task-dashboard.desktop"
check "standalone --dashboard installs icon"         test -f "$DDH/.local/share/icons/hicolor/scalable/apps/ai-task-dashboard.svg"
HOME="$DDH" run_install "$WORK/dash-st.log" "$REPO/install.sh" --status
check "--status reports ai-task-dashboard"           grep -qxF "  ai-task-dashboard: ~/.local/bin/ai-task-dashboard" "$WORK/dash-st.log"
HOME="$DDH" XDG_DATA_HOME="$DDH/.local/share" AI_TASK_DASHBOARD_OS=linux \
  run_install "$WORK/dash-un.log" "$REPO/install.sh" --dashboard --uninstall
check "standalone --dashboard --uninstall cleans up" test ! -e "$DDH/.local/bin/ai-task-dashboard" -a ! -e "$DDH/.local/share/applications/ai-task-dashboard.desktop"
DDH2="$WORK/dash-combined"; mkdir -p "$DDH2"
HOME="$DDH2" XDG_DATA_HOME="$DDH2/.local/share" AI_TASK_DASHBOARD_OS=linux \
  run_install "$WORK/dash-c1.log" "$REPO/install.sh" --harness claude --scope user --dashboard-from "$MOCK_DASH" --no-desktop
check "combined: claude skills installed"            test -L "$DDH2/.claude/skills/ai-task"
check "combined: dashboard binary installed"         test -x "$DDH2/.local/bin/ai-task-dashboard"
check "combined --no-desktop: no .desktop file"      test ! -e "$DDH2/.local/share/applications/ai-task-dashboard.desktop"
HOME="$DDH2" XDG_DATA_HOME="$DDH2/.local/share" AI_TASK_DASHBOARD_OS=linux \
  run_install "$WORK/dash-c2.log" "$REPO/install.sh" --harness claude --scope user --dashboard --uninstall
check "combined uninstall: claude + dashboard gone"  test ! -e "$DDH2/.claude/skills/ai-task" -a ! -e "$DDH2/.local/bin/ai-task-dashboard"
# shellcheck disable=SC2016  # single quotes are intended: $0 expands inside bash -c
check "--update rejects --dashboard"                 bash -c '! "$0" --update --dashboard >/dev/null 2>&1' "$REPO/install.sh"
# shellcheck disable=SC2016  # single quotes are intended: $0 expands inside bash -c
check "--status rejects --dashboard"                 bash -c '! "$0" --status --dashboard >/dev/null 2>&1' "$REPO/install.sh"

check "this checkout was not modified"        test "$(git -C "$REPO" status --porcelain)" = "$BEFORE"

if [ "$fail" -ne 0 ]; then
  echo "install check FAILED; last installer output:"; tail -n 25 "$WORK/project.log" "$WORK/user.log"
  exit 1
fi
echo "install check passed"
