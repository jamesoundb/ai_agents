#!/usr/bin/env python3
"""Tests for dungeonmap.py. Offline: the Gitea case replays tests/fixture/gitea/responses.json (a
--save of tests/gitea.sh's throwaway instance seeded with tests/org/); GitHub and GitLab answers
are built here in the shape of their APIs. Stdlib only:  python3 tests/test_dungeonmap.py
"""
import contextlib
import copy
import io
import json
import os
import shutil
import sqlite3
import stat
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import dungeonmap as dm  # noqa: E402

GITEA = json.load(open(os.path.join(HERE, "fixture", "gitea", "responses.json"), encoding="utf-8"))
# Every edge planted in tests/org/ (src, dst, via); nothing else may resolve (the decoys: react,
# numpy, github.com/google/uuid, bitnami redis, the dns registry module, golang/debian images).
PLANTED = {
    # the mock applications (skills/compass/tests/mock_apps.json): clones through a variable and a
    # literal for-loop, a chart from a private chart repository; left-pad-fork matches by name only;
    # cart-testkit is a Go module only cart-lib's tests need (build-verify's removal candidate)
    ("storefront", "cart-lib", "go"), ("cart-lib", "cart-testkit", "go"), ("recommender", "base-image", "image"),
    ("storefront", "storefront-fixtures", "script"),
    ("storefront", "pricing-stub", "script"), ("storefront", "inventory-stub", "script"),
    ("catalog-env", "catalog-api", "helm-values"), ("catalog-env", "helm-charts", "helmfile"),
    ("ledger-ui", "base-image", "image"), ("ledger-ui", "chart-widgets", "npm"), ("ledger-ui", "icons", "npm"),
    ("ledger-ui", "left-pad-fork", "npm"),
    ("payments-api", "platform-lib", "go"), ("payments-api", "proto", "submodule"),
    ("payments-api", "base-image", "image"), ("payments-api", "ci-actions", "action"),
    ("checkout-web", "ui-kit", "npm"), ("ml-pipeline", "feature-store-client", "python"),
    ("infra-live", "service-chart", "helm"), ("infra-live", "terraform-google-network", "terraform"),
    # ui-kit and design-tokens depend on each other (a cycle); design-tokens' CI uses ci-actions
    ("ui-kit", "design-tokens", "npm"), ("design-tokens", "ui-kit", "npm"), ("design-tokens", "ci-actions", "action"),
    # JVM: a BOM import through a parent property, a managed dependency, a version catalog, platform(),
    # an included build and a catalog plugin alias, archivesName + subprojects group, sbt and Clojure
    ("billing-core", "java-bom", "maven"), ("java-bom", "billing-core", "maven"),
    ("orders-service", "billing-core", "gradle"), ("orders-service", "java-bom", "gradle"),
    ("orders-service", "gradle-conventions", "gradle-build"), ("orders-service", "gradle-conventions", "gradle-plugin"),
    ("inventory-scala", "orders-service", "sbt"), ("inventory-scala", "billing-core", "sbt"),
    ("clj-tools", "inventory-scala", "clojure"),
    # .NET: central package management, a ProjectReference to a sibling checkout, packages.config, paket
    ("ledger-dotnet", "invoicing-dotnet", "nuget"), ("ledger-dotnet", "shared-dotnet", "dotnet-project"),
    ("ledger-dotnet", "shared-dotnet", "nuget"), ("invoicing-dotnet", "shared-dotnet", "nuget"),
    ("invoicing-dotnet", "shared-dotnet", "paket"),
    # C / C++: FetchContent, ExternalProject from a source archive, find_package against project(),
    # Conan, vcpkg and a vcpkg git registry, a Meson wrap
    ("cpp-app", "cpp-net", "cmake-fetch"), ("cpp-app", "cpp-core", "cmake-fetch"), ("cpp-app", "cpp-core", "cmake"),
    ("cpp-app", "cpp-core", "conan"), ("cpp-app", "cpp-core", "vcpkg"), ("cpp-app", "vcpkg-registry", "vcpkg"),
    ("cpp-app", "cpp-net", "meson"),
    # Rust: a git dependency and a registry crate (one edge), a path dependency to a sibling checkout
    ("rust-app", "rust-core", "cargo"), ("rust-app", "rust-shared", "cargo"),
    # Swift: SwiftPM, CocoaPods by name (podspec), Carthage
    ("swift-app", "swift-kit", "swiftpm"), ("swift-app", "swift-kit", "cocoapods"), ("swift-app", "swift-kit", "carthage"),
    # Bazel: bazel_dep + git_override (one edge), http_archive of a code-host archive
    ("bazel-app", "bazel-rules", "bazel"), ("bazel-app", "cpp-net", "bazel"),
    # Haskell, Zig, Elixir, Erlang
    ("polyglot-tools", "rust-shared", "cabal"), ("polyglot-tools", "cpp-net", "zig"),
    ("polyglot-tools", "cpp-core", "mix"), ("polyglot-tools", "bazel-rules", "rebar"),
    # JS: a workspace package's dependency, file: to a sibling checkout, a transitive internal package
    # only the lockfile names; Python: uv source + a PEP 735 group, Pipfile, constraints / setup.py;
    # Go: replace to the org's fork, go.work use of a sibling; Ruby, PHP, Dart, Elixir, Deno, R, Perl
    ("js-mono", "design-tokens", "npm"), ("js-mono", "js-shared", "npm"), ("js-mono", "ui-kit", "npm-lock"),
    ("py-uv-app", "py-sdk", "python"), ("py-uv-app", "feature-store-client", "python"),
    ("py-legacy", "ml-pipeline", "python"), ("py-legacy", "py-sdk", "python"),
    ("go-workspace", "go-log-fork", "go"), ("go-workspace", "go-tools", "go"),
    ("rb-app", "rb-auth", "gems"), ("php-app", "php-billing", "composer"), ("dart-app", "dart-ui", "pub"),
    ("ex-app", "ex-auth", "mix"), ("deno-tool", "deno-core", "deno"), ("r-report", "r-utils", "r-remotes"),
    ("perl-app", "perl-lib", "cpanfile"),
    # local development and CI job environments (heuristic: script, ci-script, testcontainers)
    ("dev-stack", "platform-lib", "compose"), ("dev-stack", "base-image", "compose"), ("dev-stack", "shared-compose", "compose"),
    ("devbox", "base-image", "devcontainer"), ("devbox", "devcontainer-features", "devcontainer"), ("devbox", "dev-stack", "devcontainer"),
    ("tilt-app", "infra-live", "tilt"), ("tilt-app", "proto", "script"),
    ("skaffold-app", "dev-stack", "skaffold"), ("skaffold-app", "tilt-app", "skaffold"), ("earth-app", "cpp-net", "earthly"),
    ("nix-app", "go-tools", "nix"), ("nix-app", "rust-shared", "nix-lock"),
    ("scripts-app", "platform-lib", "script"), ("scripts-app", "go-tools", "script"), ("scripts-app", "py-sdk", "script"),
    ("scripts-app", "ci-actions", "script"),
    ("ci-env", "base-image", "ci-image"), ("ci-env", "tilt-app", "ci-image"), ("ci-env", "platform-lib", "ci-needs"),
    ("ci-env", "proto", "ci-script"), ("gha-env", "base-image", "ci-image"), ("gha-env", "platform-lib", "ci-checkout"),
    ("jenkins-env", "base-image", "ci-image"), ("jenkins-env", "proto", "ci-checkout"), ("tc-app", "tilt-app", "testcontainers"),
    # deployment and test environments: gitops-env's images built by svc-web / svc-api / svc-worker,
    # service-chart, a Kustomize remote base in k8s-bases (whose own manifest runs svc-worker), and an
    # Argo CD Application of infra-live; decoys: busybox / nginx / redis images, the kustomize
    # helloWorld base, ingress-nginx / cert-manager / redis charts, podinfo, grafana's jsonnet-libs
    ("gitops-env", "svc-web", "k8s"), ("gitops-env", "svc-api", "helm-values"), ("gitops-env", "svc-worker", "kustomize"),
    ("gitops-env", "k8s-bases", "kustomize"), ("gitops-env", "infra-live", "argocd"), ("gitops-env", "service-chart", "argocd"),
    ("gitops-env", "k8s-bases", "flux"), ("gitops-env", "service-chart", "flux"), ("gitops-env", "service-chart", "helmfile"),
    ("gitops-env", "svc-api", "terraform-image"), ("gitops-env", "service-chart", "terraform-helm"),
    ("gitops-env", "k8s-bases", "jsonnet"), ("k8s-bases", "svc-worker", "k8s"),
    # heuristic: an Argo CD repository Secret's url, a HelmRelease whose HelmRepository is elsewhere;
    # decoy: podinfo from stefanprodan.github.io, of which k8s-bases carries a test copy
    ("gitops-env", "infra-live", "manifest-git"), ("gitops-env", "service-chart", "chart-name"),
    # registries: every image and package resolves to the repository whose files publish it, through
    # the registry (reg-github's image ghcr.io/dmtest/reg-github-web and reg-gitlab's
    # registry.gitlab.com/dmtest/platform/reg-gitlab-api have paths no repository has); decoys:
    # Docker Hub's nginx (a repository is named nginx), left-pad from npmjs (left-pad-fork publishes
    # left-pad to the org's Artifactory), another account's ECR
    ("env-registries", "reg-google", "k8s"), ("env-registries", "reg-aws", "k8s"), ("env-registries", "reg-aws-public", "k8s"),
    ("env-registries", "reg-jfrog", "k8s"), ("env-registries", "reg-azure", "k8s"), ("env-registries", "reg-github", "k8s"),
    ("env-registries", "reg-gitlab", "k8s"), ("env-registries", "reg-nexus", "k8s"), ("env-registries", "reg-harbor", "k8s"),
    ("env-registries", "reg-quay", "k8s"), ("env-registries", "reg-cloudsmith", "k8s"), ("env-registries", "reg-gcr", "image"),
    ("env-registries", "reg-dockerhub", "compose"),
    ("pkg-consumer", "reg-jfrog", "npm"), ("pkg-consumer", "reg-aws", "npm"), ("pkg-consumer", "reg-github", "npm"),
    ("pkg-consumer", "reg-google", "python"), ("pkg-consumer", "reg-nexus", "maven"), ("pkg-consumer", "reg-gitlab", "maven"),
    ("pkg-consumer", "reg-azure", "nuget"), ("pkg-consumer", "reg-cloudsmith", "cargo"), ("pkg-consumer", "reg-github", "helm"),
}

# The org's own references that no repository provides (src, ident): each must be reported by `gaps`.
# Look-alike decoys that must not be: @dmtest-labs/analytics (another npm scope), dmtest-analytics
# (unscoped npm: the org publishes none), github.com/dmtest/billing-sdk (the same path on another
# host), and the public packages and images above. dmtest-metrics shares the dmtest- name of two of
# the org's PyPI packages: PyPI has no namespaces, so it is reported only with --internal pypi:dmtest-
# (which `gaps` suggests), and dmtestlib never is.
UNRESOLVED = {
    # a mock application's image whose name only envsubst completes
    ("catalog-env", "localhost:3300/dmtest/catalog-${INDEXER_FLAVOR}:latest"),
    ("checkout-web", "@dmtest/analytics"), ("payments-api", "localhost/dmtest/billing-sdk"),
    ("infra-live", "dmtest/dns/google"),
    ("ledger-dotnet", "dmtest.audit"),  # NuGet prefix Dmtest. is the org's
    ("php-app", "dmtest/newsletter"),  # Composer vendor dmtest is the org's
    ("gitops-env", "dmtest/svc-missing"),  # a HelmRelease's values image under the org's image path
    ("env-registries", "library/reg-missing"),  # under the org's ECR (reg-aws publishes there), published by none
}


def run(*argv):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            rc = dm.main(list(argv))
        except SystemExit as e:
            rc = e.code
    return rc, buf.getvalue()


def edges(m, host=None):
    return {(e["src"].rsplit("/", 1)[1], e["dst"].rsplit("/", 1)[1], e["via"]) for e in m.edges
            if not host or e["src"].startswith(host)}


class Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="dungeonmap-test-")
        self.cache = os.path.join(self.tmp, "cache")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def replay(self, responses, target, provider):
        d = os.path.join(self.tmp, "rec")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "responses.json"), "w") as f:
            json.dump(responses, f)
        return run("--cache", self.cache, "build", target, "--provider", provider, "--from", d)


class GiteaFixture(Tmp):
    def test_every_planted_edge_and_no_decoy(self):
        rc, out = self.replay(GITEA, "localhost:3300/dmtest", "gitea")
        self.assertEqual(rc, 0, out)
        self.assertIn("108 repos (108 scanned, 0 unchanged, 0 failed, 1 incomplete)", out)
        m = dm.load_map(self.cache)
        self.assertEqual(edges(m), PLANTED)

    def test_the_loaded_map_answers_identity_lookups(self):
        """build-verify maps what a build fetched back to repositories with the map's own rules."""
        self.replay(GITEA, "localhost:3300/dmtest", "gitea")
        m = dm.load_map(self.cache)
        self.assertEqual(m.lookup("go", "localhost/dmtest/cart-lib"),
                         ({"localhost:3300/dmtest/cart-lib"}, "exact"))
        self.assertEqual(m.lookup("npm", "@dmtest/chart-widgets"), ({"localhost:3300/dmtest/chart-widgets"}, "exact"))
        self.assertEqual(m.lookup("go", "github.com/nobody/nothing"), (set(), ""))
        self.assertTrue(m.internal("go", "localhost/dmtest/not-in-the-map"))
        self.assertEqual(m.internal("go", "github.com/nobody/nothing"), "")

    def test_metadata(self):
        self.replay(GITEA, "localhost:3300/dmtest", "gitea")
        m = dm.load_map(self.cache)
        r = m.repos["localhost:3300/dmtest/payments-api"]
        self.assertEqual(r["topics"], ["go", "payments", "service"])
        self.assertEqual(r["default_branch"], "main")
        self.assertEqual(r["readme"], "The payments service: card charges, refunds and the ledger API used by checkout.")
        self.assertTrue(m.repos["localhost:3300/dmtest/legacy-billing"]["archived"])
        e = [e for e in m.edges if e["via"] == "go" and e["src"].endswith("/payments-api")][0]
        self.assertEqual((e["file"], e["line"]), ("go.mod", 6))

    def test_incremental_rebuild_reads_only_changed_repos(self):
        self.replay(GITEA, "localhost:3300/dmtest", "gitea")
        changed = copy.deepcopy(GITEA)
        for key, listing in changed.items():  # the org listing spans several pages
            if key.startswith("json orgs/dmtest/repos?"):
                for r in listing:
                    if r["name"] == "ui-kit":
                        r["updated_at"] = "2030-01-01T00:00:00Z"
        rc, out = self.replay(changed, "localhost:3300/dmtest", "gitea")
        self.assertEqual(rc, 0, out)
        self.assertIn("108 repos (1 scanned, 107 unchanged, 0 failed, 1 incomplete)", out)
        self.assertEqual(edges(dm.load_map(self.cache)), PLANTED)  # reused rows keep their edges
        rc, out = self.replay(changed, "localhost:3300/dmtest", "gitea")
        self.assertIn("(0 scanned, 108 unchanged", out)

    def test_no_credentials_in_the_map(self):
        self.replay(GITEA, "localhost:3300/dmtest", "gitea")
        db = sqlite3.connect(dm.graph_path("localhost:3300", "dmtest", self.cache))
        cols = {t: [c[1] for c in db.execute(f"PRAGMA table_info({t})")] for t in ("repos", "meta")}
        self.assertFalse([c for cs in cols.values() for c in cs if "token" in c or "auth" in c])
        dump = "\n".join(db.iterdump())
        # Gitea tokens are 40 hex characters; GitHub and GitLab tokens have fixed prefixes.
        self.assertNotRegex(dump, r"\b[0-9a-f]{40}\b|gh[pousr]_[A-Za-z0-9]|github_pat_|glpat-")

    def test_maps_lists_the_graph(self):
        self.replay(GITEA, "localhost:3300/dmtest", "gitea")
        rc, out = run("--cache", self.cache, "maps")
        self.assertEqual(rc, 0)
        self.assertRegex(out, r"localhost:3300/dmtest\s+gitea\s+108 repos\s+134 edges out.*gaps: 1 incomplete, 8 unresolved")


def gh_repo(name, **kw):
    r = {"full_name": f"acme/{name}", "name": name, "description": f"{name} service", "topics": [],
         "language": "Go", "default_branch": "main", "archived": False, "fork": False,
         "pushed_at": "2026-11-01T00:00:00Z", "html_url": f"https://github.com/acme/{name}",
         "clone_url": f"https://github.com/acme/{name}.git", "ssh_url": f"git@github.com:acme/{name}.git", "size": 10}
    r.update(kw)
    return r


class GitHubShape(Tmp):
    def responses(self):
        return {
            "json orgs/acme/repos?type=all&per_page=100&page=1": [gh_repo("api"), gh_repo("workflows"), gh_repo("empty", size=0)],
            "json orgs/acme/repos?type=all&per_page=100&page=2": [],
            "json repos/acme/api/git/trees/main?recursive=1": {"tree": [
                {"path": "README.md", "type": "blob", "size": 50},
                {"path": ".github/workflows/ci.yml", "type": "blob", "size": 50},
                {"path": "node_modules/x/package.json", "type": "blob", "size": 50}], "truncated": False},
            "raw repos/acme/api/contents/README.md?ref=main": "# api\n\nThe public API gateway for every acme service.\n",
            "raw repos/acme/api/contents/.github/workflows/ci.yml?ref=main":
                "jobs:\n  build:\n    uses: acme/workflows/.github/workflows/go.yml@main\n",
            "json repos/acme/workflows/git/trees/main?recursive=1": {"tree": [], "truncated": False},
        }

    def test_reusable_workflow_edge_and_skips(self):
        rc, out = self.replay(self.responses(), "https://github.com/acme", "github")
        self.assertEqual(rc, 0, out)
        m = dm.load_map(self.cache)
        self.assertEqual(edges(m), {("api", "workflows", "workflow")})
        self.assertEqual(m.repos["github.com/acme/empty"]["note"], "empty repository")
        self.assertNotIn("node_modules/x/package.json", m.repos["github.com/acme/api"]["files"])

    def test_user_account_fallback(self):
        r = self.responses()
        r["json users/acme/repos?type=owner&per_page=100&page=1"] = r.pop("json orgs/acme/repos?type=all&per_page=100&page=1")
        r["json users/acme/repos?type=owner&per_page=100&page=2"] = []
        rc, out = self.replay(r, "acme", "github")
        self.assertEqual(rc, 0, out)
        self.assertIn("3 repos", out)


def gl_project(pid, path, **kw):
    ns, name = path.rsplit("/", 1)
    p = {"id": pid, "path_with_namespace": path, "path": name, "description": "", "topics": ["x"],
         "default_branch": "main", "archived": False, "last_activity_at": "2026-11-01T00:00:00Z",
         "web_url": f"https://gitlab.example.com/{path}", "http_url_to_repo": f"https://gitlab.example.com/{path}.git",
         "ssh_url_to_repo": f"git@gitlab.example.com:{path}.git", "empty_repo": False}
    p.update(kw)
    return p


class GitLabShape(Tmp):
    def responses(self):
        q = dm.q
        return {
            f"json groups/{q('acme')}/projects?include_subgroups=false&with_shared=false&per_page=100&page=1":
                [gl_project(1, "acme/app")],
            f"json groups/{q('acme')}/projects?include_subgroups=false&with_shared=false&per_page=100&page=2": [],
            f"json groups/{q('acme')}/subgroups?all_available=true&per_page=100&page=1": [{"full_path": "acme/platform"}],
            f"json groups/{q('acme')}/subgroups?all_available=true&per_page=100&page=2": [],
            f"json groups/{q('acme/platform')}/projects?include_subgroups=false&with_shared=false&per_page=100&page=1":
                [gl_project(2, "acme/platform/ci-templates"), gl_project(3, "acme/platform/deploy")],
            f"json groups/{q('acme/platform')}/projects?include_subgroups=false&with_shared=false&per_page=100&page=2": [],
            f"json groups/{q('acme/platform')}/subgroups?all_available=true&per_page=100&page=1": [],
            "json projects/1/languages": {"Python": 70.0, "Shell": 30.0},
            "json projects/2/languages": {},
            "json projects/3/languages": {"Go": 100.0},
            "json projects/1/repository/tree?recursive=true&ref=main&per_page=100&page=1":
                [{"path": ".gitlab-ci.yml", "type": "blob"}, {"path": "src", "type": "tree"}],
            "json projects/1/repository/tree?recursive=true&ref=main&per_page=100&page=2": [],
            "raw projects/1/repository/files/.gitlab-ci.yml/raw?ref=main": (
                "include:\n  - project: 'acme/platform/ci-templates'\n    file: '/python.yml'\n"
                "  - component: $CI_SERVER_FQDN/acme/platform/ci-templates/lint@1.0\n"
                "deploy:\n  trigger:\n    project: $CI_PROJECT_NAMESPACE/platform/deploy\n"),
            "json projects/2/repository/tree?recursive=true&ref=main&per_page=100&page=1": [],
            "json projects/3/repository/tree?recursive=true&ref=main&per_page=100&page=1": [],
        }

    def test_subgroups_are_graphs_and_ci_edges_cross_them(self):
        rc, out = self.replay(self.responses(), "gitlab.example.com/acme", "gitlab")
        self.assertEqual(rc, 0, out)
        m = dm.load_map(self.cache)
        self.assertEqual(set(m.graphs), {"gitlab.example.com/acme", "gitlab.example.com/acme/platform"})
        self.assertEqual(m.graphs["gitlab.example.com/acme/platform"]["parent"], "acme")
        self.assertEqual(edges(m), {("app", "ci-templates", "ci-include"), ("app", "ci-templates", "ci-component"),
                                    ("app", "deploy", "ci-trigger")})
        self.assertEqual(m.repos["gitlab.example.com/acme/app"]["language"], "Python")

    def test_ci_api_urls_name_projects_by_id_or_path(self):
        r = self.responses()
        r["raw projects/1/repository/files/.gitlab-ci.yml/raw?ref=main"] = (
            "win:\n  variables:\n    RELEASE: $CI_API_V4_URL/projects/3/packages/generic/tools/r1/tools.wim\n"
            "  script:\n    - curl -O \"${CI_API_V4_URL}/projects/acme%2Fplatform%2Fci-templates/jobs/artifacts/main/raw/a.zip\"\n"
            "    - curl -O \"$CI_API_V4_URL/projects/99/packages/generic/x/1/x.zip\"\n")
        rc, out = self.replay(r, "gitlab.example.com/acme", "gitlab")
        self.assertEqual(rc, 0, out)
        m = dm.load_map(self.cache)
        self.assertEqual(edges(m), {("app", "deploy", "ci-script"), ("app", "ci-templates", "ci-script")})
        u = [(x["ident"], x["line"], x["why"]) for x in m.unresolved]
        # an id no repository of the map has: another group, or a project the token can't see
        self.assertEqual(u, [("gitlab.example.com#99", 6, "no repository in the map has this project id "
                                                          "(glab api projects/99 names it)")])

    def test_no_subgroups(self):
        rc, out = self.replay(self.responses(), "gitlab.example.com/acme", "gitlab")
        shutil.rmtree(self.cache)
        d = os.path.join(self.tmp, "rec")
        rc, out = run("--cache", self.cache, "build", "gitlab.example.com/acme", "--provider", "gitlab",
                      "--from", d, "--no-subgroups")
        self.assertEqual(rc, 0, out)
        self.assertIn("1 subgroups not built (--no-subgroups): acme/platform", out)
        self.assertEqual(set(dm.load_map(self.cache).graphs), {"gitlab.example.com/acme"})


class SeveralProviders(Tmp):
    """Found live on open-telemetry: the archived opentelemetry-js-api still declares
    @opentelemetry/api, so every closure through the API pulled in the archived repository."""

    def responses(self, old_archived=True, new=True):
        names = ["app", "lib-old"] + (["lib"] if new else [])
        r = {"json orgs/acme/repos?type=all&per_page=100&page=1":
             [gh_repo("app"), gh_repo("lib-old", archived=old_archived)] + ([gh_repo("lib")] if new else []),
             "json orgs/acme/repos?type=all&per_page=100&page=2": []}
        for n in names:
            r[f"json repos/acme/{n}/git/trees/main?recursive=1"] = {
                "tree": [{"path": "package.json", "type": "blob", "size": 50}], "truncated": False}
        r["raw repos/acme/app/contents/package.json?ref=main"] = '{"name": "app", "dependencies": {"@acme/lib": "1"}}'
        for n in names[1:]:
            r[f"raw repos/acme/{n}/contents/package.json?ref=main"] = '{"name": "@acme/lib"}'
        return r

    def test_an_archived_provider_gives_way_to_a_live_one(self):
        self.replay(self.responses(), "https://github.com/acme", "github")
        self.assertEqual(edges(dm.load_map(self.cache)), {("app", "lib", "npm")})

    def test_a_name_the_repository_provides_itself_makes_no_edge(self):
        """Found live on vuejs: router's workspace packages depend on "vue-router": "workspace:*" (router
        itself), and the Vue 2 vuejs/vue-router also declares vue-router: no edge to it."""
        r = self.responses(old_archived=False)
        r["raw repos/acme/app/contents/package.json?ref=main"] = '{"name": "@acme/lib", "dependencies": {"@acme/lib": "1"}}'
        self.replay(r, "https://github.com/acme", "github")
        m = dm.load_map(self.cache)
        self.assertFalse([e for e in m.edges if e["src"].endswith("/app")])
        self.assertFalse(m.unresolved)

    def test_an_archived_sole_provider_is_kept(self):
        self.replay(self.responses(new=False), "https://github.com/acme", "github")
        self.assertEqual(edges(dm.load_map(self.cache)), {("app", "lib-old", "npm")})

    def test_two_live_providers_are_both_kept(self):
        self.replay(self.responses(old_archived=False), "https://github.com/acme", "github")
        self.assertEqual(edges(dm.load_map(self.cache)), {("app", "lib", "npm"), ("app", "lib-old", "npm")})

class CrossGraph(Tmp):
    def test_edge_between_two_providers(self):
        """A GitHub repo whose go.mod requires a module that lives on a self-hosted GitLab."""
        gl = GitLabShape.responses(None)
        gl["json projects/1/repository/tree?recursive=true&ref=main&per_page=100&page=1"] = []
        self.replay(gl, "gitlab.example.com/acme", "gitlab")
        gh = GitHubShape.responses(None)
        gh["json repos/acme/api/git/trees/main?recursive=1"]["tree"] = [{"path": "go.mod", "type": "blob", "size": 9}]
        gh["raw repos/acme/api/contents/go.mod?ref=main"] = (
            "module github.com/acme/api\n\nrequire gitlab.example.com/acme/platform/deploy/pkg/client v0.3.0\n")
        self.replay(gh, "github.com/acme", "github")
        m = dm.load_map(self.cache)
        e = [e for e in m.edges if e["src"] == "github.com/acme/api"]
        self.assertEqual([(x["dst"], x["via"], x["match"]) for x in e],
                         [("gitlab.example.com/acme/platform/deploy", "go", "prefix")])


def gaps_of(m, name, host="localhost:3300/dmtest"):
    return {g["kind"]: g for g in m.repos[f"{host}/{name}"]["gaps"]}


class Completeness(Tmp):
    """Nothing the scan left out may go unreported: every limit is a gap, and every reference in the
    org's own namespaces that resolves to no repository is listed with its file:line."""

    def build(self, *extra, responses=None):
        d = os.path.join(self.tmp, "rec")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "responses.json"), "w") as f:
            json.dump(responses or GITEA, f)
        return run("--cache", self.cache, "build", "localhost:3300/dmtest", "--provider", "gitea", "--from", d, *extra)

    def test_internal_references_with_no_repository_and_no_decoy(self):
        rc, out = self.build()
        self.assertEqual(rc, 0, out)
        self.assertIn("gaps: 1 repositories read incompletely, 8 internal references with no repository", out)
        m = dm.load_map(self.cache)
        self.assertEqual({(u["src"].rsplit("/", 1)[1], u["ident"]) for u in m.unresolved}, UNRESOLVED)
        self.assertEqual(edges(m), PLANTED)  # the new references and decoys add no edge
        self.assertEqual(m.internal_hints, [("crates", "dmtest-", 3), ("pypi", "dmtest-", 4)])

    def test_a_shared_package_name_is_internal_only_when_declared(self):
        self.build()
        rc, out = run("--cache", self.cache, "gaps")
        self.assertIn("note: 4 of the org's pypi packages are named dmtest-*", out)
        self.assertIn("rebuild with --internal pypi:dmtest-", out)
        self.build("--internal", "pypi:dmtest-")
        m = dm.load_map(self.cache)
        got = {(u["src"].rsplit("/", 1)[1], u["ident"]) for u in m.unresolved}
        self.assertEqual(got, UNRESOLVED | {("ml-pipeline", "dmtest-metrics")})  # not dmtestlib
        u = [u for u in m.unresolved if u["ident"] == "dmtest-metrics"][0]
        self.assertEqual((u["file"], u["line"], u["why"]), ("pyproject.toml", 5, "internal prefix dmtest- (build --internal)"))
        self.assertEqual(m.internal_hints, [("crates", "dmtest-", 3)])  # only pypi was declared

    def test_oversized_manifest_is_a_gap(self):
        self.build()
        g = gaps_of(dm.load_map(self.cache), "big-monorepo")
        self.assertEqual(set(g), {"file-too-large"})
        self.assertEqual(g["file-too-large"]["detail"], "packages/huge/package.json")

    def test_manifest_cap_is_a_gap_with_the_counts(self):
        rc, out = self.build("--max-files", "4")
        self.assertEqual(rc, 0, out)
        g = gaps_of(dm.load_map(self.cache), "big-monorepo")["manifest-cap"]
        self.assertEqual((g["found"], g["read"]), (8, 4))
        self.assertEqual(dm.gap_text(g), "read 4 of 8 manifests (--max-files 4)")

    def test_tree_page_limit_is_a_gap(self):
        # recorded with DM_GITEA_TREE_PAGE=5: big-monorepo's 21 entries take 5 pages
        self.build("--max-tree-entries", "5")
        g = gaps_of(dm.load_map(self.cache), "big-monorepo")["tree-truncated"]
        self.assertEqual(g["detail"], "tree listing stopped at 5 of 21 entries (--max-tree-entries 5)")
        rc, out = self.build()  # the default reads all 5 pages
        self.assertNotIn("tree-truncated", gaps_of(dm.load_map(self.cache), "big-monorepo"))

    def test_github_truncated_tree_is_a_gap(self):
        r = GitHubShape.responses(None)
        r["json repos/acme/api/git/trees/main?recursive=1"]["truncated"] = True
        self.replay(r, "https://github.com/acme", "github")
        g = gaps_of(dm.load_map(self.cache), "api", host="github.com/acme")["tree-truncated"]
        self.assertIn("GitHub truncated the tree listing", dm.gap_text(g))

    def test_gitlab_tree_page_limit_is_a_gap(self):
        class T:
            calls = 0

            def json(self, endpoint):
                return [{"path": f"f{i}", "type": "blob"} for i in range(100)]
        files, cut = dm.GitLab(T(), "gitlab.example.com").tree({"_id": 1, "default_branch": "main"}, max_entries=200)
        self.assertEqual((len(files), cut), (200, "tree listing stopped at 200 entries (--max-tree-entries 200)"))

    def test_failed_scan_is_a_gap(self):
        r = copy.deepcopy(GITEA)
        del r["json repos/dmtest/ui-kit/git/trees/main?recursive=true&per_page=1000&page=1"]
        r["json repos/dmtest/ui-kit/git/trees/main?recursive=true&per_page=1000&page=1"] = None
        rc, out = self.build(responses=r)
        self.assertIn("1 failed", out)
        self.assertEqual(set(gaps_of(dm.load_map(self.cache), "ui-kit")), {"scan-failed"})

    def test_scanner_version_change_rescans_every_repository(self):
        self.build()
        rc, out = self.build()
        self.assertIn("(0 scanned, 108 unchanged", out)
        old = dm.SCANNER
        try:
            dm.SCANNER = old + 1
            rc, out = self.build()
        finally:
            dm.SCANNER = old
        self.assertIn(f"scanner {old} -> {old + 1}: rescanning every repository", out)
        self.assertIn("(108 scanned, 0 unchanged", out)

    def test_a_map_from_before_scanner_versions_is_rescanned(self):
        self.build()
        db = sqlite3.connect(dm.graph_path("localhost:3300", "dmtest", self.cache))
        db.execute("DELETE FROM meta WHERE key='scanner'")
        db.execute("DROP TABLE gaps")
        db.commit()
        db.close()
        self.assertEqual(dm.load_map(self.cache).repos["localhost:3300/dmtest/big-monorepo"]["gaps"], [])
        rc, out = self.build()
        self.assertIn(f"scanner 1 -> {dm.SCANNER}", out)
        self.assertIn("(108 scanned, 0 unchanged", out)

    def test_reused_repositories_keep_their_gaps(self):
        self.build()
        self.build()
        self.assertIn("file-too-large", gaps_of(dm.load_map(self.cache), "big-monorepo"))

    def test_internal_prefixes_are_stored_and_kept(self):
        rc, out = self.build("--internal", "npm:dmtest-")
        self.assertIn("9 internal references", out)  # dmtest-analytics is now the org's
        self.build()
        self.assertIn(("checkout-web", "dmtest-analytics"),
                      {(u["src"].rsplit("/", 1)[1], u["ident"]) for u in dm.load_map(self.cache).unresolved})
        rc, out = self.build("--internal", "nosuchns:acme-")
        self.assertEqual(rc, 2)
        self.assertIn("--internal takes NS:PREFIX", out)

    def test_references_into_a_group_that_is_not_built(self):
        self.build()
        m = dm.load_map(self.cache)
        self.assertEqual([(o["src"].rsplit("/", 1)[1], o["ident"], o["host"], o["group"]) for o in m.outside],
                         [("design-tokens", "localhost/brand/fonts", "localhost:3300", "brand"),
                          ("storefront", "localhost/shared/telemetry", "localhost:3300", "shared")])
        rc, out = run("--cache", self.cache, "gaps", "design-tokens")
        self.assertIn("dmtest/design-tokens -> localhost/brand/fonts (submodule, .gitmodules:3): localhost:3300/brand "
                      "is not in the map; add it: run.sh build localhost:3300/brand --provider gitea", out)

    def test_public_hosts_are_never_outside_the_map(self):
        """github.com/google/uuid is someone else's module, not a group to build."""
        self.build()
        self.assertFalse([o for o in dm.load_map(self.cache).outside if o["ident"].startswith("github.com/")])

    def test_gaps_command(self):
        self.build("--max-files", "4")
        rc, out = run("--cache", self.cache, "gaps")
        self.assertEqual(rc, 0)
        self.assertIn("dmtest/big-monorepo: read 4 of 8 manifests (--max-files 4)", out)
        self.assertIn("dmtest/payments-api -> localhost/dmtest/billing-sdk (go, go.mod:7; under localhost/dmtest/)", out)
        rc, out = run("--cache", self.cache, "gaps", "ui-kit")
        self.assertIn("no gaps", out)
        rc, out = run("--cache", self.cache, "gaps", "nope")
        self.assertEqual(rc, 1)


class InternalRules(unittest.TestCase):
    def rules(self, provides, forks=(), org="acme"):
        m = dm.Map()
        m.graphs[f"github.com/{org}"] = {"host": "github.com", "org": org}
        prov = {}
        for key, ns, ident in provides:
            m.repos[key] = {"fork": key in forks}
            prov.setdefault((ns, ident), set()).add(key)
        return dm.internal_rules(m, prov)

    def test_namespaces_from_what_the_org_provides(self):
        f, hints = self.rules([("github.com/acme/a", "go", "go.acme.dev/a"), ("github.com/acme/a2", "go", "go.acme.dev/a2"),
                               ("github.com/acme/b", "maven", "com.acme:b"),
                               ("github.com/acme/c", "npm", "@acme/c"), ("github.com/acme/d", "pypi", "acme-d"),
                               ("github.com/acme/e", "pypi", "acme-e"), ("github.com/acme/f", "go", "github.com/acme/f")])
        for ns, ident in (("go", "go.acme.dev/x"), ("go", "github.com/acme/x"), ("git", "github.com/acme/x"),
                          ("maven", "com.acme:x"), ("maven", "com.acme.billing:x"), ("npm", "@acme/x"),
                          ("image", "acme/x")):
            self.assertTrue(f(ns, ident), (ns, ident))
        for ns, ident in (("go", "github.com/acmecorp/x"), ("go", "github.com/other/x"), ("maven", "com.acmex:y"),
                          ("npm", "@acme-labs/x"), ("npm", "acme-x"), ("pypi", "acme_x"), ("pypi", "acmex"),
                          ("image", "library/acme")):
            self.assertFalse(f(ns, ident), (ns, ident))
        self.assertEqual(hints, [("pypi", "acme-", 2)])

    def test_shared_names_are_suggested_only_when_they_are_the_orgs_name(self):
        """Found live on open-telemetry: a conformance repository's google-adk-* and llama-index-*
        packages made google-genai and llama-index-core look internal."""
        provides = [("github.com/open-telemetry/c", "pypi", n) for n in
                    ("google-adk-conformance", "google-genai-conformance", "opentelemetry-sdk", "opentelemetry-api")]
        f, hints = self.rules(provides, org="open-telemetry")
        self.assertEqual(hints, [("pypi", "opentelemetry-", 2)])
        self.assertFalse(f("pypi", "google-genai"))
        self.assertFalse(f("pypi", "opentelemetry-instrumentation-openai"))  # traceloop's, on PyPI

    def test_a_shared_vanity_domain_is_not_the_orgs(self):
        """Found live on grpc: grpc-go's google.golang.org/grpc made google.golang.org/protobuf and
        genproto look like grpc's own modules."""
        f, _ = self.rules([("github.com/grpc/grpc-go", "go", "google.golang.org/grpc")], org="grpc")
        self.assertTrue(f("go", "google.golang.org/grpc/examples"))
        self.assertFalse(f("go", "google.golang.org/protobuf"))

    def test_a_fork_does_not_make_its_upstream_internal(self):
        f, _ = self.rules([("github.com/acme/k8s", "go", "k8s.io/kubernetes")], forks={"github.com/acme/k8s"})
        self.assertFalse(f("go", "k8s.io/client-go"))


class FilePlan(unittest.TestCase):
    def test_kinds_take_turns_under_the_cap(self):
        """700 build.gradle files cannot crowd out the Dockerfile and the workflow."""
        files = [(f"instrumentation/m{i:03}/build.gradle.kts", 10) for i in range(700)]
        files += [(".github/workflows/ci.yml", 10), ("deploy/docker/app/Dockerfile", 10),
                  ("instrumentation/m000/sub/build.gradle.kts", 10)]
        picked, found, large = dm.plan_files(files, max_files=10)
        paths = [p for p, _ in picked]
        self.assertEqual((found, len(picked), large), (703, 10, []))
        self.assertIn(".github/workflows/ci.yml", paths)
        self.assertIn("deploy/docker/app/Dockerfile", paths)
        self.assertEqual(paths, sorted(paths, key=lambda p: (p.count("/"), p)))  # read shallowest first

    def test_one_of_each_kind_and_directory_before_a_second(self):
        files = [("svc/Dockerfile", 1), ("svc/Dockerfile.dev", 1), ("svc/Dockerfile.test", 1), ("api/Dockerfile", 1)]
        picked = [p for p, _ in dm.plan_files(files, max_files=2)[0]]
        self.assertEqual(picked, ["api/Dockerfile", "svc/Dockerfile"])

    def test_oversized_manifests_are_counted_not_read(self):
        picked, found, large = dm.plan_files([("package.json", dm.MAX_FILE_BYTES + 1), ("go.mod", 10),
                                              ("big.bin", dm.MAX_FILE_BYTES * 4)])
        self.assertEqual(([p for p, _ in picked], found, large), (["go.mod"], 1, ["package.json"]))


class Deploy(unittest.TestCase):
    """dm-deploy-environments: each reader with a planted reference and public decoys."""

    def test_kubernetes_manifests(self):
        y = ("apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: web\n  annotations:\n"
             "    tool/image: ghcr.io/acme/annotated:1\nspec:\n  template:\n    spec:\n      initContainers:\n"
             "        - name: init\n          image: busybox:1.36\n      containers:\n        - name: web\n"
             "          image: ghcr.io/acme/web:1.4.0\n        - name: side\n          image: \"{{ .Values.side }}\"\n"
             "      ephemeralContainers:\n        - name: dbg\n          image: registry.acme.example/acme/debug@sha256:abc\n"
             "---\napiVersion: batch/v1\nkind: CronJob\nmetadata:\n  name: nightly\nspec:\n  jobTemplate:\n    spec:\n"
             "      template:\n        spec:\n          containers:\n            - name: job\n              image: acme/nightly\n"
             "---\napiVersion: acme.example/v1\nkind: Worker\nmetadata:\n  name: w\nspec:\n  podTemplate:\n    spec:\n"
             "      containers:\n        - image: ghcr.io/acme/worker:2\n")
        r, _ = reqs({"deploy/web.yaml": y})
        self.assertEqual(r[("k8s", "image", "acme/web")], ("deploy/web.yaml", 15, "ghcr.io/acme/web:1.4.0"))
        self.assertEqual(r[("k8s", "image", "acme/debug")][2], "registry.acme.example/acme/debug@sha256:abc")  # host kept
        self.assertEqual(r[("k8s", "image", "acme/nightly")][1], 33)
        self.assertEqual(r[("k8s", "image", "acme/worker")][1], 43)
        self.assertIn(("k8s", "image", "library/busybox"), r)
        self.assertEqual(len(r), 5)  # the annotation and the template variable stay out

    def test_an_image_whose_name_is_computed_is_kept_as_computed(self):
        y = ("apiVersion: batch/v1\nkind: Job\nmetadata:\n  name: idx\nspec:\n  template:\n    spec:\n      containers:\n"
             "        - name: a\n          image: registry.acme.example/acme/indexer-${FLAVOR}:1\n"
             "        - name: b\n          image: ${IMAGE}\n"
             "        - name: c\n          image: $(REGISTRY)/web:1\n")
        r, _ = reqs({"deploy/job.yaml": y})
        self.assertEqual(r[("k8s", "computed", "registry.acme.example/acme/indexer-${FLAVOR}:1")][1], 10)
        self.assertEqual(len(r), 1)  # a variable at the start names nothing to look for

    def test_helm_values(self):
        v = ("global:\n  imageRegistry: registry.acme.example\nimage:\n  repository: acme/api\n  tag: 1.2.0\n"
             "migrations:\n  image: ghcr.io/acme/migrate:3\nredis:\n  image:\n    registry: docker.io\n"
             "    repository: bitnami/redis\nmetrics:\n  exporterImage:\n    repository: \"{{ .Values.x }}\"\n"
             "imagePullPolicy: Always\n")
        r, _ = reqs({"charts/api/values-prod.yaml": v})
        self.assertEqual(r[("helm-values", "image", "acme/api")], ("charts/api/values-prod.yaml", 4,
                                                                    "registry.acme.example/acme/api"))
        self.assertIn(("helm-values", "image", "acme/migrate"), r)
        self.assertEqual(r[("helm-values", "image", "bitnami/redis")][2], "docker.io/bitnami/redis")
        self.assertEqual(len(r), 3)

    def test_kustomization(self):
        k = ("resources:\n  - deployment.yaml\n  - ../base\n  - https://github.com/acme/k8s-bases.git//worker?ref=v1\n"
             "  - github.com/acme/platform/base?ref=main\n  - https://example.com/install.yaml\n"
             "  - https://raw.githubusercontent.com/acme/crds/main/all.yaml\ncomponents:\n  - git@github.com:acme/components.git\n"
             "images:\n  - name: worker\n    newName: ghcr.io/acme/worker\n    newTag: \"2\"\n  - name: nginx\n"
             "helmCharts:\n  - name: ingress-nginx\n    repo: https://kubernetes.github.io/ingress-nginx\n"
             "  - name: web\n    repo: oci://ghcr.io/acme/charts\n")
        r, _ = reqs({"envs/dev/kustomization.yaml": k})
        for key in (("kustomize", "git", "github.com/acme/k8s-bases"), ("kustomize", "git", "github.com/acme/platform/base"),
                    ("kustomize", "git", "github.com/acme/crds"), ("kustomize", "git", "github.com/acme/components"),
                    ("kustomize", "image", "acme/worker"), ("kustomize", "image", "library/nginx"),
                    ("kustomize", "helm", "web"), ("kustomize", "image", "acme/charts/web")):
            self.assertIn(key, r)
        self.assertEqual(r[("kustomize", "git", "github.com/acme/k8s-bases")][1], 4)
        # local paths, the plain file URL and ingress-nginx (kubernetes.github.io: another owner's) stay out
        self.assertEqual(len(r), 8)

    def test_helmfile(self):
        h = ("repositories:\n  - name: acme\n    url: https://charts.acme.example\n  - name: acmeoci\n"
             "    url: ghcr.io/acme/charts\n    oci: true\n  - name: bitnami\n    url: https://charts.bitnami.com/bitnami\n"
             "bases:\n  - git::https://github.com/acme/helmfiles.git@envs/base.yaml?ref=v1\nreleases:\n  - name: api\n"
             "    chart: acme/api-chart\n  - name: web\n    chart: acmeoci/web\n  - name: redis\n    chart: bitnami/redis\n"
             "  - name: local\n    chart: ./charts/local\n  - name: sib\n    chart: ../../acme-charts/charts/sib\n")
        r, _ = reqs({"helmfile.yaml": h})
        for key in (("helmfile", "helm", "api-chart"), ("helmfile", "helm", "web"), ("helmfile", "image", "acme/charts/web"),
                    ("helmfile", "git", "github.com/acme/helmfiles"), ("helmfile", "git", "github.com/acme/acme-charts")):
            self.assertIn(key, r)
        self.assertEqual(len(r), 5)  # bitnami/redis: a public chart host

    def test_helmfile_release_from_an_undeclared_repository_is_a_heuristic_name(self):
        r, _ = reqs({"helmfile.d/10-apps.yaml": "releases:\n  - name: api\n    chart: platform/api-chart\n"})
        self.assertEqual(r, {("chart-name", "helm", "api-chart"): ("helmfile.d/10-apps.yaml", 3, "api-chart from platform")})

    def test_argocd(self):
        a = ("apiVersion: argoproj.io/v1alpha1\nkind: Application\nmetadata:\n  name: dev\nspec:\n  source:\n"
             "    repoURL: https://github.com/acme/app-config.git\n    path: envs/dev\n---\n"
             "apiVersion: argoproj.io/v1alpha1\nkind: Application\nmetadata:\n  name: web\nspec:\n  sources:\n"
             "    - repoURL: ghcr.io/acme/charts\n      chart: web\n      targetRevision: 1.0.0\n"
             "    - repoURL: https://charts.jetstack.io\n      chart: cert-manager\n---\n"
             "apiVersion: argoproj.io/v1alpha1\nkind: ApplicationSet\nmetadata:\n  name: all\nspec:\n  generators:\n"
             "    - git:\n        repoURL: git@github.com:acme/clusters.git\n  template:\n    spec:\n      source:\n"
             "        repoURL: '{{url}}'\n---\napiVersion: argoproj.io/v1alpha1\nkind: AppProject\nmetadata:\n  name: p\n"
             "spec:\n  sourceRepos:\n    - https://github.com/acme/infra\n    - '*'\n    - https://github.com/acme/*\n")
        r, _ = reqs({"argocd/apps.yaml": a})
        self.assertEqual(r[("argocd", "git", "github.com/acme/app-config")],
                         ("argocd/apps.yaml", 7, "https://github.com/acme/app-config.git path envs/dev"))
        for key in (("argocd", "helm", "web"), ("argocd", "image", "acme/charts/web"),
                    ("argocd", "git", "github.com/acme/clusters"), ("argocd", "git", "github.com/acme/infra")):
            self.assertIn(key, r)
        self.assertEqual(len(r), 5)  # cert-manager (charts.jetstack.io), the template variable and the wildcards stay out

    def test_flux(self):
        f = ("apiVersion: source.toolkit.fluxcd.io/v1\nkind: GitRepository\nmetadata:\n  name: bases\nspec:\n"
             "  url: ssh://git@github.com/acme/k8s-bases\n---\napiVersion: source.toolkit.fluxcd.io/v1beta2\n"
             "kind: OCIRepository\nmetadata:\n  name: podinfo\nspec:\n  url: oci://ghcr.io/stefanprodan/manifests/podinfo\n---\n"
             "apiVersion: source.toolkit.fluxcd.io/v1\nkind: HelmRepository\nmetadata:\n  name: acme\nspec:\n"
             "  type: oci\n  url: ghcr.io/acme/charts\n---\napiVersion: helm.toolkit.fluxcd.io/v2\nkind: HelmRelease\n"
             "metadata:\n  name: web\nspec:\n  chart:\n    spec:\n      chart: web\n      sourceRef:\n        kind: HelmRepository\n"
             "        name: acme\n  values:\n    image:\n      repository: ghcr.io/acme/web\n---\n"
             "apiVersion: helm.toolkit.fluxcd.io/v2\nkind: HelmRelease\nmetadata:\n  name: local\nspec:\n  chart:\n    spec:\n"
             "      chart: ./charts/local\n      sourceRef:\n        kind: GitRepository\n        name: bases\n")
        r, _ = reqs({"clusters/dev/flux.yaml": f})
        for key in (("flux", "git", "github.com/acme/k8s-bases"), ("flux", "image", "stefanprodan/manifests/podinfo"),
                    ("flux", "helm", "web"), ("flux", "image", "acme/charts/web"), ("flux", "image", "acme/web")):
            self.assertIn(key, r)
        self.assertEqual(len(r), 5)

    def test_terraform_images_and_helm_release(self):
        tf = ('module "net" {\n  source = "acme/network/google"\n}\n\nresource "google_cloud_run_v2_service" "api" {\n'
              '  template {\n    containers {\n      image = "europe-docker.pkg.dev/acme-prod/images/api:1"\n    }\n  }\n}\n\n'
              'resource "aws_ecs_task_definition" "worker" {\n  container_definitions = jsonencode([{\n'
              '    image = "public.ecr.aws/nginx/nginx:1.25"\n  }])\n}\n\nresource "kubernetes_deployment_v1" "x" {\n'
              '  spec {\n    image = "${var.image}"\n  }\n}\n\nresource "helm_release" "web" {\n  name = "web"\n'
              '  repository = "oci://ghcr.io/acme/charts"\n  chart = "web"\n}\n\nresource "google_storage_bucket" "b" {\n'
              '  image = "not/an-image"\n}\n')
        r, _ = reqs({"main.tf": tf})
        self.assertEqual(r[("terraform-image", "image", "acme-prod/images/api")][1], 8)
        self.assertIn(("terraform-image", "image", "nginx/nginx"), r)
        self.assertEqual(r[("terraform-helm", "helm", "web")][1], 28)
        self.assertIn(("terraform-helm", "image", "acme/charts/web"), r)
        self.assertIn(("terraform", "tfreg", "acme/network/google"), r)
        self.assertEqual(len(r), 5)

    def test_charts_from_another_owners_repository_never_match_by_name(self):
        """flagger carries a test copy of stefanprodan's podinfo chart; argo-cd one of dandydeveloper's redis-ha."""
        ctx = {"path": "fluxcd/flux2", "host": "github.com"}
        for repo in ("https://stefanprodan.github.io/podinfo", "oci://ghcr.io/stefanprodan/charts", "ghcr.io/stefanprodan/charts",
                     "https://charts.bitnami.com/bitnami"):
            self.assertTrue(dm.foreign_chart_repo(repo, ctx), repo)
        for repo in ("https://fluxcd.github.io/charts", "oci://ghcr.io/fluxcd/charts", "https://charts.acme.example",
                     "http://github.com/api/packages/fluxcd/helm", ""):
            self.assertFalse(dm.foreign_chart_repo(repo, ctx), repo)
        chart = "apiVersion: v2\nname: argo-cd\ndependencies:\n  - name: redis-ha\n    repository: https://dandydeveloper.github.io/charts/\n"
        r, _ = reqs({"charts/argo-cd/Chart.yaml": chart}, path="argoproj/argo-helm")
        self.assertEqual(r, {})

    def test_flux_helmrepository_in_another_file(self):
        repo = ("apiVersion: source.toolkit.fluxcd.io/v1\nkind: HelmRepository\nmetadata:\n  name: podinfo\n  namespace: flux-system\n"
                "spec:\n  url: https://stefanprodan.github.io/podinfo\n---\napiVersion: source.toolkit.fluxcd.io/v1\n"
                "kind: HelmRepository\nmetadata:\n  name: acme\nspec:\n  url: https://charts.acme.example\n")
        rel = ("apiVersion: helm.toolkit.fluxcd.io/v2\nkind: HelmRelease\nmetadata:\n  name: {0}\nspec:\n  chart:\n    spec:\n"
               "      chart: {0}\n      sourceRef:\n        kind: HelmRepository\n        name: {1}\n")
        r, _ = reqs({"infrastructure/sources/repos.yaml": repo, "apps/base/podinfo/release.yaml": rel.format("podinfo", "podinfo"),
                     "apps/base/api/release.yaml": rel.format("api", "acme"), "apps/base/web/release.yaml": rel.format("web", "elsewhere")})
        self.assertEqual(r[("flux", "helm", "api")], ("apps/base/api/release.yaml", 8, "api from https://charts.acme.example"))
        # a HelmRepository in no file of the repository: the chart's name alone, as a heuristic lead
        self.assertEqual(r[("chart-name", "helm", "web")][2], "web (HelmRepository elsewhere not in this repository)")
        self.assertIn("chart-name", dm.HEURISTIC_VIAS)
        self.assertNotIn(("flux", "helm", "podinfo"), r)

    def test_docs_yaml_is_not_a_deployment(self):
        files = [("manifests/kustomization.yaml", 10), ("docs/operator-manual/application.yaml", 10), ("doc/k8s/app.yaml", 10)]
        self.assertEqual([p for p, _ in dm.plan_files(files)[0]], ["manifests/kustomization.yaml"])

    def test_zero_indented_lists_belong_to_their_key(self):
        """argoproj-deployments' argocd/kustomization.yaml: `resources:` with `- url` in column 0."""
        k = ("apiVersion: kustomize.config.k8s.io/v1beta1\nkind: Kustomization\nresources:\n"
             "- https://raw.githubusercontent.com/argoproj/argo-cd/master/manifests/ha/install.yaml\n- local.yaml\n"
             "patches:\n- path: https://raw.githubusercontent.com/argoproj/argo-cd/master/notifications_catalog/install.yaml\n"
             "images:\n- name: quay.io/argoproj/argocd\n  newName: ghcr.io/argoproj/argo-cd/argocd\n")
        r, _ = reqs({"argocd/kustomization.yaml": k}, path="argoproj/argoproj-deployments")
        self.assertEqual(r[("kustomize", "git", "github.com/argoproj/argo-cd")][:2], ("argocd/kustomization.yaml", 4))
        self.assertEqual(r[("kustomize", "image", "argoproj/argo-cd/argocd")][:2], ("argocd/kustomization.yaml", 10))
        rows = dm.yaml_walk("a:\n- x\n- y: 1\n  z: 2\nb: 3\n")
        self.assertEqual([kp for _, kp, _ in rows], [("a",), ("a", "-2"), ("a", "-3", "y"), ("a", "-3", "z"), ("b",)])

    def test_argo_workflows_and_rollouts_run_images(self):
        w = ("apiVersion: argoproj.io/v1alpha1\nkind: WorkflowTemplate\nmetadata:\n  name: t\nspec:\n  templates:\n"
             "    - name: main\n      container:\n        image: argoproj/argosay:v2\n")
        r, _ = reqs({"workflows/t.yaml": w}, path="argoproj/argoproj-deployments")
        self.assertEqual(r, {("k8s", "image", "argoproj/argosay"): ("workflows/t.yaml", 9, "argoproj/argosay:v2")})

    def test_git_urls_in_manifest_values_are_heuristic(self):
        y = ("apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: flux\n  annotations:\n"
             "    docs: https://github.com/fluxcd/flux\nspec:\n  template:\n    spec:\n      containers:\n"
             "        - name: flux\n          image: fluxcd/flux:1.15.0\n          args:\n"
             "            - --git-url=git@github.com:fluxcd/flux-get-started\n            - --git-branch=master\n"
             "            - --registry-exclude-image=*\n---\napiVersion: v1\nkind: Secret\nmetadata:\n  name: repo\n"
             "stringData:\n  url: https://github.com/acme/private-config.git\n  homepage: https://example.com/x\n")
        r, _ = reqs({"base/flux/deployment.yaml": y}, path="fluxcd/multi-tenancy")
        self.assertEqual(r[("manifest-git", "git", "github.com/fluxcd/flux-get-started")][:2], ("base/flux/deployment.yaml", 14))
        self.assertIn(("manifest-git", "git", "github.com/acme/private-config"), r)
        self.assertIn("manifest-git", dm.HEURISTIC_VIAS)
        self.assertEqual(len(r), 3)  # the image, the two git URLs; the annotation and example.com stay out

    def test_jsonnetfile(self):
        j = ('{\n  "version": 1,\n  "dependencies": [\n    {\n      "source": {\n        "git": {\n'
             '          "remote": "https://github.com/acme/jsonnet-libs.git",\n          "subdir": "lib"\n'
             '        }\n      },\n      "version": "main"\n    },\n    {"source": {"local": {"directory": "vendor"}}}\n  ]\n}\n')
        r, _ = reqs({"environments/jsonnetfile.json": j})
        self.assertEqual(r, {("jsonnet", "git", "github.com/acme/jsonnet-libs"):
                             ("environments/jsonnetfile.json", 7, "https://github.com/acme/jsonnet-libs.git lib")})

    def test_which_yaml_is_read(self):
        files = [(p, 10) for p in (
            "deploy/web.yaml", "k8s/base/svc.yml", "src/app/config.yaml", "docs/mkdocs.yml", "web-deployment.yaml",
            "charts/web/values.yaml", "charts/web/templates/deployment.yaml", "charts/web/crds/crd.yaml",
            "charts/web/Chart.yaml", ".github/dependabot.yml", "values.yaml", ".pre-commit-config.yaml", "mkdocs.yml")]
        picked = {p for p, _ in dm.plan_files(files)[0]}
        self.assertEqual(picked, {"deploy/web.yaml", "k8s/base/svc.yml", "web-deployment.yaml", "charts/web/values.yaml",
                                  "charts/web/Chart.yaml", "values.yaml"})
        # a GitOps repository (a kustomization, an argocd / flux directory): all of its YAML
        gitops = files + [("apps/kustomization.yaml", 10), ("guestbook/ui.yaml", 10)]
        picked = {p for p, _ in dm.plan_files(gitops)[0]}
        self.assertTrue({"src/app/config.yaml", "guestbook/ui.yaml", "apps/kustomization.yaml"} <= picked)
        self.assertFalse({"charts/web/templates/deployment.yaml", ".pre-commit-config.yaml", "mkdocs.yml",
                          "charts/web/crds/crd.yaml"} & picked)
        self.assertIs(dm.extractor_for("helmfile.d/10-apps.yaml"), dm.x_deploy_yaml)

    def test_image_edges_say_they_match_by_path(self):
        self.assertEqual(dm.quality("image", "exact"), "image-path")
        self.assertEqual(dm.quality("git", "prefix"), "name")
        self.assertEqual(dm.quality("helm", "exact"), "exact")


class RegistryOrg(Tmp):
    """A replayed github.com/acme built from files, for the registry tests (no tests of its own)."""

    def org(self, repos):
        """A replayed github.com/acme with these {repo: {path: text}}."""
        r = {"json orgs/acme/repos?type=all&per_page=100&page=1": [gh_repo(n) for n in repos],
             "json orgs/acme/repos?type=all&per_page=100&page=2": []}
        for n, files in repos.items():
            r[f"json repos/acme/{n}/git/trees/main?recursive=1"] = {
                "tree": [{"path": f, "type": "blob", "size": len(t)} for f, t in files.items()], "truncated": False}
            for f, t in files.items():
                r[f"raw repos/acme/{n}/contents/{f}?ref=main"] = t
        rc, out = self.replay(r, "https://github.com/acme", "github")
        self.assertEqual(rc, 0, out)
        return dm.load_map(self.cache)

    @staticmethod
    def pub(path, text, host="github.com", repo="acme/app"):
        return sorted({(ns, i) for ns, i, _n, _d in dm.publish_scan(path, text, {"host": host, "path": repo})})


class Registries(RegistryOrg):
    """dm-registries-static: what a repository publishes, and consumers matched through the registry."""

    def test_image_identity_and_registry_roots(self):
        self.assertEqual(dm.oci_ident("nginx:1.25"), "docker.io/library/nginx")
        self.assertEqual(dm.oci_ident("registry-1.docker.io/acme/web@sha256:ab"), "docker.io/acme/web")
        self.assertEqual(dm.oci_ident("nexus.acme.example:8443/payments:2"), "nexus.acme.example/payments")
        self.assertEqual(dm.oci_ident("oci://ghcr.io/acme/charts/web"), "ghcr.io/acme/charts/web")
        roots = {"us-docker.pkg.dev/acme-prod/apps/payments": "us-docker.pkg.dev/acme-prod/apps",
                 "gcr.io/acme-prod/payments": "gcr.io/acme-prod",
                 "123456789012.dkr.ecr.us-east-1.amazonaws.com/team/payments": "123456789012.dkr.ecr.us-east-1.amazonaws.com",
                 "public.ecr.aws/acme/payments": "public.ecr.aws/acme", "acmeprod.azurecr.io/payments": "acmeprod.azurecr.io",
                 "ghcr.io/acme/payments": "ghcr.io/acme", "registry.gitlab.com/acme/payments/api": "registry.gitlab.com/acme",
                 "docker.io/acme/payments": "docker.io/acme", "quay.io/acme/payments": "quay.io/acme",
                 "acme.jfrog.io/docker-local/payments": "acme.jfrog.io/docker-local",
                 "acme-docker-local.jfrog.io/payments": "acme-docker-local.jfrog.io",
                 "docker.cloudsmith.io/acme/prod/payments": "docker.cloudsmith.io/acme/prod",
                 "harbor.acme.example/platform/payments": "harbor.acme.example/platform",
                 "nexus.acme.example/payments": "nexus.acme.example"}
        for ident, root in roots.items():
            self.assertEqual(dm.registry_root(ident), root, ident)
        self.assertIsNone(dm.org_registry_root("docker.io/library/nginx"))
        self.assertIsNone(dm.org_registry_root("123456789012.dkr.ecr.us-east-1.amazonaws.com/docker-hub/library/nginx"))
        self.assertEqual(dm.pkg_registry("https://u:p@us-python.pkg.dev/acme/py/simple/"), "us-python.pkg.dev/acme/py")
        self.assertEqual(dm.pkg_registry("https://pkgs.dev.azure.com/acme/_packaging/feed/pypi/upload"),
                         dm.pkg_registry("https://pkgs.dev.azure.com/acme/_packaging/feed/pypi/simple/"))
        self.assertEqual(dm.pkg_registry("sparse+https://cargo.acme.example/index/"), "cargo.acme.example/index")

    def test_images_a_repository_publishes(self):
        ci = ("variables:\n  REGISTRY: us-docker.pkg.dev/acme-prod/apps\nbuild:\n  script:\n"
              "    - docker build -t $REGISTRY/payments:$CI_COMMIT_SHA .\n    - docker push $REGISTRY/payments:$CI_COMMIT_SHA\n"
              "    - docker buildx build --push --tag ${CI_REGISTRY_IMAGE}/worker:latest .\n"
              "    - /kaniko/executor --context . --destination=123456789012.dkr.ecr.us-east-1.amazonaws.com/billing:1\n"
              "    - buildah bud -t quay.io/acme/batch:1 .\n    - crane copy tmp:1 acmeprod.azurecr.io/payments:1\n"
              "    - docker push $UNKNOWN/thing:1\n    - helm push web-1.0.0.tgz oci://ghcr.io/acme/charts\n")
        self.assertEqual(self.pub(".gitlab-ci.yml", ci, host="gitlab.com", repo="acme/payments"), [
            ("oci", "123456789012.dkr.ecr.us-east-1.amazonaws.com/billing"), ("oci", "acmeprod.azurecr.io/payments"),
            ("oci", "ghcr.io/acme/charts"), ("oci", "quay.io/acme/batch"), ("oci", "registry.gitlab.com/acme/payments/worker"),
            ("oci", "us-docker.pkg.dev/acme-prod/apps/payments")])
        wf = ("env:\n  IMAGE: ghcr.io/acme/web\njobs:\n  release:\n    steps:\n      - uses: docker/metadata-action@v5\n"
              "        with:\n          images: |\n            ghcr.io/acme/web-meta\n      - uses: docker/build-push-action@v6\n"
              "        with:\n          push: true\n          tags: ${{ env.IMAGE }}:latest,acme/web:latest\n"
              "      - run: KO_DOCKER_REPO=ghcr.io/acme/ko ko build ./cmd/api\n")
        self.assertEqual(self.pub(".github/workflows/release.yml", wf), [
            ("oci", "docker.io/acme/web"), ("oci", "ghcr.io/acme/ko"), ("oci", "ghcr.io/acme/web"), ("oci", "ghcr.io/acme/web-meta")])
        self.assertEqual(self.pub("cloudbuild.yaml", "steps:\n  - name: gcr.io/cloud-builders/docker\n"
                                                     "    args: ['build', '-t', 'gcr.io/acme-prod/api', '.']\nimages:\n  - gcr.io/acme-prod/api\n"),
                         [("oci", "gcr.io/acme-prod/api")])
        self.assertEqual(self.pub(".goreleaser.yaml", "dockers:\n  - image_templates:\n      - 'public.ecr.aws/acme/cli:{{ .Version }}'\n"
                                                      "kos:\n  - repository: ghcr.io/acme/cli-ko\n"),
                         [("oci", "ghcr.io/acme/cli-ko"), ("oci", "public.ecr.aws/acme/cli")])
        pom = ("<project><build><plugins><plugin><artifactId>jib-maven-plugin</artifactId><configuration><to>"
               "<image>acme.jfrog.io/docker-local/orders</image></to></configuration></plugin></plugins></build>"
               "<distributionManagement><repository><url>https://nexus.acme.example/repository/maven-releases/</url>"
               "</repository></distributionManagement></project>")
        self.assertEqual(self.pub("pom.xml", pom), [("oci", "acme.jfrog.io/docker-local/orders"),
                                                    ("pubreg", "maven|nexus.acme.example/repository/maven-releases")])
        gradle = ('jib {\n  to {\n    image = "harbor.acme.example/platform/inventory"\n  }\n}\npublishing {\n  repositories {\n'
                  '    maven {\n      url = uri("https://gitlab.com/api/v4/projects/42/packages/maven")\n    }\n  }\n}\n')
        self.assertEqual(self.pub("build.gradle.kts", gradle), [("oci", "harbor.acme.example/platform/inventory"),
                                                                ("pubreg", "maven|gitlab.com/api/v4/projects/42/packages/maven")])
        self.assertEqual(self.pub("skaffold.yaml", "build:\n  artifacts:\n    - image: docker.cloudsmith.io/acme/prod/api\n    - image: local-only\n"),
                         [("oci", "docker.cloudsmith.io/acme/prod/api")])

    def test_a_local_build_tag_is_not_a_publish(self):
        """Found live on fluxcd: `docker build -t local-fuzzing:latest` (fuzzing), `test/flagger:latest`
        (kind load) and localhost test registries were taken for published images."""
        sh = ("docker build -t local-fuzzing:latest .\ndocker build --pull -t test/flagger:latest .\nkind load docker-image test/flagger:latest\n"
              "docker build -t localhost:5050/charts/podinfo .\ndocker push localhost:5050/charts/podinfo\n"
              "docker build -t acme/web:$V .\ndocker push acme/web:$V\ndocker tag kindest/node:latest ghcr.io/acme/kindest/node:1\n"
              "docker buildx build --push -t acme/api:1 .\n")
        self.assertEqual(self.pub("hack/release.sh", sh), [("oci", "docker.io/acme/api"), ("oci", "docker.io/acme/web"),
                                                           ("oci", "ghcr.io/acme/kindest/node")])

    def test_release_patterns_found_live(self):
        """argo-cd: `$(DOCKER) build -t $(IMAGE_PREFIX)$(IMAGE_REPOSITORY)` with the prefix set in the
        Makefile; flagger: ghcr.io/fluxcd/${{ github.event.repository.name }}; argo-rollouts:
        ${{ vars.REGISTRY_NAMESPACE || 'argoproj' }}; flagger's helm push of a templated chart file;
        flux2's `flux push artifact`."""
        mk = ("DOCKER?=docker\nIMAGE_REGISTRY=\"quay.io\"\nIMAGE_NAMESPACE=\"argoproj\"\nIMAGE_PREFIX=${IMAGE_REGISTRY}/${IMAGE_NAMESPACE}/\n"
              "IMAGE_REPOSITORY=argocd\nimage:\n\tDOCKER_BUILDKIT=1 $(DOCKER) build -t $(IMAGE_PREFIX)$(IMAGE_REPOSITORY):$(IMAGE_TAG) .\n")
        self.assertEqual(self.pub("Makefile", mk, repo="argoproj/argo-cd"), [("oci", "quay.io/argoproj/argocd")])
        wf = ("env:\n  IMAGE: \"ghcr.io/fluxcd/${{ github.event.repository.name }}\"\n  NS: ${{ vars.REGISTRY_NAMESPACE || 'argoproj' }}\n"
              "jobs:\n  r:\n    steps:\n      - uses: docker/metadata-action@v5\n        with:\n          images: |\n"
              "            ${{ env.IMAGE }}\n            quay.io/${{ env.NS }}/argo-rollouts\n"
              "      - run: helm push flagger-${{ steps.prep.outputs.VERSION }}.tgz oci://ghcr.io/fluxcd/charts |& tee .digest\n"
              "      - run: flux push artifact oci://ghcr.io/fluxcd/flux-manifests:${{ steps.prep.outputs.version }} --path=.\n"
              "      - run: flux push artifact oci://localhost:5000/fluxcd/flux:test --path=.\n")
        self.assertEqual(self.pub(".github/workflows/release.yml", wf, repo="fluxcd/flagger"), [
            ("oci", "ghcr.io/fluxcd/charts"), ("oci", "ghcr.io/fluxcd/flagger"), ("oci", "ghcr.io/fluxcd/flux-manifests"),
            ("oci", "quay.io/argoproj/argo-rollouts")])

    def test_package_registries_a_repository_publishes_to(self):
        self.assertEqual(self.pub("package.json", '{"name": "@acme/ui", "publishConfig": {"registry": "https://npm.pkg.github.com"}}'),
                         [("pubreg", "npm|npm.pkg.github.com")])
        self.assertEqual(self.pub(".pypirc", "[distutils]\nindex-servers = acme\n[acme]\nrepository = https://us-python.pkg.dev/acme/py/\nusername = x\n"),
                         [("pubreg", "pypi|us-python.pkg.dev/acme/py")])
        sh = ("twine upload --repository-url https://pkgs.dev.azure.com/acme/_packaging/feed/pypi/upload dist/*\n"
              "dotnet nuget push out/*.nupkg --source https://pkgs.dev.azure.com/acme/_packaging/feed/nuget/v3/index.json\n"
              "npm publish --registry https://acme-123456789012.d.codeartifact.us-east-1.amazonaws.com/npm/npm-store/\n"
              "poetry config repositories.acme https://acme.jfrog.io/artifactory/api/pypi/pypi-local\n")
        self.assertEqual(self.pub("scripts/release.sh", sh), [
            ("pubreg", "npm|acme-123456789012.d.codeartifact.us-east-1.amazonaws.com/npm/npm-store"),
            ("pubreg", "nuget|pkgs.dev.azure.com/acme/_packaging/feed/nuget"),
            ("pubreg", "pypi|acme.jfrog.io/artifactory/api/pypi/pypi-local"),
            ("pubreg", "pypi|pkgs.dev.azure.com/acme/_packaging/feed/pypi")])
        self.assertEqual(self.pub(".github/workflows/charts.yml", "steps:\n  - uses: helm/chart-releaser-action@v1\n",
                                  repo="acme/charts"), [("pubreg", "helm|acme.github.io/charts")])
        _, prov = reqs({"Cargo.toml": '[package]\nname = "acme-core"\npublish = ["acme"]\n',
                        ".cargo/config.toml": '[registries.acme]\nindex = "sparse+https://cargo.acme.example/index/"\n'})
        self.assertIn(("pubreg", "crates|cargo.acme.example/index"), prov)

    def test_images_match_the_publishing_repository_through_the_registry(self):
        wf = "jobs:\n  b:\n    steps:\n      - run: docker push us-docker.pkg.dev/acme-prod/apps/payments:$SHA\n"
        ecr = "jobs:\n  b:\n    steps:\n      - run: docker build -t 123456789012.dkr.ecr.us-east-1.amazonaws.com/billing:$SHA .\n"
        dep = ("apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: x\nspec:\n  template:\n    spec:\n      containers:\n"
               "        - image: us-docker.pkg.dev/acme-prod/apps/payments:1.4\n"
               "        - image: 999999999999.dkr.ecr.us-east-1.amazonaws.com/billing:2\n"
               "        - image: 123456789012.dkr.ecr.us-east-1.amazonaws.com/billing:2\n"
               "        - image: nginx:1.25\n        - image: 123456789012.dkr.ecr.us-east-1.amazonaws.com/worker:1\n"
               "        - image: 123456789012.dkr.ecr.us-east-1.amazonaws.com/ghost:1\n")
        m = self.org({"publisher": {".github/workflows/ci.yml": wf, "Dockerfile": "FROM scratch\n"},
                      "billing-svc": {".github/workflows/ci.yml": ecr},
                      "env": {"deploy/app.yaml": dep}, "nginx": {"Dockerfile": "FROM scratch\n"},
                      "worker": {"README.md": "# worker\n"}})
        got = {(e["dst"].rsplit("/", 1)[1], e["quality"], e["registry"]) for e in m.edges if e["src"].endswith("/env")}
        self.assertEqual(got, {("publisher", "registry", "us-docker.pkg.dev/acme-prod/apps/payments"),
                               ("billing-svc", "registry", "123456789012.dkr.ecr.us-east-1.amazonaws.com/billing"),
                               ("worker", "name-only", "123456789012.dkr.ecr.us-east-1.amazonaws.com")})
        # the decoys: another account's ECR and Docker Hub's nginx match nothing and are no gap
        gaps = {u["ident"]: u["why"] for u in m.unresolved}
        self.assertIn("no repository publishes 123456789012.dkr.ecr.us-east-1.amazonaws.com/ghost", gaps["library/ghost"])
        self.assertEqual(set(gaps), {"library/ghost"})

    def test_packages_match_through_the_registry_and_never_a_public_namesake(self):
        local = "https://acme.jfrog.io/artifactory/api/npm/npm-local/"
        m = self.org({
            "ui-kit": {"package.json": '{"name": "@acme/ui-kit", "publishConfig": {"registry": "%s"}}' % local},
            "left-pad-fork": {"package.json": '{"name": "left-pad", "publishConfig": {"registry": "%s"}}' % local},
            "web": {"package.json": '{"name": "web", "dependencies": {"@acme/ui-kit": "1", "left-pad": "1"}}',
                    ".npmrc": "registry=https://registry.npmjs.org/\n"
                              "@acme:registry=https://acme.jfrog.io/artifactory/api/npm/npm-virtual/\n"},
            "admin": {"package.json": '{"name": "admin", "dependencies": {"@acme/ui-kit": "1", "left-pad": "1"}}'}})
        q = {(e["src"].rsplit("/", 1)[1], e["dst"].rsplit("/", 1)[1]): (e["quality"], e["registry"]) for e in m.edges}
        # web resolves left-pad from npmjs only: the public package, not the fork
        self.assertNotIn(("web", "left-pad-fork"), q)
        self.assertEqual(q[("web", "ui-kit")], ("name-only", "acme.jfrog.io/artifactory/api/npm/npm-local"))
        self.assertEqual(q[("admin", "ui-kit")][0], "name-only")  # no registry configured: the name alone
        # with the virtual repository configured, web's scope registry reaches npm-local
        rc, out = run("--cache", self.cache, "registries", "github.com/acme",
                      "--virtual", "https://acme.jfrog.io/artifactory/api/npm/npm-virtual=" + local)
        self.assertEqual(rc, 0, out)
        self.assertIn("virtual https://acme.jfrog.io/artifactory/api/npm/npm-virtual -> " + local, out)
        m = dm.load_map(self.cache)
        q = {(e["src"].rsplit("/", 1)[1], e["dst"].rsplit("/", 1)[1]): (e["quality"], e["registry"]) for e in m.edges}
        self.assertEqual(q[("web", "ui-kit")], ("registry", "acme.jfrog.io/artifactory/api/npm/npm-local"))
        rc, out = run("--cache", self.cache, "registries", "github.com/acme", "--org", "https://u:secret@x.example/")
        self.assertEqual(rc, 2, out)  # never credentials

    def test_a_computed_name_into_the_org_is_a_gap_and_elsewhere_nothing(self):
        m = self.org({
            "web": {".github/workflows/ci.yml": "jobs:\n  b:\n    steps:\n      - run: docker push ghcr.io/acme/web:1\n"},
            "env": {"deploy/job.yaml": "apiVersion: batch/v1\nkind: Job\nmetadata:\n  name: j\nspec:\n  template:\n"
                                       "    spec:\n      containers:\n        - image: ghcr.io/acme/app-${X}:1\n"
                                       "        - image: quay.io/other/app-${X}:1\n",
                    "scripts/get.sh": "for r in $(cat list); do git clone https://github.com/acme/$r; done\n"
                                      "for r in $(cat list); do git clone https://github.com/other/$r; done\n"}})
        got = {(u["ident"], u["file"], u["line"]) for u in m.unresolved if u["ns"] == "computed"}
        self.assertEqual(got, {("ghcr.io/acme/app-${X}:1", "deploy/job.yaml", 9),
                               ("https://github.com/acme/$r", "scripts/get.sh", 1)})
        u = next(u for u in m.unresolved if u["ident"] == "ghcr.io/acme/app-${X}:1")
        self.assertEqual(u["why"], "the name is computed at run time (${X}): no repository can be matched to it; read the file")
        self.assertFalse([e for e in m.edges if e["src"].endswith("/env")])

    def test_a_fork_keeping_upstreams_go_module_path_provides_it_to_nobody(self):
        r = {"json orgs/acme/repos?type=all&per_page=100&page=1": [gh_repo("go-billy", fork=True), gh_repo("cli-utils", fork=True),
                                                                   gh_repo("app")],
             "json orgs/acme/repos?type=all&per_page=100&page=2": []}
        files = {"go-billy": {"go.mod": "module github.com/go-git/go-billy/v5\n"},
                 "cli-utils": {"go.mod": "module github.com/acme/cli-utils\n"},
                 "app": {"go.mod": "module github.com/acme/app\n\nrequire (\n\tgithub.com/go-git/go-billy/v5 v5.9.2 // indirect\n"
                                   "\tgithub.com/acme/cli-utils v1.4.0\n)\n"}}
        for n, fs in files.items():
            r[f"json repos/acme/{n}/git/trees/main?recursive=1"] = {
                "tree": [{"path": f, "type": "blob", "size": len(t)} for f, t in fs.items()], "truncated": False}
            for f, t in fs.items():
                r[f"raw repos/acme/{n}/contents/{f}?ref=main"] = t
        rc, out = self.replay(r, "https://github.com/acme", "github")
        self.assertEqual(rc, 0, out)
        # Go fetches github.com/go-git/go-billy/v5 from go-git, not from acme's fork
        self.assertEqual(edges(dm.load_map(self.cache)), {("app", "cli-utils", "go")})

    def test_a_docker_virtual_repository_is_looked_through(self):
        m = self.org({"orders": {"scripts/release.sh": "docker push acme.jfrog.io/docker-local/orders:$V\n"},
                      "env": {"k8s/orders.yaml": "apiVersion: v1\nkind: Pod\nmetadata:\n  name: o\nspec:\n  containers:\n"
                                                 "    - image: acme.jfrog.io/docker-virtual/orders:3\n"}})
        self.assertFalse([e for e in m.edges if e["src"].endswith("/env")])
        run("--cache", self.cache, "registries", "github.com/acme", "--virtual", "acme.jfrog.io/docker-virtual=acme.jfrog.io/docker-local")
        m = dm.load_map(self.cache)
        self.assertEqual([(e["dst"].rsplit("/", 1)[1], e["quality"]) for e in m.edges if e["src"].endswith("/env")],
                         [("orders", "registry")])


class Provenance(RegistryOrg):
    """dm-registries-live: `run.sh provenance` asks the registries through fake CLIs on PATH. crane's
    answers are its real output against registry:2 (2026-11-30); gcloud, aws, jf and npm follow the
    JSON their docs show (no account was logged in to record them)."""

    def setUp(self):
        super().setUp()
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        self.path = os.environ["PATH"]
        os.environ["PATH"] = self.bin + os.pathsep + "/usr/bin" + os.pathsep + "/bin"
        self.calls = os.path.join(self.tmp, "calls.log")

    def tearDown(self):
        os.environ["PATH"] = self.path
        super().tearDown()

    def fake(self, name, script):
        p = os.path.join(self.bin, name)
        with open(p, "w") as f:
            f.write(f'#!/bin/sh\necho "{name} $*" >> {self.calls}\n' + script)
        os.chmod(p, 0o755)

    def ncalls(self):
        return len(open(self.calls).read().splitlines()) if os.path.exists(self.calls) else 0

    CRANE = r"""case "$1 $2" in
  "digest registry.acme.example/acme/runtime-api:1") echo sha256:ea2ac9c6b25fb920655416e16036ef7845ed8197f87279ffd6d82cc61a5f9521 ;;
  "config registry.acme.example/acme/runtime-api:1") echo '{"architecture":"amd64","config":{"Labels":{"org.opencontainers.image.revision":"0123abc","org.opencontainers.image.source":"https://github.com/acme/svc-api"}}}' ;;
  "digest registry.acme.example/acme/nolabel:1") echo sha256:1111 ;;
  "config registry.acme.example/acme/nolabel:1") echo '{"config":{"Labels":null}}' ;;
  "manifest registry.acme.example/acme/nolabel:1") echo '{"schemaVersion":2,"annotations":{"org.opencontainers.image.source":"https://github.com/acme/svc-annotated"}}' ;;
  "digest registry.acme.example/acme/gone:1") echo 'Error: fetching manifest registry.acme.example/acme/gone:1: GET https://registry.acme.example/v2/acme/gone/manifests/1: MANIFEST_UNKNOWN: manifest unknown; map[Tag:1]' >&2; exit 1 ;;
  *) echo "Error: fetching manifest $2: GET https://ghcr.io/token?scope=repository: DENIED: requested access to the resource is denied" >&2; exit 1 ;;
esac
"""

    def org_with(self, images):
        pod = "apiVersion: v1\nkind: Pod\nmetadata:\n  name: p\nspec:\n  containers:\n" + "".join(f"    - image: {i}\n" for i in images)
        return self.org({"env": {"k8s/pod.yaml": pod}, "svc-api": {"README.md": "# api\n"},
                         "svc-annotated": {"README.md": "# a\n"}, "runtime-api": {"README.md": "# same name\n"},
                         "publisher": {"scripts/release.sh": "docker push registry.acme.example/acme/other:1\n"}})

    def provenance(self, *args):
        rc, out = run("--cache", self.cache, "provenance", *args)
        self.assertEqual(rc, 0, out)
        return out

    def test_an_oci_label_ties_an_unresolved_image_to_its_repository(self):
        self.fake("crane", self.CRANE)
        self.org_with(["registry.acme.example/acme/runtime-api:1", "registry.acme.example/acme/nolabel:1",
                       "registry.acme.example/acme/gone:1"])
        out = self.provenance()
        self.assertIn("registry.acme.example/acme/runtime-api:1: https://github.com/acme/svc-api (label "
                      "org.opencontainers.image.source, sha256:ea2ac9c6b25f)", out)
        m = dm.load_map(self.cache)
        got = {(e["dst"].rsplit("/", 1)[1], e["quality"]) for e in m.edges if e["src"].endswith("/env")}
        # runtime-api was a name-only guess (a repository named runtime-api): the label moves it to svc-api
        self.assertEqual(got, {("svc-api", "provenance"), ("svc-annotated", "provenance")})
        e = next(e for e in m.edges if e["dst"].endswith("/svc-api"))
        self.assertEqual(e["provenance"], {"source": "https://github.com/acme/svc-api", "revision": "0123abc",
                                           "evidence": "label org.opencontainers.image.source",
                                           "digest": "sha256:ea2ac9c6b25fb920655416e16036ef7845ed8197f87279ffd6d82cc61a5f9521"})
        self.assertEqual([u["detail"] for u in m.unresolved], ["registry.acme.example/acme/gone:1"])  # not in the registry
        # traced references are resolved now; the one left is cached by reference: a second run asks nothing
        n = self.ncalls()
        self.assertIn("1 references, 0 traced to a source, 1 cached", self.provenance())
        self.assertEqual(self.ncalls(), n)

    def test_not_logged_in_is_a_gap_with_the_login_command(self):
        self.fake("crane", self.CRANE)
        self.org_with(["us-docker.pkg.dev/acme-prod/apps/payments:1", "acmeprod.azurecr.io/payments:1",
                       "registry.acme.example/acme/private:1"])
        # the publisher makes these the org's registries (their roots): nothing publishes the images
        out = self.provenance("--all-images")
        self.assertIn("skipped", out)
        rc, gaps = run("--cache", self.cache, "gaps")
        self.assertIn("registry.acme.example/acme/private:1: not readable (auth); log in: docker login registry.acme.example", gaps)
        self.assertEqual(dm.registry_login("us-docker.pkg.dev/a/b/c:1"), "gcloud auth login && gcloud auth configure-docker us-docker.pkg.dev")
        self.assertEqual(dm.registry_login("acmeprod.azurecr.io/x:1"), "az login && az acr login --name acmeprod")
        self.assertIn("aws sso login", dm.registry_login("123456789012.dkr.ecr.us-east-1.amazonaws.com/x:1"))
        self.assertIn("jf login", dm.registry_login("acme.jfrog.io/docker-local/x:1"))

    def test_no_registry_cli_is_a_gap_not_an_error(self):
        self.org_with(["registry.acme.example/acme/runtime-api:1"])
        out = self.provenance()
        self.assertIn("skipped (no-cli): install crane (go-containerregistry) or oras", out)

    def test_oras_when_crane_is_missing(self):
        self.fake("oras", r"""case "$1 $2" in
  "resolve registry.acme.example/acme/runtime-api:1") echo sha256:abcd ;;
  "manifest fetch-config") echo '{"config":{"Labels":{"org.label-schema.vcs-url":"https://github.com/acme/svc-api.git"}}}' ;;
esac
""")
        self.org_with(["registry.acme.example/acme/runtime-api:1"])
        self.assertIn("https://github.com/acme/svc-api.git (label org.label-schema.vcs-url, sha256:abcd)", self.provenance())

    def test_a_rate_limit_is_waited_out(self):
        look = dm.ProvenanceLookup(sleep=lambda s: None)
        n = os.path.join(self.tmp, "n")
        self.fake("crane", f'c=$(cat {n} 2>/dev/null || echo 0); echo $((c+1)) > {n}\n'
                           'if [ "$c" -lt 2 ]; then echo "TOOMANYREQUESTS: rate limit" >&2; exit 1; fi\n' + self.CRANE)
        look.have["crane"] = shutil.which("crane")
        r = look.image("registry.acme.example/acme/runtime-api:1")
        self.assertEqual(r["source"], "https://github.com/acme/svc-api")

    def test_artifact_registry_ecr_artifactory_and_npm(self):
        self.fake("gcloud", """echo '{"image_summary": {"digest": "sha256:aaaa"}, "provenance_summary": {"provenance": [{"build": {"intotoStatement": {"slsaProvenance": {"materials": [{"uri": "git+https://github.com/acme/payments@refs/heads/main", "digest": {"sha1": "9f1c"}}]}}}}]}}'\n""")
        self.fake("aws", """echo '{"images": [{"imageId": {"imageDigest": "sha256:bbbb", "imageTag": "1"}, "imageManifest": "{\\\\"schemaVersion\\\\":2,\\\\"annotations\\\\":{\\\\"org.opencontainers.image.source\\\\":\\\\"https://github.com/acme/billing\\\\"}}"}], "failures": []}'\n""")
        self.fake("jf", """case "$5" in
  /api/storage/*) echo '{"properties": {"build.name": ["orders"], "build.number": ["42"]}}' ;;
  /api/build/orders/42) echo '{"buildInfo": {"name": "orders", "number": "42", "vcs": [{"url": "https://github.com/acme/orders.git", "revision": "abc123"}]}}' ;;
esac
""")
        self.fake("npm", """echo '{"repository": {"type": "git", "url": "git+https://github.com/acme/ui-kit.git"}, "version": "1.2.0"}'\n""")
        look = dm.ProvenanceLookup()
        r = look.image("us-docker.pkg.dev/acme-prod/apps/payments:1")
        self.assertEqual((r["source"], r["evidence"], r["digest"]), ("https://github.com/acme/payments", "Artifact Registry build provenance", "sha256:aaaa"))
        r = look.image("123456789012.dkr.ecr.us-east-1.amazonaws.com/billing:1")
        self.assertEqual((r["source"], r["evidence"], r["digest"]), ("https://github.com/acme/billing", "annotation org.opencontainers.image.source", "sha256:bbbb"))
        self.assertIn("aws ecr batch-get-image --registry-id 123456789012 --region us-east-1 --repository-name billing --image-ids imageTag=1",
                      open(self.calls).read())
        r = look.image("acme.jfrog.io/docker-local/orders:7")
        self.assertEqual((r["source"], r["revision"], r["evidence"]), ("https://github.com/acme/orders.git", "abc123", "Artifactory build info orders/42"))
        self.assertIn("jf rt curl -s -XGET /api/storage/docker-local/orders/7/manifest.json?properties", open(self.calls).read())
        r = look.npm("@acme/ui-kit", "https://acme.jfrog.io/artifactory/api/npm/npm")
        self.assertEqual(r["source"], "git+https://github.com/acme/ui-kit.git")
        self.assertEqual(dm.git_ident(r["source"]), "github.com/acme/ui-kit")


class GraphQLReads(Tmp):
    """GitHub files read through GraphQL, GRAPHQL_BATCH a query, with REST for what it can't return."""

    def test_batched_reads_and_their_fallbacks(self):
        prov = dm.GitHub(None, "github.com")
        repo = {"path": "acme/app", "default_branch": "main"}
        paths = ["package.json", "missing.json", "logo.png", "big.json", "go.mod"]
        queries = []

        class T:
            def graphql(self, query):
                queries.append(query)
                return {"data": {"repository": {
                    "f0": {"text": '{"name": "app"}', "isTruncated": False, "isBinary": False},
                    "f1": None, "f2": {"text": None, "isTruncated": False, "isBinary": True},
                    "f3": {"text": "{", "isTruncated": True, "isBinary": False},
                    "f4": {"text": "module x\n", "isTruncated": False, "isBinary": False}}}}
        prov.t = T()
        got = prov.read_many(repo, paths)
        self.assertEqual(got, {"package.json": '{"name": "app"}', "missing.json": None, "logo.png": None, "go.mod": "module x\n"})
        self.assertNotIn("big.json", got)  # truncated: scan_repo reads it by REST
        self.assertIn('f0: object(expression: "main:package.json")', queries[0])
        self.assertIn('repository(owner: "acme", name: "app")', queries[0])

        class Fails:
            def graphql(self, query):
                raise dm.ApiError("graphql: Something went wrong")
        prov.t = Fails()
        self.assertEqual(prov.read_many(repo, paths), {})  # all of them by REST

        class NoLogin:
            def graphql(self, query):
                raise dm.AuthError("gh is not logged in")
        prov.t = NoLogin()
        with self.assertRaises(dm.AuthError):
            prov.read_many(repo, paths)

    def test_a_default_branch_that_does_not_exist_says_so(self):
        """Found on Shopify (1,237 repos): skypilot, an archived fork, lists master, which doesn't exist."""
        r = {"json orgs/acme/repos?type=all&per_page=100&page=1": [gh_repo("ghost")],
             "json orgs/acme/repos?type=all&per_page=100&page=2": []}
        rc, out = self.replay(r, "https://github.com/acme", "github")
        self.assertEqual(rc, 0, out)
        rc, out = run("--cache", self.cache, "gaps")
        self.assertIn("acme/ghost: scan failed: its default branch 'main' doesn't exist", out)

    def test_a_build_reads_through_graphql_and_saves_it(self):
        r = {"json orgs/acme/repos?type=all&per_page=100&page=1": [gh_repo("app"), gh_repo("lib")],
             "json orgs/acme/repos?type=all&per_page=100&page=2": [],
             "json repos/acme/app/git/trees/main?recursive=1": {"tree": [{"path": "package.json", "type": "blob", "size": 50},
                                                                       {"path": "README.md", "type": "blob", "size": 20}], "truncated": False},
             "json repos/acme/lib/git/trees/main?recursive=1": {"tree": [{"path": "package.json", "type": "blob", "size": 50}], "truncated": False}}
        q_app = dm.GitHub(None, "github.com")
        # the queries the build sends, answered as GitHub would
        sent = {}

        class Capture:
            def graphql(self, query):
                sent.setdefault("q", []).append(query)
                raise dm.ApiError("capture only")
        q_app.t = Capture()
        q_app.read_many({"path": "acme/app", "default_branch": "main"}, ["README.md", "package.json"])
        q_app.read_many({"path": "acme/lib", "default_branch": "main"}, ["package.json"])
        r["graphql " + sent["q"][0]] = {"data": {"repository": {
            "f0": {"text": "# app\n\nThe app that uses the shared library.\n", "isTruncated": False, "isBinary": False},
            "f1": {"text": '{"name": "app", "dependencies": {"@acme/lib": "1"}}', "isTruncated": False, "isBinary": False}}}}
        r["graphql " + sent["q"][1]] = {"data": {"repository": {"f0": {"text": '{"name": "@acme/lib"}', "isTruncated": False, "isBinary": False}}}}
        rc, out = self.replay(r, "https://github.com/acme", "github")
        self.assertEqual(rc, 0, out)
        m = dm.load_map(self.cache)
        self.assertEqual(edges(m), {("app", "lib", "npm")})
        self.assertEqual(m.repos["github.com/acme/app"]["readme"], "The app that uses the shared library.")
        # the recording has no REST file reads at all: the edge and the README came through GraphQL
        self.assertFalse([k for k in r if k.startswith("raw ")])

    def test_gitlab_batched_reads_and_their_fallbacks(self):
        prov = dm.GitLab(None, "gitlab.com")
        repo = {"_id": 1, "path": "acme/team/app", "default_branch": "main"}
        paths = ["package.json", "truncated.json", "oversized.json", "missing.json", "go.mod"]
        queries = []

        class T:
            def graphql(self, query):
                queries.append(query)
                return {"data": {"project": {
                    "languages": [{"name": "TypeScript", "share": 80.5}, {"name": "Go", "share": 19.5}],
                    "repository": {"blobs": {"nodes": [
                        {"path": "package.json", "rawSize": "15", "rawTextBlob": '{"name": "app"}'},
                        {"path": "truncated.json", "rawSize": "100", "rawTextBlob": '{"partial":'},
                        {"path": "oversized.json", "rawSize": "999999", "rawTextBlob": None},
                        {"path": "go.mod", "rawSize": "9", "rawTextBlob": "module x\n"},
                    ]}}}}}

        prov.t = T()
        got = prov.read_many(repo, paths)
        self.assertEqual(got, {"package.json": '{"name": "app"}', "go.mod": "module x\n"})
        self.assertEqual(repo["language"], "TypeScript")
        self.assertTrue(repo.get("_lang_from_gql"))
        self.assertNotIn("truncated.json", got)  # rawTextBlob shorter than rawSize -> REST fallback
        self.assertNotIn("oversized.json", got)  # rawTextBlob None (oversized/binary/LFS) -> REST fallback
        self.assertNotIn("missing.json", got)    # absent from nodes -> REST fallback
        self.assertIn('project(fullPath: "acme/team/app")', queries[0])
        self.assertIn("languages { name share }", queries[0])
        self.assertIn('blobs(ref: "main", paths: ', queries[0])

        class GqlErrors:
            def graphql(self, query):
                return {"data": None, "errors": [{"message": "Query has complexity of 260"}]}
        prov.t = GqlErrors()
        self.assertEqual(prov.read_many(repo, paths), {})  # all fall back to REST

        class Fails:
            def graphql(self, query):
                raise dm.ApiError("glab api graphql: 500")
        prov.t = Fails()
        self.assertEqual(prov.read_many(repo, paths), {})  # all fall back to REST

        class NoLogin:
            def graphql(self, query):
                raise dm.AuthError("glab is not logged in")
        prov.t = NoLogin()
        with self.assertRaises(dm.AuthError):
            prov.read_many(repo, paths)

        # batches larger than GRAPHQL_BATCH split across multiple queries
        many_queries = []
        class Chunked:
            def graphql(self, query):
                many_queries.append(query)
                return {"data": {"project": {"repository": {"blobs": {"nodes": []}}}}}
        prov.t = Chunked()
        prov.read_many(repo, [f"f{i}.txt" for i in range(dm.GRAPHQL_BATCH + 5)])
        self.assertEqual(len(many_queries), 2)
        self.assertIn("languages { name share }", many_queries[0])
        self.assertNotIn("languages { name share }", many_queries[1])

    def test_gitlab_build_reads_through_graphql_and_falls_back_to_rest(self):
        r = {
            "json groups/acme/projects?include_subgroups=false&with_shared=false&per_page=100&page=1": [
                gl_project(1, "acme/app"), gl_project(2, "acme/lib"), gl_project(3, "acme/extra")],
            "json groups/acme/projects?include_subgroups=false&with_shared=false&per_page=100&page=2": [],
            "json groups/acme/subgroups?all_available=true&per_page=100&page=1": [],
            # projects/1 and projects/2 get languages from GraphQL (no REST call); projects/3 omits languages -> REST fallback
            "json projects/3/languages": {"Go": 100},
            "json projects/1/repository/tree?recursive=true&ref=main&per_page=100&page=1": [
                {"path": "README.md", "type": "blob"},
                {"path": "package.json", "type": "blob"},
                {"path": "go.mod", "type": "blob"},
                {"path": "Dockerfile", "type": "blob"}],
            "json projects/1/repository/tree?recursive=true&ref=main&per_page=100&page=2": [],
            "json projects/2/repository/tree?recursive=true&ref=main&per_page=100&page=1": [
                {"path": "package.json", "type": "blob"}],
            "json projects/2/repository/tree?recursive=true&ref=main&per_page=100&page=2": [],
            "json projects/3/repository/tree?recursive=true&ref=main&per_page=100&page=1": [
                {"path": "go.mod", "type": "blob"}],
            "json projects/3/repository/tree?recursive=true&ref=main&per_page=100&page=2": [],
            # REST fallback answers ONLY for the truncated go.mod and oversized/null Dockerfile
            "raw projects/1/repository/files/go.mod/raw?ref=main": "module gitlab.example.com/acme/app\nrequire gitlab.example.com/acme/extra v1.0.0\n",
            "raw projects/1/repository/files/Dockerfile/raw?ref=main": "FROM alpine:3.20\n",
        }
        sent = {}
        class Capture:
            def graphql(self, query):
                sent.setdefault("q", []).append(query)
                raise dm.ApiError("capture only")
        cap = dm.GitLab(Capture(), "gitlab.example.com")
        picked_app = [p for p, _ in dm.plan_files(
            [("README.md", None), ("package.json", None), ("go.mod", None), ("Dockerfile", None)], dm.MAX_FILES)[0]]
        cap.read_many({"_id": 1, "path": "acme/app", "default_branch": "main"}, ["README.md"] + picked_app)
        cap.read_many({"_id": 2, "path": "acme/lib", "default_branch": "main"}, ["package.json"])
        cap.read_many({"_id": 3, "path": "acme/extra", "default_branch": "main"}, ["go.mod"])

        readme_text = "# app\n\nThe GitLab app that uses the shared library.\n"
        pkg_app = '{"name": "app", "dependencies": {"@acme/lib": "1"}}'
        pkg_lib = '{"name": "@acme/lib"}'
        go_extra = "module gitlab.example.com/acme/extra\n"
        r["graphql " + sent["q"][0]] = {"data": {"project": {
            "languages": [{"name": "JavaScript", "share": 90.0}, {"name": "Go", "share": 10.0}],
            "repository": {"blobs": {"nodes": [
                {"path": "README.md", "rawSize": str(len(readme_text)), "rawTextBlob": readme_text},
                {"path": "package.json", "rawSize": str(len(pkg_app)), "rawTextBlob": pkg_app},
                {"path": "go.mod", "rawSize": "999", "rawTextBlob": "module"},   # truncated -> REST
                {"path": "Dockerfile", "rawSize": "600000", "rawTextBlob": None}, # oversized -> REST
            ]}}}}}
        r["graphql " + sent["q"][1]] = {"data": {"project": {
            "languages": [],
            "repository": {"blobs": {"nodes": [
                {"path": "package.json", "rawSize": str(len(pkg_lib)), "rawTextBlob": pkg_lib},
            ]}}}}}
        r["graphql " + sent["q"][2]] = {"data": {"project": {"repository": {"blobs": {"nodes": [
            {"path": "go.mod", "rawSize": str(len(go_extra)), "rawTextBlob": go_extra},
        ]}}}}}

        rc, out = self.replay(r, "gitlab.example.com/acme", "gitlab")
        self.assertEqual(rc, 0, out)
        m = dm.load_map(self.cache)
        self.assertEqual(edges(m), {("app", "lib", "npm"), ("app", "extra", "go")})
        self.assertEqual(m.repos["gitlab.example.com/acme/app"]["readme"], "The GitLab app that uses the shared library.")
        self.assertEqual(m.repos["gitlab.example.com/acme/app"]["language"], "JavaScript")
        self.assertEqual(m.repos["gitlab.example.com/acme/lib"]["language"], "")
        self.assertEqual(m.repos["gitlab.example.com/acme/extra"]["language"], "Go")

    def test_gitea_incremental_rebuild_reuses_topics_without_rest_call(self):
        repo_item = {
            "full_name": "acme/app", "name": "app", "description": "", "language": "Go",
            "default_branch": "main", "archived": False, "fork": False, "empty": False,
            "updated_at": "2026-12-01T00:00:00Z", "html_url": "https://gitea.example.com/acme/app",
            "clone_url": "https://gitea.example.com/acme/app.git", "ssh_url": "git@gitea.example.com:acme/app.git",
        }  # topics omitted (older Gitea) -> list_repos sets topics=None
        r1 = {
            "json orgs/acme/repos?limit=50&page=1": [repo_item],
            "json orgs/acme/repos?limit=50&page=2": [],
            "json repos/acme/app/topics": {"topics": ["backend", "go"]},
            "json repos/acme/app/git/trees/main?recursive=true&per_page=1000&page=1": {
                "tree": [{"path": "go.mod", "type": "blob", "size": 30}], "total_count": 1},
            "raw repos/acme/app/raw/go.mod?ref=main": "module gitea.example.com/acme/app\n",
        }
        rc, out = self.replay(r1, "https://gitea.example.com/acme", "gitea")
        self.assertEqual(rc, 0, out)
        m = dm.load_map(self.cache)
        self.assertEqual(m.repos["gitea.example.com/acme/app"]["topics"], ["backend", "go"])

        # Incremental rebuild: same updated_at and default_branch; topics REST endpoint absent -> must not be called
        r2 = {
            "json orgs/acme/repos?limit=50&page=1": [repo_item],
            "json orgs/acme/repos?limit=50&page=2": [],
        }
        rc, out = self.replay(r2, "https://gitea.example.com/acme", "gitea")
        self.assertEqual(rc, 0, out)
        self.assertIn("1 unchanged", out)
        m2 = dm.load_map(self.cache)
        self.assertEqual(m2.repos["gitea.example.com/acme/app"]["topics"], ["backend", "go"])


class Pagination(unittest.TestCase):
    def test_server_cap_below_per_page_keeps_paging(self):
        data = list(range(70))
        r = {f"json things?limit=50&page={p}": data[(p - 1) * 30:p * 30] for p in range(1, 5)}
        t = dm.ReplayTransport(r)
        self.assertEqual(list(dm.pages(t, "things", per_page=50, param="limit")), data)

    def test_full_pages_stop_on_a_short_one(self):
        r = {"json x?per_page=2&page=1": [1, 2], "json x?per_page=2&page=2": [3]}
        t = dm.ReplayTransport(r)
        self.assertEqual(list(dm.pages(t, "x", per_page=2)), [1, 2, 3])
        self.assertEqual(t.calls, 2)


class Extractors(unittest.TestCase):
    ctx = {"host": "gitlab.example.com", "path": "acme/app", "git": "gitlab.example.com/acme/app"}

    def test_git_ident(self):
        cases = {
            "https://github.com/Acme/API.git": "github.com/acme/api",
            "git@gitlab.example.com:acme/sub/x.git": "gitlab.example.com/acme/sub/x",
            "ssh://git@gitea.local:2222/acme/x.git": "gitea.local/acme/x",
            "git::https://gitlab.example.com/acme/tf.git//modules/vpc?ref=v1": "gitlab.example.com/acme/tf",
            "git+https://github.com/acme/lib.git@v1.2#egg=lib": "github.com/acme/lib",
            "github.com/acme/mod": "github.com/acme/mod",
            "./local": None, "/abs/path": None,
        }
        for url, want in cases.items():
            self.assertEqual(dm.git_ident(url), want, url)
        self.assertEqual(dm.git_ident("../../other/x.git", base="gitlab.example.com/acme/sub/app"),
                         "gitlab.example.com/acme/other/x")

    def test_terraform_sources(self):
        text = ('module "a" {\n  source = "acme/dns/google"\n}\n'
                'module "b" {\n  source = "app.terraform.io/acme/vpc/aws"\n}\n'
                'module "c" {\n  source = "../local"\n}\n'
                'resource "x" "y" {\n  source = "not/a/module"\n}\n')
        _, req = dm.x_terraform("main.tf", text, self.ctx)
        self.assertEqual([(r[1], r[2], r[3]) for r in req], [("tfreg", "acme/dns/google", 2), ("tfreg", "acme/vpc/aws", 5)])
        self.assertEqual(dm.tf_provides({"name": "terraform-aws-vpc", "path": "acme/terraform-aws-vpc"}),
                         [("tfreg", "acme/vpc/aws")])

    def test_gitlab_ci_remote_and_short_trigger(self):
        text = ("include:\n  - remote: 'https://gitlab.example.com/acme/tpl/-/raw/main/a.yml'\n"
                "  - template: Auto-DevOps.gitlab-ci.yml\nx:\n  trigger: acme/downstream\n")
        _, req = dm.x_gitlab_ci(".gitlab-ci.yml", text, self.ctx)
        self.assertEqual([(r[0], r[2]) for r in req], [("ci-include", "gitlab.example.com/acme/tpl"),
                                                       ("ci-trigger", "gitlab.example.com/acme/downstream")])

    def test_action_image_inputs_and_variable_tags(self):
        wf = ("jobs:\n  e2e:\n    steps:\n      - uses: helm/kind-action@v1\n        with:\n"
              "          node_image: ghcr.io/acme/kindest/node:v${{ matrix.k8s }}-arm64\n"
              "      - uses: some/docker-run@v1\n        with:\n          image: ${{ env.IMG }}\n"
              "      - run: ./bin/flux create source git sys --url=https://github.com/acme/fleet-example --branch=main\n"
              "      - run: helm repo add b --repository=https://charts.example.com/b --repo-url=https://github.com/acme/x/issues/1\n")
        r, _ = reqs({".github/workflows/e2e.yaml": wf})
        self.assertEqual(r[("ci-image", "image", "acme/kindest/node")][1], 6)
        self.assertEqual(r[("ci-script", "git", "github.com/acme/fleet-example")][1], 10)
        self.assertEqual(set(r), {("action", "git", "github.com/helm/kind-action"), ("action", "git", "github.com/some/docker-run"),
                                  ("ci-image", "image", "acme/kindest/node"), ("ci-script", "git", "github.com/acme/fleet-example")})
        self.assertEqual(dm.oci_ident("ghcr.io/acme/kindest/node:v${{ matrix.k8s }}-arm64"), "ghcr.io/acme/kindest/node")
        self.assertIsNone(dm.oci_ident("${REGISTRY}/web:1"))

    def test_git_urls_in_end_to_end_test_code(self):
        go = ('package e2e\n\nimport (\n\t"github.com/acme/lib/fixture"\n)\n\n'
              'func TestGit(t *testing.T) {\n\tRepoURL: "https://github.com/acme/example-apps.git",\n'
              '\tother := "https://github.com/acme/app-set"\n\t// see "https://github.com/acme/app/issues/12"\n'
              '\tdocs := "https://example.com/acme/x"\n\tsame := "https://github.com/acme/example-apps.git"\n'
              '\tgitlab := "https://gitlab.acme.example/team/sub/tool.git"\n\tvar := "https://github.com/acme/" + name\n}\n')
        r, _ = reqs({"test/e2e/git_generator_test.go": go})
        self.assertEqual(r[("test-git", "git", "github.com/acme/example-apps")][1], 8)  # the first of two
        self.assertEqual(r[("test-git", "git", "github.com/acme/app-set")][1], 9)
        self.assertIn(("test-git", "git", "gitlab.acme.example/team/sub/tool"), r)
        self.assertEqual(len(r), 3)  # the import, the issue link, the other host and the open URL stay out
        self.assertEqual(reqs({"internal/git_generator.go": go})[0], {})  # not integration test code

    def test_git_urls_in_test_code_on_the_repositorys_own_host(self):
        go = 'repo := "https://git.acme.example/team/fixtures"\nother := "https://elsewhere.example/team/fixtures"\n'
        r, _ = reqs({"test/e2e/sync_e2e_test.go": go}, host="git.acme.example", path="team/app")
        self.assertEqual(set(r), {("test-git", "git", "git.acme.example/team/fixtures")})

    def test_a_repository_with_more_test_code_than_the_cap_has_a_gap(self):
        files = [(f"test/e2e/case{i:02}_e2e_test.go", 10) for i in range(12)] + [("go.mod", 10)]
        picked, _, _ = dm.plan_files(files)
        self.assertEqual(sum(1 for _p, x in picked if x is dm.x_testcontainers), dm.TESTCODE_MAX)
        self.assertEqual(dm.gap_text({"kind": "testcode-cap", "found": 12, "read": 10, "detail": "at most 10 a repository"}),
                         "read 10 of 12 integration test files (at most 10 a repository)")

    def test_workflow_forms(self):
        text = ("steps:\n  - uses: ./local\n  - uses: docker://ghcr.io/acme/tool:1\n"
                "  - uses: https://gitea.local/acme/act@v1\n  - uses: acme/act2/sub@v2\n")
        _, req = dm.x_workflow("w.yml", text, dict(self.ctx, host="github.com"))
        self.assertEqual([(r[0], r[1], r[2]) for r in req], [("action", "image", "acme/tool"),
                                                             ("action", "git", "gitea.local/acme/act"),
                                                             ("action", "git", "github.com/acme/act2")])

    def test_maven_and_gradle(self):
        pom = ('<project xmlns="http://maven.apache.org/POM/4.0.0"><groupId>com.acme</groupId><artifactId>svc</artifactId>'
               '<dependencies><dependency><groupId>com.acme</groupId><artifactId>core</artifactId></dependency>'
               '</dependencies></project>')
        prov, req = dm.extract({"pom.xml": pom}, dict(self.ctx))
        self.assertEqual(prov, [("maven", "com.acme:svc")])
        self.assertEqual([r[2] for r in req], ["com.acme:core"])
        prov, req = dm.extract({"settings.gradle": "rootProject.name = 'core'\n",
                                "build.gradle": "group = 'com.acme'\ndependencies {\n  implementation 'com.acme:util:1.0'\n}\n"},
                               dict(self.ctx))
        self.assertEqual([(r[2], r[4]) for r in req], [("com.acme:util", 3)])
        self.assertEqual(prov, [("maven", "com.acme:core")])

    def test_go_module_drops_the_port(self):
        prov, req = dm.x_go_mod("go.mod", "module localhost:3300/acme/a\nrequire localhost:3300/acme/b v1.0.0\n", self.ctx)
        self.assertEqual((prov, [r[2] for r in req]), ([("go", "localhost/acme/a")], ["localhost/acme/b"]))

    def test_python_requirements(self):
        _, req = dm.x_requirements("requirements.txt", "-r base.txt\nAcme_Client==1.0  # pinned\n"
                                   "lib @ git+https://gitlab.example.com/acme/lib.git@v2\n", self.ctx)
        self.assertEqual([(r[1], r[2], r[3]) for r in req], [("pypi", "acme-client", 2), ("pypi", "lib", 3),
                                                             ("git", "gitlab.example.com/acme/lib", 3)])

    def test_dockerfile_stage_alias_and_unresolved_arg(self):
        text = "FROM node:20 AS deps\nFROM deps\nFROM ${UNSET}\nFROM --platform=linux/amd64 registry.acme.io/acme/base:2\n"
        _, req = dm.x_dockerfile("Dockerfile", text, self.ctx)
        self.assertEqual([r[2] for r in req], ["library/node", "acme/base"])

    def test_readme_summary(self):
        self.assertEqual(dm.readme_summary("﻿# T\n\nA tool that does one useful thing well.\n"),
                         "A tool that does one useful thing well.")
        self.assertEqual(dm.readme_summary("[English](a) | [中文](b)\n\nThe actual description of it.\n"),
                         "The actual description of it.")
        self.assertEqual(dm.readme_summary("## X\n* #### A script that checks service health daily\n"),
                         "A script that checks service health daily")

    def test_example_directories_are_not_read(self):
        # found live on github.com/go-chi: chi's _examples/rest/go.mod made "chi depends on docgen"
        picked = [p for p, _ in dm.select_files([("go.mod", 10), ("_examples/rest/go.mod", 10), ("_example/go.mod", 10),
                                                 ("example/go.mod", 10), ("examples/complete/main.tf", 10),
                                                 ("cmd/example-tool/go.mod", 10)])]
        self.assertEqual(picked, ["go.mod", "cmd/example-tool/go.mod"])

    def test_readme_summary_lead_in_takes_the_table_or_list_after_it(self):
        # found live on gitlab.com: "Creates the GitLab project that backs one sandbox:" + a table
        table = ("# t\n\nCreates the GitLab project that backs one sandbox:\n\n| Resource | Purpose |\n"
                 "| --- | --- |\n| `gitlab_project` | Private repo |\n| `gitlab_branch_protection` | MR only |\n\nMore.\n")
        self.assertEqual(dm.readme_summary(table),
                         "Creates the GitLab project that backs one sandbox: gitlab_project, gitlab_branch_protection.")
        listed = "Ships two things:\n\n- the **CLI**, for people.\n- a [library](x)\n  for code\n"
        self.assertEqual(dm.readme_summary(listed), "Ships two things: the CLI, for people; a library for code.")
        self.assertEqual(dm.readme_summary("Ends with a colon but nothing after it:\n"),
                         "Ends with a colon but nothing after it:")



def reqs(files, **ctx):
    """{(via, ns, ident): (file, line, detail)} and the provides, for these files of one repository."""
    c = {"host": "github.com", "path": "acme/repo", "name": "repo", **ctx}
    c.setdefault("git", f"{c['host']}/{c['path']}")
    prov, req = dm.extract(files, c)
    out = {}
    for r in req:  # the first file:line of each, as scan_repo keeps it
        out.setdefault(r[:3], r[3:])
    return out, sorted(set(prov))


class Jvm(unittest.TestCase):
    POM = '<project xmlns="http://maven.apache.org/POM/4.0.0">{}</project>'

    def test_maven_properties_come_from_the_parent_in_the_repository(self):
        parent = self.POM.format("<groupId>com.acme</groupId><artifactId>parent</artifactId><version>1</version>"
                                 "<properties><plat>com.acme.platform</plat></properties>")
        child = self.POM.format(
            "<parent><groupId>com.acme</groupId><artifactId>parent</artifactId><version>1</version></parent>"
            "<artifactId>impl</artifactId><dependencyManagement><dependencies><dependency><groupId>${plat}</groupId>"
            "<artifactId>bom</artifactId><type>pom</type><scope>import</scope></dependency></dependencies>"
            "</dependencyManagement><dependencies><dependency><groupId>${project.groupId}</groupId>"
            "<artifactId>api</artifactId></dependency><dependency><groupId>${undefined}</groupId>"
            "<artifactId>skipped</artifactId></dependency></dependencies>"
            "<build><plugins><plugin><artifactId>maven-shade-plugin</artifactId></plugin></plugins></build>")
        r, prov = reqs({"pom.xml": parent, "impl/pom.xml": child})
        self.assertIn(("maven", "com.acme:impl"), prov)
        self.assertEqual(r[("maven", "maven", "com.acme.platform:bom")][2], "BOM import")
        self.assertIn(("maven", "maven", "com.acme:api"), r)
        self.assertIn(("maven", "maven", "org.apache.maven.plugins:maven-shade-plugin"), r)
        self.assertFalse([k for k in r if "skipped" in k[2]])  # an unresolved ${property} is not guessed

    def test_registry_urls_never_keep_credentials(self):
        pom = self.POM.format("<groupId>g</groupId><artifactId>a</artifactId><repositories><repository>"
                              "<url>https://user:p4ss@repo.acme.example/maven/?token=x</url></repository></repositories>")
        r, _ = reqs({"pom.xml": pom})
        self.assertIn(("registry", "registry", "https://repo.acme.example/maven"), r)
        self.assertIsNone(dm.registry_url("${env.REPO_URL}"))

    def test_gradle_group_only_from_project_scope(self):
        """Found on opentelemetry-java: `tasks.register("x") { group = "publishing" }` before
        `subprojects { group = "io.opentelemetry" }` made every module publishing:*."""
        r, prov = reqs({"settings.gradle.kts": 'rootProject.name = "otel"\ninclude(":api:all")\n',
                        "build.gradle.kts": 'tasks.register("x") {\n  group = "publishing"\n}\n'
                                            'subprojects {\n  group = "io.opentelemetry"\n}\n',
                        "api/all/build.gradle.kts": 'base.archivesName.set("opentelemetry-api")\n'})
        self.assertIn(("maven", "io.opentelemetry:opentelemetry-api"), prov)
        self.assertFalse([p for p in prov if p[1].startswith("publishing:")])

    def test_gradle_convention_plugin_and_parent_templates(self):
        """opentelemetry-java: sdk/build.gradle.kts names its children opentelemetry-sdk-<name>, the
        convention plugin publishes them under io.opentelemetry, and a name that already has the
        prefix keeps it."""
        conv = "buildSrc/src/main/kotlin/otel.java-conventions.gradle.kts"
        r, prov = reqs({
            "settings.gradle.kts": 'include(":sdk:testing")\ninclude(":opentelemetry-shim")\n',
            "build.gradle.kts": 'subprojects {\n  group = "io.opentelemetry"\n}\n',
            "sdk/build.gradle.kts": 'subprojects {\n  group = "io.opentelemetry.sdk"\n'
                                    '  base { archivesName.set("opentelemetry-sdk-${proj.name}") }\n}\n',
            "sdk/testing/build.gradle.kts": 'plugins {\n  id("otel.java-conventions")\n}\n',
            "opentelemetry-shim/build.gradle.kts": 'plugins {\n  id("otel.java-conventions")\n}\n',
            conv: 'base {\n  archivesName.set("opentelemetry-$name")\n}\npublishing {\n  publications {\n'
                  '    register<MavenPublication>("m") {\n      groupId = "io.opentelemetry"\n    }\n  }\n}\n'})
        self.assertIn(("maven", "io.opentelemetry:opentelemetry-sdk-testing"), prov)
        self.assertIn(("maven", "io.opentelemetry:opentelemetry-shim"), prov)
        self.assertIn(("gradle-plugin", "otel.java-conventions"), prov)

    def test_gradle_build_file_named_after_the_project(self):
        """spring-framework / spring-security: settings set project.buildFileName, modules keep
        core/spring-security-core.gradle, and take the root project's group through conventions."""
        r, prov = reqs({
            "settings.gradle": "buildFiles.each { f ->\n  project.buildFileName = f.name\n}\n",
            "build.gradle": "group = 'org.springframework.security'\n",
            "core/spring-security-core.gradle": "dependencies {\n  api 'org.springframework:spring-core'\n}\n",
            "bom/spring-framework-bom.gradle": "publishing {\n  publications {\n    mavenJava(MavenPublication) {\n"
                                               "      artifactId = 'spring-bom'\n    }\n  }\n}\n",
            "gradle/publications.gradle": "apply plugin: 'maven-publish'\n"})
        self.assertIn(("maven", "org.springframework.security:spring-security-core"), prov)
        self.assertIn(("maven", "org.springframework.security:spring-bom"), prov)
        self.assertFalse([p for p in prov if p[1].endswith(":publications")])  # an applied script is not a project

    def test_gradle_projects_from_root_project_blocks_and_settings_renames(self):
        """spring-amqp / spring-kafka configure modules in `project ('spring-rabbit') { }` blocks of the
        root script; spring-ldap renames every child in settings ("spring-ldap-" + name) and one by
        findProject(...).name."""
        r, prov = reqs({"settings.gradle": 'include ":${dir.name}"\n',
                        "build.gradle": "allprojects {\n  group = 'org.springframework.amqp'\n}\n"
                                        "project ('spring-rabbit') {\n  dependencies {\n"
                                        "    api 'com.rabbitmq:amqp-client:5'\n  }\n}\n"})
        self.assertIn(("maven", "org.springframework.amqp:spring-rabbit"), prov)
        self.assertEqual(r[("gradle", "maven", "com.rabbitmq:amqp-client")][:2], ("build.gradle", 6))
        _, prov = reqs({"settings.gradle": "include 'core'\ninclude 'test-support'\n"
                                           "rootProject.children.each { p ->\n  p.name = \"spring-ldap-\" + p.name\n}\n"
                                           'findProject(":spring-ldap-test-support").name = "spring-ldap-test"\n',
                        "build.gradle": "allprojects {\n  group = 'org.springframework.ldap'\n}\n"})
        self.assertIn(("maven", "org.springframework.ldap:spring-ldap-core"), prov)
        self.assertIn(("maven", "org.springframework.ldap:spring-ldap-test"), prov)

    def test_plugin_modules_and_annotation_processors(self):
        """spring-graphql resolves a plugin through settings' useModule(...); spring-modulith's
        configuration processor is an annotationProcessorPaths <path>, not a <dependency>."""
        r, _ = reqs({"settings.gradle": "pluginManagement {\n  resolutionStrategy {\n    eachPlugin {\n"
                                        '      useModule("org.springframework.boot:spring-boot-gradle-plugin:${v}")\n'
                                        "    }\n  }\n}\n"})
        self.assertEqual(r[("gradle", "maven", "org.springframework.boot:spring-boot-gradle-plugin")][:2], ("settings.gradle", 4))
        pom = self.POM.format("<groupId>g</groupId><artifactId>a</artifactId><build><plugins><plugin>"
                              "<artifactId>maven-compiler-plugin</artifactId><configuration><annotationProcessorPaths>"
                              "<path><groupId>org.springframework.boot</groupId>"
                              "<artifactId>spring-boot-configuration-processor</artifactId></path>"
                              "</annotationProcessorPaths></configuration></plugin></plugins></build>")
        r, _ = reqs({"pom.xml": pom})
        self.assertEqual(r[("maven", "maven", "org.springframework.boot:spring-boot-configuration-processor")][2],
                         "annotation processor")

    def test_gradle_applied_scripts_count_for_the_applying_script(self):
        """temporalio/sdk-java: the group lives in gradle/versioning.gradle, applied from the root."""
        _, prov = reqs({"settings.gradle": "rootProject.name = 'sdk'\ninclude 'temporal-sdk'\n",
                        "build.gradle": 'apply from: "$rootDir/gradle/versioning.gradle"\nallprojects {\n'
                                        '  apply from: "$rootDir/gradle/publishing.gradle"\n}\n',
                        "gradle/versioning.gradle": "subprojects {\n  group = 'io.temporal'\n}\n",
                        "gradle/publishing.gradle": "def x = 1\n", "temporal-sdk/build.gradle": "\n"})
        self.assertIn(("maven", "io.temporal:temporal-sdk"), prov)
        self.assertFalse([p for p in prov if p[1].endswith((":versioning", ":publishing", ":gradle"))])

    def test_samples_are_not_read(self):
        """temporalio/sdk-java's workflowcheck samples built as if they were the SDK's own modules."""
        picked = [p for p, _ in dm.select_files([("build.gradle", 1), ("tool/samples/app/build.gradle", 1),
                                                 ("sample/build.gradle", 1), ("samplesync/build.gradle", 1)])]
        self.assertEqual(picked, ["build.gradle", "samplesync/build.gradle"])

    def test_test_source_sets_are_not_read(self):
        """spring-boot keeps 304 fixture projects under src/intTest/ and src/test/: none is its own build."""
        picked = [p for p, _ in dm.select_files([("pom.xml", 1), ("plugin/src/intTest/projects/a/pom.xml", 1),
                                                 ("plugin/src/test/resources/b/build.gradle", 1),
                                                 ("plugin/src/it/c/pom.xml", 1), ("plugin/build.gradle", 1)])]
        self.assertEqual(picked, ["pom.xml", "plugin/build.gradle"])

    def test_gradle_version_catalog(self):
        toml = ('[libraries]\nacme-core = { module = "com.acme:core", version = "1" }\n'
                'acme-util = { group = "com.acme", name = "util", version.ref = "u" }\n'
                'guava = "com.google.guava:guava:33.0"\nunused-lib = "com.acme:unused:1"\n'
                '[bundles]\nacme = ["acme-core", "acme-util"]\n'
                '[plugins]\nacme-conv = { id = "com.acme.conventions", version = "1" }\n')
        build = ('plugins {\n  alias(libs.plugins.acme.conv)\n  kotlin("jvm")\n  id("java-library")\n}\n'
                 'dependencies {\n  implementation(libs.bundles.acme)\n  implementation(libs.guava)\n'
                 '  implementation(project(":other"))\n  api(platform("com.acme:bom:1"))\n'
                 "  testImplementation group: 'com.acme', name: 'testkit', version: '1'\n}\n")
        r, _ = reqs({"gradle/libs.versions.toml": toml, "build.gradle.kts": build})
        self.assertEqual(r[("gradle", "maven", "com.acme:core")][:2], ("build.gradle.kts", 7))
        self.assertIn(("gradle", "maven", "com.acme:util"), r)
        self.assertEqual(r[("gradle-plugin", "gradle-plugin", "com.acme.conventions")][:2], ("build.gradle.kts", 2))
        self.assertTrue(r[("gradle", "maven", "com.acme:bom")][2].startswith("platform"))
        self.assertIn(("gradle", "maven", "com.acme:testkit"), r)
        # declared in the catalog but not referenced by a script that was read: still a dependency
        self.assertEqual(r[("gradle", "maven", "com.acme:unused")][:2], ("gradle/libs.versions.toml", 5))
        self.assertFalse([k for k in r if k[2] in ("java-library", "other") or "kotlin" in k[2]])

    def test_gradle_composite_builds(self):
        r, _ = reqs({"settings.gradle.kts": 'pluginManagement {\n  includeBuild("../build-logic")\n}\n'
                                            'includeBuild("tools/inner")\nsourceControl {\n'
                                            '  gitRepository(uri("https://gitlab.acme.example/libs/util.git")) {}\n}\n'})
        self.assertEqual(r[("gradle-build", "git", "github.com/acme/build-logic")][:2], ("settings.gradle.kts", 2))
        self.assertIn(("gradle-build", "git", "gitlab.acme.example/libs/util"), r)
        self.assertEqual(len(r), 2)  # a build inside the repository is not another repository

    def test_sbt(self):
        r, prov = reqs({"build.sbt": 'ThisBuild / organization := "com.acme"\nname := "inventory"\n'
                                     'libraryDependencies += "org.typelevel" %% "cats-core" % "2.10.0"\n'
                                     '.dependsOn(RootProject(uri("https://github.com/acme/core.git#v1")))\n',
                        "project/plugins.sbt": 'addSbtPlugin("com.github.sbt" % "sbt-native-packager" % "1.9")\n'})
        self.assertIn(("maven", "com.acme:inventory"), prov)
        self.assertIn(("sbt", "maven", "org.typelevel:cats-core"), r)  # no _2.13 suffix
        self.assertIn(("sbt", "git", "github.com/acme/core"), r)
        self.assertTrue(r[("sbt", "maven", "com.github.sbt:sbt-native-packager")][2].startswith("sbt plugin"))
        self.assertEqual(dm.maven_id("org.typelevel", "cats-core_2.13"), "org.typelevel:cats-core")

    def test_clojure(self):
        r, prov = reqs({"deps.edn": '{:deps {org.clojure/clojure {:mvn/version "1.11.1"}\n'
                                    ' io.github.acme/util {:git/sha "abc"}\n'
                                    ' acme/tools {:git/url "https://gitlab.com/acme/tools.git" :git/sha "1"}}}\n',
                        "sub/project.clj": '(defproject com.acme/app "1.0"\n  :dependencies [[ring "1.9.0"]])\n'})
        self.assertIn(("clojure", "maven", "org.clojure:clojure"), r)
        self.assertIn(("clojure", "git", "github.com/acme/util"), r)
        self.assertIn(("clojure", "git", "gitlab.com/acme/tools"), r)
        self.assertIn(("clojure", "maven", "ring:ring"), r)
        self.assertIn(("maven", "com.acme:app"), prov)


class DotNet(unittest.TestCase):
    def test_project_files(self):
        csproj = ('<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup><AssemblyName>Acme.Core</AssemblyName></PropertyGroup>'
                  '<ItemGroup><PackageReference Include="Newtonsoft.Json" Version="13.0.3" />'
                  '<PackageReference Update="Ignored.Update" />'
                  '<ProjectReference Include="..\\Inner\\Inner.csproj" />'
                  '<ProjectReference Include="..\\..\\..\\shared\\src\\S.csproj" /></ItemGroup></Project>')
        props = ('<Project><ItemGroup><PackageVersion Include="Acme.Pinned" Version="1" />'
                 '<GlobalPackageReference Include="Acme.Analyzers" Version="2" /></ItemGroup></Project>')
        r, prov = reqs({"src/Core/Core.csproj": csproj, "Directory.Packages.props": props,
                        "src/Other/Other.fsproj": "<Project />"})
        self.assertEqual(prov, [("nuget", "acme.core"), ("nuget", "other")])
        self.assertIn(("nuget", "nuget", "newtonsoft.json"), r)
        self.assertIn(("nuget", "nuget", "acme.analyzers"), r)
        self.assertNotIn(("nuget", "nuget", "acme.pinned"), r)  # a central version, not a dependency
        self.assertNotIn(("nuget", "nuget", "ignored.update"), r)
        self.assertEqual(r[("dotnet-project", "git", "github.com/acme/shared")][2],
                         "ProjectReference ../../../shared/src/S.csproj")
        self.assertEqual(len([k for k in r if k[0] == "dotnet-project"]), 1)  # ../Inner stays inside

    def test_packages_config_paket_and_sources(self):
        r, _ = reqs({"packages.config": '<packages><package id="Acme.Old" version="1" /></packages>',
                     "paket.dependencies": "// a comment\nsource https://nuget.acme.example/v3/index.json\n"
                                           "nuget Acme.New ~> 2\ngithub acme/scripts:main src/a.fs\n"
                                           "git https://gitlab.com/acme/lib.git master\n",
                     "src/paket.references": "Acme.Ref\ngroup Build\n",
                     "NuGet.Config": '<configuration><packageSources><add key="a" '
                                     'value="https://u:p@pkgs.dev.azure.com/acme/_packaging/feed/nuget/v3/index.json" />'
                                     '</packageSources></configuration>'})
        for k in (("nuget", "nuget", "acme.old"), ("nuget", "nuget", "acme.new"), ("nuget", "nuget", "acme.ref"),
                  ("paket", "git", "github.com/acme/scripts"), ("paket", "git", "gitlab.com/acme/lib"),
                  ("registry", "registry", "https://nuget.acme.example/v3/index.json"),
                  ("registry", "registry", "https://pkgs.dev.azure.com/acme/_packaging/feed/nuget/v3/index.json")):
            self.assertIn(k, r)

    def test_nuget_prefix_is_internal_only_when_it_is_the_orgs_name(self):
        m = dm.Map()
        m.graphs["github.com/acme"] = {"host": "github.com", "org": "acme"}
        m.repos["github.com/acme/a"] = {"fork": False}
        f, _ = dm.internal_rules(m, {("nuget", "acme.core"): {"github.com/acme/a"},
                                     ("nuget", "newtonsoft.json.acme"): {"github.com/acme/a"},
                                     ("maven", "com.acme:core"): {"github.com/acme/a"}})
        self.assertTrue(f("nuget", "acme.audit"))
        self.assertFalse(f("nuget", "newtonsoft.json"))
        self.assertTrue(f("gradle-plugin", "com.acme.conventions"))
        self.assertFalse(f("gradle-plugin", "org.jetbrains.kotlin.jvm"))

    def test_extractor_for_the_new_files(self):
        for path, x in (("a/b.csproj", dm.x_msbuild), ("Directory.Build.props", dm.x_msbuild),
                        ("x/packages.config", dm.x_packages_config), ("paket.dependencies", dm.x_paket),
                        ("nuget.config", dm.x_nuget_config), ("gradle/libs.versions.toml", dm.x_gradle_catalog),
                        ("buildSrc/src/main/kotlin/a.b.gradle.kts", dm.x_gradle), ("gradle.properties", dm.x_gradle),
                        ("project/Dependencies.scala", dm.x_sbt), ("build.sbt", dm.x_sbt), ("deps.edn", dm.x_deps_edn),
                        ("src/main/scala/App.scala", None), ("global.json", None)):
            self.assertIs(dm.extractor_for(path), x, path)


class Native(unittest.TestCase):
    def test_cmake(self):
        cm = ('cmake_minimum_required(VERSION 3.24)\nproject(CppApp CXX)\nset(NET_URL "https://gitlab.acme.example/cpp/net.git")\n'
              'include(FetchContent)\nFetchContent_Declare(\n  net\n  GIT_REPOSITORY ${NET_URL}\n  GIT_TAG v1.2\n)\n'
              'FetchContent_Declare(googletest URL https://github.com/google/googletest/archive/refs/tags/v1.14.0.zip)\n'
              'ExternalProject_Add(legacy URL https://gitlab.acme.example/cpp/legacy/-/archive/v2/legacy-v2.tar.gz)\n'
              'CPMAddPackage("gh:fmtlib/fmt@10.2.1")\nCPMAddPackage(NAME util GITHUB_REPOSITORY acme/util VERSION 1.0)\n'
              '# FetchContent_Declare(old GIT_REPOSITORY https://github.com/acme/commented-out.git)\n'
              'find_package(AcmeCore 2.0 REQUIRED)\nfind_package(Threads)\ninstall(EXPORT AcmeAppTargets DESTINATION lib)\n')
        r, prov = reqs({"CMakeLists.txt": cm, "cmake/AcmeNetConfig.cmake.in": "@PACKAGE_INIT@\n"})
        self.assertEqual(r[("cmake-fetch", "git", "gitlab.acme.example/cpp/net")][:2], ("CMakeLists.txt", 7))  # the GIT_REPOSITORY line, not the call
        for k in (("cmake-fetch", "git", "github.com/google/googletest"), ("cmake-fetch", "git", "gitlab.acme.example/cpp/legacy"),
                  ("cmake-fetch", "git", "github.com/fmtlib/fmt"), ("cmake-fetch", "git", "github.com/acme/util"),
                  ("cmake", "cmake", "acmecore"), ("cmake", "cmake", "threads")):
            self.assertIn(k, r)
        self.assertNotIn(("cmake-fetch", "git", "github.com/acme/commented-out"), r)
        self.assertEqual(prov, [("cmake", "acmeapp"), ("cmake", "acmenet"), ("cmake", "cppapp")])

    def test_conan_vcpkg_meson(self):
        r, prov = reqs({
            "conanfile.txt": "[requires]\nacme-core/1.0@acme/stable\nzlib/1.3\n[generators]\nCMakeDeps\n",
            "pkg/conanfile.py": 'class P(ConanFile):\n    name = "acme-net"\n    requires = "acme-core/1.0", "boost/1.84"\n'
                                '    def requirements(self):\n        self.requires("openssl/3.2")\n',
            "vcpkg.json": '{"name": "acme-app", "dependencies": ["fmt", {"name": "acme-core", "features": ["x"]}]}',
            "vcpkg-configuration.json": '{"registries": [{"kind": "git", "repository": "https://gitlab.acme.example/cpp/vcpkg-registry.git",'
                                        ' "packages": ["acme-core"]}]}',
            "subprojects/net.wrap": "[wrap-git]\nurl = https://gitlab.acme.example/cpp/net.git\nrevision = v1\n",
            "subprojects/zlib.wrap": "[wrap-file]\nsource_url = https://github.com/madler/zlib/archive/v1.3.tar.gz\n"})
        for k in (("conan", "conan", "acme-core"), ("conan", "conan", "zlib"), ("conan", "conan", "boost"),
                  ("conan", "conan", "openssl"), ("vcpkg", "vcpkg", "fmt"), ("vcpkg", "vcpkg", "acme-core"),
                  ("vcpkg", "git", "gitlab.acme.example/cpp/vcpkg-registry"), ("meson", "git", "gitlab.acme.example/cpp/net"),
                  ("meson", "git", "github.com/madler/zlib")):
            self.assertIn(k, r)
        self.assertNotIn(("conan", "conan", "cmakedeps"), r)
        self.assertEqual(prov, [("conan", "acme-net"), ("vcpkg", "acme-app")])

    def test_cargo(self):
        cargo = ('[package]\nname = "acme_app"\n\n[dependencies]\nserde = { version = "1", features = ["derive"] }\n'
                 'acme-types = { git = "https://gitlab.acme.example/rust/core.git", branch = "main" }\n'
                 'acme-macros = { version = "0.2", registry = "acme" }\nshared = { path = "../../rust-shared" }\n'
                 'local = { path = "crates/local" }\nrenamed = { package = "acme_util", version = "1" }\n\n'
                 "[target.'cfg(unix)'.dependencies]\nlibc = \"0.2\"\n\n[dependencies.tokio]\nversion = \"1\"\nfeatures = [\n  \"full\",\n]\n\n"
                 '[patch.crates-io]\nacme-types = { git = "https://gitlab.acme.example/rust/core-fork.git" }\n')
        r, prov = reqs({"app/Cargo.toml": cargo,
                        ".cargo/config.toml": '[registries.acme]\nindex = "sparse+https://u:p@crates.acme.example/index/"\n'})
        self.assertEqual(prov, [("crates", "acme-app")])
        self.assertEqual(r[("cargo", "git", "gitlab.acme.example/rust/core")][:2], ("app/Cargo.toml", 6))
        for k in (("cargo", "crates", "serde"), ("cargo", "crates", "acme-macros"), ("cargo", "git", "github.com/acme/rust-shared"),
                  ("cargo", "crates", "acme-util"), ("cargo", "crates", "libc"), ("cargo", "crates", "tokio"),
                  ("cargo", "git", "gitlab.acme.example/rust/core-fork"),
                  ("registry", "registry", "https://crates.acme.example/index")):
            self.assertIn(k, r)
        self.assertEqual(r[("cargo", "crates", "tokio")][:2], ("app/Cargo.toml", 16))
        self.assertFalse([k for k in r if k[2] in ("local", "acme-types", "shared")])  # path / git deps are not crates

    def test_swift_pods_carthage(self):
        r, prov = reqs({"Package.swift": 'let package = Package(\n  name: "App",\n  dependencies: [\n'
                                         '    .package(url: "https://gitlab.acme.example/ios/kit.git", from: "1.0.0"),\n'
                                         '    .package(url: "https://github.com/apple/swift-log.git", from: "1.5.0"),\n'
                                         '    .package(path: "../ios-shared"),\n  ]\n)\n',
                        "Podfile": "target 'App' do\n  pod 'AcmeKit'\n  pod 'Net', :git => 'https://gitlab.acme.example/ios/net.git'\n"
                                   "  pod 'Alamofire', '~> 5.8'\nend\n",
                        "AcmeKit.podspec": "Pod::Spec.new do |s|\n  s.name = 'AcmeKit'\nend\n",
                        "Cartfile": 'github "Alamofire/Alamofire" ~> 5.8\ngit "https://gitlab.acme.example/ios/legacy.git" "main"\n'})
        for k in (("swiftpm", "git", "gitlab.acme.example/ios/kit"), ("swiftpm", "git", "github.com/apple/swift-log"),
                  ("swiftpm", "git", "github.com/acme/ios-shared"), ("cocoapods", "cocoapods", "acmekit"),
                  ("cocoapods", "git", "gitlab.acme.example/ios/net"), ("cocoapods", "cocoapods", "alamofire"),
                  ("carthage", "git", "github.com/alamofire/alamofire"), ("carthage", "git", "gitlab.acme.example/ios/legacy")):
            self.assertIn(k, r)
        self.assertEqual(r[("swiftpm", "git", "gitlab.acme.example/ios/kit")][:2], ("Package.swift", 4))
        self.assertEqual(prov, [("cocoapods", "acmekit")])

    def test_bazel(self):
        r, prov = reqs({
            "MODULE.bazel": 'module(name = "acme_app", version = "1.0")\nbazel_dep(name = "rules_cc", version = "0.0.9")\n'
                            'bazel_dep(name = "acme_rules", version = "1.2")\ngit_override(\n    module_name = "acme_rules",\n'
                            '    remote = "https://gitlab.acme.example/build/rules.git",\n    commit = "abc",\n)\n',
            "WORKSPACE": 'workspace(name = "acme_app")\nhttp_archive(\n    name = "acme_net",\n'
                         '    urls = ["https://gitlab.acme.example/cpp/net/-/archive/v1/net-v1.tar.gz"],\n)\n'
                         'http_archive(name = "zlib", urls = ["https://zlib.net/zlib-1.3.tar.gz"])\n'
                         'git_repository(name = "abseil", remote = "https://github.com/abseil/abseil-cpp.git")\n',
            "bazel/repositories.bzl": 'def deps():\n    new_git_repository(name = "x", remote = "https://gitlab.acme.example/cpp/x.git")\n'})
        for k in (("bazel", "bazel", "rules_cc"), ("bazel", "bazel", "acme_rules"), ("bazel", "git", "gitlab.acme.example/build/rules"),
                  ("bazel", "git", "gitlab.acme.example/cpp/net"), ("bazel", "git", "github.com/abseil/abseil-cpp"),
                  ("bazel", "git", "gitlab.acme.example/cpp/x")):
            self.assertIn(k, r)
        self.assertEqual(r[("bazel", "git", "gitlab.acme.example/build/rules")][:2], ("MODULE.bazel", 4))
        self.assertEqual(len([k for k in r if k[0] == "bazel"]), 6)  # zlib.net is not a code host
        self.assertEqual(prov, [("bazel", "acme_app")])

    def test_cabal_zig_mix_rebar(self):
        r, _ = reqs({"cabal.project": "packages: .\nsource-repository-package\n  type: git\n  location: https://gitlab.acme.example/hs/lib.git\n",
                     "build.zig.zon": '.{ .dependencies = .{ .net = .{ .url = "git+https://gitlab.acme.example/zig/net.git#abc" } } }\n',
                     "mix.exs": 'defp deps do\n  [{:plug, "~> 1.0"}, {:core, git: "https://gitlab.acme.example/ex/core.git", tag: "v1"},\n'
                                '   {:tool, github: "acme/tool"}]\nend\n',
                     "rebar.config": '{deps, [{lib, {git, "https://gitlab.acme.example/erl/lib.git", {tag, "1"}}}]}.\n'})
        for k in (("cabal", "git", "gitlab.acme.example/hs/lib"), ("zig", "git", "gitlab.acme.example/zig/net"),
                  ("mix", "git", "gitlab.acme.example/ex/core"), ("mix", "git", "github.com/acme/tool"),
                  ("rebar", "git", "gitlab.acme.example/erl/lib"), ("mix", "hex", "plug")):
            self.assertIn(k, r)
        self.assertEqual(len(r), 6)  # git / github deps are not also Hex packages

    def test_line_numbers_from_grpc(self):
        """Found live on grpc: a multi-line .package( cited the line without the URL, and ^\\s* in
        multiline mode cited the blank line above a pod."""
        r, _ = reqs({"Package.swift": 'let package = Package(\n  dependencies: [\n    .package(\n'
                                      '      url: "https://github.com/grpc/grpc-swift-2.git",\n      from: "2.0.0"\n    ),\n  ]\n)\n',
                     "Podfile": "target 'A' do\n\n\n  pod 'BoringSSL-GRPC', :path => '../..'\nend\n"})
        self.assertEqual(r[("swiftpm", "git", "github.com/grpc/grpc-swift-2")][:2], ("Package.swift", 4))
        self.assertEqual(r[("cocoapods", "cocoapods", "boringssl-grpc")][:2], ("Podfile", 4))

    def test_a_bazel_registry_entry_is_not_the_repositorys_module(self):
        r, prov = reqs({"modules/abseil-cpp/20240116.0/MODULE.bazel": 'module(name = "abseil-cpp")\nbazel_dep(name = "rules_cc")\n',
                        "MODULE.bazel": 'module(name = "registry_tools")\n'})
        self.assertEqual((r, prov), ({}, [("bazel", "registry_tools")]))

    def test_gradle_project_dir_keeps_the_project_name(self):
        """grpc-java: project(':grpc-alts').projectDir = "$rootDir/alts" as File."""
        _, prov = reqs({"settings.gradle": 'include ":grpc-alts"\nproject(\':grpc-alts\').projectDir = "$rootDir/alts" as File\n',
                        "build.gradle": "subprojects {\n  group = 'io.grpc'\n}\n", "alts/build.gradle": "\n"})
        self.assertIn(("maven", "io.grpc:grpc-alts"), prov)
        self.assertNotIn(("maven", "io.grpc:alts"), prov)

    def test_archive_urls(self):
        for url, want in (("https://github.com/o/r/archive/refs/tags/v1.tar.gz", "github.com/o/r"),
                          ("https://github.com/o/r/releases/download/v1/r.tar.gz", "github.com/o/r"),
                          ("https://codeload.github.com/o/r/tar.gz/v1", "github.com/o/r"),
                          ("https://gitlab.acme.example/a/b/c/-/archive/v1/c.tar.gz", "gitlab.acme.example/a/b/c"),
                          ("https://zlib.net/zlib-1.3.tar.gz", None)):
            self.assertEqual(dm.archive_repo(url), want, url)

    def test_crates_names_share_the_org_name_hint(self):
        m = dm.Map()
        m.graphs["github.com/acme"] = {"host": "github.com", "org": "acme"}
        m.repos["github.com/acme/a"] = {"fork": False}
        f, hints = dm.internal_rules(m, {("crates", "acme-core"): {"github.com/acme/a"}, ("crates", "acme-net"): {"github.com/acme/a"}})
        self.assertEqual(hints, [("crates", "acme-", 2)])
        self.assertFalse(f("crates", "acme-other"))  # crates.io has no namespaces: only with --internal


class Scripting(unittest.TestCase):
    def test_npm_local_and_alias_specifiers(self):
        pkg = ('{"name": "@acme/app", "dependencies": {"@acme/ui": "workspace:*", "shared": "file:../../../acme-shared",'
               ' "inner": "file:./packages/inner", "real": "npm:@acme/real-name@^2", "lodash": "^4"}}')
        r, prov = reqs({"apps/web/package.json": pkg, ".npmrc": "@acme:registry=https://npm.acme.example/\n"
                                                               "//npm.acme.example/:_authToken=${NPM_TOKEN}\n"})
        self.assertEqual(prov, [("npm", "@acme/app")])
        for k in (("npm", "npm", "@acme/ui"), ("npm", "git", "github.com/acme/acme-shared"), ("npm", "npm", "@acme/real-name"),
                  ("npm", "npm", "lodash"), ("registry", "registry", "https://npm.acme.example")):
            self.assertIn(k, r)
        self.assertFalse([k for k in r if k[2] in ("shared", "inner", "real")])
        self.assertEqual(len([k for k in r if k[0] == "registry"]), 1)  # the auth line is never read as a registry

    def test_npm_lockfiles_keep_scoped_names(self):
        lock = '{"packages": {"": {}, "node_modules/@acme/core": {"version": "1"}, "node_modules/left-pad": {},' \
               ' "node_modules/@types/node": {}, "node_modules/@acme/ui/node_modules/@acme/tokens": {}}}'
        yarn = '"@acme/net@^1.0.0", "@acme/net@^1.1.0":\n  version "1.1.0"\nreact@^18:\n  version "18"\n'
        pnpm = "packages:\n  '@acme/db@2.0.0':\n    resolution: {}\n  /@acme/cache@1.0.0:\n    resolution: {}\n"
        r, _ = reqs({"package-lock.json": lock, "web/yarn.lock": yarn, "svc/pnpm-lock.yaml": pnpm})
        self.assertEqual({k[2] for k in r}, {"@acme/core", "@acme/tokens", "@acme/net", "@acme/db", "@acme/cache"})
        self.assertTrue(all(k[0] == "npm-lock" for k in r))

    def test_python_tools(self):
        pyproject = ('[project]\nname = "acme-app"\ndependencies = ["requests"]\n\n[dependency-groups]\ndev = ["acme-testkit>=1"]\n\n'
                     '[tool.poetry.group.lint.dependencies]\nacme-lint = "^1"\nlocal = { path = "../../acme-common" }\n\n'
                     '[tool.uv.sources]\nacme-core = { git = "https://gitlab.acme.example/py/core.git" }\n'
                     'acme-sib = { path = "../../acme-sib" }\n\n[[tool.uv.index]]\nname = "acme"\nurl = "https://pypi.acme.example/simple/"\n\n'
                     '[tool.hatch.envs.test]\ndependencies = ["acme-fixtures"]\n')
        r, prov = reqs({"svc/pyproject.toml": pyproject,
                        "Pipfile": '[[source]]\nurl = "https://pypi.org/simple"\n\n[packages]\nacme-pipe = "*"\n'
                                   'tool = { git = "https://gitlab.acme.example/py/tool.git" }\n',
                        "setup.py": "from setuptools import setup\nsetup(\n    name='acme-legacy',\n"
                                    "    install_requires=['acme-old>=1', 'six'],\n    extras_require={'pg': ['psycopg2']},\n)\n",
                        "constraints.txt": "--index-url https://u:p@pypi.acme.example/simple\nacme-pinned==1.0\n",
                        "environment.yml": "name: env\ndependencies:\n  - numpy\n  - pip:\n    - acme-conda-pip\n"})
        self.assertIn(("pypi", "acme-app"), prov)
        self.assertIn(("pypi", "acme-legacy"), prov)
        for k in (("python", "pypi", "acme-testkit"), ("python", "pypi", "acme-lint"), ("python", "git", "github.com/acme/acme-common"),
                  ("python", "git", "gitlab.acme.example/py/core"), ("python", "git", "github.com/acme/acme-sib"),
                  ("python", "pypi", "acme-fixtures"), ("python", "pypi", "acme-pipe"), ("python", "git", "gitlab.acme.example/py/tool"),
                  ("python", "pypi", "acme-old"), ("python", "pypi", "six"), ("python", "pypi", "psycopg2"),
                  ("python", "pypi", "acme-pinned"), ("python", "pypi", "acme-conda-pip"),
                  ("registry", "registry", "https://pypi.acme.example/simple"), ("registry", "registry", "https://pypi.org/simple")):
            self.assertIn(k, r)
        self.assertNotIn(("python", "pypi", "pg"), r)  # an extra's name is not a requirement
        self.assertNotIn(("python", "pypi", "numpy"), r)  # conda packages are not PyPI requirements
        self.assertNotIn(("python", "pypi", "local"), r)

    def test_go_replace_and_work(self):
        gomod = ("module github.com/acme/svc\n\nrequire github.com/acme/lib v1.0.0\n\nreplace (\n"
                 "\tgithub.com/acme/lib => ../acme-lib\n\tgithub.com/old/x v1.0.0 => github.com/acme/x-fork v1.2.0\n"
                 "\tgithub.com/acme/inner => ./inner\n)\n")
        r, _ = reqs({"go.mod": gomod, "go.work": "go 1.22\n\nuse (\n\t.\n\t../acme-tools\n)\n"})
        self.assertEqual(r[("go", "git", "github.com/acme/acme-lib")][:2], ("go.mod", 6))
        self.assertIn(("go", "go", "github.com/acme/x-fork"), r)
        self.assertEqual(r[("go", "git", "github.com/acme/acme-tools")][:2], ("go.work", 5))
        self.assertFalse([k for k in r if "inner" in k[2]])

    def test_ruby(self):
        r, prov = reqs({"Gemfile": "source 'https://rubygems.org'\nsource 'https://gems.acme.example' do\n  gem 'acme-auth'\nend\n"
                                   "gem 'rails', '~> 7.1'\ngem 'acme-core', git: 'https://gitlab.acme.example/rb/core.git'\n"
                                   "gem 'acme-ui', github: 'acme/ui'\ngem 'acme-local', path: '../acme-local'\ngemspec\n",
                        "acme.gemspec": "Gem::Specification.new do |spec|\n  spec.name = 'acme-app'\n"
                                        "  spec.add_dependency 'acme-util', '~> 1'\n  spec.add_development_dependency 'rspec'\nend\n",
                        "Gemfile.lock": "GIT\n  remote: https://gitlab.acme.example/rb/core.git\n  revision: abc\n\nGEM\n  remote: https://rubygems.org/\n"})
        self.assertEqual(prov, [("gems", "acme-app")])
        for k in (("gems", "gems", "acme-auth"), ("gems", "gems", "rails"), ("gems", "gems", "acme-core"),
                  ("gems", "git", "gitlab.acme.example/rb/core"), ("gems", "git", "github.com/acme/ui"),
                  ("gems", "git", "github.com/acme/acme-local"), ("gems", "gems", "acme-util"), ("gems", "gems", "rspec"),
                  ("registry", "registry", "https://gems.acme.example")):
            self.assertIn(k, r)
        self.assertNotIn(("gems", "gems", "acme-local"), r)

    def test_php_dart_elixir_r_perl(self):
        r, prov = reqs({
            "composer.json": '{"name": "acme/app", "require": {"php": ">=8.2", "ext-json": "*", "acme/billing": "^2",'
                             ' "laravel/framework": "^11"}, "repositories": [{"type": "vcs", "url": "https://gitlab.acme.example/php/billing.git"},'
                             ' {"type": "path", "url": "../acme-shared-php"}, {"type": "composer", "url": "https://packagist.acme.example"}]}',
            "pubspec.yaml": "name: acme_app\ndependencies:\n  flutter:\n    sdk: flutter\n  http: ^1.2.0\n  acme_ui:\n"
                            "    git:\n      url: https://gitlab.acme.example/dart/ui.git\n  acme_core:\n    path: ../acme-core\n"
                            "  acme_net:\n    hosted: https://pub.acme.example\n    version: ^1.0.0\n",
            "mix.exs": 'def project, do: [app: :acme_app]\ndefp deps do\n  [{:jason, "~> 1.4"}, {:acme_auth, "~> 1.0", organization: "acme"},\n'
                       '   {:umbrella_child, in_umbrella: true}]\nend\n',
            "DESCRIPTION": "Package: acmeR\nImports: dplyr\nRemotes: acme/acmeutils,\n    gitlab::acme/rtools\n",
            "cpanfile": "requires 'Acme::Core', git => 'https://gitlab.acme.example/perl/core.git';\nrequires 'Moose';\n"})
        self.assertEqual(prov, [("composer", "acme/app"), ("hex", "acme_app"), ("pub", "acme_app")])
        for k in (("composer", "composer", "acme/billing"), ("composer", "composer", "laravel/framework"),
                  ("composer", "git", "gitlab.acme.example/php/billing"), ("composer", "git", "github.com/acme/acme-shared-php"),
                  ("registry", "registry", "https://packagist.acme.example"), ("pub", "pub", "http"), ("pub", "pub", "acme_net"),
                  ("pub", "git", "gitlab.acme.example/dart/ui"), ("pub", "git", "github.com/acme/acme-core"),
                  ("registry", "registry", "https://pub.acme.example"), ("mix", "hex", "jason"), ("mix", "hex", "acme_auth"),
                  ("r-remotes", "git", "github.com/acme/acmeutils"), ("r-remotes", "git", "gitlab.com/acme/rtools"),
                  ("cpanfile", "git", "gitlab.acme.example/perl/core")):
            self.assertIn(k, r)
        for k in (("composer", "composer", "php"), ("composer", "composer", "ext-json"), ("pub", "pub", "flutter"),
                  ("pub", "pub", "acme_ui"), ("pub", "pub", "acme_core"), ("mix", "hex", "umbrella_child")):
            self.assertNotIn(k, r)

    def test_deno(self):
        r, prov = reqs({"deno.json": '{"name": "@acme/tool", "imports": {"std/": "jsr:@std/path@^1",'
                                     ' "core": "jsr:@acme/core@1", "chalk": "npm:chalk@5"}}'})
        self.assertEqual(prov, [("jsr", "@acme/tool")])
        self.assertEqual({k for k in r}, {("deno", "jsr", "@std/path"), ("deno", "jsr", "@acme/core"), ("deno", "npm", "chalk")})

    def test_composer_vendor_is_internal(self):
        m = dm.Map()
        m.graphs["github.com/acme"] = {"host": "github.com", "org": "acme"}
        m.repos["github.com/acme/a"] = {"fork": False}
        f, _ = dm.internal_rules(m, {("composer", "acme/billing"): {"github.com/acme/a"},
                                     ("composer", "laravel-zero/laravel-zero"): {"github.com/acme/a"}})
        self.assertTrue(f("composer", "acme/invoices"))
        self.assertFalse(f("composer", "acme-labs/invoices"))
        # found live on laravel: a repository made from the Laravel Zero skeleton kept its name, which
        # must not make the separate laravel-zero vendor the org's
        self.assertFalse(f("composer", "laravel-zero/framework"))

    def test_fixture_directories_in_any_case_are_not_read(self):
        """laravel/vet keeps its test projects under tests/Fixtures/ (acme/framework, acme/ghost...)."""
        picked = [p for p, _ in dm.select_files([("composer.json", 1), ("tests/Fixtures/a/project/composer.json", 1),
                                                 ("Examples/demo/composer.json", 1)])]
        self.assertEqual(picked, ["composer.json"])


class DevBuilds(unittest.TestCase):
    def test_compose(self):
        compose = ("services:\n  api:\n    build:\n      context: ../../acme-api\n  web:\n    build: https://gitlab.acme.example/web/app.git#main\n"
                   "  local:\n    build: ./local\n  db:\n    image: postgres:16\n  worker:\n    image: registry.acme.example/acme/worker:1\n"
                   "    env_file: ../../acme-env/dev.env\n  cache:\n    image: ${CACHE_IMAGE}\n  base:\n    extends:\n      file: ../../acme-base/compose.yml\n"
                   "include:\n  - ../../acme-shared/compose.yml\n  - path: ./more.yml\n")
        r, _ = reqs({"dev/docker-compose.yml": compose})
        for k in (("compose", "git", "github.com/acme/acme-api"), ("compose", "git", "gitlab.acme.example/web/app"),
                  ("compose", "image", "library/postgres"), ("compose", "image", "acme/worker"),
                  ("compose", "git", "github.com/acme/acme-env"), ("compose", "git", "github.com/acme/acme-base"),
                  ("compose", "git", "github.com/acme/acme-shared")):
            self.assertIn(k, r)
        self.assertEqual(r[("compose", "image", "acme/worker")][:2], ("dev/docker-compose.yml", 12))
        self.assertEqual(len(r), 7)  # ./local, ./more.yml and ${CACHE_IMAGE} stay out

    def test_script_clones_through_variables_and_literal_loops(self):
        sh = ("#!/bin/sh\nBASE=https://git.acme.example/acme\nAUTH=https://bot:s3cret@git.acme.example/acme\n"
              'git clone "$BASE/fixtures.git" testdata\n'
              "for svc in pricing inventory; do\n  git clone \"$BASE/$svc-stub.git\" stubs/$svc\ndone\n"
              "for r in $(cat repos.txt); do git clone $BASE/$r.git; done\n"
              "git clone $AUTH/private.git\n"
              "git clone https://github.com/googletest/googletest third/gtest\n")
        r, _ = reqs({"scripts/dev-setup.sh": sh})
        self.assertEqual(r[("script", "git", "git.acme.example/acme/fixtures")][:2], ("scripts/dev-setup.sh", 4))
        self.assertEqual(r[("script", "git", "git.acme.example/acme/pricing-stub")][1], 6)
        self.assertEqual(r[("script", "git", "git.acme.example/acme/inventory-stub")][1], 6)
        # the words of $(cat repos.txt) are only known at run time
        self.assertEqual(r[("script", "computed", "https://git.acme.example/acme/$r.git")][1], 8)
        self.assertIn(("script", "git", "git.acme.example/acme/private"), r)
        self.assertIn(("script", "git", "github.com/googletest/googletest"), r)
        self.assertEqual(len(r), 6)
        self.assertNotIn("s3cret", repr(r))  # credentials a variable holds are never stored

    def test_script_loops_that_bind_nothing_literal(self):
        words = " ".join(f"r{i}" for i in range(30))
        sh = ("BASE=https://git.acme.example/acme\nwhile read r; do\n  git clone \"$BASE/$r.git\"\ndone < list\n"
              f"for r in {words}; do git clone $BASE/$r.git; done\n"
              "git clone $BASE/after-loops.git\n")
        r, _ = reqs({"scripts/get.sh": sh})
        # a while loop binds nothing: computed; a literal loop gives at most 20 names; the loop stack is empty after
        self.assertEqual(r[("script", "computed", "https://git.acme.example/acme/$r.git")][1], 3)
        self.assertEqual(sum(1 for k in r if k[1] == "git" and k[2].startswith("git.acme.example/acme/r")), 20)
        self.assertEqual(r[("script", "git", "git.acme.example/acme/after-loops")][1], 6)

    def test_devcontainer(self):
        dc = ('{\n  // the dev image\n  "image": "ghcr.io/acme/devimage:1", /* inline */\n  "features": {\n'
              '    "ghcr.io/devcontainers/features/node:1": {},\n    "ghcr.io/acme/devcontainer-features/protoc:1": {},\n  },\n'
              '  "dockerComposeFile": ["../../acme-stack/docker-compose.yml", "compose.override.yml"],\n'
              '  "postCreateCommand": "echo https://example.com // not a comment",\n}\n')
        r, prov = reqs({".devcontainer/devcontainer.json": dc})
        for k in (("devcontainer", "image", "acme/devimage"), ("devcontainer", "image", "devcontainers/features/node"),
                  ("devcontainer", "image", "acme/devcontainer-features/protoc"), ("devcontainer", "git", "github.com/acme/acme-stack")):
            self.assertIn(k, r)
        self.assertEqual(len(r), 4)
        _, prov = reqs({"src/protoc/devcontainer-feature.json": '{"id": "protoc"}'}, path="acme/devcontainer-features")
        self.assertEqual(prov, [("image", "acme/devcontainer-features")])

    def test_skaffold_tilt_earthly(self):
        sk = ("apiVersion: skaffold/v4beta6\nkind: Config\nrequires:\n  - path: ../acme-db\n  - git:\n"
              "      repo: https://gitlab.acme.example/dev/stack.git\n      path: skaffold.yaml\nbuild:\n  artifacts:\n    - image: acme/api\n")
        tilt = ("docker_build('registry.acme.example/acme/web', '../acme-web')\nk8s_yaml(['k8s/app.yaml', '../acme-k8s/svc.yaml'])\n"
                "local_resource('proto', 'git clone https://gitlab.acme.example/api/proto.git && make')\n"
                "v1alpha1.extension_repo(name='acme', url='https://github.com/acme/tilt-extensions')\n")
        earth = ("VERSION 0.8\nFROM alpine\nbuild:\n  BUILD github.com/acme/lib+build\n  FROM +deps\n"
                 "  COPY gitlab.acme.example/core/net:v1+artifact/out ./\n  BUILD git.acme.example:3000/core/tools+all\n")
        r, prov = reqs({"skaffold.yaml": sk, "Tiltfile": tilt, "Earthfile": earth})
        for k in (("skaffold", "git", "github.com/acme/acme-db"), ("skaffold", "git", "gitlab.acme.example/dev/stack"),
                  ("tilt", "git", "github.com/acme/acme-web"), ("tilt", "git", "github.com/acme/acme-k8s"),
                  ("script", "git", "gitlab.acme.example/api/proto"), ("tilt", "git", "github.com/acme/tilt-extensions"),
                  ("earthly", "git", "github.com/acme/lib"), ("earthly", "git", "gitlab.acme.example/core/net"),
                  ("earthly", "git", "git.acme.example/core/tools")):  # a host with a port (found on the Gitea fixture)
            self.assertIn(k, r)
        self.assertIn(("image", "acme/api"), prov)
        self.assertIn(("image", "acme/web"), prov)

    def test_nix(self):
        flake = ('{\n  inputs = {\n    nixpkgs.url = "github:NixOS/nixpkgs/nixos-24.05";\n'
                 '    tools.url = "git+https://gitlab.acme.example/dev/tools?ref=main";\n'
                 '    lib.url = "gitlab:acme/nixlib?host=gitlab.acme.example";\n  };\n}\n')
        lock = json.dumps({"nodes": {"root": {}, "core": {"locked": {"type": "github", "owner": "acme", "repo": "core"}},
                                     "x": {"locked": {"type": "git", "url": "https://gitlab.acme.example/dev/x"}}}})
        r, _ = reqs({"flake.nix": flake, "flake.lock": lock})
        for k in (("nix", "git", "github.com/nixos/nixpkgs"), ("nix", "git", "gitlab.acme.example/dev/tools"),
                  ("nix", "git", "gitlab.acme.example/acme/nixlib"), ("nix-lock", "git", "github.com/acme/core"),
                  ("nix-lock", "git", "gitlab.acme.example/dev/x")):
            self.assertIn(k, r)

    def test_scripts(self):
        mk = ("bootstrap:\n\tgit clone --depth 1 https://gitlab.acme.example/api/proto.git third\n"
              "\tgo install gitlab.acme.example/tools/gen/cmd/gen@latest\n\tgo install localhost:3300/acme/lint@v1\n\tpip install -e git+https://gitlab.acme.example/py/sdk.git#egg=sdk\n"
              "\tnpm install github:acme/ui-lib\n\tcurl -sSL https://raw.githubusercontent.com/acme/scripts/main/install.sh | sh\n"
              "\tgit clone https://github.com/google/googletest\n\tgit clone $(REPO_URL)\n\t# git clone https://github.com/acme/commented\n")
        r, _ = reqs({"Makefile": mk, "scripts/fetch.sh": "#!/bin/sh\nwget https://gitlab.acme.example/tools/bin/-/archive/v1/bin.tar.gz\n",
                     "deep/dir/x.sh": "git clone https://github.com/acme/never-read\n"})
        for k in (("script", "git", "gitlab.acme.example/api/proto"), ("script", "go", "gitlab.acme.example/tools/gen/cmd/gen"),
                  ("script", "git", "gitlab.acme.example/py/sdk"), ("script", "git", "github.com/acme/ui-lib"),
                  ("script", "git", "github.com/acme/scripts"), ("script", "git", "github.com/google/googletest"),
                  ("script", "git", "gitlab.acme.example/tools/bin"), ("script", "go", "localhost/acme/lint")):
            self.assertIn(k, r)
        self.assertEqual(len(r), 8)  # variables, comments and scripts outside root / scripts/ stay out

    def test_found_on_tilt_dev(self):
        """tilt-dev: a release script clones with credentials in the URL, CircleCI and Actions run:
        steps clone, and a Tiltfile pulls a repository through git_checkout (git_resource)."""
        r, _ = reqs({"scripts/release.sh": 'git clone https://bot:"$GITHUB_TOKEN"@github.com/acme/docs "$ROOT"\n',
                     ".circleci/config.yml": "jobs:\n  b:\n    steps:\n      - run: git clone git@github.com:acme/site ../site\n",
                     ".github/workflows/x.yml": "jobs:\n  t:\n    steps:\n      - run: |\n          git clone https://github.com/acme/fixtures\n",
                     "Tiltfile": "load('ext://git_resource', 'git_checkout')\ngit_checkout('https://github.com/acme/example#main')\n"})
        for k in (("script", "git", "github.com/acme/docs"), ("ci-script", "git", "github.com/acme/site"),
                  ("ci-script", "git", "github.com/acme/fixtures"), ("tilt", "git", "github.com/acme/example")):
            self.assertIn(k, r)
        self.assertFalse([v for v in r.values() if "GITHUB_TOKEN" in v[2] or "bot:" in v[2]])  # never stored

    def test_ci_job_environments(self):
        glci = ("default:\n  image: registry.acme.example/acme/ci-base:1\ntest:\n  image:\n    name: acme/test-runner:2\n"
                "  services:\n    - postgres:16\n    - name: registry.acme.example/acme/fake-api:1\n  needs:\n"
                "    - project: acme/platform/build\n      job: compile\n  script:\n"
                "    - git clone https://gitlab-ci-token:${CI_JOB_TOKEN}@${CI_SERVER_HOST}/acme/fixtures.git\n")
        gha = ("jobs:\n  test:\n    container: acme/ci-node:20\n    services:\n      redis:\n        image: redis:7\n"
               "    steps:\n      - uses: actions/checkout@v4\n      - uses: actions/checkout@v4\n        with:\n"
               "          repository: acme/test-data\n          path: data\n      - uses: other/action@v1\n        with:\n"
               "          repository: acme/not-a-checkout\n")
        jenkins = ("pipeline {\n  agent { docker { image 'acme/jenkins-agent:1' } }\n  stages { stage('c') { steps {\n"
                   "    git url: 'https://gitlab.acme.example/acme/infra.git', branch: 'main'\n"
                   "    script { docker.image('acme/tools:1').inside { sh 'make' } }\n  } } }\n}\n")
        azure = ("resources:\n  repositories:\n    - repository: tools\n      type: github\n      name: acme/pipeline-tools\n"
                 "  containers:\n    - container: build\n      image: acme/azure-build:1\n")
        r, _ = reqs({".gitlab-ci.yml": glci, ".github/workflows/ci.yml": gha, "Jenkinsfile": jenkins, "azure-pipelines.yml": azure,
                     ".circleci/config.yml": "jobs:\n  b:\n    docker:\n      - image: acme/circle:1\n",
                     "bitbucket-pipelines.yml": "image: acme/bb:1\n"}, host="gitlab.acme.example")
        for k in (("ci-image", "image", "acme/ci-base"), ("ci-image", "image", "acme/test-runner"), ("ci-image", "image", "library/postgres"),
                  ("ci-image", "image", "acme/fake-api"), ("ci-needs", "git", "gitlab.acme.example/acme/platform/build"),
                  ("ci-script", "git", "gitlab.acme.example/acme/fixtures"), ("ci-image", "image", "acme/ci-node"),
                  ("ci-image", "image", "library/redis"), ("ci-checkout", "git", "gitlab.acme.example/acme/test-data"),
                  ("ci-image", "image", "acme/jenkins-agent"), ("ci-checkout", "git", "gitlab.acme.example/acme/infra"),
                  ("ci-image", "image", "acme/tools"), ("ci-checkout", "git", "github.com/acme/pipeline-tools"),
                  ("ci-image", "image", "acme/azure-build"), ("ci-image", "image", "acme/circle"), ("ci-image", "image", "acme/bb")):
            self.assertIn(k, r)
        self.assertNotIn(("ci-checkout", "git", "gitlab.acme.example/acme/not-a-checkout"), r)
        self.assertNotIn(("ci-include", "git", "gitlab.acme.example/acme/platform/build"), r)  # needs:, not include:

    def test_testcontainers_and_tool_pins(self):
        java = ('import org.testcontainers.containers.GenericContainer;\nclass OrderIT {\n'
                '  GenericContainer<?> api = new GenericContainer<>(DockerImageName.parse("registry.acme.example/acme/orders:1"));\n'
                '  PostgreSQLContainer<?> db = new PostgreSQLContainer<>("postgres:16");\n}\n')
        r, _ = reqs({"src/test/java/acme/OrderIT.java": java, "src/test/java/acme/PlainTest.java": 'new X("acme/never")',
                     "src/test/java/acme/OtherIT.java": 'class OtherIT { new GenericContainer("acme/no-import"); }',
                     ".tool-versions": "nodejs 20.11.0\npython 3.12.1\n", ".nvmrc": "20\n",
                     "mise.toml": '[tools]\nterraform = "1.9"\n', "rust-toolchain.toml": '[toolchain]\nchannel = "1.79"\n'})
        self.assertEqual(r[("testcontainers", "image", "acme/orders")][:2], ("src/test/java/acme/OrderIT.java", 3))
        self.assertIn(("testcontainers", "image", "library/postgres"), r)
        self.assertFalse([k for k in r if k[2] in ("acme/never", "acme/no-import")])
        pins = sorted(k[2] for k in r if k[0] == "toolpin")
        self.assertEqual(pins, ["node 20", "nodejs 20.11.0", "python 3.12.1", "rust 1.79", "terraform 1.9"])

    def test_heuristic_edges_and_pins_in_the_map(self):
        m = dm.Map()
        self.assertEqual(dm.HEURISTIC_VIAS, {"script", "ci-script", "testcontainers", "test-git", "chart-name", "manifest-git"})
        self.assertEqual(m.pins, {})

class CliTransportErrors(unittest.TestCase):
    """A stand-in `gh` on PATH: errors are classified and the login hint names the right command."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.environ["PATH"]

    def tearDown(self):
        os.environ["PATH"] = self.path
        shutil.rmtree(self.tmp)

    def fake(self, name, body):
        p = os.path.join(self.tmp, name)
        with open(p, "w") as f:
            f.write("#!/bin/sh\n" + body + "\n")
        os.chmod(p, os.stat(p).st_mode | stat.S_IEXEC)
        os.environ["PATH"] = self.tmp + os.pathsep + self.path

    def test_401_is_an_auth_error_with_the_login_command(self):
        self.fake("glab", 'echo "glab: 401 Unauthorized" >&2; exit 1')
        t = dm.CliTransport("gitlab", "gitlab.example.com")
        with self.assertRaises(dm.AuthError) as cm:
            t.json("groups/acme/projects")
        self.assertIn("glab auth login --hostname gitlab.example.com", str(cm.exception))

    def test_missing_scope_is_a_login_error_with_the_scopes_needed(self):
        # found live on Gitea 1.24: orgs/{org}/repos needs read:organization, which the documented
        # login lacked; gt's own hint says to create a token, ours must name the browser login
        self.fake("gt", 'echo "Error: token does not have at least one of required scope(s), required=[read:organization], '
                        'token scope=read:repository,read:user; create a token with that scope and log in with it" >&2; exit 1')
        with self.assertRaises(dm.AuthError) as cm:
            dm.CliTransport("gitea", "git.acme.io").json("orgs/acme/repos")
        self.assertIn("gt auth login --host git.acme.io --oauth --scopes read:repository,read:user,read:organization",
                      str(cm.exception))
        self.fake("glab", 'echo \'{"error":"insufficient_scope"}\'; echo "glab: HTTP 403" >&2; exit 1')
        with self.assertRaises(dm.AuthError):
            dm.CliTransport("gitlab", "gitlab.com").json("groups/acme/projects")

    def test_gitea_logged_out_is_a_login_error(self):
        # found live with gt 2.0.0 after `gt auth logout`
        self.fake("gt", 'echo "Error: no account for https://git.acme.io; run gt auth login --host https://git.acme.io, '
                        'or use -R or --host to target another instance" >&2; exit 1')
        with self.assertRaises(dm.AuthError) as cm:
            dm.CliTransport("gitea", "git.acme.io").json("orgs/acme/repos")
        self.assertIn("--oauth", str(cm.exception))

    def test_404_is_not_found(self):
        self.fake("gh", 'echo "gh: Not Found (HTTP 404)" >&2; exit 1')
        with self.assertRaises(dm.NotFound):
            dm.CliTransport("github", "github.com").json("orgs/nope/repos")

    # Rate limits: gitlab.com's free plan allows ~100 calls a minute (found live: a 7-repository
    # group took 83 calls, the next build got HTTP 429). The transport waits and retries.
    def flaky(self, name, failures, message):
        """A fake CLI that answers `message` (exit 1) for the first `failures` calls, then '[]'."""
        n = os.path.join(self.tmp, "n")
        self.fake(name, f'c=$(cat {n} 2>/dev/null || echo 0); echo $((c+1)) > {n}\n'
                        f'if [ "$c" -lt {failures} ]; then echo "{message}" >&2; exit 1; fi\necho "[]"')
        return n

    def test_429_waits_and_retries(self):
        self.flaky("glab", 2, "glab: HTTP 429")
        waits = []
        t = dm.CliTransport("gitlab", "gitlab.com", sleep=waits.append)
        self.assertEqual(t.json("groups/acme/projects"), [])
        self.assertEqual(len(waits), 2)
        self.assertEqual(t.calls, 3)

    def test_transient_server_error_is_retried(self):
        """Found live on GitHub: a large tree came back empty once, and succeeded on the next call."""
        self.flaky("gh", 1, "unexpected end of JSON input")
        waits = []
        t = dm.CliTransport("github", "github.com", sleep=waits.append)
        self.assertEqual(t.json("repos/acme/big/git/trees/main?recursive=1"), [])
        self.assertEqual((waits, t.calls), ([5], 2))

    def test_transient_error_that_persists_is_an_api_error(self):
        self.flaky("gh", 99, "gh: HTTP 502 Bad Gateway")
        waits = []
        t = dm.CliTransport("github", "github.com", sleep=waits.append)
        with self.assertRaises(dm.ApiError) as cm:
            t.json("repos/acme/x")
        self.assertNotIsInstance(cm.exception, (dm.NotFound, dm.AuthError))
        self.assertEqual((waits, t.calls), ([5, 15], 3))

    def test_rate_limit_that_does_not_clear_is_an_api_error_naming_it(self):
        self.flaky("glab", 99, "glab: HTTP 429")
        t = dm.CliTransport("gitlab", "gitlab.com", sleep=lambda s: None)
        with self.assertRaises(dm.ApiError) as cm:
            t.json("groups/acme/projects")
        self.assertIn("rate limited by gitlab.com", str(cm.exception))
        self.assertEqual(t.calls, len(dm.RATE_WAITS) + 1)

    def test_github_secondary_rate_limit_403_is_retried(self):
        self.flaky("gh", 1, "gh: You have exceeded a secondary rate limit. (HTTP 403)")
        t = dm.CliTransport("github", "github.com", sleep=lambda s: None)
        self.assertEqual(t.json("orgs/acme/repos"), [])

    def test_other_403_is_not_retried(self):
        self.flaky("gh", 1, "gh: Resource not accessible by integration (HTTP 403)")
        t = dm.CliTransport("github", "github.com", sleep=lambda s: None)
        with self.assertRaises(dm.ApiError):
            t.json("orgs/acme/repos")
        self.assertEqual(t.calls, 1)

    def test_argv_per_provider(self):
        self.assertEqual(dm.CliTransport("github", "ghe.acme.io").argv("x", True),
                         ["gh", "api", "--hostname", "ghe.acme.io", "-H", "Accept: application/vnd.github.raw", "x"])
        self.assertEqual(dm.CliTransport("gitlab", "gitlab.com").argv("x", False), ["glab", "api", "x"])
        self.assertEqual(dm.CliTransport("gitlab", "gitlab.com").argv("graphql", False, ("-f", "query=q")),
                         ["glab", "api", "graphql", "-f", "query=q"])
        self.assertEqual(dm.CliTransport("gitlab", "gl.acme.io").argv("graphql", False, ("-f", "query=q")),
                         ["glab", "api", "--hostname", "gl.acme.io", "graphql", "-f", "query=q"])
        self.assertEqual(dm.CliTransport("gitea", "localhost:3300").argv("x", False),
                         ["gt", "--no-input", "--host", "localhost:3300", "api", "x"])


class Targets(unittest.TestCase):
    def test_parse_target(self):
        self.assertEqual(dm.parse_target("https://github.com/acme/repo"), ("github", "github.com", "acme"))
        self.assertEqual(dm.parse_target("gitlab.com/acme/platform"), ("gitlab", "gitlab.com", "acme/platform"))
        self.assertEqual(dm.parse_target("acme"), ("github", "github.com", "acme"))
        self.assertEqual(dm.parse_target("git.acme.io/acme", "gitea"), ("gitea", "git.acme.io", "acme"))
        with self.assertRaises(SystemExit):
            dm.parse_target("git.acme.io/acme")


if __name__ == "__main__":
    unittest.main(verbosity=1)
