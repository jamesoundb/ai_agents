#!/usr/bin/env python3
"""Tests for compass.py on the dungeon-map Gitea fixture (../dungeon-map/tests/fixture/gitea), in a
scratch ai-task workspace made by ../ai-task/scripts/ai-task init. Offline: "cloned" repositories are
local git repos whose origin is the fixture's URL. Stdlib only:  python3 tests/test_compass.py
"""
import contextlib
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SKILLS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(SKILLS, "compass", "scripts"))
import compass  # noqa: E402
import dungeonmap as dm  # noqa: E402  (compass put its directory on sys.path)

FIXTURE = os.path.join(SKILLS, "dungeon-map", "tests", "fixture", "gitea")
AI_TASK = os.path.join(SKILLS, "ai-task", "scripts", "ai-task")


def run(*argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            rc = compass.main(list(argv))
        except SystemExit as e:
            rc = e.code
    return rc, buf.getvalue()


class Compass(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="compass-test-")
        cls.cache = os.path.join(cls.tmp, "cache")
        with contextlib.redirect_stdout(io.StringIO()):
            rc = dm.main(["--cache", cls.cache, "build", "localhost:3300/dmtest", "--provider", "gitea", "--from", FIXTURE])
        assert rc == 0

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def setUp(self):
        self.ws = tempfile.mkdtemp(prefix="ws-", dir=self.tmp)
        subprocess.run([AI_TASK, "init"], cwd=self.ws, check=True, capture_output=True)
        self.cwd = os.getcwd()
        # The workspace is the scratch one this test made: a developer's exported AI_WORKSPACE
        # would win over the working directory, and seed would write into that workspace.
        self.ai_workspace = os.environ.pop("AI_WORKSPACE", None)
        os.chdir(self.ws)

    def tearDown(self):
        os.chdir(self.cwd)
        if self.ai_workspace is not None:
            os.environ["AI_WORKSPACE"] = self.ai_workspace

    def c(self, *argv):
        return run(*argv[:1], "--cache", self.cache, *argv[1:])

    def fake_clone(self, name, url):
        d = os.path.join(self.ws, name)
        subprocess.run(["git", "init", "-q", d], check=True)
        subprocess.run(["git", "-C", d, "remote", "add", "origin", url], check=True)

    # ---- queries
    def test_plan_proposes_the_matching_repos_with_reasons_and_related(self):
        rc, out = self.c("plan", "refunds fail for card payments in checkout")
        self.assertEqual(rc, 0, out)
        proposed = out.split("proposed (clone these):\n")[1].split("\n\n")[0]
        self.assertIn("dmtest/payments-api", proposed.splitlines()[0])
        self.assertIn("dmtest/checkout-web", proposed)
        self.assertIn("why: matches refunds (description)", proposed)
        related = out.split("related (")[1].split("\n\n")[0]
        self.assertIn("dmtest/payments-api depends on it: git submodule: .gitmodules:3", related)
        self.assertIn("dmtest/checkout-web depends on it: npm dependency: package.json:5", related)

    def test_archived_repos_are_not_proposed(self):
        rc, out = self.c("plan", "the old monolith")
        self.assertEqual(rc, 1)
        self.assertNotIn("proposed", out)
        self.assertIn("only archived repositories match: dmtest/legacy-billing", out)
        rc, out = self.c("find", "billing")
        self.assertIn("dmtest/legacy-billing [archived]", out)

    def test_show_both_directions(self):
        rc, out = self.c("show", "ui-kit", "platform-lib")
        self.assertEqual(rc, 0, out)
        self.assertIn("used by (3):\n    dmtest/checkout-web (npm dependency: package.json:5 in dmtest/checkout-web)", out)
        self.assertIn("dmtest/js-mono (npm lockfile (transitive): package-lock.json:7 in dmtest/js-mono)", out)
        self.assertIn("used by (5):", out)  # also dev-stack, scripts-app, ci-env, gha-env (dev / CI environments)
        self.assertIn("    dmtest/payments-api (Go module: go.mod:6 in dmtest/payments-api)", out)
        self.assertIn("    dmtest/scripts-app (script: Makefile:2 in dmtest/scripts-app, heuristic)", out)

    def test_show_lists_gaps_and_internal_references_with_no_repository(self):
        rc, out = self.c("show", "checkout-web", "big-monorepo")
        self.assertEqual(rc, 0, out)
        self.assertIn("internal references with no repository in the map (1):\n"
                      "    @dmtest/analytics (npm, package.json:6; npm scope @dmtest is the org's)", out)
        self.assertIn("localhost:3300/dmtest/big-monorepo [read incompletely]", out)
        self.assertIn("  gap: 1 manifest(s) over 512 KB not read: packages/huge/package.json", out)

    # ---- deps: the closure of a build / test environment
    def test_deps_follows_three_levels_with_the_chain_of_evidence(self):
        rc, out = self.c("deps", "checkout-web")
        self.assertEqual(rc, 0, out)
        self.assertIn("closure of dmtest/checkout-web (kinds: build, ci, dev, deploy, runtime): 3 repositories", out)
        self.assertIn("  dmtest/ci-actions  [ci]\n      dmtest/checkout-web -> dmtest/ui-kit (npm dependency: "
                      "package.json:5) -> dmtest/design-tokens (npm dependency: package.json:5) -> dmtest/ci-actions "
                      "(CI action: .gitea/workflows/ci.yml:7)", out)

    def test_deps_reports_a_cycle_once(self):
        rc, out = self.c("deps", "checkout-web")
        self.assertIn("cycles (1):\n  dmtest/design-tokens -> dmtest/ui-kit (npm dependency: package.json:5) -> "
                      "dmtest/design-tokens (npm dependency: package.json:5)\n", out)

    def test_deps_kind_filter_leaves_out_other_environments(self):
        rc, out = self.c("deps", "checkout-web", "--kinds", "build")
        self.assertIn("(kinds: build): 2 repositories", out)
        self.assertNotIn("ci-actions", out)
        rc, out = self.c("deps", "checkout-web", "--kinds", "ci,nope")
        self.assertEqual(rc, 2)

    def test_deps_of_a_gitops_environment(self):
        """Every repository the environment pulls: three images, a chart, a Kustomize base, an Argo
        CD Application; image edges say they match by image path; the missing image fails the verdict."""
        rc, out = self.c("deps", "gitops-env", "--kinds", "deploy")
        self.assertEqual(rc, 0, out)
        self.assertIn("verdict: incomplete", out)
        self.assertIn("closure of dmtest/gitops-env (kinds: deploy): 6 repositories", out)
        for line in ("dmtest/gitops-env -> dmtest/svc-web (Kubernetes manifest image: apps/web/deployment.yaml:15, image path match)",
                     "dmtest/gitops-env -> dmtest/svc-api (Terraform container image: terraform/main.tf:6, image path match)",
                     "dmtest/gitops-env -> dmtest/svc-worker (Kustomize remote base / image / chart: apps/worker/kustomization.yaml:6, image path match)",
                     "dmtest/gitops-env -> dmtest/service-chart (helmfile release: helmfile.yaml:8)",
                     "dmtest/gitops-env -> dmtest/k8s-bases (jsonnet-bundler dependency: jsonnetfile.json:7)",
                     "dmtest/gitops-env -> dmtest/infra-live (Argo CD source: argocd/apps.yaml:7)"):
            self.assertIn(line, out)
        self.assertIn("dmtest/gitops-env -> dmtest/svc-missing (flux, flux/sources.yaml:37; image path dmtest/)", out)
        rc, out = self.c("show", "gitops-env")
        for via in ("Kustomize remote base / image / chart: apps/worker/kustomization.yaml:2",
                    "Flux source / release: flux/sources.yaml:6", "Argo CD source: argocd/apps.yaml:17",
                    "Helm values image: apps/api/values.yaml:3", "Terraform helm_release: terraform/main.tf:26"):
            self.assertIn(via, out)

    def test_from_a_saved_snapshot_without_a_cache(self):
        """dungeon-map-saved-org on Claude Code: ~/.cache is read-only and /tmp empties between calls,
        so `build --from` can't keep a map; compass --from replays the snapshot for one call."""
        fixture = os.path.join(HERE, "..", "..", "dungeon-map", "tests", "fixture", "gitea")
        rc, out = run("--cache", os.path.join(self.tmp, "nothing-here"), "--from", fixture, "show", "platform-lib")
        self.assertEqual(rc, 0, out)
        self.assertIn("dmtest/payments-api (Go module: go.mod:6", out)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "nothing-here")))  # nothing written to the cache
        bare = os.path.join(self.tmp, "bare")
        os.makedirs(bare)
        shutil.copy(os.path.join(fixture, "responses.json"), bare)
        rc, out = run("--from", bare, "show", "platform-lib")
        self.assertEqual(rc, 2)
        self.assertIn("--from-target HOST/ORG", out)
        rc, out = run("--from", bare, "--from-target", "localhost:3300/dmtest", "--from-provider", "gitea", "show", "platform-lib")
        self.assertEqual(rc, 0, out)

    def test_edges_say_which_registry_they_went_through(self):
        rc, out = self.c("show", "env-registries")
        for line in ("dmtest/reg-google (Kubernetes manifest image: k8s/images.yaml:7, via us-docker.pkg.dev/dmtest-prod/apps/reg-google-api)",
                     "dmtest/reg-aws (Kubernetes manifest image: k8s/images.yaml:8, via 123456789012.dkr.ecr.us-east-1.amazonaws.com/reg-aws-api)",
                     "dmtest/reg-gcr (container base image: Dockerfile:1, via gcr.io/dmtest-prod/reg-gcr-base)"):
            self.assertIn(line, out)
        self.assertNotIn("dmtest/nginx", out)  # Docker Hub's nginx is not the org's nginx repository
        rc, out = self.c("deps", "pkg-consumer", "--kinds", "build,deploy")
        for line in ("dmtest/pkg-consumer -> dmtest/reg-github (npm dependency: package.json:6, via npm.pkg.github.com)",
                     "dmtest/pkg-consumer -> dmtest/reg-nexus (Maven dependency: pom.xml:7, via nexus.dmtest.example/repository/maven-releases)",
                     "dmtest/pkg-consumer -> dmtest/reg-google (Python dependency: requirements.txt:2, via us-python.pkg.dev/dmtest-prod/py)"):
            self.assertIn(line, out)
        self.assertNotIn("left-pad-fork", out)  # left-pad comes from npmjs
        rc, out = self.c("deps", "env-registries", "--kinds", "deploy")
        self.assertIn("no repository publishes 123456789012.dkr.ecr.us-east-1.amazonaws.com/reg-missing", out)

    def test_mock_applications_against_their_answer_keys(self):
        """Recall, precision and verdict for each mock application of mock_apps.json: every repository
        it needs is in the closure or named by a gap, nothing else is in the closure."""
        with open(os.path.join(HERE, "mock_apps.json"), encoding="utf-8") as f:
            keys = {k: v for k, v in json.load(f).items() if not k.startswith("_")}
        for app, key in keys.items():
            with self.subTest(app=app):
                rc, out = self.c("deps", app, "--kinds", key["kinds"])
                closure, _, gaps = out.partition("\nverdict: ")
                found = set(re.findall(r"^  (\S+)", closure, re.M))
                for repo in key["needs"]:
                    if repo not in found:
                        self.assertIn(key.get("gap_names", {}).get(repo, f"no gap for {repo}"), gaps)
                self.assertEqual(found - set(key["needs"]) - set(key.get("accepted_extra", {})), set())
                self.assertTrue(gaps.startswith(key["verdict"]), gaps)

        rc, out = self.c("deps", "checkout-web")
        self.assertIn("verdict: incomplete (2 gaps)", out)
        self.assertRegex(out, r"- localhost:3300/brand is not in the map \(dmtest/design-tokens -> localhost/brand/fonts "
                              r"\(submodule, \.gitmodules:3\)\); add it: \S*run\.sh build localhost:3300/brand --provider gitea")
        # a short `uses: actions/checkout@v4` comes from Gitea's DEFAULT_ACTIONS_URL, not this host
        self.assertNotIn("localhost:3300/actions", out)

    def test_deps_verdict_names_an_internal_reference_with_no_repository(self):
        rc, out = self.c("deps", "checkout-web", "--kinds", "build")
        self.assertIn("- dmtest/checkout-web -> @dmtest/analytics (npm, package.json:6; npm scope @dmtest is the org's): "
                      "no repository in the map provides it", out)

    def test_deps_complete_when_nothing_is_missing(self):
        rc, out = self.c("deps", "platform-lib")
        self.assertIn("0 repositories (nothing in the map)", out)
        self.assertIn("verdict: complete", out)

    def test_deps_depth_limit_is_a_gap(self):
        rc, out = self.c("deps", "checkout-web", "--depth", "1")
        self.assertIn("depth 1): 1 repositories", out)
        self.assertIn("- --depth 1: 1 dependencies past it not followed (dmtest/design-tokens)", out)

    def test_deps_archived_dependency_is_a_gap(self):
        m = dm.load_map(self.cache)
        k = "localhost:3300/dmtest/design-tokens"
        m.repos[k]["archived"] = 1
        gaps = compass.verdict_gaps(m, [k], set(dm.EDGE_KINDS), [], None, 10 ** 6)
        self.assertIn(("archived", "dmtest/design-tokens is archived: check the build still uses it, and which "
                                   "repository replaced it"), gaps)

    def test_unread_test_code_is_a_gap_only_for_dev(self):
        m = dm.load_map(self.cache)
        k = "localhost:3300/dmtest/design-tokens"
        m.repos[k]["gaps"] = [{"kind": "testcode-cap", "found": 12, "read": 10, "detail": "at most 10 a repository"}]
        text = ("read-incompletely", "dmtest/design-tokens: read 10 of 12 integration test files (at most 10 a repository)")
        self.assertIn(text, compass.verdict_gaps(m, [k], {"build", "dev"}, [], None, 10 ** 6))
        self.assertNotIn(text, compass.verdict_gaps(m, [k], {"build"}, [], None, 10 ** 6))

    def test_a_repository_used_as_data_is_a_leaf(self):
        def e(src, dst, via):
            return {"src": src, "dst": dst, "via": via, "kind": dm.VIA_KIND[via]}
        m = types.SimpleNamespace(edges=[e("app", "example-apps", "test-git"), e("example-apps", "lib", "go"),
                                         e("app", "tools", "ci-script"), e("tools", "tool-lib", "go")])
        order, _via, _cut = compass.closure(m, ["app"], set(dm.EDGE_KINDS), None, False)
        # the test only reads example-apps' files; a cloned tool may be built, so its library counts
        self.assertEqual(sorted(order), ["example-apps", "tool-lib", "tools"])

    def test_deps_check_lists_the_missing_transitive_repositories(self):
        self.fake_clone("checkout-web", "http://localhost:3300/dmtest/checkout-web.git")
        self.fake_clone("ui-kit", "http://localhost:3300/dmtest/ui-kit.git")
        rc, out = self.c("deps", "checkout-web", "--check")
        self.assertEqual(rc, 1, out)
        self.assertIn("is missing 2 of 4 repositories:", out)
        self.assertIn("  missing  dmtest/design-tokens (dmtest/checkout-web -> dmtest/ui-kit", out)
        self.fake_clone("design-tokens", "http://localhost:3300/dmtest/design-tokens.git")
        self.fake_clone("ci-actions", "http://localhost:3300/dmtest/ci-actions.git")
        rc, out = self.c("deps", "checkout-web", "--check")
        self.assertEqual(rc, 0, out)
        self.assertIn("has all 4 repositories", out)

    def test_deps_handoff_clones_the_whole_closure(self):
        self.fake_clone("checkout-web", "http://localhost:3300/dmtest/checkout-web.git")
        rc, out = self.c("deps", "checkout-web", "--handoff", "--slug", "web-env")
        self.assertEqual(rc, 0, out)
        nxt = out.split("next (one command per call):\n")[1].splitlines()
        self.assertEqual(nxt[:3], [f"  .ai/bin/ai-task clone http://localhost:3300/dmtest/{n}.git"
                                   for n in ("ui-kit", "design-tokens", "ci-actions")])
        self.assertEqual(nxt[4], "  .ai/bin/ai-task start web-env checkout-web ui-kit design-tokens ci-actions")

    def test_deps_follows_a_polyglot_repository_only_in_the_ecosystem_that_reached_it(self):
        """Found live on temporalio: samples-java uses ai-integrations' Java part, and the closure then
        took in sdk-go, sdk-python, sdk-dotnet and sdk-rust through its other parts (16 repositories
        instead of 3)."""
        m = dm.Map()
        for k in ("app", "mono", "jvmlib", "golib", "proto"):
            m.repos[f"h/o/{k}"] = {"path": f"o/{k}", "archived": 0, "fork": 0, "gaps": []}

        def edge(src, dst, via):
            return {"src": f"h/o/{src}", "dst": f"h/o/{dst}", "via": via, "kind": dm.VIA_KIND[via],
                    "file": "f", "line": 1, "match": "exact"}
        m.edges = [edge("app", "mono", "gradle"), edge("mono", "jvmlib", "maven"), edge("mono", "golib", "go"),
                   edge("mono", "proto", "submodule")]
        other = {}
        order, via, _ = compass.closure(m, ["h/o/app"], {"build"}, other=other)
        self.assertEqual(sorted(order), ["h/o/jvmlib", "h/o/mono", "h/o/proto"])  # neutral submodule kept
        self.assertEqual(other, {"h/o/mono": {"go"}})
        order, _, _ = compass.closure(m, ["h/o/app"], {"build"}, all_ecosystems=True)
        self.assertIn("h/o/golib", order)
        order, _, _ = compass.closure(m, ["h/o/mono"], {"build"})  # a root is followed in every ecosystem
        self.assertIn("h/o/golib", order)

    def test_every_via_has_an_ecosystem_or_is_neutral(self):
        neutral = {"submodule", "image", "terraform", "helm", "ci-include", "ci-trigger", "ci-component", "workflow",
                   "action", "bazel", "registry",
                   # local dev and CI job environments belong to no language: followed from any repository
                   "compose", "devcontainer", "skaffold", "tilt", "earthly", "nix", "nix-lock", "script",
                   "testcontainers", "ci-image", "ci-needs", "ci-checkout", "ci-script",
                   # and so are deployment and test environment definitions
                   "k8s", "helm-values", "helmfile", "kustomize", "argocd", "flux", "terraform-image",
                   "terraform-helm", "jsonnet", "chart-name", "manifest-git", "test-git"}
        self.assertEqual(set(dm.VIA_KIND) - set(dm.VIA_FAMILY), neutral)

    def test_every_edge_kind_has_compass_text(self):
        self.assertEqual(set(compass.VIA_TEXT), set(dm.VIA_KIND))
        self.assertTrue({e["kind"] for e in dm.load_map(self.cache).edges} <= set(dm.EDGE_KINDS))

    def test_find_by_topic_and_language(self):
        rc, out = self.c("find", "--topic", "helm")
        self.assertEqual([l.split(" ")[0] for l in out.splitlines()], ["dmtest/catalog-env", "dmtest/helm-charts", "dmtest/infra-live", "dmtest/service-chart"])
        rc, out = self.c("find", "--language", "HCL")  # gitops-env too: Gitea counts its terraform/main.tf
        self.assertEqual([l.split(" ")[0] for l in out.splitlines()],
                         ["dmtest/gitops-env", "dmtest/infra-live", "dmtest/terraform-google-network"], out)

    def test_cache_flag_before_the_command_like_dungeon_map(self):
        rc, out = run("--cache", self.cache, "show", "ui-kit")
        self.assertEqual(rc, 0, out)
        self.assertIn("dmtest/ui-kit", out)

    def test_unknown_and_ambiguous_names(self):
        rc, out = self.c("show", "nope")
        self.assertEqual(rc, 1)
        self.assertIn("no repository 'nope' in the map", out)

    # ---- handoff to ai-task
    def test_handoff_skips_present_clones_and_flags_a_basename_clash(self):
        self.fake_clone("payments-api", "http://localhost:3300/dmtest/payments-api.git")
        self.fake_clone("proto", "https://github.com/someone-else/proto.git")
        rc, out = self.c("handoff", "payments-api", "proto", "ui-kit", "--slug", "fix-refunds")
        self.assertEqual(rc, 0, out)
        self.assertIn("have     dmtest/payments-api -> payments-api/", out)
        self.assertIn("CLASH    dmtest/proto: proto/ already holds another repository (github.com/someone-else/proto)", out)
        nxt = out.split("next (one command per call):\n")[1].splitlines()
        self.assertEqual(nxt[0], "  .ai/bin/ai-task clone http://localhost:3300/dmtest/ui-kit.git")
        # the map was read from --cache, so seed must read the same one
        self.assertTrue(nxt[1].endswith(f"run.sh --cache {self.cache} seed dmtest/ui-kit"), nxt[1])
        self.assertEqual(nxt[2], "  .ai/bin/ai-task start fix-refunds payments-api ui-kit")

    def test_handoff_from_a_subdirectory_names_the_root(self):
        os.makedirs(os.path.join(self.ws, "sub"))
        os.chdir(os.path.join(self.ws, "sub"))
        rc, out = self.c("handoff", "ui-kit")
        self.assertIn(f"(run these from the workspace root {os.path.realpath(self.ws)})", out.replace(self.ws, os.path.realpath(self.ws)))
        self.assertIn(os.path.join(".ai", "bin", "ai-task") + " clone", out)
        self.assertIn(f"{compass.RUN} --cache {self.cache} seed dmtest/ui-kit", out)

    def test_workspace_is_found_as_ai_task_finds_it(self):
        # Other tools create folders named .ai too: like ai-task, compass needs .ai/ai_work_logs/,
        # so a stray .ai/ in a subdirectory does not become the workspace.
        sub = os.path.join(self.ws, "sub")
        os.makedirs(os.path.join(sub, ".ai"))
        self.assertEqual(os.path.realpath(compass.find_workspace(sub)), os.path.realpath(self.ws))
        # AI_WORKSPACE names the workspace when no --workspace is given, from any directory.
        outside = tempfile.mkdtemp(dir=self.tmp)
        os.chdir(outside)
        old = os.environ.get("AI_WORKSPACE")
        os.environ["AI_WORKSPACE"] = self.ws
        try:
            self.assertEqual(os.path.realpath(compass.find_workspace()), os.path.realpath(self.ws))
        finally:
            if old is None:
                os.environ.pop("AI_WORKSPACE")
            else:
                os.environ["AI_WORKSPACE"] = old

    def test_handoff_without_a_workspace(self):
        bare = tempfile.mkdtemp(dir=self.tmp)
        rc, out = self.c("handoff", "ui-kit", "--workspace", bare)
        self.assertEqual(rc, 1)
        self.assertIn("no ai-task workspace", out)

    def test_clone_spec(self):
        gh = {"host": "github.com", "path": "acme/api", "clone_https": "https://github.com/acme/api.git",
              "clone_ssh": "git@github.com:acme/api.git", "web_url": ""}
        self.assertEqual(compass.clone_spec(gh), "acme/api")  # ai-task resolves owner/name on github.com
        self.assertEqual(compass.clone_spec(gh, ssh=True), "git@github.com:acme/api.git")
        gl = dict(gh, host="gitlab.com", path="acme/sub/api", clone_https="https://gitlab.com/acme/sub/api.git")
        self.assertEqual(compass.clone_spec(gl), "https://gitlab.com/acme/sub/api.git")

    # ---- seed
    def test_seed_writes_a_block_and_rewrites_it_in_place(self):
        ref = os.path.join(self.ws, ".ai", "instructions", "reference", "payments-api.md")
        with open(ref, "w") as f:
            f.write("# payments-api\n\nLiving reference: architecture, setup, gotchas. Not a worklog.\n\n## Gotchas\n\n- mine\n")
        rc, out = self.c("seed", "payments-api")
        self.assertEqual(rc, 0, out)
        rc, out = self.c("seed", "payments-api")
        with open(ref) as f:
            text = f.read()
        self.assertEqual(text.count(compass.BEGIN), 1)
        self.assertIn("- mine\n", text)
        self.assertIn("- Depends on: dmtest/proto (git submodule: .gitmodules:3)", text)
        self.assertTrue(text.startswith("# payments-api\n"))

    def test_seed_before_clone_uses_ai_task_header(self):
        rc, out = self.c("seed", "ui-kit")
        with open(os.path.join(self.ws, ".ai", "instructions", "reference", "ui-kit.md")) as f:
            text = f.read()
        self.assertTrue(text.startswith("# ui-kit\n\nLiving reference: architecture, setup, gotchas. Not a worklog.\n"))
        self.assertIn("- Used by: dmtest/checkout-web", text)

    # ---- map missing or stale
    def test_missing_map_points_to_dungeon_map(self):
        rc, out = run("status", "--cache", os.path.join(self.tmp, "empty"))
        self.assertEqual(rc, 1)
        self.assertIn("no dungeon map", out)
        self.assertIn("dungeon-map/scripts/run.sh build https://github.com/ORG", out)

    def test_stale_map_is_reported_with_the_rebuild_command(self):
        cache = os.path.join(self.tmp, "stale")
        shutil.copytree(self.cache, cache)
        db = sqlite3.connect(dm.graph_path("localhost:3300", "dmtest", cache))
        db.execute("UPDATE meta SET value='2026-01-01T00:00:00Z' WHERE key='built_at'")
        db.commit()
        db.close()
        rc, out = run("plan", "payments", "--cache", cache)
        self.assertRegex(out, r"stale: localhost:3300/dmtest was built \d+ days ago; .* build localhost:3300/dmtest --provider gitea")


if __name__ == "__main__":
    unittest.main(verbosity=1)
