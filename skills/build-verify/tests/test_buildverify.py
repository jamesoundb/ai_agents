#!/usr/bin/env python3
"""Tests for build-verify on the dungeon-map Gitea fixture (../dungeon-map/tests/fixture/gitea) and
its mock applications (../compass/tests/mock_apps.json), in a scratch ai-task workspace. Offline:
"cloned" repositories are local git repos made from tests/org with their origin set to the
fixture's URL, and the resolvers (go, npm, python3 -m pip, mvn, helm) are fake CLIs on PATH
(fake_tool.py) answering with recorded output. The runtime pass uses the real code-graph engine
and is skipped where it is not set up. Stdlib only:  python3 tests/test_buildverify.py
"""
import contextlib
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SKILLS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(SKILLS, "build-verify", "scripts"))
import buildverify as bv  # noqa: E402
import dungeonmap as dm  # noqa: E402  (buildverify put compass's directory on sys.path)

FIXTURE = os.path.join(SKILLS, "dungeon-map", "tests", "fixture", "gitea")
ORG = os.path.join(SKILLS, "dungeon-map", "tests", "org")
AI_TASK = os.path.join(SKILLS, "ai-task", "scripts", "ai-task")
FAKE = os.path.join(HERE, "fake_tool.py")
with open(os.path.join(SKILLS, "compass", "tests", "mock_apps.json"), encoding="utf-8") as _f:
    KEYS = json.load(_f)
GITEA_NPM = "http://localhost:3300/api/packages/dmtest/npm"
# What `npm install --package-lock-only` writes for ledger-ui's registry dependencies: the published
# @dmtest/chart-widgets@2.0.3 depends on @dmtest/date-utils, which its default branch no longer
# declares; left-pad comes from the public registry (not the org's fork of it).
LEDGER_LOCK = json.dumps({"name": "build-verify-probe", "lockfileVersion": 3, "packages": {
    "": {"name": "build-verify-probe", "dependencies": {"@dmtest/chart-widgets": "^2.0.0", "left-pad": "^1.3.0"}},
    "node_modules/@dmtest/chart-widgets": {
        "version": "2.0.3", "dependencies": {"@dmtest/date-utils": "^1.1.0"},
        "resolved": f"{GITEA_NPM}/@dmtest%2Fchart-widgets/-/2.0.3/chart-widgets-2.0.3.tgz"},
    "node_modules/@dmtest/date-utils": {
        "version": "1.1.0", "resolved": f"{GITEA_NPM}/@dmtest%2Fdate-utils/-/1.1.0/date-utils-1.1.0.tgz"},
    "node_modules/left-pad": {"version": "1.3.0", "resolved": "https://registry.npmjs.org/left-pad/-/left-pad-1.3.0.tgz"},
}}, indent=2)
# go list output for storefront (module path, version; the main module's own packages included)
GO_BUILD = ("localhost:3300/dmtest/storefront\t\nlocalhost:3300/dmtest/storefront\t\n\n"
            "localhost:3300/dmtest/cart-lib\tv0.3.0\nlocalhost:3300/shared/telemetry\tv1.2.0\n"
            "google.golang.org/grpc\tv1.64.0\n")
GO_TEST = GO_BUILD + "github.com/stretchr/testify\tv1.9.0\n"
GO_ALL = ("localhost:3300/dmtest/storefront\nlocalhost:3300/dmtest/cart-lib\nlocalhost:3300/dmtest/cart-testkit\n"
          "localhost:3300/shared/telemetry\ngoogle.golang.org/grpc\ngithub.com/stretchr/testify\n")
GO_RULES = [{"tool": "go", "has": ["list", "-deps", "-test"], "stdout": GO_TEST},
            # progress on stderr is not an error (flux2: `go: downloading ...` made the resolver look failed)
            {"tool": "go", "has": ["list", "-deps"], "stdout": GO_BUILD,
             "stderr": "go: downloading localhost:3300/dmtest/cart-lib v0.3.0\ngo: finding module for package x\n"},
            {"tool": "go", "has": ["list", "-m", "all"], "stdout": GO_ALL}]
HELM_OUT = """---
# Source: catalog-chart/templates/deployment.yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: catalog-catalog
spec:
  template:
    spec:
      containers:
        - name: catalog
          image: "localhost:3300/dmtest/catalog-api:1.8.0"
"""


def git(*args, cwd=None):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


class BuildVerify(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="build-verify-test-")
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
        self.bin = tempfile.mkdtemp(prefix="bin-", dir=self.tmp)
        self.log = os.path.join(self.bin, "calls.jsonl")
        self.rules = os.path.join(self.bin, "rules.json")
        self.cwd, self.env = os.getcwd(), dict(os.environ)
        # The workspace is the scratch one this test made: a developer's exported AI_WORKSPACE would
        # win over the working directory (compass finds workspaces as ai-task does).
        os.environ.pop("AI_WORKSPACE", None)
        os.chdir(self.ws)

    def tearDown(self):
        os.chdir(self.cwd)
        os.environ.clear()
        os.environ.update(self.env)

    def clone(self, *names):
        """tests/org/<name> as a local clone in the workspace, origin the fixture's URL."""
        for name in names:
            d = os.path.join(self.ws, name)
            for base, _, files in os.walk(os.path.join(ORG, name)):
                for f in files:
                    src = os.path.join(base, f)
                    dst = os.path.join(d, os.path.relpath(src, os.path.join(ORG, name)))
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    with open(src, encoding="utf-8") as fh:
                        text = fh.read().replace("{HOST}", "localhost:3300").replace("{ORGTITLE}", "Dmtest") \
                            .replace("{ORG}", "dmtest")
                    with open(dst, "w", encoding="utf-8") as fh:
                        fh.write(text)
            git("init", "-q", "-b", "main", d)
            git("-C", d, "add", "-A")
            git("-C", d, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "init")
            git("-C", d, "remote", "add", "origin", f"http://localhost:3300/dmtest/{name}.git")
        return os.path.join(self.ws, names[0])

    def fake(self, rules, tools=("go", "npm", "mvn", "helm", "kubectl", "kustomize", "python3")):
        """Fake CLIs on PATH answering from rules; the real python3 stays available as BV_REAL_PY."""
        for t in tools:
            p = os.path.join(self.bin, t)
            with open(p, "w", encoding="utf-8") as fh:
                fh.write(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE}" {t} "$@"\n')
            os.chmod(p, 0o755)
        with open(self.rules, "w", encoding="utf-8") as fh:
            json.dump(rules, fh)
        os.environ.update({"PATH": self.bin + os.pathsep + os.environ["PATH"], "BV_FAKE_LOG": self.log,
                           "BV_FAKE_RULES": self.rules})

    def calls(self, tool=None):
        if not os.path.exists(self.log):
            return []
        with open(self.log, encoding="utf-8") as fh:
            rows = [json.loads(ln) for ln in fh]
        return [r for r in rows if tool is None or r["tool"] == tool]

    def check(self, *argv, cache=None):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            try:
                rc = bv.main(["--cache", cache or self.cache, "check", *argv])
            except SystemExit as e:
                rc = e.code
        return rc, buf.getvalue()

    def check_json(self, *argv, cache=None):
        rc, out = self.check(*argv, "--json", cache=cache)
        return rc, json.loads(out[out.index("{"):]), out

    def assertClean(self, d):
        """Nothing written into the clone (resolvers work in temporary copies)."""
        st = subprocess.run(["git", "-C", d, "status", "--porcelain"], capture_output=True, text=True).stdout
        self.assertEqual(st, "", f"the clone was changed: {st}")

    # ------------------------------------------------------------------ the mock applications

    def test_ledger_ui_a_package_only_the_published_version_needs_is_a_miss(self):
        """resolution_only: @dmtest/date-utils comes in through the published chart-widgets; the
        map reads chart-widgets' default branch, which no longer declares it."""
        app = self.clone("ledger-ui", "chart-widgets", "icons", "base-image", "left-pad-fork")
        self.fake([{"tool": "npm", "has": ["install", "--package-lock-only", "--ignore-scripts"],
                    "write": {"package-lock.json": LEDGER_LOCK}}])
        rc, j, out = self.check_json("ledger-ui", "--no-runtime")
        self.assertEqual(rc, 1, out)
        key = KEYS["ledger-ui"]
        for repo in key["needs"]:
            self.assertIn(repo, j["fetched"], out)
        misses = {x["name"]: x for x in j["misses"]}
        self.assertEqual(set(misses), set(key["resolution_only"]), out)
        miss = misses["dmtest/date-utils"]
        self.assertIn("@dmtest/chart-widgets requires it in the version the build fetched", miss["cause"])
        self.assertIn("default branch", miss["cause"])
        self.assertEqual(miss["clone"], "http://localhost:3300/dmtest/date-utils.git")
        self.assertEqual(miss["evidence"], "npm install --package-lock-only (package.json)")
        # the left-pad the build fetched is the public one: the org's fork is a removal candidate
        cands = {c["name"]: c["why"] for c in j["candidates"]}
        self.assertEqual(set(cands), set(key["accepted_extra"]), out)
        self.assertIn("from registry.npmjs.org", cands["dmtest/left-pad-fork"])
        # npm ran in a temporary copy, scripts off; the git dependency never reached npm
        (call,) = self.calls("npm")
        self.assertIn("--ignore-scripts", call["args"])
        self.assertFalse(call["cwd"].startswith(self.ws), call["cwd"])
        self.assertClean(app)
        rc, out = self.check("ledger-ui", "--no-runtime")
        self.assertIn("clone: .ai/bin/ai-task clone http://localhost:3300/dmtest/date-utils.git", out)

    def test_a_package_from_the_orgs_registry_no_repository_publishes_is_a_miss(self):
        """An unscoped package from a registry the org publishes to is internal though its name says
        nothing. From a private registry the map does not know (it may proxy the public one), it is
        an unchecked part that names the setting, not a miss."""
        self.clone("ledger-ui")
        lock = json.loads(LEDGER_LOCK)
        lock["packages"]["node_modules/ledger-format"] = {
            "version": "0.2.0", "resolved": f"{GITEA_NPM}/ledger-format/-/0.2.0/ledger-format-0.2.0.tgz"}
        self.fake([{"tool": "npm", "has": ["install"], "write": {"package-lock.json": json.dumps(lock)}}])
        rc, j, out = self.check_json("ledger-ui", "--no-runtime")
        self.assertNotIn("ledger-format", {x["name"] for x in j["misses"]}, out)
        rc, out = self.check("ledger-ui", "--no-runtime")
        self.assertIn("1 npm packages came from localhost/api/packages/dmtest/npm, a private registry the map does not "
                      "know as the org's (ledger-format)", out)
        self.assertIn("registries localhost:3300/dmtest --org localhost/api/packages/dmtest/npm", out)
        self.assertIn("--internal npm:ledger-format", out)
        # told that the org publishes there (registries.json), the package is a miss
        cache = os.path.join(self.tmp, "with-registry")
        if not os.path.exists(cache):
            shutil.copytree(self.cache, cache)
            with open(os.path.join(cache, "localhost_3300", "dmtest", "registries.json"), "w", encoding="utf-8") as fh:
                json.dump({"org": [GITEA_NPM]}, fh)
        rc, j, out = self.check_json("ledger-ui", "--no-runtime", cache=cache)
        misses = {x["name"]: x for x in j["misses"]}
        self.assertIn("ledger-format", misses, out)
        self.assertIn("fetched from localhost/api/packages/dmtest/npm, a registry the org publishes to (registries.json)",
                      misses["ledger-format"]["cause"])
        self.assertIn("find the repository that publishes ledger-format@0.2.0", misses["ledger-format"]["cause"])
        self.assertIsNone(misses["ledger-format"]["clone"])

    def test_storefront_go_modules_test_only_module_and_a_group_outside_the_map(self):
        app = self.clone("storefront", "cart-lib", "storefront-fixtures", "pricing-stub", "inventory-stub")
        self.fake(GO_RULES)
        rc, j, out = self.check_json("storefront", "--kinds", "build", "--no-runtime")
        self.assertIn("dmtest/cart-lib", j["fetched"])
        self.assertEqual(j["fetched"]["dmtest/cart-lib"], ["localhost:3300/dmtest/cart-lib v0.3.0"])
        # shared/telemetry: on the map's host, in a group the map lacks; the clone URL is derived
        misses = {x["name"]: x for x in j["misses"]}
        self.assertEqual(set(misses), {"localhost/shared/telemetry"}, out)
        self.assertIn("a group the map does not have", misses["localhost/shared/telemetry"]["cause"])
        self.assertEqual(misses["localhost/shared/telemetry"]["clone"], "http://localhost:3300/shared/telemetry.git")
        # cart-testkit: required by cart-lib's go.mod for its own tests, compiled for nobody
        cands = {c["name"]: c["why"] for c in j["candidates"]}
        self.assertEqual(set(cands), set(KEYS["storefront"]["accepted_extra"]), out)
        self.assertIn("module graph (go list -m all) but none of its packages is compiled", cands["dmtest/cart-testkit"])
        for call in self.calls("go"):
            self.assertEqual(call["args"][0], "list", call)  # never build, generate, test or mod tidy
            self.assertEqual(call["env"], {"GOFLAGS": "-mod=readonly", "GOWORK": "off"})
        self.assertClean(app)

    def test_catalog_env_rendering_resolves_the_computed_image(self):
        """--kinds deploy renders the helmfile release from the workspace clone of the chart's
        repository, and fills the computed image name from the environment's env file."""
        app = self.clone("catalog-env", "helm-charts", "catalog-api", "catalog-indexer")
        self.fake([{"tool": "helm", "has": ["template", "catalog"], "stdout": HELM_OUT}])
        rc, j, out = self.check_json("catalog-env", "--kinds", "deploy,build", "--no-runtime")
        key = KEYS["catalog-env"]
        self.assertEqual(set(j["fetched"]), set(key["needs"]), out)
        misses = {x["name"]: x for x in j["misses"]}
        self.assertEqual(set(misses), {"dmtest/catalog-indexer"}, out)
        self.assertIn("computed", misses["dmtest/catalog-indexer"]["cause"])
        self.assertIn("environments/test/indexer-job.yaml:10 with INDEXER_FLAVOR=indexer (environments/test/test.env)",
                      out)
        (call,) = self.calls("helm")
        chart = os.path.join(self.ws, "helm-charts", "charts", "catalog-chart")
        self.assertEqual(call["args"][:3], ["template", "catalog", chart])
        self.assertIn(os.path.join(app, "environments", "test", "values.yaml"), call["args"])
        self.assertIn("chart catalog-chart from the workspace clone of dmtest/helm-charts", out)
        self.assertEqual(j["candidates"], [], out)
        self.assertClean(app)

    @unittest.skipUnless(shutil.which("helm"), "helm is not installed")
    def test_catalog_env_with_the_real_helm(self):
        """The same rendering with helm itself: the chart comes from the workspace clone, so no chart
        repository is needed (offline)."""
        self.clone("catalog-env", "helm-charts", "catalog-api", "catalog-indexer")
        rc, j, out = self.check_json("catalog-env", "--kinds", "deploy,build", "--no-runtime")
        self.assertEqual(set(j["fetched"]), set(KEYS["catalog-env"]["needs"]), out)
        self.assertEqual(j["fetched"]["dmtest/catalog-api"], ["localhost:3300/dmtest/catalog-api:1.8.0"], out)

    def test_ci_is_reported_as_not_resolved(self):
        self.clone("ledger-ui")
        self.fake([{"tool": "npm", "has": ["install"], "write": {"package-lock.json": LEDGER_LOCK}}])
        rc, out = self.check("ledger-ui", "--kinds", "build,ci", "--no-runtime")
        self.assertIn("ci: what CI jobs pull (job images, checkouts, actions) is not resolved", out)

    def test_without_a_value_the_computed_image_is_a_gap(self):
        self.clone("catalog-env", "helm-charts")
        os.remove(os.path.join(self.ws, "catalog-env", "environments", "test", "test.env"))
        self.fake([{"tool": "helm", "has": ["template"], "stdout": HELM_OUT}])
        rc, out = self.check("catalog-env", "--kinds", "deploy", "--no-runtime")
        self.assertIn("needs INDEXER_FLAVOR (give --set NAME=value)", out)
        rc, j, out = self.check_json("catalog-env", "--kinds", "deploy", "--no-runtime", "--set", "INDEXER_FLAVOR=indexer")
        self.assertIn("dmtest/catalog-indexer", j["fetched"], out)

    def test_runtime_pass_matches_services_through_code_graph(self):
        """runtime_only: main.go reads RECOMMENDER_URL (default http://recommender:9000) and dials
        inventory-stub:50051; comments, localhost and documentation URLs are not services."""
        app = self.clone("storefront", "cart-lib")
        # a test that clones an org repository by URL (argo-cd's e2e tests and argocd-example-apps)
        with open(os.path.join(app, "internal", "clients", "clients_test.go"), "w", encoding="utf-8") as fh:
            fh.write('package clients\n\nconst fixtures = "http://localhost:3300/dmtest/storefront-fixtures.git"\n')
        self.fake(GO_RULES, tools=("go",))
        rc, j, out = self.check_json("storefront")
        if j["runtime"] is None:
            self.skipTest(f"code-graph engine not set up here: {out[-300:]}")
        found = {x["signal"]: x for x in j["runtime"]["found"]}
        self.assertEqual(found["env RECOMMENDER_URL"]["repos"], ["localhost:3300/dmtest/recommender"])
        self.assertEqual(found["env RECOMMENDER_URL"]["evidence"], ["main.go:17"])
        self.assertEqual(found["endpoint http://recommender:9000"]["repos"], ["localhost:3300/dmtest/recommender"])
        self.assertEqual(found["endpoint inventory-stub:50051"]["repos"], ["localhost:3300/dmtest/inventory-stub"])
        self.assertEqual(found["env DATABASE_URL"]["repos"], [])
        for decoy in ("wiki", "localhost", "pkg.go.dev", "LOG_LEVEL"):
            self.assertFalse([s for s in found if decoy in s], (decoy, sorted(found)))
        repo = found["repository dmtest/storefront-fixtures"]
        self.assertEqual((repo["repos"], repo["evidence"], repo["test"]),
                         (["localhost:3300/dmtest/storefront-fixtures"], ["internal/clients/clients_test.go:3"], True))
        runtime = {k for x in found.values() for k in x["repos"]}
        for repo in KEYS["storefront"]["runtime_only"]:
            self.assertIn(f"localhost:3300/{repo}", runtime)
        rc, out = self.check("storefront")
        self.assertIn("env RECOMMENDER_URL -> dmtest/recommender (not in the closure)", out)
        self.assertIn("clone if a local run needs it: .ai/bin/ai-task clone http://localhost:3300/dmtest/recommender.git", out)
        self.assertFalse(os.path.exists(os.path.join(app, ".ast-graph")), "the graph went into the clone")

    # ------------------------------------------------------------------ completeness of the map

    def test_a_stale_map_without_the_repository_reports_it_with_a_clone_command(self):
        stale = os.path.join(self.tmp, "stale")
        if not os.path.exists(stale):
            shutil.copytree(self.cache, stale)
            db = sqlite3.connect(os.path.join(stale, "localhost_3300", "dmtest", "map.db"))
            for table in ("repos", "provides", "requires"):
                col = "path" if table == "repos" else "repo"
                db.execute(f"DELETE FROM {table} WHERE {col} = 'dmtest/cart-lib'")
            db.commit()
            db.close()
        self.clone("storefront")
        self.fake(GO_RULES)
        rc, j, out = self.check_json("storefront", "--no-runtime", cache=stale)
        self.assertEqual(rc, 1)
        misses = {x["name"]: x for x in j["misses"]}
        self.assertIn("localhost/dmtest/cart-lib", misses, out)
        m = misses["localhost/dmtest/cart-lib"]
        self.assertIn("no repository in the map provides localhost/dmtest/cart-lib (under localhost/dmtest/)", m["cause"])
        self.assertEqual(m["clone"], "http://localhost:3300/dmtest/cart-lib.git")
        self.assertEqual(m["evidence"], "go list -deps ./... (go.mod)")

    def test_a_go_tools_module_is_listed_with_the_tools_tag(self):
        """argo-cd's hack/tools module holds only `//go:build tools` files: ./... matches nothing without the tag."""
        app = self.clone("storefront")
        os.makedirs(os.path.join(app, "hack", "tools"))
        with open(os.path.join(app, "hack", "tools", "go.mod"), "w", encoding="utf-8") as fh:
            fh.write("module localhost:3300/dmtest/storefront/hack/tools\n")
        self.fake([{"tool": "go", "has": ["-tags", "tools"], "stdout": "github.com/golangci/golangci-lint\tv2.1.0\n"},
                   {"tool": "go", "has": ["list", "-deps"], "cwd": "tools",
                    "stderr": 'go: warning: "./..." matched no packages\n'}] + GO_RULES)
        rc, j, out = self.check_json("storefront", "--no-runtime", "--dir", app)
        (go,) = [r for r in j["resolved"] if r["eco"] == "go"]
        self.assertIn("go list -deps -tags tools ./... (hack/tools/go.mod)", go["ran"])
        self.assertEqual(go["gaps"], [])
        # argo-cd's own hack/tools: no package under either tag is not a failure to resolve
        self.fake([{"tool": "go", "has": ["list", "-deps"], "cwd": "tools",
                    "stderr": 'go: warning: "./..." matched no packages\n'}] + GO_RULES)
        rc, j, out = self.check_json("storefront", "--no-runtime", "--dir", app)
        (go,) = [r for r in j["resolved"] if r["eco"] == "go"]
        self.assertIn("go list -deps -tags tools ./... (hack/tools/go.mod): no packages", go["ran"])
        self.assertEqual(go["gaps"], [])

    def test_no_network_is_one_clean_line(self):
        self.clone("storefront")
        self.fake([{"tool": "go", "has": ["list"], "rc": 1,
                    "stderr": "go: localhost:3300/dmtest/cart-lib@v0.3.0: Get \"https://proxy.golang.org/...\": dial tcp: "
                              "lookup proxy.golang.org on 127.0.0.53:53: Temporary failure in name resolution\n"}])
        rc, out = self.check("storefront", "--no-runtime")
        self.assertEqual(rc, 3)
        self.assertEqual(len(out.strip().splitlines()), 1, out)
        self.assertRegex(out, r"^build-verify: no network access \(go: Temporary failure in name resolution\); run it "
                              r"where the network is reachable: .*run\.sh check dmtest/storefront --kinds build\n$")

    def test_no_credential_reaches_the_output(self):
        self.clone("ledger-ui")
        self.fake([{"tool": "npm", "has": ["install"], "rc": 1,
                    "stderr": "npm error 401 Unauthorized - GET https://ci:s3cr3tvalue@npm.dmtest.example.com/@dmtest%2f"
                              "chart-widgets - //npm.dmtest.example.com/:_authToken=npm_SECRET123 glpat-abcdefgh12345678\n"}])
        rc, out = self.check("ledger-ui", "--no-runtime")
        self.assertIn("npm error 401 Unauthorized", out)
        for secret in ("s3cr3tvalue", "npm_SECRET123", "glpat-abcdefgh12345678"):
            self.assertNotIn(secret, out)

    # ------------------------------------------------------------------ ecosystems

    def test_submodules_are_read_recursively_at_their_pinned_commits(self):
        """A submodule that is not checked out and not in the workspace is read through a
        temporary blobless clone, for its own submodules."""
        bare = os.path.join(self.tmp, "bare-" + os.path.basename(self.ws), "dmtest")
        os.makedirs(bare)

        def repo(name, gitmodules=None, link=None):
            d = os.path.join(self.tmp, "src-" + name + os.path.basename(self.ws))
            os.makedirs(d)
            git("init", "-q", "-b", "main", d)
            with open(os.path.join(d, "README.md"), "w", encoding="utf-8") as fh:
                fh.write(name)
            if gitmodules:
                with open(os.path.join(d, ".gitmodules"), "w", encoding="utf-8") as fh:
                    fh.write(gitmodules)
                git("-C", d, "update-index", "--add", "--cacheinfo", f"160000,{link[1]},{link[0]}")
            git("-C", d, "add", "README.md", *([".gitmodules"] if gitmodules else []))  # -A would drop the gitlink
            git("-C", d, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", name)
            git("clone", "-q", "--bare", d, os.path.join(bare, f"{name}.git"))
            return subprocess.run(["git", "-C", d, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        base = repo("base-image")
        icons = repo("icons", '[submodule "img"]\n\tpath = img\n\turl = ../base-image.git\n', ("img", base))
        app = self.clone("storefront")
        with open(os.path.join(app, ".gitmodules"), "w", encoding="utf-8") as fh:
            fh.write('[submodule "vendor-icons"]\n\tpath = assets/icons\n\turl = ../icons.git\n')
        git("-C", app, "update-index", "--add", "--cacheinfo", f"160000,{icons},assets/icons")
        git("-C", app, "add", ".gitmodules")
        git("-C", app, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "submodule")
        # the fixture's host is served from the bare repositories
        os.environ.update({"GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": f"url.file://{os.path.dirname(bare)}/.insteadOf",
                           "GIT_CONFIG_VALUE_0": "http://localhost:3300/", "GIT_CONFIG_KEY_1": "protocol.file.allow",
                           "GIT_CONFIG_VALUE_1": "always"})
        self.fake(GO_RULES, tools=("go",))
        # --dir: with the rewrite, `git remote get-url` names file://, which compass would call a clash
        rc, j, out = self.check_json("storefront", "--no-runtime", "--dir", app)
        self.assertIn("dmtest/icons", j["fetched"], out)
        self.assertIn("dmtest/base-image", j["fetched"], out)
        self.assertEqual(j["fetched"]["dmtest/base-image"], ["assets/icons/img -> ../base-image.git"])
        self.assertIn(".gitmodules, recursively (2 submodules)", out)
        self.assertIn(f"assets/icons/.gitmodules:1 at {base[:12]}", out)

    def test_python_wheels_only_and_an_sdist_is_a_gap(self):
        self.clone("ml-pipeline", "feature-store-client")
        report = {"install": [
            {"metadata": {"name": "feature-store-client", "version": "0.4.2"},
             "download_info": {"url": "http://localhost:3300/api/packages/dmtest/pypi/files/feature-store-client/0.4.2/"
                                      "feature_store_client-0.4.2-py3-none-any.whl"}},
            {"metadata": {"name": "numpy", "version": "2.1.0", "project_url": ["Source, https://github.com/numpy/numpy"]},
             "download_info": {"url": "https://files.pythonhosted.org/packages/xx/numpy-2.1.0-cp312-manylinux.whl"}}]}
        self.fake([{"tool": "python3", "has": ["--dry-run", "--only-binary=:all:"], "req_has": "dmtestlib", "rc": 1,
                    "stderr": "ERROR: Could not find a version that satisfies the requirement dmtestlib (from versions: "
                              "none)\nERROR: No matching distribution found for dmtestlib\n"},
                   {"tool": "python3", "has": ["--dry-run", "--only-binary=:all:"], "req_not": "dmtestlib",
                    "write_arg": {"--report": json.dumps(report)}}], tools=("python3",))
        rc, j, out = self.check_json("ml-pipeline", "--no-runtime")
        self.assertIn("dmtest/feature-store-client", j["fetched"], out)
        self.assertIn("published only as an sdist; building its metadata runs its setup.py", out)
        self.assertEqual(len(self.calls("python3")), 2)

    def test_maven_dependency_list_and_no_run_when_the_build_loads_its_own_code(self):
        app = self.clone("pkg-consumer", "reg-nexus", "reg-gitlab")
        deps = ("\nThe following files have been resolved:\n   com.dmtest:reg-nexus:jar:1.0:compile -- module reg.nexus\n"
                "   com.dmtest:reg-gitlab:jar:1.0:test\n   junit:junit:jar:4.13.2:test\n")
        self.fake([{"tool": "mvn", "has": ["dependency:list"], "write_arg": {"-DoutputFile": deps}}])
        rc, j, out = self.check_json("pkg-consumer", "--kinds", "build,dev", "--no-runtime")
        self.assertIn("dmtest/reg-nexus", j["fetched"], out)
        self.assertIn("dmtest/reg-gitlab", j["fetched"], out)
        os.makedirs(os.path.join(app, ".mvn"))
        with open(os.path.join(app, ".mvn", "extensions.xml"), "w", encoding="utf-8") as fh:
            fh.write("<extensions/>")
        open(self.log, "w").close()
        rc, out = self.check("pkg-consumer", "--no-runtime")
        self.assertEqual(self.calls("mvn"), [])
        self.assertIn("mvn not run: the build loads its own code before resolving (.mvn/extensions.xml)", out)

    def test_seed_writes_the_result_into_the_reference_notes(self):
        self.clone("ledger-ui")
        self.fake([{"tool": "npm", "has": ["install"], "write": {"package-lock.json": LEDGER_LOCK}}])
        self.check("ledger-ui", "--no-runtime", "--seed")
        with open(os.path.join(self.ws, ".ai", "instructions", "reference", "ledger-ui.md"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn(bv.BEGIN, text)
        self.assertIn("- Missing from compass's closure: dmtest/date-utils", text)
        self.check("ledger-ui", "--no-runtime", "--seed")  # replaced in place, not appended
        with open(os.path.join(self.ws, ".ai", "instructions", "reference", "ledger-ui.md"), encoding="utf-8") as fh:
            self.assertEqual(fh.read().count(bv.BEGIN), 1)

    def test_not_cloned_says_how_to_clone(self):
        rc, out = self.check("ledger-ui", "--no-runtime")
        self.assertEqual(rc, 1)
        self.assertIn("dmtest/ledger-ui is not cloned", out)
        self.assertIn("compass deps dmtest/ledger-ui --handoff", out)


class Parsers(unittest.TestCase):
    def test_pnpm_lock_git_dependency_through_codeload(self):
        """argo-cd's ui/pnpm-lock.yaml resolves argo-ui as a codeload tarball (v9 and v6 keys)."""
        v9 = ("lockfileVersion: '9.0'\n\npackages:\n\n  argo-ui@https://codeload.github.com/argoproj/argo-ui/tar.gz/"
              "b179d542:\n    resolution: {tarball: https://codeload.github.com/argoproj/argo-ui/tar.gz/b179d542}\n"
              "    version: 1.0.0\n\n  '@babel/core@7.24.0':\n    resolution: {integrity: sha512-x}\n")
        rows = bv.parse_pnpm_lock(v9)
        self.assertEqual(rows[0][:3], ("argo-ui", "1.0.0", "https://codeload.github.com/argoproj/argo-ui/tar.gz/b179d542"))
        self.assertEqual(rows[1][:2], ("@babel/core", "7.24.0"))
        self.assertEqual(bv.npm_source(rows[0][2], "argo-ui"), ("git", "github.com/argoproj/argo-ui"))
        v6 = ("lockfileVersion: '6.0'\npackages:\n  /left-pad@1.3.0:\n    resolution: {integrity: sha512-y}\n    dev: true\n"
              "  github.com/argoproj/argo-ui/b179d542:\n    resolution: {tarball: https://codeload.github.com/argoproj/"
              "argo-ui/tar.gz/b179d542}\n    name: argo-ui\n")
        rows = bv.parse_pnpm_lock(v6)
        self.assertEqual([r[:4] for r in rows], [("left-pad", "1.3.0", "", True),
                                                 ("argo-ui", "", "https://codeload.github.com/argoproj/argo-ui/tar.gz/b179d542",
                                                  False)])

    def test_yarn_lock_v1_and_berry(self):
        v1 = ('"@dmtest/chart-widgets@^2.0.0":\n  version "2.0.3"\n  resolved "http://localhost:3300/api/packages/dmtest/npm/'
              '@dmtest%2Fchart-widgets/-/2.0.3/chart-widgets-2.0.3.tgz#abc"\n')
        (row,) = bv.parse_yarn_lock(v1)
        self.assertEqual(row[:2], ("@dmtest/chart-widgets", "2.0.3"))
        self.assertEqual(bv.npm_source(row[2], row[0]), ("registry", "localhost/api/packages/dmtest/npm"))
        berry = ('"icons@git+http://localhost:3300/dmtest/icons.git#v1":\n  version: 1.0.0\n'
                 '  resolution: "icons@git+http://localhost:3300/dmtest/icons.git#commit=abc"\n'
                 '"left-pad@npm:^1.3.0":\n  version: 1.3.0\n  resolution: "left-pad@npm:1.3.0"\n')
        rows = bv.parse_yarn_lock(berry)
        self.assertEqual(bv.npm_source(rows[0][2], "icons"), ("git", "localhost/dmtest/icons"))
        self.assertEqual(rows[1][2], "")  # the default registry

    def test_package_lock_v1_tree(self):
        text = json.dumps({"lockfileVersion": 1, "dependencies": {"a": {
            "version": "1.0.0", "resolved": "https://registry.npmjs.org/a/-/a-1.0.0.tgz",
            "dependencies": {"b": {"version": "2.0.0", "dev": True, "resolved": "https://registry.npmjs.org/b/-/b-2.0.0.tgz"}}}}})
        self.assertEqual([(r[0], r[3], r[5]) for r in bv.parse_package_lock(text)], [("a", False, ""), ("b", True, "a")])

    def test_dockerfile_build_args_and_stages(self):
        text = ("ARG BASE=localhost:3300/dmtest/base-image\nARG TAG\nFROM ${BASE}:1 AS build\nFROM build AS test\n"
                "FROM --platform=$BUILDPLATFORM \\\n  gcr.io/distroless/base\nCOPY --from=build /x /x\n"
                "COPY --from=docker.io/library/busybox:1 /bin/sh /sh\nFROM scratch\nFROM node:${TAG}\n")
        self.assertEqual(bv.dockerfile_images(text), [
            ("localhost:3300/dmtest/base-image:1", 3, ""), ("gcr.io/distroless/base", 5, ""),
            ("docker.io/library/busybox:1", 8, ""), ("node:${TAG}", 10, "node:${TAG}")])

    def test_kustomize_remote_resources(self):
        self.assertEqual(bv.remote_resource_repo("https://github.com/fluxcd/source-controller/releases/download/"
                                                 "v1.7.0/source-controller.crds.yaml"), "github.com/fluxcd/source-controller")
        self.assertEqual(bv.remote_resource_repo("https://github.com/org/bases//deploy/app?ref=v1"), "github.com/org/bases")
        self.assertEqual(bv.remote_resource_repo("https://gitlab.com/g/sub/repo/-/raw/main/x.yaml"), "gitlab.com/g/sub/repo")
        self.assertIsNone(bv.remote_resource_repo("https://example.com/manifest.yaml"))

    def test_gradle_is_read_only_from_lockfiles(self):
        d = tempfile.mkdtemp(prefix="gradle-")
        try:
            with open(os.path.join(d, "build.gradle"), "w", encoding="utf-8") as fh:
                fh.write("plugins { id 'java' }\n")
            r = bv.resolve_gradle(d, "app")
            self.assertEqual(r.fetches, [])
            self.assertIn("resolving runs the build scripts", r.gaps[0])
            with open(os.path.join(d, "gradle.lockfile"), "w", encoding="utf-8") as fh:
                fh.write("com.dmtest:billing-core:1.2=compileClasspath,runtimeClasspath\n"
                         "junit:junit:4.13.2=testCompileClasspath\nempty=annotationProcessor\n")
            r = bv.resolve_gradle(d, "app")
            self.assertEqual([(f["ident"], f["kind"]) for f in r.fetches],
                             [("com.dmtest:billing-core", "build"), ("junit:junit", "dev")])
            self.assertTrue(r.clean)
        finally:
            shutil.rmtree(d)

    def test_test_files_of_several_languages(self):
        for path in ("testfiles/src/uri-test.cpp", "cmd/flux/migrate_test.go", "src/test/java/a/FooTest.java",
                     "ui/src/x.spec.ts", "tests/test_x.py", "test/e2e/app_test.go", "pkg/util_test.py"):
            self.assertTrue(bv.TEST_FILE.search(path), path)
        for path in ("main.go", "src/rdf.cpp", "common/common.go", "internal/testable.go"):
            self.assertFalse(bv.TEST_FILE.search(path), path)

    def test_the_applications_own_services(self):
        m = dm.Map()
        m.repos["github.com/argoproj/argo-cd"] = {"name": "argo-cd"}
        self.assertTrue(bv.own_service(m, "github.com/argoproj/argo-cd", "argocd-repo-server"))
        self.assertFalse(bv.own_service(m, "github.com/argoproj/argo-cd", "dex"))

    def test_endpoints_in_source_literals(self):
        self.assertEqual(bv.line_endpoints('u := "http://recommender:9000"; g := "inventory-stub:50051"'),
                         [("http://recommender:9000", "recommender"), ("inventory-stub:50051", "inventory-stub")])
        self.assertEqual(bv.line_endpoints('d = "http://pricing.shop.svc.cluster.local/v1"'),
                         [("http://pricing.shop.svc.cluster.local", "pricing")])
        # CSS and key:value strings, public sites and XML namespaces, localhost: no service
        for decoy in ('"font-weight:700"', '"font-size:12"', '"http://creativecommons.org/ns#"',
                      '"https://api.stripe.com/v1"', '"localhost:8080"', '"http://127.0.0.1:9000"'):
            self.assertEqual(bv.line_endpoints(decoy), [], decoy)
        self.assertEqual(bv.line_endpoints('"metrics.example.internal:9090"'), [("metrics.example.internal:9090", "")])

    def test_a_python_lockfile_package_without_a_source_comes_from_pypi(self):
        """inkscape's share/extensions/poetry.lock lists scour without a source: PyPI's, and its
        metadata names github.com/scour-project/scour, not the group's inkscape/extras/scour."""
        d = tempfile.mkdtemp(prefix="py-")
        try:
            with open(os.path.join(d, "pyproject.toml"), "w", encoding="utf-8") as fh:
                fh.write('[tool.poetry]\nname = "x"\n')
            with open(os.path.join(d, "poetry.lock"), "w", encoding="utf-8") as fh:
                fh.write('[[package]]\nname = "scour"\nversion = "0.37"\n\n[[package]]\nname = "inkex"\n'
                         'version = "1.4.0"\n\n[package.source]\ntype = "git"\n'
                         'url = "https://gitlab.com/inkscape/extensions.git"\n')
            r = bv.resolve_python(d, "app")
            self.assertEqual([(f["ns"], f["ident"], f["source"]) for f in r.fetches],
                             [("pypi", "scour", "pypi.org"), ("git", "gitlab.com/inkscape/extensions", None)])
        finally:
            shutil.rmtree(d)
        m = dm.Map()
        m.repos["gitlab.com/inkscape/extras/scour"] = {"path": "inkscape/extras/scour", "fork": False,
                                                       "clone_https": "https://gitlab.com/inkscape/extras/scour.git",
                                                       "web_url": "https://gitlab.com/inkscape/extras/scour"}
        m.resolve = lambda name: ["gitlab.com/inkscape/extras/scour"]
        asked = []
        orig = bv.pypi_project_urls
        bv.pypi_project_urls = lambda name, ver: asked.append((name, ver)) or {"github.com/scour-project/scour"}
        try:
            why = bv.namesake(m, r.fetches[0], "gitlab.com/inkscape/extras/scour")
        finally:
            bv.pypi_project_urls = orig
        self.assertEqual(asked, [("scour", "0.37")])
        self.assertEqual(why, "scour 0.37 names github.com/scour-project/scour as its source on pypi.org, not "
                              "inkscape/extras/scour")

    def test_a_package_whose_metadata_names_another_repository_is_a_namesake(self):
        m = dm.Map()
        m.repos["gitlab.com/inkscape/extras/scour"] = {"path": "inkscape/extras/scour", "fork": False,
                                                       "clone_https": "https://gitlab.com/inkscape/extras/scour.git",
                                                       "web_url": "https://gitlab.com/inkscape/extras/scour"}
        m.resolve = lambda name: ["gitlab.com/inkscape/extras/scour"]
        f = bv.fetch("python", "pypi", "scour", "scour==0.38.2", "build", "pyproject.toml:31", source="pypi.org",
                     meta_repos={"github.com/scour-project/scour"})
        self.assertEqual(bv.namesake(m, f, "gitlab.com/inkscape/extras/scour"),
                         "scour==0.38.2 names github.com/scour-project/scour as its source, not inkscape/extras/scour")
        f["meta_repos"] = ["gitlab.com/inkscape/extras/scour"]
        self.assertEqual(bv.namesake(m, f, "gitlab.com/inkscape/extras/scour"), "")


if __name__ == "__main__":
    unittest.main()
