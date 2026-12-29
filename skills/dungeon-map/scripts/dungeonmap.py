#!/usr/bin/env python3
"""dungeonmap.py -- a map of every repository in an org (stdlib only, Python 3.10+).

  dungeonmap.py build https://github.com/acme              # one graph per org / GitLab group
  dungeonmap.py build gitea.example.com/acme --provider gitea
  dungeonmap.py maps                                       # every graph in the local cache

Reads repository metadata and a few manifest files through the provider's own CLI (`gh api`,
`glab api`, `gt api`), so the user's existing login is used and this script never sees a token.
Nothing is cloned. Each org (and each GitLab subgroup) becomes one SQLite graph under
~/.cache/dungeon-map/<host>/<path>/map.db (DUNGEONMAP_DIR); together they are the top-level map.

Per repository the graph keeps metadata (description, topics, language, default branch, archived,
last activity, README summary), what it *provides* (its git URL, go module, npm / PyPI / Maven /
Helm names, Terraform registry name, container image path) and what it *requires* (submodules,
package dependencies, Helm dependencies, Terraform module sources, GitLab CI include / trigger /
component, GitHub workflow and action `uses:`, Dockerfile FROM), each with file:line. Requires are
resolved against the provides of every cached graph when the map is loaded (load_map), so an
edge between two orgs appears as soon as both are built.

compass (../../compass) imports this module to query the map.
"""
import argparse
import concurrent.futures
import configparser
import datetime as dt
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET

try:  # Python 3.11+; 3.10 falls back to a line-based reader for pyproject.toml
    import tomllib
except ImportError:  # pragma: no cover - exercised only on 3.10
    tomllib = None

SCHEMA = 1
# What the extractors and select_files read. Bump it whenever either changes: the next build then
# rescans every repository, so the fix reaches repositories that have not changed since.
SCANNER = 12
# Manifests read per repository. 300 reads all but 3 of open-telemetry's 113 repositories completely
# (4,032 file reads for the org; reading all of them would take ~4,600, close to GitHub's 5,000 calls
# an hour). What the cap leaves out is reported as a gap, never dropped silently.
MAX_FILES = 300
# Files read per GitHub GraphQL query (GitHub.read_many). A full read was ~38 REST calls a repository
# (open-telemetry: 4,258 calls for 113 repositories); batched, a repository costs about 3.
GRAPHQL_BATCH = 40
# Tree entries listed per repository on GitLab (100 a page) and Gitea (the server's page size).
MAX_TREE_ENTRIES = 20000
# The environment each edge is needed in (compass deps --kinds). Every via an extractor emits is
# listed (a test checks it); later ecosystems add theirs here.
EDGE_KINDS = ("build", "ci", "dev", "deploy", "runtime")
VIA_KIND = {
    "submodule": "build", "npm": "build", "go": "build", "python": "build", "maven": "build",
    "gradle": "build", "terraform": "build", "image": "build",
    "gradle-plugin": "build", "gradle-build": "build", "sbt": "build", "clojure": "build",
    "nuget": "build", "dotnet-project": "build", "paket": "build",
    "cmake": "build", "cmake-fetch": "build", "conan": "build", "vcpkg": "build", "meson": "build",
    "cargo": "build", "swiftpm": "build", "cocoapods": "build", "carthage": "build", "bazel": "build",
    "cabal": "build", "zig": "build", "mix": "build", "rebar": "build",
    "npm-lock": "build", "deno": "build", "gems": "build", "composer": "build", "pub": "build",
    "r-remotes": "build", "cpanfile": "build",
    # local development environments and CI job environments (dm-local-dev-builds)
    "compose": "dev", "devcontainer": "dev", "skaffold": "dev", "tilt": "dev", "earthly": "dev", "nix": "dev",
    "nix-lock": "dev", "script": "dev", "testcontainers": "dev", "test-git": "dev",
    "ci-image": "ci", "ci-needs": "ci", "ci-checkout": "ci", "ci-script": "ci",
    # a package registry URL (repositories, nuget.config): recorded for dm-registries-static,
    # never matched to a repository yet
    "registry": "build",
    "ci-include": "ci", "ci-component": "ci", "ci-trigger": "ci", "workflow": "ci", "action": "ci",
    "helm": "deploy",
    # deployment and test environments (dm-deploy-environments)
    "k8s": "deploy", "helm-values": "deploy", "helmfile": "deploy", "kustomize": "deploy", "argocd": "deploy",
    "flux": "deploy", "terraform-image": "deploy", "terraform-helm": "deploy", "jsonnet": "deploy",
    "chart-name": "deploy", "manifest-git": "deploy",
}
# The ecosystem of each via. compass deps follows a repository it reached through one ecosystem only
# through that ecosystem's edges and language-neutral ones (None: submodules, images, Terraform,
# Helm, CI, Bazel), so a Java build that uses a polyglot monorepo's Java part does not pull in
# everything its Go / Python / JS parts depend on.
VIA_FAMILY = {
    "maven": "jvm", "gradle": "jvm", "gradle-plugin": "jvm", "gradle-build": "jvm", "sbt": "jvm", "clojure": "jvm",
    "go": "go", "python": "python", "npm": "js",
    "nuget": "dotnet", "dotnet-project": "dotnet", "paket": "dotnet",
    "cargo": "rust", "swiftpm": "swift", "cocoapods": "swift", "carthage": "swift",
    "cmake": "native", "cmake-fetch": "native", "conan": "native", "vcpkg": "native", "meson": "native",
    "cabal": "haskell", "zig": "zig", "mix": "beam", "rebar": "beam",
    "npm-lock": "js", "deno": "js", "gems": "ruby", "composer": "php", "pub": "dart", "r-remotes": "r", "cpanfile": "perl",
}
# Edges found by regex in scripts and test code: marked heuristic everywhere (compass shows it).
# chart-name: a Helm chart named by a Flux HelmRelease or a helmfile release whose chart repository
# is not in the repository, matched by the chart's name alone.
HEURISTIC_VIAS = {"script", "ci-script", "testcontainers", "test-git", "chart-name", "manifest-git"}
# Lockfile evidence: an edge only when it resolves and nothing else links the two repositories.
LOCK_VIAS = {"npm-lock", "nix-lock"}
# Code hosts shared by many owners: a Go module path on one is internal only under host/org/.
SHARED_GO_HOSTS = {"github.com", "gitlab.com", "bitbucket.org", "gitea.com", "codeberg.org", "gopkg.in"}
CACHE = os.environ.get("DUNGEONMAP_DIR") or os.path.join(os.path.expanduser("~"), ".cache", "dungeon-map")
PROVIDERS = ("github", "gitlab", "gitea")
KNOWN_HOSTS = {"github.com": "github", "gitlab.com": "gitlab", "gitea.com": "gitea"}
LOGIN_HINT = {
    "github": "gh auth login{host}",
    "gitlab": "glab auth login{host}",
    "gitea": "gt auth login --host {h} --oauth --scopes read:repository,read:user,read:organization",
}
MAX_FILE_BYTES = 512 * 1024
# Waits (seconds) after each rate-limited answer before trying again; then the call fails. gitlab.com's
# free plan allows ~100 calls a minute per user (a repository costs ~12), GitHub's secondary limits ask
# for a minute or more. Matched on the CLI's message: HTTP 429, or a 403 that says "rate limit".
RATE_WAITS = (15, 30, 60, 60, 60)
RATE_LIMITED = re.compile(r"\b429\b|rate limit|too many requests")
# A server or network hiccup, not a refusal: retried twice after these waits (seconds), on this
# call only. Found live on GitHub: a 43,647-entry tree once came back empty ("unexpected end of
# JSON input") and succeeded on the next call.
TRANSIENT = re.compile(r"unexpected end of json input|unexpected eof|\b50[0234]\b|bad gateway|gateway time-?out|"
                       r"service unavailable|internal server error|connection reset|tls handshake timeout")
TRANSIENT_WAITS = (5, 15)


class ApiError(Exception):
    pass


class NotFound(ApiError):
    pass


class AuthError(ApiError):
    pass


def now():
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(s):
    if not s:
        return None
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


# --------------------------------------------------------------------------------- transport
class CliTransport:
    """Runs the provider CLI's `api` command. The CLI holds the login; we only read stdout."""

    def __init__(self, provider, host, timeout=60, sleep=time.sleep):
        self.provider, self.host, self.timeout = provider, host, timeout
        self.calls = 0
        self._sleep = sleep
        self._lock = threading.Lock()
        self._resume = 0.0  # time.monotonic() before which no thread calls (one of them hit a rate limit)

    def _hold(self):
        """Wait out a rate-limit pause another thread started, so the pool does not burn calls on 429s."""
        delay = self._resume - time.monotonic()
        if delay > 0:
            self._sleep(delay)

    def _pause(self, wait):
        with self._lock:
            now = time.monotonic()
            if now >= self._resume:  # a new pause, not one already in effect: say so once
                print(f"dungeon-map: rate limited by {self.host}; waiting {wait}s, then continuing", file=sys.stderr)
            self._resume = max(self._resume, now + wait)
        self._hold()

    def argv(self, endpoint, raw, args=()):
        p, h = self.provider, self.host
        if p == "github":
            a = ["gh", "api"] + ([] if h == "github.com" else ["--hostname", h])
            if raw:
                a += ["-H", "Accept: application/vnd.github.raw"]
        elif p == "gitlab":
            a = ["glab", "api"] + ([] if h == "gitlab.com" else ["--hostname", h])
        else:
            a = ["gt", "--no-input", "--host", h, "api"]
        return a + [endpoint, *args]

    def fetch(self, endpoint, raw=False, args=()):
        exe = self.argv(endpoint, raw, args)
        if not shutil.which(exe[0]):
            raise ApiError(f"{exe[0]} is not installed (needed for {self.provider}); install it and log in: "
                           + login_hint(self.provider, self.host))
        env = dict(os.environ, GH_PROMPT_DISABLED="1", NO_COLOR="1", GLAB_NO_PROMPT="1")
        self._hold()  # before a retry, _pause has already waited
        rate_waits, transient_waits = iter((*RATE_WAITS, None)), list(TRANSIENT_WAITS)
        while True:
            with self._lock:
                self.calls += 1
            try:
                r = subprocess.run(exe, capture_output=True, text=True, timeout=self.timeout, env=env)
            except subprocess.TimeoutExpired:
                if transient_waits:
                    self._sleep(transient_waits.pop(0))
                    continue
                raise ApiError(f"{exe[0]} api {endpoint}: timed out after {self.timeout}s, "
                               f"{len(TRANSIENT_WAITS) + 1} tries") from None
            if r.returncode == 0:
                return r.stdout
            low = (r.stderr + r.stdout).lower()
            if RATE_LIMITED.search(low):
                wait = next(rate_waits)
                if wait is None:
                    raise ApiError(f"{exe[0]} api {endpoint}: rate limited by {self.host} for {sum(RATE_WAITS)}s; "
                                   "run the build again in a few minutes")
                self._pause(wait)
                continue
            if TRANSIENT.search(low) and transient_waits:
                self._sleep(transient_waits.pop(0))
                continue
            break
        msg = (r.stderr.strip() or r.stdout.strip()).splitlines()
        text = " ".join(msg[-3:])[:400]
        if "404" in low or "not found" in low:
            raise NotFound(endpoint)
        # a login without a permission the call needs (Gitea: "required scope(s)", GitLab: insufficient_scope)
        if "required scope" in low or "insufficient_scope" in low:
            raise AuthError(f"{exe[0]}'s login to {self.host} lacks a permission this needs ({text}); "
                            f"log in again: {login_hint(self.provider, self.host)}")
        if any(k in low for k in ("401", "unauthorized", "not logged in", "no account for", "authentication", "bad credentials", "no token")):
            raise AuthError(f"{exe[0]} is not logged in to {self.host} ({text}); run: {login_hint(self.provider, self.host)}")
        raise ApiError(f"{exe[0]} api {endpoint}: {text}")

    def json(self, endpoint):
        out = self.fetch(endpoint)
        try:
            return json.loads(out) if out.strip() else None
        except json.JSONDecodeError:
            raise ApiError(f"{endpoint}: response is not JSON: {out[:120]!r}") from None

    def raw(self, endpoint):
        return self.fetch(endpoint, raw=True)

    def graphql(self, query):
        """GitHub / GitLab GraphQL (batched file reads)."""
        out = self.fetch("graphql", args=("-f", f"query={query}"))
        try:
            return json.loads(out) if out.strip() else None
        except json.JSONDecodeError:
            raise ApiError(f"graphql: response is not JSON: {out[:120]!r}") from None


class RecordingTransport:
    """Wraps a transport and keeps every response, for --save (test fixtures, offline sharing)."""

    def __init__(self, inner):
        self.inner, self.saved = inner, {}

    @property
    def calls(self):
        return self.inner.calls

    def _do(self, kind, endpoint):
        key = f"{kind} {endpoint}"
        try:
            body = getattr(self.inner, kind)(endpoint)
        except NotFound:
            self.saved[key] = None
            raise
        self.saved[key] = body
        return body

    def json(self, endpoint):
        return self._do("json", endpoint)

    def raw(self, endpoint):
        return self._do("raw", endpoint)

    def graphql(self, query):
        return self._do("graphql", query)


class ReplayTransport:
    """Answers from a responses.json written by --save (or built by a test). Missing = 404."""

    def __init__(self, responses):
        self.responses, self.calls = responses, 0

    def _do(self, kind, endpoint):
        self.calls += 1
        body = self.responses.get(f"{kind} {endpoint}")
        if body is None:
            raise NotFound(endpoint)
        return body

    def json(self, endpoint):
        return self._do("json", endpoint)

    def raw(self, endpoint):
        return self._do("raw", endpoint)

    def graphql(self, query):
        return self._do("graphql", query)


def login_hint(provider, host):
    known = KNOWN_HOSTS.get(host) == provider
    return LOGIN_HINT[provider].format(host="" if known else f" --hostname {host}", h=host)


def pages(t, endpoint, per_page=100, param="per_page", max_pages=100):
    """Yield every item of a paged list. Stops on an empty page, or on a short page once a full
    page proved the server honours per_page (a server cap below per_page then still pages on)."""
    sep = "&" if "?" in endpoint else "?"
    full_seen = False
    for page in range(1, max_pages + 1):
        data = t.json(f"{endpoint}{sep}{param}={per_page}&page={page}") or []
        if not data:
            return
        yield from data
        if len(data) >= per_page:
            full_seen = True
        elif full_seen:
            return


def q(s):
    return urllib.parse.quote(s, safe="")


# --------------------------------------------------------------------------------- providers
class GitHub:
    name = "github"

    def __init__(self, t, host):
        self.t, self.host = t, host

    def list_repos(self, org):
        try:
            items = list(pages(self.t, f"orgs/{q(org)}/repos?type=all"))
        except NotFound:  # a user account, not an org
            items = list(pages(self.t, f"users/{q(org)}/repos?type=owner"))
        return [{
            "path": r["full_name"], "name": r["name"], "description": r.get("description") or "",
            "topics": r.get("topics") or [], "language": r.get("language") or "",
            "default_branch": r.get("default_branch") or "", "archived": bool(r.get("archived")),
            "fork": bool(r.get("fork")), "last_activity": r.get("pushed_at") or r.get("updated_at") or "",
            "web_url": r.get("html_url") or "", "clone_https": r.get("clone_url") or "",
            "clone_ssh": r.get("ssh_url") or "", "empty": (r.get("size") == 0), "_id": r["full_name"],
        } for r in items]

    def subgroups(self, org):
        return []

    def tree(self, repo, max_entries=MAX_TREE_ENTRIES):
        """([(path, size)], why the listing is incomplete or ""). One call; GitHub cuts it itself."""
        try:
            d = self.t.json(f"repos/{repo['path']}/git/trees/{q(repo['default_branch'])}?recursive=1") or {}
        except NotFound:  # Shopify/skypilot: an archived fork listing "master", which has no such branch
            raise ApiError(f"its default branch {repo['default_branch']!r} doesn't exist (GitHub lists it as the "
                           "default, but there is no such branch)") from None
        files = [(e["path"], e.get("size")) for e in d.get("tree", []) if e.get("type") == "blob"]
        cut = ("GitHub truncated the tree listing (over 100,000 entries or 7 MB): "
               f"{len(d.get('tree', []))} entries listed") if d.get("truncated") else ""
        return files, cut

    def read(self, repo, path):
        return self.t.raw(f"repos/{repo['path']}/contents/{urllib.parse.quote(path)}?ref={q(repo['default_branch'])}")

    def read_many(self, repo, paths):
        """{path: text, or None when it isn't there or is binary} for the files GraphQL returned,
        GRAPHQL_BATCH a query. A file it truncated, and every file of a query that failed or that
        a saved recording doesn't have, is left out: scan_repo reads those one by one (REST)."""
        out = {}
        owner, name = repo["path"].split("/", 1)
        ref = repo["default_branch"]
        for i in range(0, len(paths), GRAPHQL_BATCH):
            chunk = paths[i:i + GRAPHQL_BATCH]
            fields = " ".join(f"f{j}: object(expression: {json.dumps(ref + ':' + p)}) {{ ... on Blob {{ text isTruncated isBinary }} }}"
                              for j, p in enumerate(chunk))
            query = f"query {{ repository(owner: {json.dumps(owner)}, name: {json.dumps(name)}) {{ {fields} }} }}"
            try:
                d = self.t.graphql(query)
            except AuthError:
                raise
            except ApiError:  # GraphQL unavailable, or not in a saved recording: one by one
                continue
            got = ((d or {}).get("data") or {}).get("repository")
            if not isinstance(got, dict):
                continue
            for j, p in enumerate(chunk):
                b = got.get(f"f{j}")
                if b is None or b.get("isBinary"):
                    out[p] = None
                elif not b.get("isTruncated") and isinstance(b.get("text"), str):
                    out[p] = b["text"]
        return out


class GitLab:
    name = "gitlab"

    def __init__(self, t, host):
        self.t, self.host = t, host

    def list_repos(self, group):
        try:
            items = list(pages(self.t, f"groups/{q(group)}/projects?include_subgroups=false&with_shared=false"))
        except NotFound:  # a user namespace
            items = list(pages(self.t, f"users/{q(group)}/projects"))
        out = []
        for r in items:
            out.append({
                "path": r["path_with_namespace"], "name": r["path"], "description": r.get("description") or "",
                "topics": r.get("topics") or r.get("tag_list") or [], "language": "",
                "default_branch": r.get("default_branch") or "", "archived": bool(r.get("archived")),
                "fork": bool(r.get("forked_from_project")), "last_activity": r.get("last_activity_at") or "",
                "web_url": r.get("web_url") or "", "clone_https": r.get("http_url_to_repo") or "",
                "clone_ssh": r.get("ssh_url_to_repo") or "", "empty": bool(r.get("empty_repo")), "_id": str(r["id"]),
            })
        return out

    def subgroups(self, group):
        # all_available: without it GitLab lists only the subgroups the user is a member of, so a
        # developer without direct membership saw none (found on gitlab.com/inkscape: 0 of 7)
        try:
            return [g["full_path"] for g in pages(self.t, f"groups/{q(group)}/subgroups?all_available=true")]
        except NotFound:
            return []

    def language(self, repo):
        try:
            langs = self.t.json(f"projects/{repo['_id']}/languages") or {}
        except NotFound:
            return ""
        return max(langs, key=langs.get) if langs else ""

    def tree(self, repo, max_entries=MAX_TREE_ENTRIES):
        """([(path, None)], why the listing is incomplete or ""): 100 entries a call, up to max_entries."""
        files, n, max_pages = [], 0, max(1, -(-max_entries // 100))
        for e in pages(self.t, f"projects/{repo['_id']}/repository/tree?recursive=true&ref={q(repo['default_branch'])}",
                       max_pages=max_pages):
            n += 1
            if e.get("type") == "blob":
                files.append((e["path"], None))
        cut = f"tree listing stopped at {n} entries (--max-tree-entries {max_entries})" if n >= 100 * max_pages else ""
        return files, cut

    def read(self, repo, path):
        return self.t.raw(f"projects/{repo['_id']}/repository/files/{q(path)}/raw?ref={q(repo['default_branch'])}")

    def read_many(self, repo, paths):
        """{path: text} for the files GraphQL returned, GRAPHQL_BATCH a query.
        Also folds `languages { name share }` into the first query to save the per-repo REST call.
        Truncated, oversized, binary/LFS (rawTextBlob is None), missing-from-nodes or errored
        files are left out: scan_repo reads those one by one (REST)."""
        out = {}
        full_path = repo["path"]
        ref = repo["default_branch"]
        for i in range(0, len(paths), GRAPHQL_BATCH):
            chunk = paths[i:i + GRAPHQL_BATCH]
            lang_field = " languages { name share }" if i == 0 else ""
            query = (f"query {{ project(fullPath: {json.dumps(full_path)}) "
                     f"{{{lang_field} repository {{ blobs(ref: {json.dumps(ref)}, paths: {json.dumps(chunk)}) "
                     f"{{ nodes {{ path rawSize rawTextBlob }} }} }} }} }}")
            try:
                d = self.t.graphql(query)
            except AuthError:
                raise
            except ApiError:  # GraphQL unavailable, complexity/timeout error, or not in a saved recording: one by one
                continue
            proj = ((d or {}).get("data") or {}).get("project")
            if not isinstance(proj, dict):
                continue
            if i == 0 and isinstance(proj.get("languages"), list):
                langs = {x["name"]: x.get("share") or 0 for x in proj["languages"]
                         if isinstance(x, dict) and x.get("name")}
                repo["language"] = max(langs, key=langs.get) if langs else ""
                repo["_lang_from_gql"] = True
            blobs = (proj.get("repository") or {}).get("blobs")
            if not isinstance(blobs, dict) or not isinstance(blobs.get("nodes"), list):
                continue
            for b in blobs["nodes"]:
                if not isinstance(b, dict):
                    continue
                p, text = b.get("path"), b.get("rawTextBlob")
                if not isinstance(p, str) or not isinstance(text, str):
                    continue
                raw_size = b.get("rawSize")
                try:
                    if raw_size is not None and len(text.encode("utf-8")) < int(raw_size):
                        continue
                except (TypeError, ValueError):
                    pass
                out[p] = text
        return out


class Gitea:
    name = "gitea"

    def __init__(self, t, host):
        self.t, self.host = t, host

    def list_repos(self, org):
        try:
            items = list(pages(self.t, f"orgs/{q(org)}/repos", per_page=50, param="limit"))
        except NotFound:  # a user account
            items = list(pages(self.t, f"users/{q(org)}/repos", per_page=50, param="limit"))
        out = []
        for r in items:
            out.append({
                "path": r["full_name"], "name": r["name"], "description": r.get("description") or "",
                "topics": r.get("topics"), "language": r.get("language") or "",
                "default_branch": r.get("default_branch") or "", "archived": bool(r.get("archived")),
                "fork": bool(r.get("fork")), "last_activity": r.get("updated_at") or "",
                "web_url": r.get("html_url") or "", "clone_https": r.get("clone_url") or "",
                "clone_ssh": r.get("ssh_url") or "", "empty": bool(r.get("empty")), "_id": r["full_name"],
            })
        return out

    def subgroups(self, org):
        return []

    def topics(self, repo):  # older Gitea leaves topics out of the repository listing
        try:
            return (self.t.json(f"repos/{repo['path']}/topics") or {}).get("topics") or []
        except NotFound:
            return []

    def tree(self, repo, max_entries=MAX_TREE_ENTRIES):
        """([(path, size)], why the listing is incomplete or ""): pages of the server's size (up to
        1000, DEFAULT_GIT_TREES_PER_PAGE) until total_count is listed or max_entries is reached."""
        files, seen, page = [], 0, 1
        while True:
            d = self.t.json(f"repos/{repo['path']}/git/trees/{q(repo['default_branch'])}"
                            f"?recursive=true&per_page=1000&page={page}") or {}
            ents = d.get("tree") or []
            seen += len(ents)
            files += [(e["path"], e.get("size")) for e in ents if e.get("type") == "blob"]
            total = d.get("total_count") or 0
            if not ents or not d.get("truncated") and seen >= total:
                return files, ""
            if seen >= max_entries:
                return files, f"tree listing stopped at {seen} of {total} entries (--max-tree-entries {max_entries})"
            page += 1

    def read(self, repo, path):
        return self.t.raw(f"repos/{repo['path']}/raw/{urllib.parse.quote(path)}?ref={q(repo['default_branch'])}")


PROVIDER_CLASS = {"github": GitHub, "gitlab": GitLab, "gitea": Gitea}


# --------------------------------------------------------------------------------- identities
def git_ident(url, base=None):
    """Normalize a git URL (https, ssh, scp-like, terraform git::, pip git+, host/path shorthand)
    to 'host/path' (lowercase, no .git). `base` ('host/path' of the referring repo) resolves
    relative submodule URLs. Returns None for anything that is not a remote repository."""
    u = (url or "").strip().strip("'\"")
    if not u or u.startswith(("./", "/")) and not u.startswith("//"):
        return None
    if u.startswith("../") and base:
        parts = base.split("/")
        rel = u
        while rel.startswith("../"):
            rel, parts = rel[3:], parts[:-1]
        return norm_path("/".join(parts + [rel]))
    u = re.sub(r"^(git::|git\+|hg::)", "", u)
    u = u.split("?", 1)[0].split("#", 1)[0]
    m = re.match(r"^[a-z][a-z0-9+.-]*://(?:[^@/]+@)?([^/:]+)(?::\d+)?/(.+)$", u, re.I)
    if m:
        host, path = m.group(1), m.group(2)
    else:
        m = re.match(r"^(?:[^@/]+@)?([^/:]+\.[^/:]+):(?!\d+/)(.+)$", u)  # git@host:group/repo.git
        if m:
            host, path = m.group(1), m.group(2)
        else:
            m = re.match(r"^([a-z0-9-]+(?:\.[a-z0-9-]+)+)/(.+)$", u, re.I)  # github.com/o/r shorthand
            if not m:
                return None
            host, path = m.group(1), m.group(2)
    path = path.split("//", 1)[0]  # terraform subdirectory
    path = re.sub(r"@[^/]*$", "", path)  # pip ...repo.git@v1
    return norm_path(f"{host}/{path}")


def norm_path(p):
    p = p.strip("/").lower()
    p = re.sub(r"\.git$", "", p)
    p = re.sub(r"/+", "/", p)
    return p if "/" in p else None


def pypi_norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def line_of(text, needle, start=0):
    i = text.find(needle, start)
    return text.count("\n", 0, i) + 1 if i >= 0 else 0


# --------------------------------------------------------------------------------- extractors
# Each extractor takes (path, text, ctx) and returns (provides, requires):
#   provides: [(ns, ident)]          requires: [(via, ns, ident, line, detail)]
# ctx: {"host": repo host, "path": repo path, "git": 'host/path' of the repo, "provider": ...}

def x_gitmodules(path, text, ctx):
    req = []
    for i, line in enumerate(text.splitlines(), 1):
        m = re.match(r"\s*url\s*=\s*(\S+)", line)
        if m:
            g = git_ident(m.group(1), base=ctx["git"])
            if g:
                req.append(("submodule", "git", g, i, m.group(1)))
    return [], req


def x_package_json(path, text, ctx):
    try:
        d = json.loads(text)
    except json.JSONDecodeError:
        return [], []
    prov, req = [], []
    if isinstance(d.get("name"), str):
        prov.append(("npm", d["name"].lower()))
    for sect in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
        for name, ver in (d.get(sect) or {}).items():
            ln = line_of(text, f'"{name}"')
            v = str(ver)
            alias = re.match(r"^npm:(@?[^@\s]+)", v)  # "x": "npm:@acme/real@^1"
            loc = re.match(r"^(?:file|link|portal):(.+)$", v)
            if loc:  # a local package: only one outside the repository is another repository
                sib = sibling_repo(path, loc.group(1), ctx)
                if sib:
                    req.append(("npm", "git", sib, ln, f"{sect} {v}"))
                continue
            req.append(("npm", "npm", (alias.group(1) if alias else name).lower(), ln, f"{sect} {ver}"))
            g = None
            if re.match(r"^(git\+|git://|https?://|ssh://)", v):
                g = git_ident(v)
            elif re.match(r"^(github|gitlab):", v):
                h = "github.com" if v.startswith("github:") else "gitlab.com"
                g = norm_path(f"{h}/{v.split(':', 1)[1].split('#')[0]}")
            if g:
                req.append(("npm", "git", g, ln, v))
    return prov, req


def sibling_repo(path, rel, ctx):
    """A relative path that leaves the repository (`../shared/lib`) -> the sibling repository it
    names, as a git identity next to this one; None when it stays inside."""
    rel = (rel or "").strip().strip("'\"").replace("\\", "/")
    tgt = os.path.normpath(os.path.join(os.path.dirname(path), rel))
    if not tgt.startswith("../"):
        return None
    sib = [x for x in tgt.split("/") if x != ".."]
    return git_ident(f"../{sib[0]}", base=ctx.get("git")) if sib else None


def go_ident(mod):
    """Module path, lowercased, without a port on its host (git identities never carry one)."""
    return re.sub(r"^([^/:]+):\d+/", r"\1/", mod.strip('"').lower())


def x_go_mod(path, text, ctx):
    """go.mod / go.work: module provided; require; replace to another module or to a local path
    that leaves the repository; go.work use directories that leave it."""
    prov, req, block = [], [], ""
    for i, line in enumerate(text.splitlines(), 1):
        s = line.split("//", 1)[0].strip()
        m = re.match(r"module\s+(\S+)", s)
        if m:
            prov.append(("go", go_ident(m.group(1))))
            continue
        m = re.match(r"(require|replace|use)\s*\($", s)
        if m:
            block = m.group(1)
            continue
        if block and s == ")":
            block = ""
            continue
        m = re.match(r"require\s+(\S+)\s+(\S+)", s) or (block == "require" and re.match(r"(\S+)\s+(v\S+)", s))
        if m:
            req.append(("go", "go", go_ident(m.group(1)), i, m.group(2)))
            continue
        if s.startswith("replace ") or block == "replace":
            m = re.match(r"(?:replace\s+)?(\S+)(?:\s+v\S+)?\s+=>\s+(\S+)(?:\s+(v\S+))?$", s)
            if m:
                tgt = m.group(2)
                if tgt.startswith((".", "/")):
                    sib = sibling_repo(path, tgt, ctx)
                    if sib:
                        req.append(("go", "git", sib, i, f"replace {m.group(1)} => {tgt}"))
                else:
                    req.append(("go", "go", go_ident(tgt), i, f"replace {m.group(1)} => {tgt} {m.group(3) or ''}".strip()))
            continue
        if s.startswith("use ") or block == "use":
            m = re.match(r"(?:use\s+)?(\.\S*)$", s)
            sib = sibling_repo(path, m.group(1), ctx) if m else None
            if sib:
                req.append(("go", "git", sib, i, f"go.work use {m.group(1)}"))
    return prov, req


REQ_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(\[[^\]]*\])?\s*(.*)$")


def py_requirement(spec, line, file_via="python"):
    """One requirement string -> requires rows (pypi name, plus git for 'x @ git+...' / git+ URLs)."""
    s = spec.split(" #", 1)[0].strip()
    if not s or s.startswith(("#", "-r", "-c", "--")):
        return []
    rows = []
    if s.startswith("-e "):
        s = s[3:].strip()
    if re.match(r"^(git\+|https?://|ssh://)", s):
        g = git_ident(s)
        if g:
            rows.append((file_via, "git", g, line, s))
        m = re.search(r"#egg=([A-Za-z0-9._-]+)", s)
        if m:
            rows.append((file_via, "pypi", pypi_norm(m.group(1)), line, s))
        return rows
    m = REQ_NAME.match(s)
    if not m:
        return []
    rows.append((file_via, "pypi", pypi_norm(m.group(1)), line, s))
    at = re.search(r"@\s*(\S+)", m.group(3) or "")
    if at:
        g = git_ident(at.group(1))
        if g:
            rows.append((file_via, "git", g, line, s))
    return rows


def x_requirements(path, text, ctx):
    """requirements*.txt / constraints*.txt: each requirement; --index-url / --extra-index-url /
    -i recorded as registries. -r / -c includes are read on their own (they match these names)."""
    req = []
    for i, line in enumerate(text.splitlines(), 1):
        m = re.match(r"^\s*(?:--index-url|--extra-index-url|-i)[\s=]+(\S+)", line)
        if m:
            u = registry_url(m.group(1))
            if u:
                req.append(("registry", "registry", u, i, "pip index"))
            continue
        req += py_requirement(line, i)
    return [], req


def x_pyproject(path, text, ctx):
    prov, req = [], []
    if tomllib:
        try:
            d = tomllib.loads(text)
        except tomllib.TOMLDecodeError:
            return [], []
        proj = d.get("project") or {}
        poetry = (d.get("tool") or {}).get("poetry") or {}
        name = proj.get("name") or poetry.get("name")
        if name:
            prov.append(("pypi", pypi_norm(name)))
        deps = list(proj.get("dependencies") or [])
        for v in (proj.get("optional-dependencies") or {}).values():
            deps += list(v)
        for spec in deps:
            req += py_requirement(spec, line_of(text, spec.split(";")[0].strip()))
        tool = d.get("tool") or {}
        # PEP 735 dependency groups, PDM dev groups, Hatch environments: lists of requirement strings
        lists = list((d.get("dependency-groups") or {}).values())
        lists += list(((tool.get("pdm") or {}).get("dev-dependencies") or {}).values())
        for env in ((tool.get("hatch") or {}).get("envs") or {}).values():
            if isinstance(env, dict):
                lists += [env.get("dependencies") or [], env.get("extra-dependencies") or []]
        for lst in lists:
            for spec in lst if isinstance(lst, list) else []:
                if isinstance(spec, str):
                    req += py_requirement(spec, line_of(text, spec.split(";")[0].strip()))
        # Poetry: main / dev / group dependencies, git and path entries, sources
        sects = [("dependencies", poetry.get("dependencies")), ("dev-dependencies", poetry.get("dev-dependencies"))]
        sects += [(f"group {g}", (v or {}).get("dependencies")) for g, v in (poetry.get("group") or {}).items()]
        for sect, deps in sects:
            for name2, v in (deps or {}).items():
                if name2.lower() == "python":
                    continue
                ln = line_of(text, name2)
                if isinstance(v, dict) and v.get("path"):
                    sib = sibling_repo(path, v["path"], ctx)
                    if sib:
                        req.append(("python", "git", sib, ln, f"poetry {sect} path {v['path']}"))
                    continue
                req.append(("python", "pypi", pypi_norm(name2), ln, f"poetry {sect}"))
                if isinstance(v, dict) and v.get("git"):
                    g = git_ident(v["git"])
                    if g:
                        req.append(("python", "git", g, ln, v["git"]))
        indexes = [x.get("url") for x in poetry.get("source") or [] if isinstance(x, dict)]
        # uv: sources (git, path), workspace members outside the repository, indexes
        uv = tool.get("uv") or {}
        for name2, v in (uv.get("sources") or {}).items():
            ln = line_of(text, name2)
            for v1 in v if isinstance(v, list) else [v]:
                if not isinstance(v1, dict):
                    continue
                if v1.get("git"):
                    g = git_ident(v1["git"])
                    if g:
                        req.append(("python", "git", g, ln, f"uv source {v1['git']}"))
                if v1.get("path"):
                    sib = sibling_repo(path, v1["path"], ctx)
                    if sib:
                        req.append(("python", "git", sib, ln, f"uv source path {v1['path']}"))
        for mem in ((uv.get("workspace") or {}).get("members") or []):
            sib = sibling_repo(path, mem, ctx) if isinstance(mem, str) else None
            if sib:
                req.append(("python", "git", sib, line_of(text, mem), f"uv workspace member {mem}"))
        indexes += [x.get("url") for x in uv.get("index") or [] if isinstance(x, dict)]
        indexes += [uv.get("index-url")] + list(uv.get("extra-index-url") or [])
        indexes += [x.get("url") for x in (tool.get("pdm") or {}).get("source") or [] if isinstance(x, dict)]
        for url in indexes:
            u = registry_url(url) if isinstance(url, str) else None
            if u:
                req.append(("registry", "registry", u, line_of(text, url), "python package index"))
        return prov, req
    # Python 3.10: name = "..." under [project] / [tool.poetry], and quoted strings in dependencies = [...]
    sect, in_deps = "", False
    for i, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if s.startswith("["):
            sect, in_deps = s.strip("[]").strip(), False
            continue
        m = re.match(r'name\s*=\s*"([^"]+)"', s)
        if m and sect in ("project", "tool.poetry"):
            prov.append(("pypi", pypi_norm(m.group(1))))
        if sect == "project" and s.startswith("dependencies"):
            in_deps = True
        if in_deps or sect == "project.optional-dependencies":
            for spec in re.findall(r'"([^"]+)"', s):
                req += py_requirement(spec, i)
            if "]" in s:
                in_deps = False
    return prov, req


def x_setup_cfg(path, text, ctx):
    cp = configparser.ConfigParser(interpolation=None)
    try:
        cp.read_string(text)
    except configparser.Error:
        return [], []
    prov, req = [], []
    if cp.has_option("metadata", "name"):
        prov.append(("pypi", pypi_norm(cp.get("metadata", "name"))))
    if cp.has_option("options", "install_requires"):
        for spec in cp.get("options", "install_requires").splitlines():
            if spec.strip():
                req += py_requirement(spec, line_of(text, spec.strip()))
    return prov, req


def x_pipfile(path, text, ctx):
    """Pipfile: [packages] / [dev-packages] (git, path and index entries); [[source]] urls."""
    req = []
    if not tomllib:
        return [], req
    try:
        d = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return [], req
    for sect in ("packages", "dev-packages"):
        for name, v in (d.get(sect) or {}).items():
            ln = line_of(text, name)
            if isinstance(v, dict) and v.get("path"):
                sib = sibling_repo(path, v["path"], ctx)
                if sib:
                    req.append(("python", "git", sib, ln, f"Pipfile {sect} path {v['path']}"))
                continue
            req.append(("python", "pypi", pypi_norm(name), ln, f"Pipfile {sect}"))
            if isinstance(v, dict) and v.get("git"):
                g = git_ident(v["git"])
                if g:
                    req.append(("python", "git", g, ln, v["git"]))
    for src in d.get("source") or []:
        u = registry_url(src.get("url")) if isinstance(src, dict) else None
        if u:
            req.append(("registry", "registry", u, line_of(text, src["url"]), "Pipfile source"))
    return [], req


def x_setup_py(path, text, ctx):
    """setup.py, read as text (never executed): name= provided; the strings of install_requires,
    setup_requires, tests_require and the lists inside extras_require required."""
    prov, req = [], []
    m = re.search(r"""\bname\s*=\s*['"]([\w.\-]+)['"]""", text)
    if m:
        prov.append(("pypi", pypi_norm(m.group(1))))
    for m in re.finditer(r"\b(install_requires|setup_requires|tests_require|extras_require)\s*=\s*([\[{])", text):
        opener = m.group(2)
        closer = "]" if opener == "[" else "}"
        depth, i = 1, m.end()
        while i < len(text) and depth:
            depth += {opener: 1, closer: -1}.get(text[i], 0)
            i += 1
        body = text[m.end():i - 1]
        if m.group(1) == "extras_require":  # only the strings inside the lists, not the extras' names
            spans = [(lm.start() + 1, lm.end() - 1) for lm in re.finditer(r"\[[^\[\]]*\]", body)]
        else:
            spans = [(0, len(body))]
        for a, b2 in spans:
            for sm in re.finditer(r"""['"]([^'"]+)['"]""", body[a:b2]):
                req += py_requirement(sm.group(1), _ln(text, m.end() + a + sm.start()))
    return prov, req


def x_conda_env(path, text, ctx):
    """environment.yml: the requirements of its `- pip:` list."""
    req, in_pip, indent = [], False, 0
    for n, line in enumerate(text.splitlines(), 1):
        if re.match(r"^\s*-\s*pip\s*:\s*$", line):
            in_pip, indent = True, len(line) - len(line.lstrip())
            continue
        if in_pip:
            m = re.match(r"^(\s*)-\s+(.+?)\s*$", line)
            if m and len(m.group(1)) > indent:
                req += py_requirement(m.group(2).strip("'\""), n)
            elif line.strip():
                in_pip = False
    return [], req


def x_npmrc(path, text, ctx):
    """.npmrc: registry= and @scope:registry= recorded (never the auth lines)."""
    req = []
    for n, line in enumerate(text.splitlines(), 1):
        m = re.match(r"^\s*(@[\w.\-]+:)?registry\s*=\s*(\S+)", line)
        u = registry_url(m.group(2)) if m else None
        if u:
            req.append(("registry", "registry", u, n, f"npm registry {m.group(1) or ''}".strip()))
    return [], req


# npm lockfiles: only scoped names are kept (internal packages are scoped in practice; thousands of
# public unscoped ones would bloat the map), and only resolved ones become edges (load_map).
NPM_LOCK_SKIP_SCOPES = ("@types/",)


def x_npm_lock(path, text, ctx):
    """package-lock.json, yarn.lock, pnpm-lock.yaml: scoped packages installed transitively, as
    `npm-lock` rows. load_map keeps one only when a repository provides it and no other edge
    already joins the same two repositories; unresolved ones are dropped (no gap)."""
    names = {}
    b = os.path.basename(path)
    if b == "package-lock.json":
        pat = r'"(?:[^"]*/)?node_modules/(@[\w.\-]+/[\w.\-]+)"\s*:'
    elif b == "yarn.lock":
        pat = r'^"?(@[\w.\-]+/[\w.\-]+)@'
    else:  # pnpm-lock.yaml: '/@acme/x@1.0.0', '@acme/x@1.0.0', /@acme/x/1.0.0
        pat = r"^\s+'?/?(@[\w.\-]+/[\w.\-]+)[@/]\d"
    for m in re.finditer(pat, text, re.M):
        names.setdefault(m.group(1).lower(), _ln(text, m.start(1)))
    return [], [("npm-lock", "npm", n, ln, f"{b} (transitive)") for n, ln in names.items()
                if not n.startswith(NPM_LOCK_SKIP_SCOPES)]


def x_deno(path, text, ctx):
    """deno.json(c): name provided as `jsr`; npm: / jsr: specifiers in imports required."""
    try:
        d = json.loads(re.sub(r"(?m)^\s*//.*$", "", text))
    except ValueError:
        return [], []
    prov, req = [], []
    if isinstance(d.get("name"), str):
        prov.append(("jsr", d["name"].lower()))
    for k, v in (d.get("imports") or {}).items():
        m = re.match(r"^(npm|jsr):/?(@[^@/\s]+/[^@/\s]+|[^@/\s]+)", str(v))
        if m:
            req.append(("deno", "npm" if m.group(1) == "npm" else "jsr", m.group(2).lower(),
                        line_of(text, f'"{k}"'), str(v)[:100]))
    return prov, req


# ---- Ruby, PHP, Dart, R, Perl
def x_gemfile(path, text, ctx):
    """Gemfile: gem names (`gems`), git: / github: / path: sources, source registries; *.gemspec:
    name provided, add_*dependency required; Gemfile.lock: GIT remotes."""
    prov, req, b = [], [], os.path.basename(path)
    if b == "Gemfile.lock":
        for m in re.finditer(r"^GIT\n\s+remote:\s*(\S+)", text, re.M):
            g = git_ident(m.group(1))
            if g:
                req.append(("gems", "git", g, _ln(text, m.start(1)), "Gemfile.lock GIT"))
        return prov, req
    if b.endswith(".gemspec"):
        m = re.search(r"""\.name\s*=\s*['"]([\w.\-]+)['"]""", text)
        if m:
            prov.append(("gems", m.group(1).lower()))
        for m in re.finditer(r"""\.add_(?:runtime_|development_)?dependency\s*\(?\s*['"]([\w.\-]+)['"]""", text):
            req.append(("gems", "gems", m.group(1).lower(), _ln(text, m.start()), m.group(0)[:80]))
        return prov, req
    for m in re.finditer(r"""^[ \t]*source\s+['"]([^'"]+)['"]""", text, re.M):
        u = registry_url(m.group(1))
        if u:
            req.append(("registry", "registry", u, _ln(text, m.start()), "gem source"))
    for m in re.finditer(r"""^[ \t]*gem\s+['"]([\w.\-]+)['"]([^\n]*)""", text, re.M):
        n, rest = _ln(text, m.start()), m.group(2)
        gm = re.search(r"""\b(git|github|path)\s*(?::|=>)\s*['"]([^'"]+)['"]""", rest)
        if gm and gm.group(1) == "path":
            sib = sibling_repo(path, gm.group(2), ctx)
            if sib:
                req.append(("gems", "git", sib, n, m.group(0).strip()[:100]))
            continue
        req.append(("gems", "gems", m.group(1).lower(), n, m.group(0).strip()[:100]))
        if gm:
            g = git_ident(gm.group(2) if gm.group(1) == "git" else f"github.com/{gm.group(2)}")
            if g:
                req.append(("gems", "git", g, n, m.group(0).strip()[:100]))
    return prov, req


def x_composer(path, text, ctx):
    """composer.json: name provided (`composer`), require / require-dev required (platform
    packages skipped), vcs / git / path repositories, composer repositories recorded."""
    try:
        d = json.loads(text)
    except ValueError:
        return [], []
    prov, req = [], []
    if isinstance(d.get("name"), str):
        prov.append(("composer", d["name"].lower()))
    for sect in ("require", "require-dev"):
        for name in (d.get(sect) or {}):
            if "/" in name:  # php, ext-*, lib-* are the platform
                req.append(("composer", "composer", name.lower(), line_of(text, f'"{name}"'), sect))
    repos = d.get("repositories") or []
    for r in (repos.values() if isinstance(repos, dict) else repos):
        if not isinstance(r, dict) or not isinstance(r.get("url"), str):
            continue
        t, url = r.get("type", ""), r["url"]
        if t in ("vcs", "git", "github", "gitlab"):
            g = git_ident(url)
            if g:
                req.append(("composer", "git", g, line_of(text, url), f"repository {t}"))
        elif t == "path":
            sib = sibling_repo(path, url, ctx)
            if sib:
                req.append(("composer", "git", sib, line_of(text, url), f"repository path {url}"))
        elif t == "composer" and registry_url(url):
            req.append(("registry", "registry", registry_url(url), line_of(text, url), "composer repository"))
    return prov, req


def yaml_blocks(text):
    """A small YAML subset reader (pubspec.yaml): [(line, indent, key, inline value)] for each
    `key:` line, comments dropped. Enough for name / dependencies / git / path / hosted."""
    out = []
    for n, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        s = re.sub(r"\s+#.*$", "", line.rstrip())
        m = re.match(r"^(\s*)([\w.\-]+)\s*:\s*(.*)$", s)
        if m:
            out.append((n, len(m.group(1)), m.group(2), m.group(3).strip().strip("'\"")))
    return out


def x_pubspec(path, text, ctx):
    """pubspec.yaml: name provided (`pub`); dependencies / dev_dependencies / dependency_overrides
    required, git (`git: url` or `git: {url:}`) and path entries; hosted urls recorded."""
    prov, req = [], []
    sect, dep, dep_line, dep_indent, nonpub = None, None, 0, 0, set()
    for n, ind, key, val in yaml_blocks(text):
        if ind == 0:
            sect = key if key in ("dependencies", "dev_dependencies", "dependency_overrides") else None
            dep = None
            if key == "name" and val:
                prov.append(("pub", val.lower()))
            continue
        if not sect:
            continue
        if dep is None or ind <= dep_indent:
            dep, dep_line, dep_indent = key, n, ind
            if key not in ("flutter", "flutter_test", "flutter_localizations", "sdk"):
                req.append(("pub", "pub", key.lower(), n, f"{sect} {val}".strip()))
            continue
        if key in ("git", "url") and val and re.match(r"^(https?|git|ssh)://|^git@", val) and "pub.dev" not in val:
            g = git_ident(val)
            if g:
                req.append(("pub", "git", g, dep_line, f"{dep} git {val}"))
                nonpub.add(dep.lower())
        elif key == "hosted" and val and registry_url(val):
            req.append(("registry", "registry", registry_url(val), n, "pub hosted"))
        elif key == "path" and val:
            nonpub.add(dep.lower())
            sib = sibling_repo(path, val, ctx)
            if sib:
                req.append(("pub", "git", sib, dep_line, f"{dep} path {val}"))
        elif key == "sdk":
            nonpub.add(dep.lower())
    # a git, path or SDK dependency is not a package from pub.dev
    return prov, [r for r in req if not (r[1] == "pub" and r[2] in nonpub)]


def x_r_description(path, text, ctx):
    """R DESCRIPTION: Remotes (github::, gitlab::, bitbucket::, git::, bare org/repo)."""
    req = []
    m = re.search(r"^Remotes:[ \t]*((?:.*)(?:\n[ \t]+.*)*)", text, re.M)
    if m:
        for item in re.split(r"[,\n]", m.group(1)):
            v = item.strip()
            if not v:
                continue
            kind, _, ref = v.rpartition("::")
            ref = ref.split("@", 1)[0].split("#", 1)[0]
            host = {"github": "github.com", "gitlab": "gitlab.com", "bitbucket": "bitbucket.org", "": "github.com"}.get(kind)
            if kind in ("git", "url"):
                g = git_ident(ref)
            else:
                g = norm_path(f"{host}/{ref}") if host and ref.count("/") == 1 else None
            if g:
                req.append(("r-remotes", "git", g, _ln(text, text.find(v, m.start())), v))
    return [], req


def x_cpanfile(path, text, ctx):
    """cpanfile: requires with a git => source."""
    req = []
    for m in re.finditer(r"""requires\s+['"]([\w:]+)['"][^;\n]*?\bgit\s*=>\s*['"]([^'"]+)['"]""", text):
        g = git_ident(m.group(2))
        if g:
            req.append(("cpanfile", "git", g, _ln(text, m.start()), m.group(0)[:100]))
    return [], req


# ---- Local development builds, CI job environments, tool pins ------------------------------------
def yaml_walk(text):
    """A forgiving YAML subset walker (stdlib only): [(line, key path, value)] for every `key: value`
    and every list item. A list item is the path element "-<line>", so the keys of one item (a step's
    `uses:` and its `with: repository:`) share it. Comments and block-scalar bodies are kept as
    plain items; anchors, flow maps and multi-document files are read loosely. A list may sit at its
    key's own indent (`resources:` then `- x` in the same column, common in Kustomize): its items
    belong to that key."""
    out, stack = [], []  # stack: [(indent, key, open)]; open: a key with no value of its own
    for n, raw in enumerate(text.splitlines(), 1):
        if not raw.strip() or raw.lstrip().startswith("#") or raw.strip() in ("---", "..."):
            continue
        line = re.sub(r"\s+#.*$", "", raw.rstrip()) if not re.search(r"""['"][^'"]*#""", raw) else raw.rstrip()
        indent = len(line) - len(line.lstrip())
        content = line.strip()
        item = content.startswith("- ") or content == "-"
        while stack and (stack[-1][0] > indent or (stack[-1][0] == indent and not (item and stack[-1][2]))):
            stack.pop()
        if item:
            stack.append((indent, f"-{n}", False))
            content = content[1:].strip()
            indent += 2
            if not content:
                continue
            m = re.match(r"""^(["']?)([\w.\-/@$:{}]+?)\1\s*:(?:\s+(.*))?$""", content)
            if not m:
                out.append((n, tuple(k for _, k, _ in stack), content.strip("'\"")))
                continue
        else:
            m = re.match(r"""^(["']?)([\w.\-/@$:{}]+?)\1\s*:(?:\s+(.*))?$""", content)
            if not m:
                out.append((n, tuple(k for _, k, _ in stack) + ("-",), content.strip("'\"")))
                continue
        key, val = m.group(2), (m.group(3) or "").strip()
        out.append((n, tuple(k for _, k, _ in stack) + (key,), val.strip("'\"")))
        stack.append((indent, key, not val))
    return out


def yaml_items(val):
    """`[a, b]` flow list or a single value -> values."""
    v = (val or "").strip()
    if v.startswith("[") and v.endswith("]"):
        return [x.strip().strip("'\"") for x in v[1:-1].split(",") if x.strip()]
    return [v.strip("'\"")] if v and v not in ("|", ">", "|-", ">-") else []


def image_ref(v):
    """An image reference as the map's image identity, or None for variables, templates and empty
    values in its name. A variable tag (`ghcr.io/acme/node:v${{ matrix.k8s }}-arm64`) still names the image."""
    v = (v or "").strip().strip("'\"")
    repo = v.split("@", 1)[0]
    last = repo.rsplit("/", 1)[-1]
    if ":" in last:  # the tag: whatever it holds, the repository part names the image
        repo = repo[:len(repo) - len(last) + last.index(":")]
    if not repo or "$" in repo or " " in repo or "{{" in repo or "<" in repo:
        return None
    return image_path(repo)


def raw_url_repo(url):
    """A raw / archive / release URL on a code host -> its repository: raw.githubusercontent.com/O/R/...,
    github.com/O/R/(raw|archive|releases|blob)/..., GitLab .../-/(raw|archive)/..., Gitea O/R/(raw|archive|media)/..."""
    u = (url or "").strip().strip("'\"")
    m = re.match(r"^https?://raw\.githubusercontent\.com/([^/]+)/([^/]+)/", u)
    if m:
        return norm_path(f"github.com/{m.group(1)}/{m.group(2)}")
    m = re.match(r"^[a-z]+://(?:[^@/]+@)?([^/]+)/(.+?)/-/(?:raw|archive|blob)/", u, re.I)
    if m:
        return norm_path(f"{m.group(1).split(':')[0]}/{m.group(2)}")
    m = re.match(r"^[a-z]+://(?:[^@/]+@)?([^/]+)/([^/]+)/([^/]+)/(?:raw|archive|releases/download|blob|media)/", u, re.I)
    if m:
        return norm_path(f"{m.group(1).split(':')[0]}/{m.group(2)}/{m.group(3)}")
    return None


SCRIPT_URL = r"""((?:https?|ssh|git)://[^\s'"`;|&)]+|git@[\w.\-]+:[^\s'"`;|&)]+)"""


def loop_bindings(loops, limit=20):
    """The variable values of the enclosing literal `for VAR in a b c` loops, one dict per
    combination ([{}] outside loops; None when a loop's words are not literal)."""
    combos = [{}]
    for var, words in loops:
        if words is None:
            return None
        combos = [{**c, var: w} for c in combos for w in words][:limit]
    return combos


def script_refs(text, via, offset_line=0, env=None):
    """Repositories a script pulls in, found by regex (heuristic): git clone / git submodule add,
    go install|get module@version, npm|yarn|pnpm install|add of a git URL, pip install git+URL, and
    curl / wget of a raw or archive URL on a code host. Variables the file sets literally (`env`)
    and the words of literal `for` loops are expanded; a clone URL that still holds a variable is
    kept as a `computed` row (load_map reports it when it points into the org)."""
    rows, loops = [], []
    for n, line in enumerate(text.splitlines(), 1 + offset_line):
        # credentials in a URL, variables and quotes included (https://bot:"$GITHUB_TOKEN"@host/...),
        # are dropped before matching; the map never stores them
        s = re.sub(r"://[^\s/@]*@", "://", line.strip())
        if s.startswith("#"):
            continue
        fm = re.match(r"for\s+(\w+)\s+in\s+([^;]*?)\s*(?:;\s*do\b|$)", s)
        if fm:  # literal words only: `for r in $(cat repos.txt)` binds nothing
            words = fm.group(2).split()
            loops.append((fm.group(1), words if words and not re.search(r"[$`*?]", fm.group(2)) else None))
        elif re.match(r"(?:while|until)\b", s):
            loops.append(("", None))
        variants = []
        for b in loop_bindings(loops) or [{}]:
            v = expand(s, {**(env or {}), **b}) if (env or b) else s
            v = re.sub(r"://[^\s/@]*@", "://", v)  # a variable may hold credentials too: never stored
            if v not in variants:
                variants.append(v)
        if loops and re.search(r"\bdone\b", s):
            loops.pop()
        for s in variants:
            rows += script_line_refs(s, via, n)
    return list(dict.fromkeys(rows))


def script_line_refs(s, via, n):
    """The references on one (expanded) script line."""
    rows = []
    for m in re.finditer(r"\bgit\s+(?:clone|submodule\s+add)\b[^\n]*?\s['\"]?" + SCRIPT_URL, s):
        url = m.group(1).rstrip(".,")
        if "$" in url:
            rows.append((via, "computed", url, n, s[:120]))
            continue
        g = git_ident(url)
        if g:
            rows.append((via, "git", g, n, s[:120]))
    for m in re.finditer(r"\bgo\s+(?:install|get)\s+(?:-\S+\s+)*((?:[\w.\-]+\.[a-z]{2,}|localhost|[\w\-]+:\d+)(?::\d+)?/[\w.\-/~]+)@", s):
        rows.append((via, "go", go_ident(m.group(1)), n, s[:120]))
    for m in re.finditer(r"\b(?:npm|yarn|pnpm)\s+(?:install|i|add)\b[^\n]*?\s(git\+[^\s'\"]+|github:[\w.\-]+/[\w.\-]+|"
                         r"(?:https?|ssh)://[^\s'\"]+\.git)", s):
        v = m.group(1)
        g = norm_path(f"github.com/{v[7:].split('#')[0]}") if v.startswith("github:") else git_ident(v)
        if g:
            rows.append((via, "git", g, n, s[:120]))
    for m in re.finditer(r"\bpip3?\s+install\b[^\n]*?\s(?:-e\s+)?(git\+[^\s'\"]+)", s):
        g = git_ident(m.group(1))
        if g:
            rows.append((via, "git", g, n, s[:120]))
    # a repository handed to a tool by flag: `flux create source git --url=https://github.com/o/r`,
    # `--repo-url git@host:o/r.git`; a code host's owner/repo or a .git / ssh URL only
    for m in re.finditer(r"--[\w-]*(?:url|repo|repository)[\w-]*[= ]['\"]?" + SCRIPT_URL, s, re.I):
        url = m.group(1).rstrip(".,")
        g = None if "$" in url else git_ident(url)
        if g and (url.endswith(".git") or url.startswith(("git@", "ssh://"))
                  or (g.split("/", 1)[0] in SHARED_GO_HOSTS and g.count("/") == 2)):
            rows.append((via, "git", g, n, s[:120]))
    if re.search(r"\b(curl|wget)\b", s):
        for m in re.finditer(SCRIPT_URL, s):
            if "$" not in m.group(1):
                g = raw_url_repo(m.group(1))
                if g:
                    rows.append((via, "git", g, n, s[:120]))
    return rows


def x_scripts(path, text, ctx):
    """Makefile, Taskfile, justfile and shell scripts in the root or scripts/ (heuristic)."""
    return [], script_refs(text, "script", env=literal_vars(path, text, ctx))


def sibling_or_git(path, v, ctx):
    """A build context / include value: a git URL, or a relative path that leaves the repository."""
    v = (v or "").strip().strip("'\"")
    if not v or "$" in v:
        return None
    if re.match(r"^(https?|ssh|git)://|^git@", v):
        return git_ident(v.split("#", 1)[0])
    return sibling_repo(path, v, ctx)


def x_compose(path, text, ctx):
    """docker-compose*.yml / compose*.yaml: service images, build contexts (git or outside the
    repository), extends.file, include, env_file outside the repository."""
    req = []
    for n, kp, v in yaml_walk(text):
        key = kp[-1] if kp else ""
        if key == "image" and "services" in kp:
            img = image_ref(v)
            if img:
                req.append(("compose", "image", img, n, v))
        elif (key == "context" and "build" in kp) or (key == "build" and v):
            g = sibling_or_git(path, v, ctx)
            if g:
                req.append(("compose", "git", g, n, f"build {v}"))
        elif (key == "file" and "extends" in kp) or ("include" in kp and (key.startswith("-") or key == "path")) \
                or ("env_file" in kp and (key.startswith("-") or key == "env_file")):
            for item in yaml_items(v):
                g = sibling_or_git(path, item, ctx)
                if g:
                    req.append(("compose", "git", g, n, f"{key} {item}"))
    return [], req


def jsonc(text):
    """JSON with comments and trailing commas (devcontainer.json) -> object, or None."""
    out, i, q = [], 0, None
    while i < len(text):
        ch = text[i]
        if q:
            out.append(ch)
            if ch == "\\":
                out.append(text[i + 1] if i + 1 < len(text) else "")
                i += 1
            elif ch == q:
                q = None
        elif ch == '"':
            q = ch
            out.append(ch)
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = len(text) if j < 0 else j
            continue
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            out.append("\n" * text.count("\n", i, j if j >= 0 else len(text)))
            i = len(text) if j < 0 else j + 2
            continue
        else:
            out.append(ch)
        i += 1
    try:
        return json.loads(re.sub(r",(\s*[}\]])", r"\1", "".join(out)))
    except ValueError:
        return None


def x_devcontainer(path, text, ctx):
    """devcontainer.json: image, features (OCI references), dockerComposeFile and build.dockerfile /
    context outside the repository. devcontainer-feature.json: the repository provides the feature
    images published under its path (ghcr.io/OWNER/REPO/<feature>)."""
    if os.path.basename(path) == "devcontainer-feature.json":
        return [("image", ctx["path"].lower())], []
    d = jsonc(text)
    if not isinstance(d, dict):
        return [], []
    req = []
    img = image_ref(d.get("image"))
    if img:
        req.append(("devcontainer", "image", img, line_of(text, str(d["image"])), d["image"]))
    for ref in (d.get("features") or {}):
        img = image_ref(ref.split("@", 1)[0]) if "/" in ref else None
        if img:
            req.append(("devcontainer", "image", img, line_of(text, ref), f"feature {ref}"))
    comp = d.get("dockerComposeFile")
    build = d.get("build") if isinstance(d.get("build"), dict) else {}
    for v in ([comp] if isinstance(comp, str) else list(comp or [])) + [build.get("dockerfile"), build.get("context")]:
        g = sibling_or_git(path, v, ctx) if isinstance(v, str) else None
        if g:
            req.append(("devcontainer", "git", g, line_of(text, v), v))
    return [], req


def x_skaffold(path, text, ctx):
    """skaffold.yaml: requires (git repositories and paths outside the repository); the images its
    build artifacts produce are provided."""
    prov, req = [], []
    for n, kp, v in yaml_walk(text):
        key = kp[-1] if kp else ""
        if "requires" in kp and key == "path":
            g = sibling_or_git(path, v, ctx)
            if g:
                req.append(("skaffold", "git", g, n, f"requires path {v}"))
        elif "requires" in kp and key == "repo":
            g = git_ident(v)
            if g:
                req.append(("skaffold", "git", g, n, f"requires git {v}"))
        elif "artifacts" in kp and key == "image" and image_ref(v):
            prov.append(("image", image_ref(v)))
    return prov, req


def x_tiltfile(path, text, ctx):
    """Tiltfile: docker_build images provided and contexts outside the repository, k8s_yaml / include
    paths outside it, extension repositories; local_resource commands through script_refs."""
    prov, req = [], []
    for m in re.finditer(r"""\bdocker_build\(\s*['"]([^'"]+)['"]\s*,\s*['"]([^'"]+)['"]""", text):
        img = image_ref(m.group(1))
        if img:
            prov.append(("image", img))
        g = sibling_or_git(path, m.group(2), ctx)
        if g:
            req.append(("tilt", "git", g, _ln(text, m.start()), m.group(0)[:100]))
    for m in re.finditer(r"""\b(?:k8s_yaml|include|load_dynamic)\(\s*(\[[^\]]*\]|['"][^'"]+['"])""", text):
        for v in re.findall(r"""['"]([^'"]+)['"]""", m.group(1)):
            g = sibling_or_git(path, v, ctx)
            if g:
                req.append(("tilt", "git", g, _ln(text, m.start()), m.group(0)[:100]))
    for m in re.finditer(r"""\bgit_checkout\(\s*['"]([^'"#]+)""", text):  # the git_resource extension
        g = git_ident(m.group(1))
        if g:
            req.append(("tilt", "git", g, _ln(text, m.start()), m.group(0)[:100]))
    for m in re.finditer(r"""\bextension_repo\([^)]*url\s*=\s*['"]([^'"]+)['"]""", text):
        g = git_ident(m.group(1))
        if g:
            req.append(("tilt", "git", g, _ln(text, m.start()), m.group(0)[:100]))
    return prov, req + script_refs(text, "script")


def x_earthfile(path, text, ctx):
    """Earthfile: FROM / BUILD / COPY of a remote target (host/org/repo[/path]+target)."""
    req = []
    for m in re.finditer(r"^\s*(?:FROM|BUILD|COPY|DO|IMPORT)\s+(?:--\S+\s+)*((?:[\w.\-]+\.[a-z]{2,}|localhost)(?::\d+)?/[\w.\-/]+?)(?::[\w.\-]+)?\+",
                         text, re.M):
        parts = m.group(1).split("/")
        g = norm_path(f"{parts[0].split(':')[0]}/{parts[1]}/{parts[2]}") if len(parts) >= 3 else None
        if g:
            req.append(("earthly", "git", g, _ln(text, m.start()), m.group(0).strip()[:100]))
    return [], req


def flake_ref(u):
    """A flake input URL -> repository identity: github:O/R, gitlab:O/R, git+https://..., sourcehut."""
    u = (u or "").strip()
    m = re.match(r"^(github|gitlab|sourcehut):([^/?]+)/([^/?]+)(?:[/?].*)?$", u)
    if m:
        q = re.search(r"[?&]host=([^&]+)", u)
        host = q.group(1) if q else {"github": "github.com", "gitlab": "gitlab.com", "sourcehut": "git.sr.ht"}[m.group(1)]
        return norm_path(f"{host}/{m.group(2)}/{m.group(3)}")
    if u.startswith(("git+", "https://", "http://", "ssh://")):
        return git_ident(re.sub(r"^git\+", "", u).split("?", 1)[0])
    return None


def x_flake(path, text, ctx):
    """flake.nix inputs (url = "..."); flake.lock locked nodes as nix-lock rows (an edge only when
    resolved, like npm lockfiles)."""
    req = []
    if path.endswith("flake.lock"):
        try:
            nodes = json.loads(text).get("nodes") or {}
        except ValueError:
            return [], []
        for name, node in nodes.items():
            lk = (node or {}).get("locked") or {}
            t = lk.get("type")
            u = f"{t}:{lk.get('owner')}/{lk.get('repo')}" if t in ("github", "gitlab") else lk.get("url") if t == "git" else None
            if t in ("github", "gitlab") and lk.get("host"):
                u += f"?host={lk['host']}"
            g = flake_ref(u) if u else None
            if g:
                req.append(("nix-lock", "git", g, line_of(text, f'"{name}"'), f"flake.lock {name}"))
        return [], req
    for m in re.finditer(r"""\burl\s*=\s*"([^"]+)\"""", text):
        g = flake_ref(m.group(1))
        if g:
            req.append(("nix", "git", g, _ln(text, m.start()), m.group(1)[:100]))
    return [], req


TOOLPIN_FILES = {".nvmrc": "node", ".node-version": "node", ".python-version": "python", ".ruby-version": "ruby",
                 ".go-version": "go", ".java-version": "java", ".terraform-version": "terraform",
                 "rust-toolchain": "rust"}


def x_toolpins(path, text, ctx):
    """.tool-versions, mise.toml / .mise.toml, .nvmrc and other single-version files,
    rust-toolchain(.toml), .sdkmanrc: the toolchain a build expects, as metadata only (`toolpin`
    rows that never match; compass show lists them)."""
    b, rows = os.path.basename(path), []
    if b == ".tool-versions" or b == ".sdkmanrc":
        for n, line in enumerate(text.splitlines(), 1):
            m = re.match(r"^\s*([\w.\-]+)\s*[ =]\s*(\S+)", line.split("#", 1)[0])
            if m:
                rows.append(("toolpin", "toolchain", f"{m.group(1)} {m.group(2)}", n, b))
    elif b in ("mise.toml", ".mise.toml", "rust-toolchain.toml"):
        sect = ""
        for n, line in enumerate(text.splitlines(), 1):
            s = line.split("#", 1)[0].strip()
            if s.startswith("["):
                sect = s.strip("[]")
                continue
            m = re.match(r"""^["']?([\w.\-:/]+)["']?\s*=\s*["']?([^"'\s]+)""", s)
            if m and (sect == "tools" or (b == "rust-toolchain.toml" and sect == "toolchain" and m.group(1) == "channel")):
                tool = "rust" if b == "rust-toolchain.toml" else m.group(1)
                rows.append(("toolpin", "toolchain", f"{tool} {m.group(2)}", n, b))
    elif b in TOOLPIN_FILES:
        v = text.strip().splitlines()[0].strip() if text.strip() else ""
        if v and len(v) < 40:
            rows.append(("toolpin", "toolchain", f"{TOOLPIN_FILES[b]} {v}", 1, b))
    return [], rows


def x_jenkinsfile(path, text, ctx):
    """Jenkinsfile: git url / checkout userRemoteConfigs repositories, docker images."""
    req = []
    for m in re.finditer(r"""\bgit\s*(?:\(\s*)?(?:url\s*:\s*)?['"]((?:https?|ssh|git)://[^'"]+|git@[^'"]+)['"]|"""
                         r"""\burl\s*:\s*['"]((?:https?|ssh)://[^'"]+?\.git|git@[^'"]+)['"]""", text):
        g = git_ident(m.group(1) or m.group(2))
        if g:
            req.append(("ci-checkout", "git", g, _ln(text, m.start()), m.group(0)[:100]))
    for m in re.finditer(r"""\bdocker\.image\(\s*['"]([^'"]+)['"]|\bimage\s+['"]([^'"]+)['"]""", text):
        img = image_ref(m.group(1) or m.group(2))
        if img:
            req.append(("ci-image", "image", img, _ln(text, m.start()), m.group(0)[:100]))
    return [], req


def x_ci_yaml(path, text, ctx):
    """Azure Pipelines (resources.repositories, container / resources.containers images), CircleCI
    (docker images), Bitbucket Pipelines (image, service images)."""
    req, repo_type = [], {}
    rows = yaml_walk(text)
    for _n, kp, v in rows:
        key = kp[-1] if kp else ""
        item = next((k for k in reversed(kp[:-1]) if k.startswith("-")), None)
        if "repositories" in kp and key == "type":
            repo_type[item] = v.lower()
    for n, kp, v in rows:
        key = kp[-1] if kp else ""
        item = next((k for k in reversed(kp[:-1]) if k.startswith("-")), None)
        if "repositories" in kp and key == "name" and repo_type.get(item) in ("github", "githubenterprise", "bitbucket"):
            host = {"github": "github.com", "bitbucket": "bitbucket.org"}.get(repo_type[item], ctx["host"])
            g = norm_path(f"{host}/{v}") if v.count("/") == 1 else None
            if g:
                req.append(("ci-checkout", "git", g, n, f"resources.repositories {v}"))
        elif key in ("image", "container") and v and not v.startswith(("{", "[")):
            img = image_ref(v.split()[0])
            if img:
                req.append(("ci-image", "image", img, n, v))
        elif key == "name" and kp[-2:-1] and kp[-2] in ("image",) and image_ref(v):
            req.append(("ci-image", "image", image_ref(v), n, v))
    return [], req + script_refs(text, "ci-script", env=literal_vars(path, text, ctx))  # run / script steps that clone or download


TESTCODE = re.compile(r"(?i)(integration|container|testcontainers|e2e|IT)[\w\-]*(?:Test|Tests|_test|\.test|\.spec)?"
                      r"\.(java|kt|scala|go|py|ts|js|cs)$")
TESTCODE_MAX = 10


TEST_GIT = re.compile(r"""["'`]((?:https?|ssh)://[^\s"'`]+|git@[\w.\-]+:[^\s"'`]+)["'`]""")
TESTCODE_SKIP = re.compile(r"(^|/)(node_modules|vendor|third_party|_?examples?|samples?)/", re.I)


def x_testcontainers(path, text, ctx):
    """Integration test code (heuristic): the container images a Testcontainers test starts, and
    the git repositories an end-to-end test points at in a string literal
    (`RepoURL: "https://github.com/acme/example-apps.git"`): a .git or ssh URL, or owner/repo on a
    code host or the repository's own host. Only an org repository becomes an edge."""
    req, seen = [], set()
    own = (ctx or {}).get("host", "").split(":", 1)[0].lower()
    for m in TEST_GIT.finditer(text):
        url = m.group(1).rstrip(".,")
        g = None if "$" in url or "{" in url else git_ident(url)
        if g and g not in seen and (url.endswith(".git") or url.startswith(("git@", "ssh://"))
                                    or (g.split("/", 1)[0] in SHARED_GO_HOSTS | {own} and g.count("/") == 2)):
            seen.add(g)
            req.append(("test-git", "git", g, _ln(text, m.start()), url[:100]))
    if "testcontainers" not in text.lower():
        return [], req
    for m in re.finditer(r"""(?:DockerImageName\.parse|GenericContainer(?:<[^>]*>)?|\w+Container(?:<[^>]*>)?)\s*\(\s*["']([^"']+)["']|"""
                         r"""\bImage\s*:\s*"([^"]+)\"""", text):
        img = image_ref(m.group(1) or m.group(2))
        if img:
            req.append(("testcontainers", "image", img, _ln(text, m.start()), m.group(0)[:100]))
    return [], req


# ---- JVM and .NET -----------------------------------------------------------------
# Maven, Gradle and sbt files depend on each other inside a repository (a module's groupId comes
# from its parent POM, `libs.x` from the version catalog, a project's group from the root script or
# a convention plugin), so their extractors only keep the text; jvm_finish resolves them together
# once every file is read. .NET and Clojure files stand alone.
SCALA_SUFFIX = re.compile(r"_(?:2\.1[0-3]|3)$")


def maven_id(g, a):
    """group:artifact, lowercase, without the Scala binary-version suffix (cats-core_2.13)."""
    return f"{g}:{SCALA_SUFFIX.sub('', a)}".lower()


def registry_url(url):
    """A package registry URL as recorded for dm-registries-static: no credentials, no query."""
    u = (url or "").strip()
    if not re.match(r"^[a-z][a-z0-9+.-]*://", u, re.I) or "$" in u:
        return None
    u = re.sub(r"^([a-z][a-z0-9+.-]*://)[^@/]*@", r"\1", u, flags=re.I)
    return u.split("?", 1)[0].split("#", 1)[0].rstrip("/").lower()


def defer_jvm(path, text, ctx):
    ctx.setdefault("_jvm", {})[path] = text
    ctx.setdefault("_finish", set()).add(jvm_finish)
    return [], []


def x_pom(path, text, ctx):
    return defer_jvm(path, text, ctx)


def x_gradle(path, text, ctx):
    return defer_jvm(path, text, ctx)


def x_gradle_catalog(path, text, ctx):
    return defer_jvm(path, text, ctx)


def x_sbt(path, text, ctx):
    return defer_jvm(path, text, ctx)


def _strip_ns(root):
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    return root


def jvm_finish(ctx):
    """Every Maven / Gradle / sbt file of the repository at once: (provides, requires with file)."""
    files = ctx.get("_jvm", {})
    prov, req = [], []
    for fn, pick in ((maven_model, lambda f: os.path.basename(f) == "pom.xml"),
                     (gradle_model, lambda f: f.endswith((".gradle", ".gradle.kts", "gradle.properties", ".versions.toml"))),
                     (sbt_model, lambda f: f.endswith((".sbt", ".scala")))):
        sub = {f: t for f, t in files.items() if pick(f)}
        if sub:
            p, r = fn(sub, ctx)
            prov += p
            req += r
    return prov, req


def _parse_xml(text):
    """Parse XML text safely, rejecting DOCTYPE/ENTITY declarations."""
    if re.search(r"<!(?:DOCTYPE|ENTITY)\b", text, re.IGNORECASE):
        raise ET.ParseError("DOCTYPE/ENTITY declarations are not allowed")
    # nosemgrep: bandit.B314 -- DOCTYPE/ENTITY rejected above; stdlib Expat disables external entities
    return ET.fromstring(text)


# ---- Maven
def maven_model(poms, ctx):
    """Coordinates with ${property} resolved through the parent chain inside the repository
    (relativePath, else the parent's coordinates); parent, dependencies, managed and BOM-imported
    dependencies, plugins and extensions required; repository URLs recorded."""
    info = {}
    for path, text in poms.items():
        try:
            root = _strip_ns(_parse_xml(text))
        except ET.ParseError:
            continue
        par = root.find("parent")
        pget = (lambda k, par=par: par.findtext(k)) if par is not None else (lambda k: None)
        props = root.find("properties")
        info[path] = {"root": root, "text": text, "g": root.findtext("groupId"), "a": root.findtext("artifactId"),
                      "v": root.findtext("version"), "pg": pget("groupId"), "pa": pget("artifactId"),
                      "pv": pget("version"), "rel": pget("relativePath"),
                      "props": {c.tag: (c.text or "").strip() for c in (props if props is not None else [])
                                if isinstance(c.tag, str)}}
    by_coord = {((i["g"] or i["pg"]), i["a"]): p for p, i in info.items()}

    def parent_of(p):
        i = info[p]
        if not i["pa"]:
            return None
        rel = i["rel"] if i["rel"] is not None else "../pom.xml"
        cand = os.path.normpath(os.path.join(os.path.dirname(p), rel or "."))
        if not cand.endswith(".xml"):
            cand = os.path.join(cand, "pom.xml")
        cand = os.path.normpath(cand)
        if cand in info and cand != p and info[cand]["a"] == i["pa"]:
            return cand
        hit = by_coord.get((i["pg"], i["pa"]))
        return hit if hit != p else None

    memo = {}

    def props_of(p, seen=()):
        if p in memo:
            return memo[p]
        i, par = info[p], parent_of(p)
        out = dict(props_of(par, seen + (p,))) if par and par not in seen else {}
        out.update(i["props"])
        g, v = i["g"] or i["pg"], i["v"] or i["pv"]
        for k, val in (("project.groupId", g), ("pom.groupId", g), ("groupId", g), ("project.artifactId", i["a"]),
                       ("project.version", v), ("version", v), ("project.parent.groupId", i["pg"]),
                       ("parent.groupId", i["pg"]), ("project.parent.artifactId", i["pa"]),
                       ("project.parent.version", i["pv"])):
            if val:
                out[k] = val
        memo[p] = out
        return out

    def res(s, pr):
        s = (s or "").strip()
        for _ in range(6):
            if "${" not in s:
                return s or None
            s = re.sub(r"\$\{([^}]+)\}", lambda m: pr.get(m.group(1), m.group(0)), s)
            if all(m.group(1) not in pr for m in re.finditer(r"\$\{([^}]+)\}", s)):
                break
        return None if "${" in s else (s or None)

    prov, req = [], []
    for path, i in info.items():
        root, text, pr = i["root"], i["text"], props_of(path)
        g, a = res(i["g"] or i["pg"], pr), res(i["a"], pr)
        if g and a:
            prov.append(("maven", maven_id(g, a)))
        pg, pa = res(i["pg"], pr), res(i["pa"], pr)
        if pg and pa:
            req.append(("maven", "maven", maven_id(pg, pa), path, line_of(text, f"<artifactId>{i['pa']}</artifactId>"),
                        "parent"))
        managed = {id(el) for dm_ in root.iter("dependencyManagement") for el in dm_.iter("dependency")}
        for dep in root.iter("dependency"):
            dg, da = res(dep.findtext("groupId"), pr), res(dep.findtext("artifactId"), pr)
            if not (dg and da):
                continue
            imp = (dep.findtext("scope") or "") == "import"
            detail = "BOM import" if imp else ("managed " if id(dep) in managed else "") + (dep.findtext("version") or "")
            req.append(("maven", "maven", maven_id(dg, da), path,
                        line_of(text, f"<artifactId>{dep.findtext('artifactId')}</artifactId>"), detail.strip()))
        for ap in root.iter("annotationProcessorPaths"):  # compiler plugin annotation processors
            for el in ap.iter("path"):
                pg_, pa_ = res(el.findtext("groupId"), pr), res(el.findtext("artifactId"), pr)
                if pg_ and pa_:
                    req.append(("maven", "maven", maven_id(pg_, pa_), path,
                                line_of(text, f"<artifactId>{el.findtext('artifactId')}</artifactId>"),
                                "annotation processor"))
        for tag in ("plugin", "extension"):
            for pl in root.iter(tag):
                pa_ = res(pl.findtext("artifactId"), pr)
                pg_ = res(pl.findtext("groupId"), pr) or ("org.apache.maven.plugins" if tag == "plugin" else None)
                if pg_ and pa_:
                    req.append(("maven", "maven", maven_id(pg_, pa_), path,
                                line_of(text, f"<artifactId>{pl.findtext('artifactId')}</artifactId>"), f"Maven {tag}"))
        dist = {id(el) for d in root.iter("distributionManagement") for el in d.iter()}
        for tag in ("repository", "pluginRepository", "snapshotRepository"):
            for el in root.iter(tag):
                url = registry_url(el.findtext("url"))
                if url:
                    where = "distributionManagement" if id(el) in dist else tag
                    req.append(("registry", "registry", url, path, line_of(text, el.findtext("url").strip()),
                                f"maven {where}"))
    return prov, req


# ---- Gradle
GRADLE_SCOPES_FOR_GROUP = {"allprojects", "subprojects", "configure", "project"}
GRADLE_CONFIG_CALL = re.compile(
    r"""(?<![\w.])([A-Za-z_]\w*|"[\w-]+")\s*\(?\s*(?:(platform|enforcedPlatform)\s*\(\s*)?"""
    r"""['"]([\w.\-]+):([\w.\-]+)(?::[^'"\s]*)?['"]""")
GRADLE_NOT_CONFIG = {"id", "version", "apply", "println", "print", "uri", "file", "files", "url", "from", "include",
                     "includeBuild", "exclude", "group", "name", "set", "mavenBundle", "module", "library"}
GRADLE_MAP_DEP = re.compile(r"""\bgroup\s*[:=]\s*['"]([\w.\-]+)['"]\s*,\s*name\s*[:=]\s*['"]([\w.\-]+)['"]""")


def gradle_lines(text):
    """[(line number, code without comments, enclosing block names)] for a Gradle script."""
    text = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), text, flags=re.S)
    out, stack = [], []
    for n, raw in enumerate(text.splitlines(), 1):
        code = re.sub(r"(^|\s)//.*$", r"\1", raw)
        out.append((n, code, tuple(stack)))
        bare = re.sub(r"(['\"]).*?\1", '""', code)
        for m in re.finditer(r"[{}]", bare):
            if m.group(0) == "{":
                head = re.findall(r"([A-Za-z_][\w]*)\s*(?:<[^>]*>)?\s*(?:\([^()]*\))?\s*$", bare[:m.start()])
                stack.append(head[-1] if head else "")
            elif stack:
                stack.pop()
    return out


def catalog_entries(text):
    """A version catalog's libraries, plugins and bundles: {accessor: (kind, value, line)}."""
    out, section, pending = {}, None, None
    for n, line in enumerate(text.splitlines(), 1):
        s = line.split("#", 1)[0].strip()
        m = re.match(r"^\[(\w+)\]$", s)
        if m:
            section, pending = m.group(1), None
            continue
        if pending:
            pending[1].append(s)
            if "]" in s:
                names = re.findall(r"['\"]([^'\"]+)['\"]", " ".join(pending[1]))
                out[f"bundles.{pending[0]}"] = ("bundle", names, pending[2])
                pending = None
            continue
        m = re.match(r"^([\w.\-]+)\s*=\s*(.+)$", s)
        if not m or section not in ("libraries", "plugins", "bundles"):
            continue
        key, val = re.sub(r"[-_.]", ".", m.group(1)).lower(), m.group(2)
        if section == "libraries":
            mm = re.match(r"""^['"]([\w.\-]+):([\w.\-]+)(?::[^'"]*)?['"]""", val) \
                or re.search(r"""module\s*=\s*['"]([\w.\-]+):([\w.\-]+)['"]""", val)
            if not mm:
                g, a = re.search(r"""group\s*=\s*['"]([\w.\-]+)['"]""", val), re.search(r"""name\s*=\s*['"]([\w.\-]+)['"]""", val)
                mm = (g.group(1), a.group(1)) if g and a else None
            else:
                mm = (mm.group(1), mm.group(2))
            if mm:
                out[key] = ("library", maven_id(*mm), n)
        elif section == "plugins":
            mm = re.match(r"""^['"]([\w.\-]+)(?::[^'"]*)?['"]""", val) or re.search(r"""id\s*=\s*['"]([\w.\-]+)['"]""", val)
            if mm:
                out[f"plugins.{key}"] = ("plugin", mm.group(1).lower(), n)
        else:
            names = re.findall(r"['\"]([^'\"]+)['\"]", val)
            if "]" in val:
                out[f"bundles.{key}"] = ("bundle", names, n)
            else:
                pending = (key, [val], n)
    return out


def gradle_model(files, ctx):
    """Projects (settings includes, every script directory), their group (gradle.properties, the root's
    allprojects / subprojects block, an applied convention plugin, the project's own script) and
    artifact (archivesName, publication artifactId, else the project name); dependencies as strings,
    map notation or version-catalog accessors; plugin ids applied and provided; composite builds."""
    prov, req = [], []
    scripts = {f: gradle_lines(t) for f, t in files.items() if f.endswith((".gradle", ".gradle.kts"))}
    props = {}
    for f, t in files.items():
        if f.endswith("gradle.properties"):
            kv = dict(re.findall(r"^\s*([\w.]+)\s*[=:]\s*(.*?)\s*$", t, re.M))
            props[os.path.dirname(f)] = {k.lower(): v for k, v in kv.items()}
    # build roots: every directory with a settings script (the repository root counts as one)
    settings = {os.path.dirname(f): f for f in scripts if os.path.basename(f).startswith("settings.gradle")}
    roots = sorted(set(settings) | {""}, key=len, reverse=True)

    def root_of(d):
        return next(r for r in roots if r == "" or d == r or d.startswith(r + "/"))

    catalogs = {}  # (build root, name) -> {accessor: entry}
    for f, t in files.items():
        if f.endswith(".versions.toml"):
            r = root_of(os.path.dirname(os.path.dirname(f)) if os.path.dirname(f).endswith("gradle") else os.path.dirname(f))
            name = os.path.basename(f).split(".", 1)[0]
            catalogs[(r, name)] = {k: v + (f,) for k, v in catalog_entries(t).items()}
    names, includes, projdirs = {}, {}, {}
    child_prefix, renamed = {}, {}  # settings renames: every child ("spring-ldap-" + name), or one project
    for r, sf in settings.items():
        for n, code, _stack in scripts[sf]:
            m = re.search(r"""rootProject\.name\s*=\s*['"]([^'"]+)['"]""", code)
            if m:
                names[r] = m.group(1)
            m = re.match(r"^\s*include\b(.*)$", code)
            if m:
                for pth in re.findall(r"""['"]:?([\w.\-:]+)['"]""", m.group(1)):
                    includes.setdefault(r, []).append(pth.strip(":").replace(":", "/"))
            m = re.search(r"""\b\w+\.name\s*=\s*['"]([\w.\-]+)['"]\s*\+\s*\w+""", code)
            if m:
                child_prefix[r] = m.group(1)
            m = re.search(r"""(?:findProject|project)\(\s*['"]:([\w.\-:]+)['"]\s*\)\.name\s*=\s*['"]([\w.\-]+)['"]""", code)
            if m:
                renamed[(r, m.group(1))] = m.group(2)
            m = re.search(r"""project\(\s*['"]:([\w.\-:]+)['"]\s*\)\.projectDir\s*=\s*(?:file\()?\s*['"]([^'"]+)['"]""", code)
            if m:
                pdir = re.sub(r"^\$\{?rootDir\}?/?|^\$\{?rootProject\.projectDir\}?/?", "", m.group(2)).strip("./")
                if "$" not in pdir:
                    projdirs[(r, m.group(1).replace(":", "/"))] = pdir
            for m in re.finditer(r"""\bincludeBuild\s*\(?\s*['"]([^'"]+)['"]""", code):
                tgt = os.path.normpath(os.path.join(r, m.group(1)))
                if tgt.startswith(".."):
                    sib = tgt.split("/")[tgt.split("/").count("..")] if tgt.strip("./") else ""
                    g = git_ident("../" * 1 + sib, base=ctx.get("git")) if sib else None
                    if g:
                        req.append(("gradle-build", "git", g, sf, n, f"includeBuild {m.group(1)}"))
            m = re.search(r"""create\(\s*['"](\w+)['"]\s*\)\s*\{?.*?from\(\s*['"]([\w.\-]+):([\w.\-]+)""", code)
            if m:
                req.append(("gradle", "maven", maven_id(m.group(2), m.group(3)), sf, n, "published version catalog"))
            m = re.search(r"""\blibrary\(\s*['"]([\w.\-]+)['"]\s*,\s*['"]([\w.\-]+)(?::([\w.\-]+))?['"](?:\s*,\s*['"]([\w.\-]+)['"])?""", code)
            if m:
                art = m.group(3) or m.group(4)
                if art:
                    catalogs.setdefault((r, "libs"), {})[re.sub(r"[-_.]", ".", m.group(1)).lower()] = (
                        "library", maven_id(m.group(2), art), n, sf)
            for m in re.finditer(r"""gitRepository\(\s*(?:uri|java\.net\.URI\.create)\(\s*['"]([^'"]+)['"]""", code):
                g = git_ident(m.group(1))
                if g:
                    req.append(("gradle-build", "git", g, sf, n, "sourceControl gitRepository"))

    # facts per script
    facts = {}  # script -> {"group": [(scope, value)], "artifact": [...], "plugins": [...], "pubs": [...]}
    used = set()  # (root, accessor) referenced by a script
    provided_plugins = set()
    for f, lines in scripts.items():
        r = root_of(os.path.dirname(f))
        cats = {name: cat for (cr, name), cat in catalogs.items() if cr == r}
        fx = facts.setdefault(f, {"group": [], "artifact": [], "plugins": [], "pubs": [], "applies": []})
        for n, code, stack in lines:
            inner = set(stack)
            m = re.match(r"""^\s*(?:project\.)?group\s*=?\s*['"]([^'"$]+)['"]""", code)
            if m and (not stack or inner <= GRADLE_SCOPES_FOR_GROUP):
                fx["group"].append(("all" if inner & {"allprojects"} else "sub" if inner else "own", m.group(1)))
            if m and inner & {"publications", "publishing"}:
                fx["pubs"].append(("group", m.group(1)))
            scope = "all" if "allprojects" in inner else "sub" if "subprojects" in inner else "own"
            for mm in re.finditer(r"""\bapply\s*\(?\s*from\s*[:=]\s*(?:file\()?\s*['"]([^'"]+\.gradle(?:\.kts)?)['"]""", code):
                raw_t = mm.group(1)
                if re.match(r"^\$\{?(?:rootDir|rootProject\.projectDir)\}?/", raw_t):  # the build root
                    base, tgt = r, re.sub(r"^\$\{?(?:rootDir|rootProject\.projectDir)\}?/", "", raw_t)
                else:  # $projectDir/x or a plain relative path: the script's own directory
                    base, tgt = os.path.dirname(f), re.sub(r"^\$\{?projectDir\}?/", "", raw_t)
                if "$" not in tgt and not tgt.startswith("http"):
                    fx["applies"].append((scope, os.path.normpath(os.path.join(base, tgt))))
            for m in re.finditer(r"""\b(?:archivesName\s*(?:\.set\s*\(|=)|archivesBaseName\s*=)\s*['"]([^'"]+)['"]""", code):
                fx["artifact"].append((scope, m.group(1)))
            m = re.match(r"""^\s*artifactId\s*=?\s*['"]([^'"$]+)['"]""", code)
            if m and inner & {"publications", "publishing", "create", "register"}:
                fx["pubs"].append(("artifact", m.group(1)))
            m = re.match(r"""^\s*groupId\s*=?\s*['"]([^'"$]+)['"]""", code)
            if m and inner & {"publications", "publishing", "create", "register"}:
                fx["pubs"].append(("group", m.group(1)))
            m = re.match(r"""^\s*id\s*=?\s*['"]([\w.\-]+)['"]""", code)
            if m and "gradlePlugin" in inner:
                provided_plugins.add(m.group(1).lower())
                prov.append(("gradle-plugin", m.group(1).lower()))
            elif "plugins" in inner or re.match(r"^\s*plugins\s*\{", code):
                for mm in re.finditer(r"""\bid\s*\(?\s*['"]([\w.\-]+)['"]""", code):
                    if "." in mm.group(1):
                        fx["plugins"].append(mm.group(1).lower())
                        req.append(("gradle-plugin", "gradle-plugin", mm.group(1).lower(), f, n, code.strip()[:120]))
            for mm in re.finditer(r"""apply\s*\(?\s*plugin\s*[:=]\s*['"]([\w.\-]+)['"]""", code):
                if "." in mm.group(1):
                    fx["plugins"].append(mm.group(1).lower())
                    req.append(("gradle-plugin", "gradle-plugin", mm.group(1).lower(), f, n, code.strip()[:120]))
            if not stack or "dependencies" in inner or "buildscript" in inner or "constraints" in inner:
                for mm in GRADLE_CONFIG_CALL.finditer(code):
                    if mm.group(1).strip('"') in GRADLE_NOT_CONFIG:
                        continue
                    detail = (mm.group(2) or "") + " " + code.strip()[:120]
                    req.append(("gradle", "maven", maven_id(mm.group(3), mm.group(4)), f, n, detail.strip()))
                for mm in GRADLE_MAP_DEP.finditer(code):
                    req.append(("gradle", "maven", maven_id(mm.group(1), mm.group(2)), f, n, code.strip()[:120]))
            for mm in re.finditer(r"""\buseModule\(\s*['"]([\w.\-]+):([\w.\-]+)""", code):
                # pluginManagement { resolutionStrategy { eachPlugin { useModule("g:a:v") } } }
                req.append(("gradle", "maven", maven_id(mm.group(1), mm.group(2)), f, n, "plugin " + code.strip()[:110]))
            for cname, cat in cats.items():
                refs = [mm.group(1) for mm in re.finditer(rf"\b{cname}\.((?:[A-Za-z_]\w*\.)*[A-Za-z_]\w*)", code)]
                refs += [re.sub(r"[-_.]", ".", mm.group(1)).lower()
                         for mm in re.finditer(r"""\bfindLibrary\(\s*['"]([\w.\-]+)['"]""", code)] if cname == "libs" else []
                for ref in refs:
                    parts = ref.lower().split(".")
                    key = next((".".join(parts[:k]) for k in range(len(parts), 0, -1) if ".".join(parts[:k]) in cat), None)
                    if not key:
                        continue
                    used.add((r, cname, key))
                    kind, val, _, _src = cat[key]
                    members = [x for x in (re.sub(r"[-_.]", ".", b).lower() for b in val) if x in cat] \
                        if kind == "bundle" else []
                    used.update((r, cname, x) for x in members)
                    vals = [cat[x][1] for x in members] if kind == "bundle" else [val]
                    for v in vals:
                        if kind == "plugin":
                            fx["plugins"].append(v)
                            req.append(("gradle-plugin", "gradle-plugin", v, f, n, f"{cname}.{key}"))
                        elif isinstance(v, str):
                            req.append(("gradle", "maven", v, f, n, f"{cname}.{key} " + code.strip()[:100]))
        # a precompiled script plugin (src/main/kotlin/acme.java-conventions.gradle.kts) provides its id
        m = re.search(r"/src/main/(?:kotlin|groovy)/(?:.*/)?([\w.\-]+)\.gradle(?:\.kts)?$", "/" + f)
        if m:
            provided_plugins.add(m.group(1).lower())
            prov.append(("gradle-plugin", m.group(1).lower()))
    # an applied script (apply from: "$rootDir/gradle/versioning.gradle") counts for the script that
    # applies it, with the scope of the apply line: inside allprojects / subprojects its facts take
    # that scope (temporalio/sdk-java sets its group this way)
    for _round in range(2):
        for f, fx in facts.items():
            for scope, tgt in fx.get("applies", []):
                tf = facts.get(tgt)
                if not tf or tgt == f:
                    continue
                for key in ("group", "artifact"):
                    for sc, v in tf[key]:
                        item = (sc if scope == "own" else scope, v)
                        if item not in fx[key]:
                            fx[key].append(item)
                for item in tf["pubs"]:
                    if item not in fx["pubs"]:
                        fx["pubs"].append(item)
    # catalog entries no script read here references: still declared dependencies of the build
    for (r, cname), cat in catalogs.items():
        for key, (kind, val, n, src) in cat.items():
            if (r, cname, key) in used or kind == "bundle":
                continue
            req.append(("gradle-plugin", "gradle-plugin", val, src, n, f"version catalog {cname}.{key}") if kind == "plugin"
                       else ("gradle", "maven", val, src, n, f"version catalog {cname}.{key}"))

    # projects and their coordinates, in Gradle's order: gradle.properties, then the subprojects /
    # allprojects blocks of each ancestor script (root first), then applied convention plugins, then
    # the project's own script. A publication's groupId / artifactId wins for what is published.
    conv = {}  # convention plugin id -> its facts
    for f in scripts:
        m = re.search(r"/src/main/(?:kotlin|groovy)/(?:.*/)?([\w.\-]+)\.gradle(?:\.kts)?$", "/" + f)
        if m:
            conv[m.group(1).lower()] = facts[f]
    projects, dir_name = {}, {}
    # settings that set project.buildFileName (spring-framework, spring-security): a script named
    # <project name>.gradle is that project's build file, wherever it is
    if any("buildFileName" in files[sf] for sf in settings.values()):
        for f in scripts:
            stem = re.sub(r"\.gradle(\.kts)?$", "", os.path.basename(f))
            d = os.path.dirname(f)
            if stem in ("build", "settings") or "/src/main/" in "/" + f or d.split("/")[0] in ("buildSrc", "gradle") \
                    or os.path.basename(d) == "gradle" or f.endswith("gradle.properties"):
                continue
            if not any(os.path.join(d, b) in scripts for b in ("build.gradle", "build.gradle.kts")):
                projects.setdefault(d, root_of(d))
                dir_name[d] = stem
    for r in roots:
        projects[r] = r
        for inc in includes.get(r, []):
            d = projdirs.get((r, inc), inc)
            if d != inc:  # a remapped projectDir keeps the include's project name
                dir_name[os.path.normpath(os.path.join(r, d)) if r else os.path.normpath(d)] = inc.rsplit("/", 1)[-1]
            parts = d.split("/")
            for k in range(1, len(parts) + 1):  # include(":a:b") also makes project :a
                sub = "/".join(parts[:k]) if k < len(parts) else d
                projects.setdefault(os.path.normpath(os.path.join(r, sub)) if r else os.path.normpath(sub), r)
    for f in scripts:
        d = os.path.dirname(f)
        if os.path.basename(f) in ("build.gradle", "build.gradle.kts") and "/src/main/" not in "/" + f:
            projects.setdefault(d, root_of(d))
    # project('spring-rabbit') { ... } blocks in a build's root script declare (and configure) projects
    # that may have no script of their own (spring-amqp, spring-kafka)
    for r in roots:
        rs = next((f for f in (os.path.join(r, "build.gradle"), os.path.join(r, "build.gradle.kts")) if f in scripts), None)
        for _n, code, stack in scripts.get(rs, []):
            m = re.match(r"""^\s*project\s*\(\s*['"]:?([\w.\-:]+)['"]\s*\)\s*\{""", code)
            if m and not stack:
                projects.setdefault(os.path.normpath(os.path.join(r, m.group(1).replace(":", "/"))), r)
    # settings renames
    for d, r in list(projects.items()):
        if d == r:
            continue
        rel = os.path.relpath(d, r) if r else d
        # findProject(":spring-ldap-test-support") names the project after the prefix rename
        new = renamed.get((r, rel.replace("/", ":"))) or renamed.get((r, child_prefix.get(r, "") + os.path.basename(d)))
        if new or r in child_prefix:
            dir_name[d] = new or child_prefix[r] + os.path.basename(d)

    def script_of(d):
        named = [os.path.join(d, f"{dir_name[d]}{ext}") for ext in (".gradle.kts", ".gradle")] if d in dir_name else []
        return next((f for f in [os.path.join(d, "build.gradle.kts"), os.path.join(d, "build.gradle")] + named
                     if f in facts), None)

    def fill(tmpl, d):
        """An archivesName template ("opentelemetry-sdk-${proj.name}") for project d. A name that
        already starts with the template's prefix keeps it (the usual `if (!startsWith(...))`)."""
        name = dir_name.get(d) or (os.path.basename(d) if d else (names.get(d) or ctx.get("name") or ""))
        pat = r"\$\{?(?:project\.|proj\.|it\.)?name\}?"
        pre = re.split(pat, tmpl or "", maxsplit=1)[0]
        if pre and pre != tmpl and name.startswith(pre):
            return name
        v = re.sub(pat, name, tmpl or "")
        return None if not v or "$" in v else v

    empty = {"group": [], "artifact": [], "plugins": [], "pubs": [], "applies": []}
    for d, r in sorted(projects.items()):
        if d.split("/")[0] == "buildSrc" or d == "buildSrc":
            continue
        fx = facts.get(script_of(d), empty)
        chain = [a for a in [r] + ["/".join(d.split("/")[:k]) for k in range(1, d.count("/") + 1)]
                 if a != d and (a == r or a.startswith(r + "/") or r == "")]
        group = next((props[a]["group"] for a in [d] + chain[::-1] if a in props and props[a].get("group")), None)
        art = None
        for a in dict.fromkeys(chain):
            afx = facts.get(script_of(a), empty)
            for sc, v in afx["group"]:
                if sc in ("all", "sub"):
                    group = v
            for sc, v in afx["artifact"]:
                if sc in ("all", "sub"):
                    art = fill(v, d) or art
        for sc, v in facts.get(script_of(r), empty)["group"]:
            if d == r and sc in ("all", "own"):
                group = v
        pub_group = None
        for pid in fx["plugins"]:
            c = conv.get(pid)
            if not c:
                continue
            group = next((v for sc, v in c["group"] if sc == "own"), group)
            pub_group = dict(c["pubs"]).get("group", pub_group)
            if not art:
                art = next((fill(v, d) for sc, v in c["artifact"] if sc == "own" and fill(v, d)), None)
        own_group = [v for sc, v in fx["group"] if sc == "own"]
        if own_group and d != r:
            group = own_group[-1]
        if not group and d != r:
            # last resort: the root project's own group, which convention plugins usually copy to
            # every project (spring-security: project.group = rootProject.group)
            group = next((v for sc, v in facts.get(script_of(r), empty)["group"] if sc in ("own", "all")), None)
        own_art = [fill(v, d) for sc, v in fx["artifact"] if sc == "own" and fill(v, d)]
        art = (own_art[-1] if own_art else None) or art or props.get(d, {}).get("archivesbasename") \
            or (names.get(r) or ctx.get("name") if d == r else dir_name.get(d) or os.path.basename(d))
        pubs = dict(fx["pubs"])
        g = pubs.get("group") or pub_group or group
        if g and art:
            prov.append(("maven", maven_id(g, art)))
        for k, v in fx["pubs"]:
            if k == "artifact" and g:
                prov.append(("maven", maven_id(g, v)))
    return prov, req


# ---- sbt
SBT_DEP = re.compile(r'"([\w.\-]+)"\s*(%%%|%%|%)\s*"([\w.\-]+)"')


def sbt_model(files, ctx):
    """organization + each project name provided; `"g" %% "a" % v` dependencies and sbt plugins;
    RootProject / ProjectRef URIs to other repositories."""
    prov, req, orgs, names = [], [], [], []
    for f, t in files.items():
        for n, line in enumerate(t.splitlines(), 1):
            code = re.sub(r"(^|\s)//.*$", r"\1", line)
            m = re.search(r"""\borganization\s*(?:in\s+ThisBuild\s*)?:=\s*"([^"$]+)\"""", code)
            if m:
                orgs.append(m.group(1))
            for mm in re.finditer(r"""\bname\s*:=\s*"([^"$]+)\"""", code):
                names.append(mm.group(1))
            for mm in re.finditer(r"""\blazy\s+val\s+(\w+)\s*=\s*\(?\s*(?:project\b|Project\()""", code):
                if mm.group(1) != "root":
                    names.append(re.sub(r"(?<!^)(?=[A-Z])", "-", mm.group(1)).lower())
            for mm in SBT_DEP.finditer(code):
                kind = "sbt plugin" if "addSbtPlugin" in code else mm.group(2)
                req.append(("sbt", "maven", maven_id(mm.group(1), mm.group(3)), f, n, f"{kind} {code.strip()[:100]}"))
            for mm in re.finditer(r"""\b(?:RootProject|ProjectRef)\s*\(\s*uri\(\s*"([^"]+)"\s*\)""", code):
                g = git_ident(mm.group(1))
                if g:
                    req.append(("sbt", "git", g, f, n, code.strip()[:120]))
    for o in dict.fromkeys(orgs):
        for nm in dict.fromkeys(names):
            prov.append(("maven", maven_id(o, nm)))
    return prov, req


# ---- Clojure
def x_deps_edn(path, text, ctx):
    req = []
    for m in re.finditer(r"([\w.\-]+(?:/[\w.\-]+)?)\s*\{([^{}]*)\}", text):
        lib, body = m.group(1), m.group(2)
        n = text.count("\n", 0, m.start()) + 1
        url = re.search(r':git/url\s+"([^"]+)"', body)
        if url or ":git/sha" in body or ":git/tag" in body:
            g = git_ident(url.group(1)) if url else None
            if not g:  # tools.deps infers io.github.ORG/REPO -> github.com/ORG/REPO
                mm = re.match(r"^(?:io|com)\.(github|gitlab)\.([\w\-]+)/([\w.\-]+)$", lib)
                g = norm_path(f"{mm.group(1)}.com/{mm.group(2)}/{mm.group(3)}") if mm else None
            if g:
                req.append(("clojure", "git", g, n, f"{lib} {body.strip()[:80]}"))
        elif ":mvn/version" in body:
            grp, _, art = lib.partition("/")
            req.append(("clojure", "maven", maven_id(grp, art or grp), n, body.strip()[:80]))
    return [], req


def x_project_clj(path, text, ctx):
    prov, req = [], []
    m = re.search(r"\(defproject\s+([\w.\-]+(?:/[\w.\-]+)?)\s", text)
    if m:
        grp, _, art = m.group(1).partition("/")
        prov.append(("maven", maven_id(grp, art or grp)))
    for mm in re.finditer(r"\[([\w.\-]+(?:/[\w.\-]+)?)\s+\"[^\"]+\"", text[m.end() if m else 0:]):
        grp, _, art = mm.group(1).partition("/")
        off = (m.end() if m else 0) + mm.start()
        req.append(("clojure", "maven", maven_id(grp, art or grp), text.count("\n", 0, off) + 1, mm.group(0)[:80]))
    return prov, req


# ---- .NET
def nuget_id(name):
    return (name or "").strip().lower()


def x_msbuild(path, text, ctx):
    """*.csproj / *.fsproj / *.vbproj and Directory.*.props / .targets: PackageReference and
    GlobalPackageReference required, PackageId (else AssemblyName, else the file name) provided,
    a ProjectReference that leaves the repository required as the sibling repository."""
    try:
        root = _strip_ns(_parse_xml(text))
    except ET.ParseError:
        return [], []
    prov, req = [], []
    b = os.path.basename(path)
    if not b.startswith("Directory."):
        pid = root.findtext(".//PackageId") or root.findtext(".//AssemblyName") or os.path.splitext(b)[0]
        if pid and "$(" not in pid:
            prov.append(("nuget", nuget_id(pid)))
    for tag in ("PackageReference", "GlobalPackageReference"):
        for el in root.iter(tag):
            name = el.get("Include")
            if name and "$(" not in name:
                ver = el.get("Version") or el.findtext("Version") or ""
                req.append(("nuget", "nuget", nuget_id(name), line_of(text, f'"{name}"'), f"{tag} {ver}".strip()))
    for el in root.iter("ProjectReference"):
        inc = (el.get("Include") or "").replace("\\", "/")
        tgt = os.path.normpath(os.path.join(os.path.dirname(path), inc))
        if tgt.startswith("../"):
            sib = [x for x in tgt.split("/") if x != ".."][0]
            g = git_ident(f"../{sib}", base=ctx.get("git"))
            if g:
                req.append(("dotnet-project", "git", g, line_of(text, el.get("Include")), f"ProjectReference {inc}"))
    return prov, req


def x_packages_config(path, text, ctx):
    req = []
    for m in re.finditer(r"""<package\s[^>]*\bid\s*=\s*["']([^"']+)["']""", text):
        req.append(("nuget", "nuget", nuget_id(m.group(1)), text.count("\n", 0, m.start()) + 1, "packages.config"))
    return [], req


def x_paket(path, text, ctx):
    """paket.dependencies (nuget / github / git / source lines) and paket.references (package names)."""
    req = []
    refs = os.path.basename(path).lower().startswith("paket.references")
    for n, line in enumerate(text.splitlines(), 1):
        s = line.strip()  # comments start a line (// or #); a URL carries // of its own
        parts = s.split()
        if not parts or parts[0].startswith(("#", "//")):
            continue
        if refs:
            if parts[0] not in ("group", "File:") and re.match(r"^[\w.\-]+$", parts[0]):
                req.append(("nuget", "nuget", nuget_id(parts[0]), n, "paket.references"))
        elif parts[0] == "nuget" and len(parts) > 1:
            req.append(("nuget", "nuget", nuget_id(parts[1]), n, s[:100]))
        elif parts[0] in ("github", "gist") and len(parts) > 1:
            g = git_ident(f"github.com/{parts[1].split(':', 1)[0]}") if parts[0] == "github" else None
            if g:
                req.append(("paket", "git", "/".join(g.split("/")[:3]), n, s[:100]))
        elif parts[0] == "git" and len(parts) > 1:
            g = git_ident(parts[1])
            if g:
                req.append(("paket", "git", g, n, s[:100]))
        elif parts[0] == "source" and len(parts) > 1:
            u = registry_url(parts[1])
            if u:
                req.append(("registry", "registry", u, n, "paket source"))
    return [], req


def x_nuget_config(path, text, ctx):
    req = []
    for m in re.finditer(r"""<add\s[^>]*\bvalue\s*=\s*["']([^"']+)["']""", text):
        u = registry_url(m.group(1))
        if u:
            req.append(("registry", "registry", u, text.count("\n", 0, m.start()) + 1, "nuget packageSource"))
    return [], req


# ---- C, C++, Rust, Swift, Bazel and others ----------------------------------------
def archive_repo(url):
    """A source archive URL on a code host -> the repository it is cut from (host/org/repo), else
    None: github.com/O/R/archive/..., /releases/download/..., codeload.github.com/O/R/...,
    GitLab .../-/archive/..., Gitea / Forgejo O/R/archive/..."""
    u = (url or "").strip().strip("'\"")
    m = re.match(r"^[a-z]+://(?:[^@/]+@)?([^/]+)/(.+?)/-/archive/", u, re.I)  # GitLab, any group depth
    if m:
        return norm_path(f"{m.group(1).split(':')[0]}/{m.group(2)}")
    m = re.match(r"^[a-z]+://codeload\.github\.com/([^/]+)/([^/]+)/", u, re.I)
    if m:
        return norm_path(f"github.com/{m.group(1)}/{m.group(2)}")
    m = re.match(r"^[a-z]+://(?:[^@/]+@)?([^/]+)/([^/]+)/([^/]+)/(?:archive|releases/download)/", u, re.I)
    if m:
        return norm_path(f"{m.group(1).split(':')[0]}/{m.group(2)}/{m.group(3)}")
    return None


def source_ident(url, base=None):
    """A git URL or a source archive URL -> repository identity."""
    return archive_repo(url) or git_ident(url, base=base)


def _ln(text, pos):
    return text.count("\n", 0, pos) + 1


def _strip_hash_comments(text):
    """Drop # comments (CMake, Starlark, TOML-ish) outside quotes, keeping line breaks."""
    out = []
    for line in text.splitlines():
        q, cut = None, len(line)
        for i, ch in enumerate(line):
            if q:
                q = None if ch == q else q
            elif ch in "\"'":
                q = ch
            elif ch == "#":
                cut = i
                break
        out.append(line[:cut])
    return "\n".join(out)


# ---- CMake
CMAKE_FETCH = re.compile(r"\b(FetchContent_Declare|ExternalProject_Add|CPMAddPackage|CPMDeclarePackage)\s*\(([^)]*)\)",
                         re.I | re.S)


def x_cmake(path, text, ctx):
    """CMakeLists.txt / *.cmake: FetchContent_Declare, ExternalProject_Add and CPM sources (git or a
    source archive; cmake-fetch); find_package(X) as `cmake` x; project(X) and XConfig.cmake files
    provide `cmake` x."""
    prov, req = [], []
    code = _strip_hash_comments(text)
    var = {m.group(1): m.group(2) for m in re.finditer(r"\bset\s*\(\s*(\w+)\s+\"?([^\s\")]+)\"?", code, re.I)}

    def expand(v):
        v = re.sub(r"\$\{(\w+)\}", lambda m: var.get(m.group(1), m.group(0)), v.strip().strip('"'))
        return None if "${" in v else v
    for m in CMAKE_FETCH.finditer(code):
        body, n = m.group(2), _ln(code, m.start())
        args = re.findall(r'"[^"]*"|\S+', body)
        url = None
        for k in ("GIT_REPOSITORY", "URL", "GITHUB_REPOSITORY", "GITLAB_REPOSITORY"):
            if k in args and args.index(k) + 1 < len(args):
                raw_arg = args[args.index(k) + 1]
                # cite the line that holds the source, not the opening line of a multi-line call
                n = _ln(code, m.start(2) + body.find(raw_arg, body.find(k)))
                url = expand(raw_arg)
                if url and k == "GITHUB_REPOSITORY":
                    url = f"github.com/{url}"
                elif url and k == "GITLAB_REPOSITORY":
                    url = f"gitlab.com/{url}"
                break
        if not url and args and m.group(1).lower().startswith("cpm"):
            short = re.match(r'^"?(gh|gl|bb):([\w.\-]+/[\w.\-]+)', args[0])  # "gh:fmtlib/fmt@10.0.0"
            if short:
                host = {"gh": "github.com", "gl": "gitlab.com", "bb": "bitbucket.org"}[short.group(1)]
                url = f"{host}/{short.group(2)}"
        g = source_ident(url) if url else None
        if g:
            req.append(("cmake-fetch", "git", g, n, f"{m.group(1)} {url}"[:120]))
    for m in re.finditer(r"\bfind_package\s*\(\s*([\w.\-+]+)", code, re.I):
        req.append(("cmake", "cmake", m.group(1).lower(), _ln(code, m.start()), m.group(0)[:80]))
    if os.path.basename(path) == "CMakeLists.txt":
        m = re.search(r"\bproject\s*\(\s*([\w.\-+]+)", code, re.I)
        if m:
            prov.append(("cmake", m.group(1).lower()))
    m = re.match(r"^([\w.\-+]+?)(?:Config|-config)\.cmake(?:\.in)?$", os.path.basename(path))
    if m:
        prov.append(("cmake", m.group(1).lower()))
    for m in re.finditer(r"\binstall\s*\(\s*EXPORT\s+([\w.\-+]+?)(?:Targets|-targets)?\b", code):
        prov.append(("cmake", m.group(1).lower()))
    return prov, req


# ---- Conan, vcpkg, Meson
def x_conan(path, text, ctx):
    """conanfile.txt [requires] / [tool_requires], conanfile.py requires / self.requires(); name provided."""
    prov, req = [], []
    if path.endswith(".txt"):
        sect = ""
        for n, line in enumerate(text.splitlines(), 1):
            s = line.split("#", 1)[0].strip()
            if s.startswith("["):
                sect = s.strip("[]")
            elif s and sect in ("requires", "tool_requires", "build_requires", "test_requires"):
                req.append(("conan", "conan", s.split("/", 1)[0].lower(), n, s[:80]))
        return prov, req
    code = _strip_hash_comments(text)
    m = re.search(r"^\s*name\s*=\s*['\"]([\w.\-+]+)['\"]", code, re.M)
    if m:
        prov.append(("conan", m.group(1).lower()))
    for m in re.finditer(r"""\b(?:requires|tool_requires|build_requires|test_requires)\s*(?:=|\()\s*([^\n)]*)""", code):
        for ref in re.findall(r"""['"]([\w.\-+]+)/[^'"]*['"]""", m.group(1)):
            req.append(("conan", "conan", ref.lower(), _ln(code, m.start()), m.group(0).strip()[:80]))
    return prov, req


def x_vcpkg(path, text, ctx):
    """vcpkg.json dependencies (name provided); vcpkg-configuration.json git registries."""
    try:
        d = json.loads(text)
    except ValueError:
        return [], []
    prov, req = [], []
    if os.path.basename(path) == "vcpkg.json":
        if d.get("name"):
            prov.append(("vcpkg", str(d["name"]).lower()))
        for dep in d.get("dependencies") or []:
            name = dep if isinstance(dep, str) else (dep.get("name") if isinstance(dep, dict) else None)
            if name:
                req.append(("vcpkg", "vcpkg", name.lower(), line_of(text, f'"{name}"'), "vcpkg dependency"))
        return prov, req
    regs = list(d.get("registries") or []) + ([d["default-registry"]] if isinstance(d.get("default-registry"), dict) else [])
    for r in regs:
        if not isinstance(r, dict):
            continue
        loc = r.get("repository") or r.get("location") or ""
        if r.get("kind") == "git":
            g = git_ident(loc)
            if g:
                req.append(("vcpkg", "git", g, line_of(text, loc), f"vcpkg git registry for {', '.join(r.get('packages') or [])}"[:120]))
        elif r.get("kind") == "artifact" and registry_url(loc):
            req.append(("registry", "registry", registry_url(loc), line_of(text, loc), "vcpkg artifact registry"))
    return prov, req


def x_meson_wrap(path, text, ctx):
    """subprojects/*.wrap: [wrap-git] url, [wrap-file] source_url on a code host."""
    req = []
    for m in re.finditer(r"^[ \t]*(url|source_url)\s*=\s*(\S+)", text, re.M):
        g = source_ident(m.group(2)) if m.group(1) == "source_url" else git_ident(m.group(2))
        if g:
            req.append(("meson", "git", g, _ln(text, m.start()), m.group(2)[:120]))
    return [], req


# ---- Rust
def crate_name(name):
    """crates.io treats - and _ in a crate name as the same character."""
    return (name or "").strip().lower().replace("_", "-")


def toml_tables(text):
    """A forgiving line-based TOML reader for Cargo.toml: [(table, key, value text, line)], with
    [dependencies.serde] sub-table keys reported under table "dependencies" and key "serde"."""
    out, table = [], ""
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        raw = lines[i]
        s = raw.split(" #", 1)[0].strip() if not raw.strip().startswith("#") else ""
        n = i + 1
        i += 1
        if not s:
            continue
        m = re.match(r"^\[\[?\s*([^\]]+?)\s*\]\]?$", s)
        if m:
            table = m.group(1).replace('"', "").replace("'", "")
            continue
        m = re.match(r"""^(["']?)([\w.\-]+)\1\s*=\s*(.*)$""", s)
        if not m:
            continue
        val = m.group(3)
        while val.count("{") > val.count("}") or val.count("[") > val.count("]"):
            if i >= len(lines):
                break
            val += " " + lines[i].split(" #", 1)[0].strip()
            i += 1
        out.append((table, m.group(2), val, n))
    return out


CARGO_DEP_TABLE = re.compile(r"^(?:workspace\.)?(?:target\.[^.]+(?:\.[^.]+)*\.)?(dependencies|dev-dependencies|build-dependencies)$")


def x_cargo(path, text, ctx):
    """Cargo.toml: [package] name provided as `crates`; each dependency (all sections, target
    tables, workspace.dependencies, [dependencies.x] tables, `package =` renames) required as
    `crates`, a `git =` source as `git`, a `path =` that leaves the repository as the sibling
    repository; [patch.*] git sources."""
    prov, req = [], []
    rows = toml_tables(text)
    sub = {}  # [dependencies.x] tables: (section, crate) -> {key: value}
    for table, key, val, n in rows:
        if table == "package" and key == "name":
            prov.append(("crates", crate_name(val.strip("\"'"))))
        m = re.match(r"^(.*(?:dependencies))\.([\w\-]+)$", table)
        if m and CARGO_DEP_TABLE.match(m.group(1)):
            sub.setdefault((m.group(1), m.group(2)), {"_line": n})[key] = val.strip()

    def dep(name, spec, n, section):
        git = re.search(r"""\bgit\s*=\s*["']([^"']+)["']""", spec)
        pth = re.search(r"""\bpath\s*=\s*["']([^"']+)["']""", spec)
        pkg = re.search(r"""\bpackage\s*=\s*["']([^"']+)["']""", spec)
        reg = re.search(r"""\bregistry\s*=\s*["']([^"']+)["']""", spec)
        real = crate_name(pkg.group(1) if pkg else name)
        if git:
            g = git_ident(git.group(1))
            if g:
                req.append(("cargo", "git", g, n, f"{section} {name} git {git.group(1)}"[:120]))
        if pth:
            tgt = os.path.normpath(os.path.join(os.path.dirname(path), pth.group(1)))
            if tgt.startswith("../"):
                sib = [x for x in tgt.split("/") if x != ".."][0]
                g = git_ident(f"../{sib}", base=ctx.get("git"))
                if g:
                    req.append(("cargo", "git", g, n, f"{section} {name} path {pth.group(1)}"[:120]))
            return  # a path dependency inside the repository is the repository itself
        if not git:
            req.append(("cargo", "crates", real, n, f"{section} {spec[:60]}" + (f" registry {reg.group(1)}" if reg else "")))
    for table, key, val, n in rows:
        m = CARGO_DEP_TABLE.match(table)
        if m:
            dep(key, val, n, m.group(1))
        elif table.startswith("patch."):
            g = re.search(r"""\bgit\s*=\s*["']([^"']+)["']""", val)
            if g and git_ident(g.group(1)):
                req.append(("cargo", "git", git_ident(g.group(1)), n, f"[{table}] {key}"))
    for (section, name), kv in sub.items():
        dep(name, " ".join(f"{k} = {v}" for k, v in kv.items() if k != "_line"), kv["_line"], section)
    return prov, req


def x_cargo_config(path, text, ctx):
    req = []
    for table, key, val, n in toml_tables(text):
        if table.startswith("registries.") and key == "index":
            u = registry_url(val.strip("\"'").removeprefix("sparse+"))
            if u:
                req.append(("registry", "registry", u, n, f"cargo registry {table.split('.', 1)[1]}"))
    return [], req


# ---- Swift and Apple
def x_swift_package(path, text, ctx):
    req = []
    for m in re.finditer(r"""\.package\s*\(\s*(?:name:\s*"[^"]*"\s*,\s*)?(url|path):\s*"([^"]+)\"""", text):
        kind, v = m.group(1), m.group(2)
        if kind == "url":
            g = git_ident(v)
        else:
            tgt = os.path.normpath(os.path.join(os.path.dirname(path), v))
            g = git_ident(f"../{[x for x in tgt.split('/') if x != '..'][0]}", base=ctx.get("git")) \
                if tgt.startswith("../") else None
        if g:
            req.append(("swiftpm", "git", g, _ln(text, m.start(2)), m.group(0)[:120]))
    return [], req


def x_podfile(path, text, ctx):
    """Podfile pods (`cocoapods` name, `:git =>` as git); *.podspec name provided."""
    prov, req = [], []
    if path.endswith(".podspec"):
        m = re.search(r"""\.name\s*=\s*['"]([\w.\-+]+)['"]""", text)
        if m:
            prov.append(("cocoapods", m.group(1).lower()))
        return prov, req
    for m in re.finditer(r"""^[ \t]*pod\s+['"]([\w.\-+/]+)['"]([^\n]*)""", text, re.M):
        n, rest = _ln(text, m.start()), m.group(2)
        g = re.search(r""":git\s*=>\s*['"]([^'"]+)['"]|git:\s*['"]([^'"]+)['"]""", rest)
        if g:
            gi = git_ident(g.group(1) or g.group(2))
            if gi:
                req.append(("cocoapods", "git", gi, n, m.group(0).strip()[:120]))
        else:
            req.append(("cocoapods", "cocoapods", m.group(1).split("/", 1)[0].lower(), n, m.group(0).strip()[:120]))
    return prov, req


def x_cartfile(path, text, ctx):
    req = []
    for m in re.finditer(r"""^[ \t]*(github|git)\s+"([^"]+)\"""", text, re.M):
        g = git_ident(f"github.com/{m.group(2)}") if m.group(1) == "github" and "://" not in m.group(2) else git_ident(m.group(2))
        if g:
            req.append(("carthage", "git", g, _ln(text, m.start()), m.group(0).strip()[:120]))
    return [], req


# ---- Bazel
def _starlark_calls(code, names):
    """(function, {kwarg: value}, offset) for each call of these functions: string and list kwargs."""
    for m in re.finditer(rf"\b({'|'.join(names)})\s*\(", code):
        depth, i = 1, m.end()
        while i < len(code) and depth:
            depth += {"(": 1, ")": -1}.get(code[i], 0)
            i += 1
        body = code[m.end():i - 1]
        kw = {}
        for k in re.finditer(r"\b(\w+)\s*=\s*(\"[^\"]*\"|'[^']*'|\[[^\]]*\])", body):
            v = k.group(2)
            kw[k.group(1)] = re.findall(r"[\"']([^\"']*)[\"']", v) if v.startswith("[") else v[1:-1]
        yield m.group(1), kw, m.start()


def x_bazel(path, text, ctx):
    """MODULE.bazel: module(name) provided, bazel_dep required as `bazel`, git_override /
    archive_override sources; WORKSPACE and *deps*.bzl: git_repository / new_git_repository remote,
    http_archive urls on a code host; workspace(name) provided."""
    if re.search(r"(^|/)modules/[^/]+/[^/]+/MODULE\.bazel$", path):
        return [], []  # a registry entry (bazel-central-registry layout): another module's copy
    prov, req = [], []
    code = _strip_hash_comments(text)
    calls = ("module", "bazel_dep", "git_override", "archive_override", "workspace", "git_repository",
             "new_git_repository", "http_archive")
    for fn, kw, off in _starlark_calls(code, calls):
        n = _ln(code, off)
        if fn in ("module", "workspace") and isinstance(kw.get("name"), str):
            prov.append(("bazel", kw["name"].lower()))
        elif fn == "bazel_dep" and isinstance(kw.get("name"), str):
            req.append(("bazel", "bazel", kw["name"].lower(), n, f"bazel_dep {kw.get('version', '')}".strip()))
        elif fn in ("git_override", "git_repository", "new_git_repository") and isinstance(kw.get("remote"), str):
            g = git_ident(kw["remote"])
            if g:
                req.append(("bazel", "git", g, n, f"{fn} {kw.get('module_name') or kw.get('name') or ''}".strip()))
        elif fn in ("archive_override", "http_archive"):
            urls = kw.get("urls") or ([kw["url"]] if isinstance(kw.get("url"), str) else [])
            g = next((archive_repo(u) for u in urls if archive_repo(u)), None)
            if g:
                req.append(("bazel", "git", g, n, f"{fn} {kw.get('module_name') or kw.get('name') or ''}".strip()))
    return prov, req


# ---- Haskell, Zig, Elixir, Erlang
def x_other_git_deps(path, text, ctx):
    """cabal.project source-repository-package, build.zig.zon urls, mix.exs git / github deps,
    rebar.config git deps."""
    req, b = [], os.path.basename(path)
    if b.startswith("cabal.project"):
        for m in re.finditer(r"^[ \t]*location:\s*(\S+)", text, re.M):
            g = git_ident(m.group(1))
            if g:
                req.append(("cabal", "git", g, _ln(text, m.start()), m.group(0).strip()[:120]))
    elif b == "build.zig.zon":
        for m in re.finditer(r'\.url\s*=\s*"([^"]+)"', text):
            u = re.sub(r"^git\+", "", m.group(1)).split("#", 1)[0]
            g = archive_repo(u) or git_ident(u)
            if g:
                req.append(("zig", "git", g, _ln(text, m.start()), m.group(0)[:120]))
    elif b == "mix.exs":
        for m in re.finditer(r"""\{\s*:(\w+)\s*,([^{}]*)\}""", text):
            body, n = m.group(2), _ln(text, m.start())
            gm = re.search(r"""\b(git|github):\s*"([^"]+)\"""", body)
            pm = re.search(r"""\bpath:\s*"([^"]+)\"""", body)
            if gm:
                g = git_ident(gm.group(2) if gm.group(1) == "git" else f"github.com/{gm.group(2)}")
                if g:
                    req.append(("mix", "git", g, n, m.group(0)[:120]))
            elif pm:
                sib = sibling_repo(path, pm.group(1), ctx)
                if sib:
                    req.append(("mix", "git", sib, n, m.group(0)[:120]))
            elif "in_umbrella" not in body:  # a Hex package (organization: for a private one)
                req.append(("mix", "hex", m.group(1).lower(), n, m.group(0)[:120]))
        m = re.search(r"\bapp:\s*:(\w+)", text)
        if m:
            return [("hex", m.group(1).lower())], req
    elif b == "rebar.config":
        for m in re.finditer(r"""\{\s*(\w+)\s*,\s*(?:"[^"]*"\s*,\s*)?\{\s*git\s*,\s*"([^"]+)\"""", text):
            g = git_ident(m.group(2))
            if g:
                req.append(("rebar", "git", g, _ln(text, m.start()), m.group(0)[:120]))
    return [], req


def yaml_list_of_maps(text, key):
    """Items of a top-level `key:` list of maps, line-based: [(line, {k: v})]. Enough for
    Chart.yaml dependencies; not a YAML parser."""
    items, inside, cur, ind = [], False, None, None
    for i, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if re.match(rf"^{key}\s*:", line):
            inside = True
            continue
        if inside and re.match(r"^\S", line):
            break
        if not inside:
            continue
        m = re.match(r"^(\s*)-\s+(\w[\w-]*)\s*:\s*(.*)$", line)
        if m:
            cur = {m.group(2): m.group(3).strip().strip("'\"")}
            ind = len(m.group(1))
            items.append((i, cur))
            continue
        m = re.match(r"^(\s*)(\w[\w-]*)\s*:\s*(.*)$", line)
        if m and cur is not None and len(m.group(1)) > (ind or 0):
            cur[m.group(2)] = m.group(3).strip().strip("'\"")
    return items


def x_chart(path, text, ctx):
    prov, req = [], []
    m = re.search(r"^name\s*:\s*['\"]?([\w.\-]+)", text, re.M)
    if m:
        prov.append(("helm", m.group(1).lower()))
    for ln, item in yaml_list_of_maps(text, "dependencies"):
        name, repo = item.get("name"), item.get("repository", "")
        if name and not repo.startswith("file://"):
            if not foreign_chart_repo(repo, ctx):  # redis-ha from dandydeveloper.github.io is not argo-cd's copy
                req.append(("helm", "helm", name.lower(), ln, repo))
            g = git_ident(repo) if repo.startswith("oci://") else None
            if g:  # the chart's own OCI path: oci://ghcr.io/acme/charts + web
                req.append(("helm", "image", f"{g.split('/', 1)[1]}/{name.lower()}", ln, f"{repo.rstrip('/')}/{name}"))
    return prov, req


TF_SOURCE = re.compile(r'^\s*source\s*=\s*"([^"]+)"')


def x_terraform(path, text, ctx):
    """Module sources; container images (literal strings) in Cloud Run, ECS task definitions and
    kubernetes_* workloads; helm_release chart + repository."""
    req, in_module, res, helm = [], False, None, None

    def flush():
        if helm and "chart" in helm:
            n, chart = helm["chart"]
            req.extend(chart_reqs("terraform-helm", chart, (helm.get("repository") or (0, ""))[1], n, ctx))

    for i, line in enumerate(text.splitlines(), 1):
        if re.match(r"^\S", line):  # a top-level statement or a block's closing brace
            flush()
            m = TF_IMAGE_RES.match(line)
            res = m.group(1) if m else None
            helm = {} if re.match(r'^resource\s+"helm_release"', line) else None
        if res:
            m = re.match(r'^\s*"?image"?\s*[=:]\s*"([^"]+)"', line)
            if m and "${" not in m.group(1) and (img := image_ref(m.group(1))):
                req.append(("terraform-image", "image", img, i, m.group(1)))
        elif helm is not None:
            m = re.match(r'^\s*(chart|repository)\s*=\s*"([^"$]+)"', line)
            if m:
                helm[m.group(1)] = (i, m.group(2))
        if re.match(r'^\s*module\s+"', line):
            in_module = True
        elif re.match(r"^\S", line) and not line.startswith("}"):
            in_module = False
        m = TF_SOURCE.match(line)
        if not (m and in_module):
            continue
        src = m.group(1)
        if src.startswith(("./", "../")):
            continue
        parts = src.split("//", 1)[0].split("?", 1)[0].split("/")
        if re.match(r"^(git::|git@|https?://|ssh://|github\.com/|bitbucket\.org/)", src) or src.endswith(".git"):
            g = git_ident(src)
            if g:
                req.append(("terraform", "git", g, i, src))
        elif len(parts) == 3 and "." not in parts[0]:
            req.append(("terraform", "tfreg", "/".join(parts).lower(), i, src))
        elif len(parts) == 4 and "." in parts[0]:
            req.append(("terraform", "tfreg", "/".join(parts[1:]).lower(), i, src))  # private registry host
        elif len(parts) >= 3 and "." in parts[0]:
            g = git_ident(src)
            if g:
                req.append(("terraform", "git", g, i, src))
    flush()
    return [], req


def tf_provides(repo):
    """terraform-<provider>-<name> -> tfreg:<owner>/<name>/<provider> (the registry convention)."""
    m = re.match(r"^terraform-([a-z0-9]+)-(.+)$", repo["name"].lower())
    if not m:
        return []
    owner = repo["path"].lower().split("/")[-2] if "/" in repo["path"] else ""
    return [("tfreg", f"{owner}/{m.group(2)}/{m.group(1)}")]


# ------------------------------------------------------------- deployment and test environments
# (dm-deploy-environments) Kubernetes manifests, Helm values, helmfile, Kustomize, Argo CD, Flux,
# Terraform and jsonnet-bundler. Images keep their registry host in the detail; they match a
# repository by image path only (the edge's quality says so) until dm-registries-static maps
# registries to the repositories that publish to them.

def yaml_docs(text):
    """[(line offset, document text)] of a multi-document YAML file (split at `---` lines)."""
    docs, cur, start = [], [], 0
    for i, line in enumerate(text.splitlines()):
        if re.match(r"^---(\s|$)", line):
            if cur:
                docs.append((start, "\n".join(cur)))
            cur, start = [], i + 1
        else:
            cur.append(line)
    if cur:
        docs.append((start, "\n".join(cur)))
    return docs


def yaml_maps(rows):
    """{parent key path: {key: (line, value)}} of yaml_walk rows: the keys of each mapping together."""
    maps = {}
    for n, kp, v in rows:
        if kp:
            maps.setdefault(kp[:-1], {}).setdefault(kp[-1], (n, v))
    return maps


def oci_path(url):
    """oci://ghcr.io/acme/charts/web -> the image path acme/charts/web (registry host dropped)."""
    u = (url or "").strip().strip("'\"")
    if "$" in u or "{{" in u:
        return None
    return image_path(re.sub(r"^oci://", "", u).rstrip("/")) if u else None


# Chart repositories that publish only public charts: a chart from one is never an org repository's,
# even when an org repository carries a copy of the chart under the same name.
PUBLIC_CHART_HOSTS = {"charts.bitnami.com", "charts.jetstack.io", "helm.releases.hashicorp.com", "charts.helm.sh",
                      "registry-1.docker.io", "docker.io", "artifacthub.io", "charts.min.io", "helm.elastic.co",
                      "helm.datadoghq.com", "helm.cilium.io", "helm.traefik.io", "aws.github.io"}


def foreign_chart_repo(repo, ctx):
    """True when a chart repository belongs to another owner: another owner's GitHub Pages site
    (https://stefanprodan.github.io/podinfo), an OCI path under another owner
    (oci://ghcr.io/stefanprodan/charts), or a public chart host. flagger carries a test copy of the
    podinfo chart, so a podinfo chart from stefanprodan's repository must not match flagger."""
    if not repo or not ctx:
        return False
    org = ctx["path"].split("/", 1)[0].lower()
    u = re.sub(r"^[a-z]+://", "", repo.strip().lower()).rstrip("/")
    host, _, rest = u.partition("/")
    host = host.split(":", 1)[0]
    m = re.match(r"^([\w-]+)\.github\.io$", host)
    if m:
        return m.group(1) != org
    if host in PUBLIC_CHART_HOSTS:
        return True
    if repo.lower().startswith("oci://") or ("://" not in repo and rest):
        owner = rest.split("/", 1)[0]
        return bool(owner) and host != ctx.get("host") and owner != org
    return False


def chart_reqs(via, chart, repo, line, ctx=None):
    """A Helm chart by name (helm:<name>) from a repository URL, plus its OCI path when the chart is
    in an OCI registry (oci://..., or Argo CD's scheme-less registry/path form). A chart from another
    owner's repository (foreign_chart_repo) gives only its OCI path, never a name to match."""
    chart, repo = (chart or "").strip().strip("'\""), (repo or "").strip().strip("'\"")
    if not chart or "$" in chart or "{{" in chart or chart.startswith((".", "/")):
        return []
    name = chart.rstrip("/").rsplit("/", 1)[-1].lower()
    detail = f"{chart} from {repo}" if repo else chart
    foreign = foreign_chart_repo(chart if chart.startswith("oci://") else repo, ctx)
    out = [] if foreign else [(via, "helm", name, line, detail)]
    oci = chart if chart.startswith("oci://") else None
    if not oci and (repo.startswith("oci://") or (repo and "://" not in repo and "/" in repo and "." in repo.split("/", 1)[0])):
        oci = f"{repo.rstrip('/')}/{name}"
    p = oci_path(oci) if oci else None
    if p:
        out.append((via, "image", p, line, oci))
    return out


def remote_base(v):
    """A Kustomize remote resource / component / base, or a helmfile git URL -> the repository's git
    identity; None for local paths and plain file URLs (https://example.com/install.yaml)."""
    v = (v or "").strip().strip("'\"")
    if not v or v.startswith((".", "/")) or "$" in v or "{{" in v:
        return None
    r = raw_url_repo(v)
    if r:
        return r
    v = re.sub(r"(\.git)@[^?]*", r"\1", v)  # helmfile: git::https://host/o/r.git@path/file.yaml?ref=
    rest = v.split("://", 1)[-1]
    if re.match(r"^(git@|ssh://|git::)", v) or "//" in rest or re.search(r"[?&](ref|version|timeout)=", v) \
            or re.search(r"\.git($|[/?])", v):
        return git_ident(v)
    if re.match(r"^(https?://)?[a-z0-9-]+(\.[a-z0-9-]+)+/[^/]+/[^/?]+", v, re.I) and not \
            re.search(r"\.(ya?ml|json)$", v.split("?", 1)[0], re.I):
        return git_ident(v)
    return None


IMAGE_KEY = re.compile(r"(?i)^(image|\w*Image)$")


def computed_ref(v):
    """A reference whose name holds a variable (${FLAVOR}, $(X), {{ .Values.x }}) after a literal
    host/owner/ prefix, as written; None when it is literal or the variable starts it."""
    v = (v or "").strip().strip("'\"")
    lit = re.split(r"\$|\{\{", v, maxsplit=1)[0]
    if lit == v or " " in v or re.sub(r"^[a-z+]+://", "", lit).count("/") < 2:
        return None
    return v


def image_reqs(via, rows, globals_registry=""):
    """Images in a manifest or values tree: `image: repo:tag` scalars, and image blocks, mappings
    named image / *Image with repository (+ registry, falling back to global.imageRegistry). An
    image whose name is computed (registry/org/app-${FLAVOR}) is kept as a `computed` row."""
    out = []
    for parent, keys in yaml_maps(rows).items():
        if parent and parent[0] == "metadata":
            continue  # annotations name images that are not run
        for k, (n, v) in keys.items():
            if IMAGE_KEY.match(k) and v and not v.startswith(("|", ">")):
                img = image_ref(v)
                if img and (k == "image" or "/" in v or ":" in v):
                    out.append((via, "image", img, n, v))
                elif not img and (c := computed_ref(v)):
                    out.append((via, "computed", c, n, v))
        if parent and IMAGE_KEY.match(parent[-1]) and "repository" in keys:
            n, repo = keys["repository"]
            reg = (keys.get("registry") or (0, globals_registry))[1]
            ref = f"{reg.rstrip('/')}/{repo}" if reg and not repo.startswith(reg) else repo
            img = image_ref(ref)
            if img:
                out.append((via, "image", img, n, ref))
            elif c := computed_ref(ref):
                out.append((via, "computed", c, n, ref))
    return out


MANIFEST_GIT = re.compile(r"(?:ssh://|git@)[\w.\-]+[:/][\w.\-/~]+|https?://[\w.\-]+(?::\d+)?/[\w.\-]+/[\w.\-]+(?:\.git\b|/?(?=$|[\s'\",]))")


def manifest_git_reqs(rows, ctx):
    """Heuristic: git repository URLs inside manifest values outside metadata (Flux v1
    `--git-url=git@github.com:o/r`, an Argo CD repository Secret's `url:`). An https URL counts
    when it ends in .git or names host/owner/repo on a code host (github.com, gitlab.com, ..., or
    the repository's own host)."""
    hosts = SHARED_GO_HOSTS | {(ctx or {}).get("host", "")}
    out = []
    for n, kp, v in rows:
        if not kp or kp[0] == "metadata" or not v or "$" in v or "{{" in v:
            continue
        for u in MANIFEST_GIT.findall(v):
            if u.startswith("http") and not u.endswith(".git") and u.split("/")[2].split(":")[0] not in hosts:
                continue
            g = git_ident(u)
            if g and g.count("/") >= 2:
                out.append(("manifest-git", "git", g, n, u))
    return out


def kustomize_reqs(rows, ctx=None):
    out = []
    for parent, keys in yaml_maps(rows).items():
        top = parent[0] if parent else ""
        if top in ("resources", "components", "bases", "patchesStrategicMerge", "crds") and len(parent) == 1:
            for n, v in keys.values():
                g = remote_base(v)
                if g:
                    out.append(("kustomize", "git", g, n, v))
        elif top in ("patches", "patchesJson6902") and len(parent) == 2 and "path" in keys:
            n, v = keys["path"]
            g = remote_base(v)
            if g:
                out.append(("kustomize", "git", g, n, v))
        elif top == "images" and len(parent) == 2:
            n, v = keys.get("newName") or keys.get("name") or (0, "")
            img = image_ref(v)
            if img:
                out.append(("kustomize", "image", img, n, v))
        elif top == "helmCharts" and len(parent) == 2 and "name" in keys:
            n, name = keys["name"]
            out += chart_reqs("kustomize", name, (keys.get("repo") or (0, ""))[1], n, ctx)
    # flow lists: resources: [a, b]
    for n, kp, v in rows:
        if len(kp) == 1 and kp[0] in ("resources", "components", "bases") and v.startswith("["):
            out += [("kustomize", "git", g, n, i) for i in yaml_items(v) if (g := remote_base(i))]
    return out


def helmfile_reqs(path, rows, ctx):
    maps = yaml_maps(rows)
    repos = {}  # repository name -> (url, oci)
    for parent, keys in maps.items():
        if parent and parent[0] == "repositories" and "name" in keys:
            url = (keys.get("url") or (0, ""))[1]
            repos[keys["name"][1]] = ("oci://" + url if (keys.get("oci") or (0, ""))[1] == "true"
                                      and not url.startswith("oci://") else url)
    out = []
    for parent, keys in maps.items():
        top = parent[0] if parent else ""
        if top == "releases" and "chart" in keys:
            n, chart = keys["chart"]
            if chart.startswith("../"):
                g = sibling_repo(path, chart, ctx)
                if g:
                    out.append(("helmfile", "git", g, n, chart))
            elif "/" in chart and not chart.startswith(("oci://", ".", "/")):
                rn, name = chart.split("/", 1)
                out += chart_reqs("helmfile" if rn in repos else "chart-name", name, repos.get(rn, rn), n, ctx)
            else:
                out += chart_reqs("helmfile", chart, "", n, ctx)
        elif top in ("bases", "helmfiles"):
            for k, (n, v) in keys.items():
                if k.startswith("-") or k == "path":
                    g = remote_base(v)
                    if g:
                        out.append(("helmfile", "git", g, n, v))
    return out


def argocd_reqs(kind, rows, ctx=None):
    out = []
    for parent, keys in yaml_maps(rows).items():
        if not parent or parent[0] != "spec":
            continue
        if "repoURL" in keys:
            n, url = keys["repoURL"]
            if "chart" in keys:
                out += chart_reqs("argocd", keys["chart"][1], url, keys["chart"][0], ctx)
            else:
                g = git_ident(url) if re.match(r"^(https?|ssh|git)://|^git@", url) and "{{" not in url else None
                if g:
                    where = f" path {keys['path'][1]}" if "path" in keys else ""
                    out.append(("argocd", "git", g, n, f"{url}{where}"))
        if kind == "AppProject" and parent[-1] == "sourceRepos":
            for k, (n, v) in keys.items():
                if k.startswith("-") and "*" not in v:
                    g = git_ident(v)
                    if g:
                        out.append(("argocd", "git", g, n, v))
    for n, kp, v in rows:  # sourceRepos: [a, b]
        if kind == "AppProject" and kp[-1:] == ("sourceRepos",) and v.startswith("["):
            out += [("argocd", "git", g, n, i) for i in yaml_items(v) if "*" not in i and (g := git_ident(i))]
    return out


def flux_reqs(path, kind, rows, helm_repos, ctx):
    maps = yaml_maps(rows)
    spec = maps.get(("spec",), {})
    out = []
    if kind == "GitRepository" and "url" in spec:
        n, url = spec["url"]
        g = git_ident(url)
        if g:
            out.append(("flux", "git", g, n, url))
    elif kind == "OCIRepository" and "url" in spec:
        n, url = spec["url"]
        p = oci_path(url)
        if p:
            out.append(("flux", "image", p, n, url))
    elif kind in ("HelmRelease", "HelmChart"):
        cs = maps.get(("spec", "chart", "spec"), {}) if kind == "HelmRelease" else spec
        ref = maps.get(("spec", "chart", "spec", "sourceRef") if kind == "HelmRelease" else ("spec", "sourceRef"), {})
        if "chart" in cs and (ref.get("kind") or (0, "HelmRepository"))[1] == "HelmRepository":
            n, chart = cs["chart"]
            src = (ref.get("name") or (0, ""))[1]
            if src in helm_repos:
                out += chart_reqs("flux", chart, helm_repos[src], n, ctx)
            else:  # the HelmRepository is in another file: deploy_finish looks it up in the whole repository
                ctx.setdefault("_flux_pending", []).append((path, n, chart, src))
                ctx.setdefault("_finish", set()).add(deploy_finish)
        if kind == "HelmRelease":  # spec.values: the release's Helm values
            out += image_reqs("flux", [(n, kp[2:], v) for n, kp, v in rows if kp[:2] == ("spec", "values")])
    return out


def x_deploy_yaml(path, text, ctx):
    """Deployment and test environment YAML: Kubernetes manifests (every `image:` outside metadata,
    in any apiVersion + kind document: workloads, CronJobs, custom resources with pod templates),
    Argo CD and Flux objects, kustomization.yaml, helmfile and Helm values files."""
    b = os.path.basename(path).lower()
    values = b.startswith("values")
    # a Helm template (values files may hold {{ }} for tpl: they stay structured, row by row)
    templated = not values and bool(re.search(r"(?<!\$)\{\{", text))
    if b in ("kustomization.yaml", "kustomization.yml", "kustomization"):
        return [], kustomize_reqs(yaml_walk(text), ctx)
    if b.startswith("helmfile") or "/helmfile.d/" in f"/{path}":
        return [], helmfile_reqs(path, yaml_walk(text), ctx)
    docs = [(off, [(n + off, kp, v) for n, kp, v in yaml_walk(doc)]) for off, doc in yaml_docs(text)]
    helm_repos = {}  # Flux HelmRepository name -> url (oci:// when type: oci), within this file
    for _, rows in docs:
        maps = yaml_maps(rows)
        top, spec = maps.get((), {}), maps.get(("spec",), {})
        if (top.get("kind") or (0, ""))[1] == "HelmRepository" and "url" in spec:
            url = spec["url"][1]
            oci = (spec.get("type") or (0, ""))[1] == "oci" and not url.startswith("oci://")
            helm_repos[(maps.get(("metadata",), {}).get("name") or (0, ""))[1]] = ("oci://" + url) if oci else url
    ctx.setdefault("_flux_repos", {}).update(helm_repos)
    req = []
    for _, rows in docs:
        top = yaml_maps(rows).get((), {})
        api, kind = (top.get("apiVersion") or (0, ""))[1], (top.get("kind") or (0, ""))[1]
        if api and kind:
            if api.startswith("argoproj.io/") and kind in ("Application", "ApplicationSet", "AppProject"):
                req += argocd_reqs(kind, rows, ctx)
            elif "toolkit.fluxcd.io/" in api:  # a HelmRelease's values: read by flux_reqs
                req += flux_reqs(path, kind, rows, helm_repos, ctx)
            elif api.startswith("kustomize.config.k8s.io/"):
                req += kustomize_reqs(rows, ctx)
            elif not templated:  # workloads, Argo Workflows / Rollouts / Events, other custom resources
                req += image_reqs("k8s", rows) + manifest_git_reqs(rows, ctx)
        elif values:
            g = yaml_maps(rows)
            reg = (g.get(("global",), {}).get("imageRegistry") or g.get(("global", "image"), {}).get("registry")
                   or (0, ""))[1]
            req += image_reqs("helm-values", [r for r in rows if r[1][:1] != ("global",)], reg)
    if templated:  # a Helm template: only literal images (the rest comes from values)
        for n, line in enumerate(text.splitlines(), 1):
            m = re.match(r"^\s*-?\s*image:\s*['\"]?([^'\"\s{]+)['\"]?\s*$", line)
            if m and (img := image_ref(m.group(1))):
                req.append(("k8s", "image", img, n, m.group(1)))
    return [], req


def deploy_finish(ctx):
    """Flux HelmReleases whose HelmRepository is defined in another file of the repository. One that
    is in no file of it (another repository's flux-system) leaves only the chart's name: chart-name,
    heuristic (fluxcd/webui's podinfo would otherwise be flagger's test copy of the chart)."""
    req = []
    for path, n, chart, src in ctx.get("_flux_pending", ()):
        url = ctx.get("_flux_repos", {}).get(src)
        req += [(via, ns, ident, path, line, detail if url is not None else f"{detail} (HelmRepository {src} not in this repository)")
                for via, ns, ident, line, detail in chart_reqs("flux" if url is not None else "chart-name", chart, url or "", n, ctx)]
    return [], req


def x_publish_only(path, text, ctx):
    """cloudbuild.yaml, .goreleaser.yml, .pypirc, .ko.yaml: read for what they publish (publish_scan)."""
    return [], []


def x_jsonnetfile(path, text, ctx):
    """jsonnetfile.json (jsonnet-bundler, Tanka): git dependencies."""
    try:
        deps = json.loads(text).get("dependencies") or []
    except (ValueError, AttributeError):
        return [], []
    lines, req = text.splitlines(), []
    for d in deps:
        remote = (((d or {}).get("source") or {}).get("git") or {}).get("remote")
        g = git_ident(remote) if isinstance(remote, str) else None
        if g:
            n = next((i for i, line in enumerate(lines, 1) if remote in line), 0)
            sub = (d["source"]["git"].get("subdir") or "")
            req.append(("jsonnet", "git", g, n, f"{remote} {sub}".strip()))
    return [], req


# Files that look like deploy YAML by place or name. A GitOps repository (one with a kustomization,
# a helmfile, or argocd / flux directories) has all its YAML read.
DEPLOY_DIR = re.compile(r"(^|/)(k8s|kube|kubernetes|deploy|deploys|deployment|deployments|manifests?|kustomize|overlays?"
                        r"|bases?|components|argo|argocd|argo-cd|flux|flux-system|gitops|clusters?|apps|applications"
                        r"|environments?|envs?|helm|charts?|releases|infra|infrastructure|platform|tanka)/", re.I)
DEPLOY_NAME = re.compile(r"(?i)(deployment|statefulset|daemonset|cronjob|job|pod|application|appset|app-of-apps"
                         r"|helmrelease|gitrepository|ocirepository|manifest|k8s|kube)[\w.\-]*\.ya?ml$")
GITOPS_MARK = re.compile(r"(^|/)(kustomization\.ya?ml|helmfile[\w.\-]*\.ya?ml)$|(^|/)(argocd|argo-cd|flux-system|flux)/", re.I)
NOT_DEPLOY = re.compile(r"(?i)(^|/)(crds?/|docs?/|website/|[^/]*\.(gotmpl|tpl)$|gotk-components\.ya?ml$|\.pre-commit[\w.\-]*$"
                        r"|mkdocs\.ya?ml$|codecov\.ya?ml$|\.?golangci[\w.\-]*$|\.?goreleaser[\w.\-]*$|chart\.ya?ml$"
                        r"|\.?yamllint[\w.\-]*$|openapi[\w.\-]*$|swagger[\w.\-]*$|renovate[\w.\-]*$|\.?markdownlint[\w.\-]*$)")


def deploy_candidate(path, gitops, chart_dirs):
    """A YAML file with no other extractor, read as deploy YAML: in a GitOps repository, or by place
    or name elsewhere. Chart templates (images come from values), CRDs, Flux's own install bundle
    and dot-directories (.github: read as CI) are left out."""
    if not re.search(r"\.ya?ml$", path, re.I) or NOT_DEPLOY.search(path) or re.search(r"(^|/)\.", path):
        return False
    parts = path.split("/")
    for i, seg in enumerate(parts[:-1]):  # charts/web/templates/deployment.yaml of charts/web/Chart.yaml
        if seg == "templates" and "/".join(parts[:i]) in chart_dirs:
            return False
    return gitops or bool(DEPLOY_DIR.search(path) or DEPLOY_NAME.search(os.path.basename(path)))


TF_IMAGE_RES = re.compile(r'^resource\s+"(google_cloud_run_service|google_cloud_run_v2_service|google_cloud_run_v2_job'
                          r'|aws_ecs_task_definition|kubernetes_(?:deployment|stateful_set|daemon_set|daemonset|cron_job'
                          r'|job|pod)(?:_v1|_v2)?)"')


def ci_value(s):
    return s.split("#", 1)[0].strip().strip("'\"")


def x_gitlab_ci(path, text, ctx):
    req = []
    ns = ctx["path"].rsplit("/", 1)[0] if "/" in ctx["path"] else ""
    subst = {"$CI_PROJECT_NAMESPACE": ns, "${CI_PROJECT_NAMESPACE}": ns, "$CI_SERVER_HOST": ctx["host"],
             "${CI_SERVER_HOST}": ctx["host"], "$CI_SERVER_FQDN": ctx["host"], "${CI_SERVER_FQDN}": ctx["host"]}

    def expand(v):
        for k, val in subst.items():
            v = v.replace(k, val)
        return None if "$" in v else v

    lines = text.splitlines()
    for i, line in enumerate(lines, 1):
        m = re.match(r"^(\s*)(?:-\s+)?(project|component|remote|trigger)\s*:\s*(.*)$", line)
        if not m:
            continue
        key, val = m.group(2), expand(ci_value(m.group(3)))
        if not val:
            continue
        if key == "project":
            parent = ""
            for j in range(i - 2, -1, -1):  # nearest less-indented key: trigger: or include:
                pm = re.match(r"^(\s*)(?:-\s+)?([\w-]+)\s*:", lines[j])
                if pm and len(pm.group(1)) < len(m.group(1)):
                    parent = pm.group(2)
                    break
            via = {"trigger": "ci-trigger", "needs": "ci-needs"}.get(parent, "ci-include")
            g = norm_path(f"{ctx['host']}/{val}")
            if g:
                req.append((via, "git", g, i, val))
        elif key == "component":
            p = val.split("@", 1)[0].rsplit("/", 1)[0]
            g = norm_path(p)
            if g:
                req.append(("ci-component", "git", g, i, val))
        elif key == "remote":
            if "/-/raw/" in val:
                g = git_ident(val.split("/-/raw/", 1)[0])
                if g:
                    req.append(("ci-include", "git", g, i, val))
        elif key == "trigger" and "/" in val and ":" not in val:
            g = norm_path(f"{ctx['host']}/{val}")
            if g:
                req.append(("ci-trigger", "git", g, i, val))
    # job and default images and services (image: x, image: {name: x}, services: [x, {name: x}])
    for n, kp, v in yaml_walk(text):
        key = kp[-1] if kp else ""
        if (key == "image" and v) or (key == "name" and len(kp) >= 2 and (kp[-2] == "image" or
                                                                          (kp[-2].startswith("-") and "services" in kp))) \
                or (key.startswith("-") and len(kp) >= 2 and kp[-2] == "services"):
            img = image_ref(expand(v) or "")
            if img:
                req.append(("ci-image", "image", img, n, v))
    # script lines that clone other repositories, with CI_SERVER_* expanded and
    # gitlab-ci-token:${CI_JOB_TOKEN}@ credentials dropped
    body = re.sub(r"://[^/@\s]*\$\{?CI_JOB_TOKEN\}?@", "://", text)
    for k, val in subst.items():
        body = body.replace(k, val)
    body = body.replace("${CI_SERVER_URL}", f"https://{ctx['host']}").replace("$CI_SERVER_URL", f"https://{ctx['host']}")
    req += script_refs(body, "ci-script", env=literal_vars(path, body, ctx))
    # the API names another project by id or by its encoded path: a package, a job artifact or a
    # file it downloads ($CI_API_V4_URL/projects/46863172/packages/generic/...)
    for m in re.finditer(r"(?:\$\{?CI_API_V4_URL\}?|/api/v4)/projects/(\d+|[\w.\-]+(?:%2F[\w.\-]+)+)/", text):
        ref, n = m.group(1), _ln(text, m.start())
        if ref.isdigit():
            req.append(("ci-script", "gitlab-project", f"{ctx['host']}#{ref}", n, m.group(0)))
        elif g := norm_path(f"{ctx['host']}/{ref.replace('%2F', '/')}"):
            req.append(("ci-script", "git", g, n, m.group(0)))
    return [], req


def x_workflow(path, text, ctx):
    """GitHub / Gitea Actions `uses:`: reusable workflows, actions, docker:// images."""
    req = []
    # Gitea resolves bare owner/repo through DEFAULT_ACTIONS_URL; the instance itself is the one
    # that can match a repository of this map ('self'), so bare names are looked up there.
    host = ctx["host"]
    for i, line in enumerate(text.splitlines(), 1):
        m = re.match(r"^\s*(?:-\s+)?uses\s*:\s*(.+)$", line)
        if not m:
            continue
        v = ci_value(m.group(1))
        if not v or v.startswith("./") or "${{" in v:
            continue
        if v.startswith("docker://"):
            img = image_path(v[len("docker://"):])
            if img:
                req.append(("action", "image", img, i, v))
            continue
        ref = v.split("@", 1)[0]
        if re.match(r"^https?://", ref):
            g = git_ident(ref)
            via = "workflow" if "/.github/workflows/" in ref or "/.gitea/workflows/" in ref else "action"
        else:
            parts = ref.split("/")
            if len(parts) < 2:
                continue
            g = norm_path(f"{host}/{parts[0]}/{parts[1]}")
            via = "workflow" if re.search(r"/\.(github|gitea)/workflows/", ref) else "action"
        if g:
            if via == "workflow" and "/.github/workflows/" in g:
                g = g.split("/.github/workflows/", 1)[0]
            req.append((via, "git", g, i, v))
    rows = yaml_walk(text)
    uses = {}  # step item -> the action it uses
    for _n, kp, v in rows:
        if kp and kp[-1] == "uses" and len(kp) >= 2:
            uses[kp[-2]] = v
    for n, kp, v in rows:
        key = kp[-1] if kp else ""
        if (key == "container" and v) or (key == "image" and ("container" in kp or "services" in kp)):
            img = image_ref(v)
            if img:
                req.append(("ci-image", "image", img, n, v))
        elif len(kp) >= 3 and kp[-2] == "with" and re.search(r"(?i)(?:^|[_-])image$", key) and v:
            # an action's image input (helm/kind-action node_image, a docker-run action's image)
            img = image_ref(v)
            if img:
                req.append(("ci-image", "image", img, n, v))
        elif key == "repository" and len(kp) >= 3 and kp[-2] == "with" and \
                re.match(r"^actions/checkout@", uses.get(kp[-3], "")) and v.count("/") == 1 and "${{" not in v:
            g = norm_path(f"{host}/{v}")
            if g:
                req.append(("ci-checkout", "git", g, n, f"actions/checkout repository: {v}"))
    return [], req + script_refs(text, "ci-script", env=literal_vars(path, text, ctx))  # run: steps that clone or download


def image_path(ref):
    """Image reference -> registry-agnostic repository path (no tag/digest), lowercased."""
    ref = ref.strip().split("@", 1)[0]
    parts = ref.split("/")
    if len(parts) > 1 and ("." in parts[0] or ":" in parts[0] or parts[0] == "localhost"):
        parts = parts[1:]
    if not parts:
        return None
    parts[-1] = parts[-1].split(":", 1)[0]
    p = "/".join(parts).lower()
    if "/" not in p:
        p = f"library/{p}"
    return p


def x_dockerfile(path, text, ctx):
    req, stages, args = [], set(), {}
    lines = text.replace("\\\n", " ").splitlines()
    for i, line in enumerate(lines, 1):
        s = line.strip()
        m = re.match(r"(?i)^ARG\s+(\w+)(?:=(\S+))?", s)
        if m and m.group(2):
            args[m.group(1)] = m.group(2).strip("'\"")
            continue
        m = re.match(r"(?i)^FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+(\S+))?", s)
        if not m:
            continue
        img = re.sub(r"\$\{?(\w+)\}?", lambda mm: args.get(mm.group(1), "$"), m.group(1))
        if m.group(2):
            stages.add(m.group(2).lower())
        if "$" in img or img.lower() == "scratch" or img.lower() in stages:
            continue
        p = image_path(img)
        if p:
            req.append(("image", "image", p, line_of(text, m.group(0).split()[1]) or i, img))
    return [], req


# Directories whose manifests are not the repository's own dependencies: vendored code, test data,
# examples, and test source sets (spring-boot's maven plugin keeps 304 fixture projects under
# src/intTest/, src/test/).
SKIP_DIRS = re.compile(r"(^|/)(node_modules|vendor|third_party|\.terraform|testdata|fixtures|__fixtures__|_?examples?|samples?"
                       r"|src/(?:it|test|intTest|integrationTest|functionalTest|testFixtures))/", re.I)  # tests/Fixtures/ too


def extractor_for(path):
    """The extractor that reads this path, or None when it is not a manifest."""
    b = os.path.basename(path)
    bl = b.lower()
    if path == ".gitmodules":
        return x_gitmodules
    if b == "package.json":
        return x_package_json
    if b in ("go.mod", "go.work"):
        return x_go_mod
    if b == "pyproject.toml":
        return x_pyproject
    if b == "setup.cfg":
        return x_setup_cfg
    if (bl.startswith("requirements") or bl.startswith("constraints")) and bl.endswith(".txt"):
        return x_requirements
    if b == "Pipfile":
        return x_pipfile
    if b == "setup.py":
        return x_setup_py
    if bl in ("environment.yml", "environment.yaml"):
        return x_conda_env
    if b == ".npmrc":
        return x_npmrc
    if b in ("package-lock.json", "yarn.lock", "pnpm-lock.yaml"):
        return x_npm_lock
    if b in ("deno.json", "deno.jsonc"):
        return x_deno
    if b in ("Gemfile", "Gemfile.lock", "gems.rb") or bl.endswith(".gemspec"):
        return x_gemfile
    if b == "composer.json":
        return x_composer
    if b == "pubspec.yaml":
        return x_pubspec
    if b == "DESCRIPTION" and "/" not in path:
        return x_r_description
    if b == "cpanfile":
        return x_cpanfile
    if re.match(r"^(docker-)?compose[\w.\-]*\.ya?ml$", bl):
        return x_compose
    if b in ("devcontainer.json", ".devcontainer.json", "devcontainer-feature.json"):
        return x_devcontainer
    if bl in ("skaffold.yaml", "skaffold.yml"):
        return x_skaffold
    if b == "Tiltfile" or b.endswith(".tiltfile"):
        return x_tiltfile
    if b == "Earthfile":
        return x_earthfile
    if b in ("flake.nix", "flake.lock"):
        return x_flake
    if b in (".tool-versions", ".sdkmanrc", "mise.toml", ".mise.toml", "rust-toolchain.toml") or b in TOOLPIN_FILES:
        return x_toolpins
    if b in ("Makefile", "makefile", "GNUmakefile", "Taskfile.yml", "Taskfile.yaml", "justfile", "Justfile", ".justfile") \
            or (b.endswith(".sh") and (path.count("/") == 0 or re.match(r"^(scripts|hack|bin|tools)/[^/]+$", path))):
        return x_scripts
    if b.startswith("Jenkinsfile"):
        return x_jenkinsfile
    if bl in ("azure-pipelines.yml", "azure-pipelines.yaml", "bitbucket-pipelines.yml") or path == ".circleci/config.yml" \
            or (path.startswith(".azure-pipelines/") and bl.endswith((".yml", ".yaml"))):
        return x_ci_yaml
    if TESTCODE.search(b) and re.search(r"(^|/)(test|tests|it|e2e|integration|__tests__|src/test|src/it|src/integrationTest)/", path):
        return x_testcontainers
    if b == "pom.xml":
        return x_pom
    if b.endswith((".gradle", ".gradle.kts")) or b == "gradle.properties":
        return x_gradle
    if bl.endswith(".versions.toml"):
        return x_gradle_catalog
    if b.endswith(".sbt") or (path.startswith("project/") and b.endswith(".scala") and path.count("/") == 1):
        return x_sbt
    if b == "deps.edn":
        return x_deps_edn
    if b == "project.clj":
        return x_project_clj
    if bl.endswith((".csproj", ".fsproj", ".vbproj")) or bl in ("directory.packages.props", "directory.build.props",
                                                                  "directory.build.targets"):
        return x_msbuild
    if bl == "packages.config":
        return x_packages_config
    if bl in ("paket.dependencies", "paket.references"):
        return x_paket
    if bl == "nuget.config":
        return x_nuget_config
    if b == "CMakeLists.txt" or bl.endswith(".cmake") or bl.endswith(("config.cmake.in", "-config.cmake.in")):
        return x_cmake
    if bl in ("conanfile.txt", "conanfile.py"):
        return x_conan
    if b in ("vcpkg.json", "vcpkg-configuration.json"):
        return x_vcpkg
    if bl.endswith(".wrap") and "subprojects/" in "/" + path:
        return x_meson_wrap
    if b == "Cargo.toml":
        return x_cargo
    if re.search(r"(^|/)\.cargo/config(\.toml)?$", path):
        return x_cargo_config
    if b == "Package.swift":
        return x_swift_package
    if b == "Podfile" or bl.endswith(".podspec"):
        return x_podfile
    if b in ("Cartfile", "Cartfile.private"):
        return x_cartfile
    if b in ("MODULE.bazel", "WORKSPACE", "WORKSPACE.bazel") or (bl.endswith(".bzl") and re.search(r"(deps|repositories|workspace)", bl)):
        return x_bazel
    if b.startswith("cabal.project") or b in ("build.zig.zon", "mix.exs", "rebar.config"):
        return x_other_git_deps
    if b == "Chart.yaml":
        return x_chart
    if bl in ("kustomization.yaml", "kustomization.yml") or b == "Kustomization" \
            or re.match(r"^helmfile[\w.\-]*\.ya?ml$", bl) or (path.startswith("helmfile.d/") and bl.endswith((".yaml", ".yml"))) \
            or (re.match(r"^values[\w.\-]*\.ya?ml$", bl) and not re.search(r"(^|/)\.", path)):
        return x_deploy_yaml
    if b == "jsonnetfile.json":
        return x_jsonnetfile
    if re.match(r"^cloudbuild[\w.\-]*\.ya?ml$", bl) or re.match(r"^\.?goreleaser\.ya?ml$", bl) or b in (".pypirc", ".ko.yaml"):
        return x_publish_only
    if b.endswith(".tf"):
        return x_terraform
    if path == ".gitlab-ci.yml" or (path.startswith(".gitlab/") and bl.endswith((".yml", ".yaml"))):
        return x_gitlab_ci
    if re.match(r"^\.(github|gitea)/workflows/[^/]+\.ya?ml$", path) or b in ("action.yml", "action.yaml"):
        return x_workflow
    if bl in ("dockerfile", "containerfile") or bl.startswith("dockerfile.") or bl.endswith(".dockerfile"):
        return x_dockerfile
    return None


def plan_files(files, max_files=MAX_FILES):
    """The manifests to read from a tree: ([(path, extractor)], manifests found, [paths too large]).

    Under the cap, the first manifest of each kind in a directory comes before a second one of that
    kind there, and the kinds take turns, so 700 build.gradle files cannot crowd out a repository's
    Dockerfiles and workflows. The picked files are returned shallowest first (the order they are read).
    """
    found, large, testcode = [], [], 0
    gitops = any(GITOPS_MARK.search(p) and not SKIP_DIRS.search(p) for p, _ in files)
    chart_dirs = {os.path.dirname(p) for p, _ in files if os.path.basename(p) == "Chart.yaml"}
    for path, size in sorted(files, key=lambda f: (f[0].count("/"), f[0])):
        x = extractor_for(path) or (x_deploy_yaml if deploy_candidate(path, gitops, chart_dirs) else None)
        if x is x_testcontainers:  # test code lives under src/test/: only vendored code is skipped
            if TESTCODE_SKIP.search(path) or testcode >= TESTCODE_MAX:
                continue
            testcode += 1
        elif SKIP_DIRS.search(path):
            continue
        if not x:
            continue
        if (size or 0) > MAX_FILE_BYTES:
            if x is not x_npm_lock:  # lockfiles are extra evidence; a large one is not a gap
                large.append(path)
            continue
        found.append((path, x))
    in_dir, in_kind, keyed = {}, {}, []
    for path, x in found:
        d = (x, os.path.dirname(path))
        in_dir[d] = in_dir.get(d, -1) + 1
        in_kind[x] = in_kind.get(x, -1) + 1
        keyed.append(((in_dir[d], in_kind[x], path.count("/"), path), path, x))
    picked = [(p, x) for _, p, x in sorted(keyed, key=lambda k: k[0])[:max(0, max_files)]]
    picked.sort(key=lambda px: (px[0].count("/"), px[0]))
    return picked, len(found), large


def select_files(files, max_files=MAX_FILES):
    """Pick the manifest files worth reading from a repository's tree: [(path, extractor)]."""
    return plan_files(files, max_files)[0]


TABLE_OR_LIST = re.compile(r"^\s*(?:\||[*+-]\s|\d+\.\s)")


def md_inline(s):
    """Markdown inline markup removed: images, link targets, emphasis, code ticks, HTML tags."""
    s = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"[*`]+|(?<!\w)_+|_+(?!\w)", "", s)  # `_` only as emphasis: snake_case names stay searchable
    s = re.sub(r"<[^>]+>", "", s)
    return re.sub(r"\s+", " ", s).strip()


def lead_in_items(lines):
    """The items of a table (first column of each body row) or list that a lead-in ending in ':' introduces."""
    if not lines:
        return ""
    if lines[0].lstrip().startswith("|"):
        rows = [l.strip().strip("|").split("|")[0] for l in lines[1:] if l.lstrip().startswith("|")]
        items = [md_inline(r) for r in rows if not re.fullmatch(r"[\s:-]*", r)]
        return ", ".join(i for i in items if i)
    items = []
    for l in lines:
        if re.match(r"^\s*(?:[*+-]|\d+\.)\s+", l):
            items.append(re.sub(r"^\s*(?:[*+-]|\d+\.)\s+", "", l))
        elif items:
            items[-1] += " " + l.strip()  # a wrapped list item
    return "; ".join(i for i in (md_inline(i).rstrip(".;, ") for i in items) if i)


def readme_summary(text, limit=300):
    """First prose paragraph of a README, markdown stripped, at most `limit` characters. A paragraph
    ending in ':' is followed by the table or list it introduces ("Manages: a, b, c.")."""
    text = text.lstrip("\ufeff")
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    paras = re.split(r"\n\s*\n", text)
    for i, p in enumerate(paras):
        lines = [l for l in p.strip().splitlines() if l.strip()]
        if not lines:
            continue
        if all(re.match(r"^\s*(#|=+$|-+$|\[!\[|!\[|<|\||>|\*\s*\[|-\s*\[)", l) for l in lines):
            continue
        # a row of links ("English | 中文 | ..."): navigation, not prose
        if len(re.findall(r"\]\([^)]*\)", p)) >= 2 and " | " in p:
            continue
        lines = [l for l in lines if not re.match(r"^\s*(#|=+$|-+$|\[!\[|!\[)", l)]
        if not lines:
            continue
        # a lead-in line ending in ':' with its table or list right under it, in the same paragraph
        block = []
        for j in range(1, len(lines)):
            if TABLE_OR_LIST.match(lines[j]) and lines[j - 1].rstrip().endswith(":"):
                lines, block = lines[:j], lines[j:]
                break
        # list markers and headings inside them ("* #### A script that ...")
        lines = [re.sub(r"^\s*(?:[*+-]|\d+\.)\s+(?:#+\s*)?", "", l) for l in lines]
        s = md_inline(" ".join(l.strip() for l in lines))
        if s.endswith(":"):
            if not block and i + 1 < len(paras):
                nxt = [l for l in paras[i + 1].strip().splitlines() if l.strip()]
                block = nxt if nxt and TABLE_OR_LIST.match(nxt[0]) else []
            items = lead_in_items(block)
            if items:
                s = f"{s} {items}."
        if len(s) < 20:
            continue
        return s if len(s) <= limit else s[:limit - 1].rsplit(" ", 1)[0] + "…"
    return ""


# --------------------------------------------------------------------------------- build
DDL = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE repos(path TEXT PRIMARY KEY, name TEXT, description TEXT, topics TEXT, language TEXT,
  default_branch TEXT, archived INT, fork INT, last_activity TEXT, web_url TEXT, clone_https TEXT,
  clone_ssh TEXT, readme TEXT, files TEXT, note TEXT, scanned_at TEXT);
CREATE TABLE provides(repo TEXT, ns TEXT, ident TEXT);
CREATE TABLE requires(repo TEXT, via TEXT, ns TEXT, ident TEXT, file TEXT, line INT, detail TEXT);
CREATE TABLE subgroups(path TEXT PRIMARY KEY);
CREATE TABLE gaps(repo TEXT, kind TEXT, found INT, read INT, detail TEXT);
CREATE INDEX provides_ident ON provides(ns, ident);
CREATE INDEX requires_repo ON requires(repo);
"""

# Why a repository's scan is incomplete. found / read are counts where the kind has them.
GAP_KINDS = {
    "manifest-cap": "read {read} of {found} manifests ({detail})",
    "testcode-cap": "read {read} of {found} integration test files ({detail})",
    "tree-truncated": "{detail}; deeper files not seen",
    "file-too-large": "{found} manifest(s) over 512 KB not read: {detail}",
    "scan-failed": "scan failed: {detail}",
}


def gap_text(g):
    return GAP_KINDS.get(g["kind"], "{kind}: {detail}").format(**g)


def graph_dir(host, org, cache=None):
    safe_host = host.replace(":", "_")
    return os.path.join(cache or CACHE, safe_host, *org.split("/"))


def graph_path(host, org, cache=None):
    return os.path.join(graph_dir(host, org, cache), "map.db")


# ------------------------------------------------------------------ registries (dm-registries-static)
# Builds consume artifacts by registry name (us-docker.pkg.dev/acme-prod/apps/payments,
# 123456789012.dkr.ecr.us-east-1.amazonaws.com/payments, acme.jfrog.io/.../npm-local/@acme/ui-kit).
# A repository provides what its own files say it publishes: ("oci", image) for images and OCI
# charts, ("pubreg", "kind|registry") for the package registries it publishes to. load_map then
# prefers registry + path a repository publishes, then the path convention, then the name alone.

DOCKER_HUB_HOSTS = {"docker.io", "index.docker.io", "registry-1.docker.io", "registry.hub.docker.com"}


def oci_ident(ref):
    """An image / OCI artifact reference -> registry host + path, lowercase, without scheme, tag,
    digest or port. Docker Hub is docker.io, its official images docker.io/library/x."""
    r = (ref or "").strip().strip("'\"")
    r = re.sub(r"^(oci|docker|https?)://", "", r, flags=re.I)
    r = r.split("@", 1)[0]
    last = r.rsplit("/", 1)[-1]
    if ":" in last:  # the tag, variables and all (`node:v${{ matrix.k8s }}-arm64`), names nothing
        r = r[:len(r) - len(last) + last.index(":")]
    if not r or "$" in r or "{{" in r or " " in r or "<" in r:
        return None
    if not re.fullmatch(r"[\w.\-/:]+", r):
        return None
    parts = [p for p in r.split("/") if p]
    if not parts:
        return None
    if len(parts) > 1 and ("." in parts[0] or ":" in parts[0] or parts[0] == "localhost"):
        host, path = parts[0].split(":", 1)[0].lower(), parts[1:]
    else:
        host, path = "docker.io", parts
    if host in DOCKER_HUB_HOSTS:
        host = "docker.io"
        if len(path) == 1:
            path = ["library"] + path
    path[-1] = path[-1].split(":", 1)[0]
    if not all(path) or not path:
        return None
    return "/".join([host] + path).lower()


# Registries shared by many owners, with a namespace per owner
SHARED_REGISTRY_HOSTS = {"docker.io", "ghcr.io", "quay.io", "public.ecr.aws", "registry.gitlab.com", "docker.cloudsmith.io"}

# ECR pull-through cache namespaces: images of other registries, not the account's own
ECR_PULL_THROUGH = {"docker-hub", "ecr-public", "quay", "ghcr", "k8s", "registry-k8s-io", "gitlab", "azure",
                    "chainguard", "github"}


def registry_root(ident):
    """The registry repository an image lives in, the unit an org owns: Artifact Registry
    host/project/repo, gcr.io host/project, ECR the account host, ACR the host, ghcr.io / Docker
    Hub / Quay / public ECR host/owner, Cloudsmith host/org/repo, Artifactory host/repo-key (or
    the host for a per-repository subdomain), anything else (Harbor, Nexus, GitLab) host/first."""
    if not ident or "/" not in ident:
        return None
    host, *path = ident.split("/")
    if host.endswith(".pkg.dev"):
        n = 2
    elif host.endswith(".dkr.ecr.amazonaws.com") or re.search(r"\.dkr\.ecr\.[\w-]+\.amazonaws\.com(\.cn)?$", host) \
            or host.endswith(".azurecr.io"):
        n = 0
    elif host.endswith(".jfrog.io") and re.match(r"^[\w-]+-(docker|oci|helm)[\w-]*\.jfrog\.io$", host):
        n = 0
    elif host == "docker.cloudsmith.io":
        n = 2
    else:
        n = 1
    k = min(n, len(path) - 1)  # never the image name itself: nexus.acme.example/payments -> the host
    if k < 0:
        return None
    return "/".join([host] + path[:k])


def org_registry_root(ident):
    """registry_root, except ECR pull-through namespaces (account/docker-hub/library/nginx is
    Docker Hub's nginx) and Docker Hub's official images, which no org owns."""
    root = registry_root(ident)
    if not root:
        return None
    host, *path = ident.split("/")
    if ".dkr.ecr." in host and path and path[0] in ECR_PULL_THROUGH:
        return None
    if root == "docker.io/library":
        return None
    return root


# Public package registries: a name resolved from one of them is the public package, never an org
# repository's that publishes the same name to a private registry.
PUBLIC_PKG_HOSTS = {"registry.npmjs.org", "registry.yarnpkg.com", "registry.npmmirror.com", "pypi.org", "pypi.python.org",
                    "files.pythonhosted.org", "repo.maven.apache.org", "repo1.maven.org", "central.sonatype.com",
                    "plugins.gradle.org", "jcenter.bintray.com", "maven.google.com", "dl.google.com", "api.nuget.org",
                    "www.nuget.org", "crates.io", "index.crates.io", "static.crates.io", "rubygems.org",
                    "repo.packagist.org", "packagist.org", "pub.dev", "pub.dartlang.org",
                    "hex.pm", "repo.hex.pm"}


def pkg_registry(url):
    """A package registry URL as one identity: no scheme, credentials, query, `sparse+` or trailing
    /simple, /upload, /index.json; lowercase. An upload URL and its index give the same identity
    (Artifact Registry and Artifactory PyPI: .../repo and .../repo/simple; Azure Artifacts: .../upload)."""
    u = (url or "").strip().strip("'\"")
    if not u or "$" in u or "{{" in u:
        return None
    u = re.sub(r"^(sparse|registry)\+", "", u, flags=re.I)
    if not re.match(r"^[a-z][a-z0-9+.-]*://", u, re.I):
        return None
    u = re.sub(r"^[a-z][a-z0-9+.-]*://([^@/]*@)?", "", u, flags=re.I)
    u = u.split("?", 1)[0].split("#", 1)[0].rstrip("/").lower()
    u = re.sub(r"(/v3)?/index\.json$", "", u)
    u = re.sub(r"/(simple|upload|legacy)$", "", u)
    host = u.split("/", 1)[0].split(":", 1)[0]
    return host + ("/" + u.split("/", 1)[1] if "/" in u else "")


def public_pkg_registry(reg):
    return bool(reg) and reg.split("/", 1)[0] in PUBLIC_PKG_HOSTS


# The registry kind of a consumer's `registry` row, from the file that configures it.
def registry_kind(path):
    b = os.path.basename(path).lower()
    if b in (".npmrc", "package.json", ".yarnrc", ".yarnrc.yml"):
        return "npm"
    if b.startswith(("requirements", "constraints")) or b in ("pyproject.toml", "pipfile", "setup.cfg", "pip.conf", ".pypirc"):
        return "pypi"
    if b == "pom.xml" or b.endswith((".gradle", ".gradle.kts")) or b == "settings.xml":
        return "maven"
    if b in ("nuget.config", "paket.dependencies") or b.endswith((".csproj", ".fsproj", ".vbproj")):
        return "nuget"
    if re.search(r"(^|/)\.cargo/config(\.toml)?$", path) or b == "cargo.toml":
        return "crates"
    if b in ("gemfile", "gems.rb"):
        return "gems"
    if b == "composer.json":
        return "composer"
    if b == "pubspec.yaml":
        return "pub"
    return None


# The namespace each package kind's names live in (pubreg kinds -> provides / requires ns)
PKG_NS = {"npm": "npm", "pypi": "pypi", "maven": "maven", "nuget": "nuget", "crates": "crates", "helm": "helm"}

# Files whose shell lines may build and push images or publish packages
PUBLISH_TEXT = re.compile(r"(^|/)(\.gitlab-ci\.yml|\.gitlab/.*\.ya?ml|\.(github|gitea)/workflows/[^/]+\.ya?ml|Jenkinsfile[^/]*"
                          r"|azure-pipelines\.ya?ml|\.azure-pipelines/.*\.ya?ml|\.circleci/config\.yml|bitbucket-pipelines\.yml"
                          r"|cloudbuild[\w.\-]*\.ya?ml|Makefile|makefile|GNUmakefile|Taskfile\.ya?ml|[Jj]ustfile|\.justfile"
                          r"|[^/]+\.sh|\.goreleaser\.ya?ml|goreleaser\.ya?ml|skaffold\.ya?ml)$")


def literal_vars(path, text, ctx):
    """Variables a file defines literally: GitLab `variables:`, Actions `env:`, shell / make
    assignments; plus the CI's own where they are known ($CI_REGISTRY_IMAGE on gitlab.com)."""
    v = {}
    if ctx.get("host") == "gitlab.com":
        v["CI_REGISTRY_IMAGE"] = f"registry.gitlab.com/{ctx['path'].lower()}"
        v["CI_REGISTRY"] = "registry.gitlab.com"
    v["CI_PROJECT_PATH"] = ctx["path"].lower()
    v["GITHUB_REPOSITORY"] = ctx["path"].lower()
    v["GITHUB_REPOSITORY_OWNER"] = ctx["path"].split("/", 1)[0].lower()
    v["github.repository"] = v["GITHUB_REPOSITORY"]
    v["github.repository_owner"] = v["GITHUB_REPOSITORY_OWNER"]
    v["github.event.repository.name"] = ctx["path"].rsplit("/", 1)[-1].lower()
    if re.search(r"\.ya?ml$", path):
        for _n, kp, val in yaml_walk(text):
            if len(kp) >= 2 and kp[-2] in ("variables", "env", "environment") and re.fullmatch(r"[A-Za-z_]\w*", kp[-1]) and val:
                v.setdefault(kp[-1], val.strip("'\""))
    for m in re.finditer(r"(?m)^\s*(?:export\s+)?([A-Za-z_]\w*)\s*(?:\?=|:=|=)\s*['\"]?([^\s'\"#]+)", text):
        v.setdefault(m.group(1), m.group(2))
    return v


def expand(s, env, depth=3):
    """$VAR, ${VAR}, $(VAR), ${{ env.VAR }} and ${{ github.repository }}-like values from env;
    ${{ vars.X || 'lit' }} gives its literal default. Unknown ones stay (callers skip them)."""
    for _ in range(depth):
        n = re.sub(r"\$\{\{\s*[\w.]+\s*\|\|\s*'([^']*)'\s*\}\}", r"\1", s)
        n = re.sub(r"\$\{\{\s*(?:env|vars)\.(\w+)\s*\}\}|\$\{\{\s*(github\.[\w.]+)\s*\}\}|\$\{(\w+)\}|\$\((\w+)\)|\$(\w+)",
                   lambda m: env.get(next(g for g in m.groups() if g), m.group(0)), n)
        if n == s:
            break
        s = n
    return s


def image_target(raw, env):
    """A pushed image reference with variables expanded; the tag may stay a variable."""
    r = expand(raw.strip().strip("'\""), env)
    # a variable tag (${CI_COMMIT_SHA}, $(VERSION)) is fine: only the repository part matters
    m = re.match(r"^(.*?/[^/:]+|[^/:]+)(?::[^/]*)?$", r)
    repo = m.group(1) if m else r
    return oci_ident(repo) if "$" not in repo and "{{" not in repo else None


# (command, its target argument, a push by itself): a build or tag target is only a name until it is
# pushed (`docker build -t local-fuzzing` for a fuzz run, `test/flagger:latest` for kind)
PUSH_CMDS = [
    # docker / podman / nerdctl build -t X, buildx build --tag X, buildah bud -t X
    (re.compile(r"\b(?:docker|podman|nerdctl|buildah)\b(?:\s+buildx)?\s+(?:image\s+)?(?:build|bud)\b[^\n;&|]*"), re.compile(r"(?:-t|--tag)[= ]+(\S+)")),
    (re.compile(r"\b(?:docker|podman|nerdctl|buildah)\s+(?:image\s+)?push\b[^\n;&|]*"), re.compile(r"push\s+(?:--\S+\s+)*(\S+)")),
    (re.compile(r"\b(?:docker|podman)\s+(?:image\s+)?tag\s+\S+\s+\S+"), re.compile(r"tag\s+\S+\s+(\S+)")),
    (re.compile(r"\b(?:executor|kaniko)\b[^\n;&|]*--destination[^\n;&|]*"), re.compile(r"--destination[= ]+(\S+)")),
    (re.compile(r"\bcrane\s+(?:push|copy|cp|append|mutate)\b[^\n;&|]*"), re.compile(r"\s(\S+)\s*$")),
]


LOCAL_REGISTRY = re.compile(r"^(localhost|127\.0\.0\.1|0\.0\.0\.0|host\.docker\.internal|kind-registry|registry\.local|[\w.-]+\.local)(/|$)")


def explicit_registry(ref):
    """The reference names its registry host (ghcr.io/x, nexus.acme.example:8443/x), not Docker Hub by default."""
    first = ref.strip().strip("'\"").split("/", 1)[0]
    return "/" in ref and ("." in first or ":" in first)


def publish_scan(path, text, ctx):
    """What a repository's files say it publishes: [("oci", image)], [("pubreg", "kind|registry")]
    with the file:line of each, for provides. Literal values and same-file variables only."""
    env = literal_vars(path, text, ctx)
    out = []  # (ns, ident, line, detail)
    b = os.path.basename(path)
    if PUBLISH_TEXT.search(path):
        named, pushed = [], set()
        for n, line in enumerate(text.replace("\\\n", " ").splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            line = expand(line, env)  # $(DOCKER) build -t $(IMAGE_PREFIX)argocd
            for i, (cmd, arg) in enumerate(PUSH_CMDS):
                for c in cmd.finditer(line):
                    for a in arg.findall(c.group(0)):
                        img = image_target(a, env)
                        if img and not a.startswith("-") and not LOCAL_REGISTRY.match(img):
                            if i in (0, 2) and not re.search(r"--push\b|--output[= ]\S*push=true", c.group(0)):
                                named.append((img, n, a, explicit_registry(expand(a, env))))
                            else:
                                pushed.add(img)
                                out.append(("oci", img, n, a))
            m = re.search(r"\b(?:helm\s+push|flux\s+push\s+artifact|oras\s+push)\s.*?(oci://[^\s|;&]+)", line)
            if m and (t := image_target(m.group(1), env)):
                out.append(("oci", t, n, m.group(1)))  # helm push: a prefix, charts land under it by name
            for m in re.finditer(r"(?:--repository-url|--publish-url)[= ]+(\S+)|\bnpm\s+publish\b[^\n;&|]*--registry[= ]+(\S+)"
                                 r"|\b(?:dotnet\s+nuget|nuget)\s+push\b[^\n;&|]*?(?:-s|--source|-Source)[= ]+(\S+)", line):
                url = expand(next(g for g in m.groups() if g), env)
                kind = "pypi" if m.group(1) else "npm" if m.group(2) else "nuget"
                reg = pkg_registry(url)
                if reg:
                    out.append(("pubreg", f"{kind}|{reg}", n, url))
            m = re.search(r"\bpoetry\s+config\s+repositories\.[\w-]+\s+(\S+)", line)
            if m and (reg := pkg_registry(expand(m.group(1), env))):
                out.append(("pubreg", f"pypi|{reg}", n, m.group(1)))
            m = re.search(r"KO_DOCKER_REPO\s*[:=]\s*['\"]?([^\s'\"]+)", line)
            if m and (t := oci_ident(expand(m.group(1), env))):
                out.append(("oci", t, n, m.group(1)))  # ko pushes under it
            if re.search(r"helm/chart-releaser-action|\bcr\s+upload\b", line):
                owner, _, repo = ctx["path"].lower().partition("/")
                out.append(("pubreg", f"helm|{owner}.github.io/{repo.rsplit('/', 1)[-1]}", n, "chart-releaser (GitHub Pages)"))
        out += [("oci", img, n, a) for img, n, a, explicit in named if img in pushed or explicit]
    if re.search(r"\.ya?ml$", path):
        rows = yaml_walk(text)
        maps = yaml_maps(rows)
        uses = {}  # list item -> action
        for parent, keys in maps.items():
            if "uses" in keys:
                uses[parent] = keys["uses"][1].split("@", 1)[0].lower()
        for n, kp, v in rows:
            key = kp[-1] if kp else ""
            item = next((uses[kp[:i]] for i in range(len(kp), 0, -1) if kp[:i] in uses), "")
            vals = []
            if item == "docker/build-push-action" and "with" in kp and (key == "tags" or (kp[-2:-1] == ("tags",))):
                vals = re.split(r"[,\n]", v)
            elif item == "docker/metadata-action" and "with" in kp and (key == "images" or kp[-2:-1] == ("images",)):
                vals = [x.split(",")[0] for x in re.split(r"\n", v)]  # images: name=...,enable= -> name
            elif re.match(r"cloudbuild", b) and (kp[:1] == ("images",) and key.startswith("-")):
                vals = [v]
            elif re.match(r"\.?goreleaser", b) and (key == "image_templates" or kp[-2:-1] == ("image_templates",)
                                                       or key in ("repository",) and "kos" in kp or kp[-2:-1] == ("repositories",) and "kos" in kp):
                vals = [v]
            elif b.startswith("skaffold") and key == "image" and "artifacts" in kp and v and "/" in v.split(":", 1)[0] \
                    and "." in v.split("/", 1)[0]:
                vals = [v]  # only with a registry host: otherwise skaffold's --default-repo decides
            for x in vals:
                x = re.sub(r"^name=", "", x.strip())
                if x in ("|", ">", "|-", ">-"):
                    continue
                if x and (img := image_target(x, env)):
                    out.append(("oci", img, n, x))
    if b == "package.json":
        try:
            pc = json.loads(text).get("publishConfig") or {}
        except (ValueError, AttributeError):
            pc = {}
        if isinstance(pc, dict) and isinstance(pc.get("registry"), str) and (reg := pkg_registry(pc["registry"])):
            out.append(("pubreg", f"npm|{reg}", line_of(text, pc["registry"]), pc["registry"]))
    elif b == ".pypirc":
        for m in re.finditer(r"(?m)^\s*repository\s*[:=]\s*(\S+)", text):
            if (reg := pkg_registry(m.group(1))):
                out.append(("pubreg", f"pypi|{reg}", line_of(text, m.group(0)), m.group(1)))
    elif b == "pom.xml":
        for blk in re.finditer(r"<distributionManagement>.*?</distributionManagement>", text, re.S):
            for m in re.finditer(r"<url>\s*([^<\s]+)\s*</url>", blk.group(0)):
                if (reg := pkg_registry(expand(m.group(1), env))):
                    out.append(("pubreg", f"maven|{reg}", line_of(text, m.group(1)), m.group(1)))
        for m in re.finditer(r"<artifactId>jib-maven-plugin</artifactId>.*?<to>\s*<image>\s*([^<\s]+)\s*</image>", text, re.S):
            if (img := image_target(m.group(1), env)):
                out.append(("oci", img, line_of(text, m.group(1)), m.group(1)))
    elif b.endswith((".gradle", ".gradle.kts")):
        for blk in re.finditer(r"publishing\s*\{.*?repositories\s*\{(.*?)\n\s*\}", text, re.S):
            for m in re.finditer(r"url\s*(?:=|\()?\s*(?:uri\()?\s*['\"]([^'\"]+)['\"]", blk.group(1)):
                if (reg := pkg_registry(m.group(1))):
                    out.append(("pubreg", f"maven|{reg}", line_of(text, m.group(1)), m.group(1)))
        for m in re.finditer(r"\bjib\b[^\n]*?\{[^}]*?\bto\b\s*\{[^}]*?\bimage\s*=\s*['\"]([^'\"]+)['\"]|jib\.to\.image\s*=\s*['\"]([^'\"]+)['\"]", text, re.S):
            raw = m.group(1) or m.group(2)
            if (img := image_target(raw, env)):
                out.append(("oci", img, line_of(text, raw), raw))
    elif b == "Cargo.toml":
        m = re.search(r"(?m)^\s*publish\s*=\s*\[([^\]]*)\]", text)
        if m:
            for name in re.findall(r"['\"]([\w-]+)['\"]", m.group(1)):
                ctx.setdefault("_cargo_publish", []).append((path, line_of(text, m.group(0)), name))
                ctx.setdefault("_finish", set()).add(registries_finish)
    if re.search(r"(^|/)\.cargo/config(\.toml)?$", path):
        for m in re.finditer(r"(?ms)^\[registries\.([\w-]+)\]\s*\n(?:[^\[]*?)\bindex\s*=\s*['\"]([^'\"]+)['\"]", text):
            ctx.setdefault("_cargo_index", {})[m.group(1)] = m.group(2)
    for m in re.finditer(r"\bcargo\s+publish\b[^\n;&|]*--registry[= ]+([\w-]+)", text):
        ctx.setdefault("_cargo_publish", []).append((path, line_of(text, m.group(0)), m.group(1)))
        ctx.setdefault("_finish", set()).add(registries_finish)
    # a local test registry (kind, `flux push artifact oci://localhost:5000/...`) publishes nothing
    return [o for o in out if not (o[0] == "oci" and LOCAL_REGISTRY.match(o[1]))]


def registries_finish(ctx):
    """Cargo publish targets named in Cargo.toml / CI, resolved through .cargo/config registries."""
    prov = []
    for _path, _n, name in ctx.get("_cargo_publish", ()):
        idx = ctx.get("_cargo_index", {}).get(name)
        if idx and (reg := pkg_registry(idx)):
            prov.append(("pubreg", f"crates|{reg}"))
    return prov, []


def extract(texts, ctx):
    """Run the extractors over {path: text}, then the repository-wide finishers they registered
    (jvm_finish): (provides, requires [(via, ns, ident, file, line, detail)])."""
    provides, requires = [], []
    for path, text in texts.items():
        # YAML with no extractor of its own was picked as deploy YAML (plan_files, deploy_candidate)
        x = extractor_for(path) or (x_deploy_yaml if re.search(r"\.ya?ml$", path, re.I) else None)
        if not x:
            continue
        p, r = x(path, text, ctx)
        provides += p
        requires += [(via, ns, ident, path, line, detail) for via, ns, ident, line, detail in r]
        # what the file says the repository publishes: images, OCI charts, package registries
        provides += [(ns, ident) for ns, ident, _line, _detail in publish_scan(path, text, ctx)]
    for fn in sorted(ctx.get("_finish", ()), key=lambda f: f.__name__):
        p, r = fn(ctx)
        provides += p
        requires += r
    return provides, requires


def scan_repo(prov, repo, max_files=MAX_FILES, max_tree_entries=MAX_TREE_ENTRIES):
    """Read a repository's tree and manifest files: (provides, requires, readme, files, note, gaps).

    gaps: [(kind, found, read, detail)], everything that left the scan incomplete (GAP_KINDS)."""
    host = prov.host
    # identities never carry a port (https and ssh ports differ for the same repository)
    ctx = {"host": host.lower().split(":", 1)[0], "path": repo["path"], "provider": prov.name, "name": repo["name"],
           "git": git_ident(repo["clone_https"]) or norm_path(f"{host}/{repo['path']}")}
    provides = [("git", ctx["git"])] + tf_provides(repo)
    if prov.name == "gitlab" and repo.get("_id"):  # CI jobs name projects by id in API URLs
        provides.append(("gitlab-project", f"{ctx['host']}#{repo['_id']}"))
    if repo.get("empty") or not repo.get("default_branch"):
        return provides, [], "", [], "empty repository", []
    files, cut = prov.tree(repo, max_tree_entries)
    gaps = [("tree-truncated", len(files), None, cut)] if cut else []
    note, requires, readme, read = "", [], "", []
    rd = next((p for p, _ in files if "/" not in p and re.match(r"(?i)^readme(\.(md|markdown|rst|txt))?$", p)), None)
    picked, found, large = plan_files(files, max_files)
    # GitHub / GitLab: the README and every picked file through a few GraphQL queries; the rest one by one
    batch = prov.read_many(repo, ([rd] if rd else []) + [p for p, _ in picked]) if hasattr(prov, "read_many") else {}

    def read_one(path):
        if path in batch:
            if batch[path] is None:
                raise NotFound(path)
            return batch[path]
        return prov.read(repo, path)

    if rd:
        try:
            readme = readme_summary(read_one(rd))
        except NotFound:
            pass
    if found > len(picked):
        gaps.append(("manifest-cap", found, len(picked), f"--max-files {max_files}"))
    tests = sum(1 for p, _ in files if extractor_for(p) is x_testcontainers and not TESTCODE_SKIP.search(p))
    if tests > TESTCODE_MAX:  # their images and git URLs (dev edges) may be missing
        gaps.append(("testcode-cap", tests, TESTCODE_MAX, f"at most {TESTCODE_MAX} a repository"))
    if large:
        more = f" (+{len(large) - 5} more)" if len(large) > 5 else ""
        gaps.append(("file-too-large", len(large), 0, ", ".join(large[:5]) + more))
    texts = {}
    for path, _x in picked:
        try:
            texts[path] = read_one(path)
        except NotFound:
            continue
        read.append(path)
    p, requires = extract(texts, ctx)
    provides += p
    if any(extractor_for(f) is x_dockerfile for f in texts):
        provides.append(("image", repo["path"].lower()))
    # drop duplicates, keep the first file:line of each
    seen, req = set(), []
    for row in requires:
        # images with the same path on two registries are two references (another account's ECR)
        k = row[:3] + ((oci_ident(row[5]),) if row[1] == "image" else ())
        if k not in seen:
            seen.add(k)
            req.append(row)
    return sorted(set(provides)), req, readme, read, note, gaps


def build_graph(t, provider, host, org, cache=None, jobs=8, max_files=MAX_FILES, full=False, parent="",
                log=print, max_tree_entries=MAX_TREE_ENTRIES, internal=None):
    """Build (or incrementally refresh) one graph; returns (path, stats, subgroup paths).

    A repository is rescanned when it changed, when its last scan failed, and every repository is
    when the scanner version or the limits differ from the last build's. internal: ["ns:prefix"]
    replaces the stored list; None keeps it."""
    prov = PROVIDER_CLASS[provider](t, host)
    t0 = time.time()
    repos = prov.list_repos(org)
    subs = prov.subgroups(org)
    dbp = graph_path(host, org, cache)
    limits = {"scanner": str(SCANNER), "max_files": str(max_files), "max_tree_entries": str(max_tree_entries)}
    old, ometa = {}, {}
    if os.path.exists(dbp):
        try:
            odb = sqlite3.connect(dbp)
            ometa = dict(odb.execute("SELECT key, value FROM meta"))
            changed = [f"{k} {ometa.get(k, '1' if k == 'scanner' else '?')} -> {v}" for k, v in limits.items()
                       if ometa.get(k) != v]
            if ometa.get("schema") != str(SCHEMA) or full:
                odb.close()
            elif changed:
                log(f"{host}/{org}: {', '.join(changed)}: rescanning every repository")
                odb.close()
            else:
                for row in odb.execute("SELECT path, last_activity, default_branch, note FROM repos"):
                    old[row[0]] = row[1:]
                old["__db__"] = odb
        except sqlite3.Error:
            old = {}
    if internal is None:
        internal = json.loads(ometa.get("internal") or "[]")
    stats = {"repos": len(repos), "scanned": 0, "reused": 0, "failed": 0, "requires": 0, "incomplete": 0}
    results = {}

    def work(r):
        o = old.get(r["path"])
        if o and o[0] == r["last_activity"] and o[1] == r["default_branch"] and not (o[2] or "").startswith("error"):
            return r, None
        if provider == "gitea" and r.get("topics") is None:
            r["topics"] = prov.topics(r)
        try:
            res = scan_repo(prov, r, max_files, max_tree_entries)
            if provider == "gitlab" and not r.get("_lang_from_gql") and not (r.get("empty") or not r.get("default_branch")):
                r["language"] = prov.language(r)
            return r, res
        except ApiError as e:
            if isinstance(e, AuthError):
                raise
            err = str(e)[:300]
            return r, ([("git", git_ident(r["clone_https"]) or "")], [], "", [], f"error: {err}",
                       [("scan-failed", None, None, err)])

    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, jobs)) as ex:
        for r, res in ex.map(work, repos):
            results[r["path"]] = (r, res)

    os.makedirs(os.path.dirname(dbp), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(dbp), prefix=".map-", suffix=".db")
    os.close(fd)
    db = sqlite3.connect(tmp)
    db.executescript(DDL)
    odb = old.get("__db__")
    stamp = iso(now())
    for path, (r, res) in sorted(results.items()):
        if res is None:  # unchanged since the last build: copy its rows
            orow = odb.execute("SELECT language, readme, files, note, scanned_at, topics FROM repos WHERE path=?", (path,)).fetchone()
            lang, readme, files, note, scanned = orow[:5]
            if provider == "gitlab":
                r["language"] = lang
            if r.get("topics") is None:
                r["topics"] = json.loads(orow[5] or "[]")
            db.executemany("INSERT INTO provides VALUES (?,?,?)",
                           odb.execute("SELECT * FROM provides WHERE repo=?", (path,)))
            db.executemany("INSERT INTO requires VALUES (?,?,?,?,?,?,?)",
                           odb.execute("SELECT * FROM requires WHERE repo=?", (path,)))
            db.executemany("INSERT INTO gaps VALUES (?,?,?,?,?)",
                           odb.execute("SELECT * FROM gaps WHERE repo=?", (path,)))
            stats["reused"] += 1
        else:
            provides, requires, readme, files, note, gaps = res
            files, scanned = json.dumps(files), stamp
            db.executemany("INSERT INTO provides VALUES (?,?,?)", [(path, ns, i) for ns, i in provides if i])
            db.executemany("INSERT INTO requires VALUES (?,?,?,?,?,?,?)", [(path,) + row for row in requires])
            db.executemany("INSERT INTO gaps VALUES (?,?,?,?,?)", [(path,) + g for g in gaps])
            stats["failed" if note.startswith("error") else "scanned"] += 1
        db.execute("INSERT INTO repos VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            path, r["name"], r["description"], json.dumps(sorted(r.get("topics") or [])), r["language"],
            r["default_branch"], int(r["archived"]), int(r["fork"]), r["last_activity"], r["web_url"],
            r["clone_https"], r["clone_ssh"], readme, files, note, scanned))
    stats["requires"] = db.execute("SELECT COUNT(*) FROM requires").fetchone()[0]
    stats["incomplete"] = db.execute("SELECT COUNT(DISTINCT repo) FROM gaps").fetchone()[0]
    db.executemany("INSERT INTO subgroups VALUES (?)", [(s,) for s in subs])
    meta = {"schema": str(SCHEMA), "provider": provider, "host": host, "org": org, "parent": parent,
            "built_at": stamp, "seconds": f"{time.time() - t0:.1f}", "api_calls": str(t.calls),
            "internal": json.dumps(sorted(set(internal))), **limits}
    db.executemany("INSERT INTO meta VALUES (?,?)", meta.items())
    db.commit()
    db.close()
    if odb:
        odb.close()
    os.replace(tmp, dbp)
    return dbp, stats, subs


def parse_target(target, provider=None):
    """'https://host/org[/sub]', 'host/org' or 'org' (with --provider github/gitlab) -> (provider, host, org)."""
    t = re.sub(r"^[a-z]+://", "", target.strip()).strip("/")
    if "/" not in t:
        host = {"github": "github.com", "gitlab": "gitlab.com", "gitea": "gitea.com"}.get(provider or "github")
        org = t
    else:
        first, rest = t.split("/", 1)
        if "." in first or ":" in first or first == "localhost":
            host, org = first, rest
        else:
            host = {"github": "github.com", "gitlab": "gitlab.com", "gitea": "gitea.com"}.get(provider or "github")
            org = t
    provider = provider or KNOWN_HOSTS.get(host)
    if not provider:
        raise SystemExit(f"dungeon-map: cannot tell which provider {host} runs; pass --provider github|gitlab|gitea")
    if provider == "github":
        org = org.split("/")[0]
    return provider, host, org


SNAPSHOT_FILE = "snapshot.json"


def snapshot_target(d):
    """(target, provider) a saved snapshot directory names in its snapshot.json, or (None, None)."""
    try:
        with open(os.path.join(d, SNAPSHOT_FILE), encoding="utf-8") as f:
            s = json.load(f)
        return s.get("target"), s.get("provider")
    except (OSError, ValueError, AttributeError):
        return None, None


INTERNAL_NS = ("git", "go", "npm", "pypi", "maven", "image", "tfreg", "helm", "nuget", "gradle-plugin", "crates",
               "cmake", "conan", "vcpkg", "cocoapods", "bazel", "gems", "composer", "pub", "hex", "jsr")


def cmd_build(a):
    bad = [e for e in a.internal or [] if e.partition(":")[0] not in INTERNAL_NS or not e.partition(":")[2]]
    if bad:
        print(f"dungeon-map: --internal takes NS:PREFIX with NS one of {', '.join(INTERNAL_NS)}: {', '.join(bad)}",
              file=sys.stderr)
        return 2
    provider, host, org = parse_target(a.target, a.provider)
    cache = a.cache
    if a.from_dir:
        with open(os.path.join(a.from_dir, "responses.json"), encoding="utf-8") as f:
            t = ReplayTransport(json.load(f))
    else:
        t = CliTransport(provider, host, timeout=a.timeout)
    if a.save:
        t = RecordingTransport(t)
    todo, built = [(org, "")], []
    try:
        while todo:
            o, parent = todo.pop(0)
            dbp, st, subs = build_graph(t, provider, host, o, cache=cache, jobs=a.jobs, max_files=a.max_files,
                                        full=a.full, parent=parent, max_tree_entries=a.max_tree_entries,
                                        internal=a.internal)
            built.append(o)
            inc = f", {st['incomplete']} incomplete" if st["incomplete"] else ""
            print(f"{host}/{o}: {st['repos']} repos ({st['scanned']} scanned, {st['reused']} unchanged, "
                  f"{st['failed']} failed{inc}), {st['requires']} references -> {dbp}")
            if subs and a.subgroups:
                todo += [(s, o) for s in subs]
            elif subs:
                print(f"  {len(subs)} subgroups not built (--no-subgroups): {', '.join(subs[:5])}")
    except AuthError as e:
        print(f"dungeon-map: {e}", file=sys.stderr)
        return 3
    except NotFound as e:
        print(f"dungeon-map: {host}/{org} not found ({e}); check the org/group path and your access", file=sys.stderr)
        return 2
    except ApiError as e:
        print(f"dungeon-map: {e}", file=sys.stderr)
        return 2
    except OSError as e:  # a read-only cache (an eval or other sandbox): say so, no traceback
        print(f"dungeon-map: cannot write the map under {cache or CACHE} ({e.strerror or e}); give --cache a writable "
              f"directory{', or query the saved responses directly: compass run.sh --from ' + a.from_dir + ' ...' if a.from_dir else ''}",
              file=sys.stderr)
        return 2
    finally:
        if a.save and isinstance(t, RecordingTransport):
            os.makedirs(a.save, exist_ok=True)
            with open(os.path.join(a.save, "responses.json"), "w", encoding="utf-8") as f:
                json.dump(t.saved, f, indent=1, sort_keys=True)
            # what the responses are of, so `compass --from DIR` can replay them without being told
            with open(os.path.join(a.save, SNAPSHOT_FILE), "w", encoding="utf-8") as f:
                json.dump({"target": f"{host}/{org}", "provider": provider}, f, indent=1)
                f.write("\n")
    m = load_map(cache)
    gks = {f"{host.lower()}/{o}" for o in built}
    n_edges = sum(1 for e in m.edges if e["src_graph"] in gks)
    print(f"map: {len(m.graphs)} graphs, {len(m.repos)} repos, {len(m.edges)} cross-repository edges "
          f"({n_edges} from what was just built)")
    n_inc = sum(1 for r in m.repos.values() if r["graph"] in gks and r["gaps"])
    n_unr = sum(1 for u in m.unresolved if u["src_graph"] in gks)
    if n_inc or n_unr:
        print(f"gaps: {n_inc} repositories read incompletely, {n_unr} internal references with no "
              f"repository in the map; list them: run.sh gaps")
    if m.unresolved_hint:
        print(m.unresolved_hint)
    return 0


# --------------------------------------------------------------------------------- read side
class Map:
    """Every cached graph loaded at once, with requires resolved to edges between repositories."""

    def __init__(self):
        self.graphs = {}   # "host/org" -> meta dict (+ path)
        self.repos = {}    # "host/path" -> repo dict (+ graph)
        self.edges = []    # {src, dst, via, ns, ident, file, line, detail, match, src_graph}
        self.unresolved_hint = ""
        self.unresolved = []  # internal requires that resolve to no repository (internal_rules)
        self.internal_hints = []  # [(ns, prefix, packages)]: shared names worth --internal
        # references to a self-hosted host of the map, in a group / org that is not built
        self.outside = []  # {src, via, kind, ns, ident, file, line, host, provider, group}
        self.pins = {}     # repo key -> [(tool and version, file, line)]: the toolchain it expects
        self.registries = None  # Registries: what is published where, and registries.json
        self.provenance_gaps = []  # registry lookups skipped (not logged in, no CLI): run.sh provenance
        # (ns, ident) -> ({repo keys}, how) and (ns, ident) -> why it is the org's ("" if not),
        # with load_map's matching rules: build-verify maps fetched dependencies back through them
        self.lookup = lambda ns, ident: (set(), "")
        self.internal = lambda ns, ident: ""

    def out_edges(self, key):
        return [e for e in self.edges if e["src"] == key]

    def in_edges(self, key):
        return [e for e in self.edges if e["dst"] == key]

    def unresolved_from(self, key):
        return [u for u in self.unresolved if u["src"] == key]

    def resolve(self, name):
        """A repository key from 'host/path', 'path', a URL, or a bare name -> [keys]."""
        n = name.strip().rstrip("/")
        g = git_ident(n) if ("://" in n or n.startswith("git@")) else None
        if g and g in self.repos:
            return [g]
        n = n.lower().removesuffix(".git")
        if n in self.repos:
            return [n]
        hits = [k for k in self.repos if k.split("/", 1)[1] == n]
        if hits:
            return hits
        return [k for k in self.repos if k.rsplit("/", 1)[1] == n]


def find_graphs(cache=None):
    root = cache or CACHE
    out = []
    for d, _, files in os.walk(root):
        if "map.db" in files:
            out.append(os.path.join(d, "map.db"))
    return sorted(out)


def quality(ns, how):
    """How sure a match is, strongest first: registry (the registry + path or the package registry
    a repository publishes to), exact, name (a path prefix), image-path (an image matched by its path
    convention, whatever the registry: ghcr.io/acme/web and registry.example/acme/web both give
    acme/web), name-only (the artifact's name alone, under a registry the org publishes to)."""
    if how in ("registry", "name-only", "provenance"):
        return how
    return "image-path" if ns == "image" else ("name" if how == "prefix" else how)


REGISTRIES_FILE = "registries.json"
QUALITY_RANK = {"registry": 0, "provenance": 1, "exact": 2, "name": 3, "image-path": 4, "name-only": 5}


class Registries:
    """What the map knows about registries: the images each repository publishes, the package
    registries each publishes to and consumes from, and the per-map registries.json (virtual /
    remote repositories that aggregate a local one, extra org registries). No credentials."""

    def __init__(self, m, provides, requires, configs):
        self.oci = {i: k for (ns, i), k in provides.items() if ns == "oci"}
        self.virtual, self.org_roots = {}, {}
        for cfg in configs:
            for v, members in (cfg.get("virtual") or {}).items():
                key = self.norm(v)
                self.virtual.setdefault(key, set()).update(self.norm(x) for x in members)
            for r in cfg.get("org") or []:
                self.org_roots.setdefault(self.norm(r), "registries.json")
        orgs = {re.sub(r"[-_.]", "", g["org"].split("/", 1)[0].lower()) for g in m.graphs.values()}
        for i, keys in self.oci.items():
            root = org_registry_root(i)
            host, _, owner = (root or "").partition("/")
            # on a shared public host only the org's own namespace is the org's: fluxcd's demo
            # script pushing docker.io/stefanprodan/podinfo doesn't make stefanprodan's namespace fluxcd's
            if root and (host not in SHARED_REGISTRY_HOSTS or re.sub(r"[-_.]", "", owner.split("/", 1)[0]) in orgs):
                self.org_roots.setdefault(root, sorted(keys)[0])
        self.pub = {}   # repo -> {kind: {registry}}
        for (ns, i), keys in provides.items():
            if ns == "pubreg" and "|" in i:
                kind, reg = i.split("|", 1)
                for k in keys:
                    self.pub.setdefault(k, {}).setdefault(kind, set()).add(reg)
        self.cons = {}  # repo -> {kind: {scope: {registry}}}
        for src, via, _ns, ident, f, _line, detail, _gk in requires:
            if via != "registry":
                continue
            kind, reg = registry_kind(f), pkg_registry(ident)
            if kind and reg:
                sc = re.search(r"(@[\w.\-]+):", detail or "")
                self.cons.setdefault(src, {}).setdefault(kind, {}).setdefault(sc.group(1) if sc else "", set()).add(reg)
        # a publisher's own .npmrc names the registry of its scope
        npm = {}
        for (ns, i), keys in provides.items():
            if ns == "npm" and i.startswith("@"):
                for k in keys:
                    npm.setdefault(k, set()).add(i.split("/", 1)[0])
        for k, scopes in npm.items():
            for sc in scopes:
                for reg in self.cons.get(k, {}).get("npm", {}).get(sc, ()):
                    self.pub.setdefault(k, {}).setdefault("npm", set()).add(reg)
        for regs in self.pub.values():
            for kind, rs in regs.items():
                for r in rs:
                    if not public_pkg_registry(r):
                        self.org_roots.setdefault(f"{kind}|{r}", "")

    @staticmethod
    def norm(x):
        return pkg_registry(x) if "://" in x else (x or "").strip().strip("/").lower()

    def expand(self, x):
        """x and every registry a virual / remote one at x aggregates (transitively)."""
        out, todo = set(), [x]
        while todo:
            y = todo.pop()
            if y not in out:
                out.add(y)
                todo += list(self.virtual.get(y, ()))
        return out

    def image(self, oid):
        """(repos, image) publishing this image: exact, then the longest published prefix (a ko
        repository, a helm push target); a virtual Docker repository is looked through."""
        cands = {oid}
        for v in self.virtual:
            if oid.startswith(v + "/"):
                cands |= {mem + oid[len(v):] for mem in self.expand(v) - {v}}
        for c in sorted(cands):
            if c in self.oci:
                return self.oci[c], c
        for c in sorted(cands):
            parts = c.split("/")
            for i in range(len(parts) - 1, 1, -1):
                pre = "/".join(parts[:i])
                if pre in self.oci:
                    return self.oci[pre], pre
        return None

    def root_of(self, oid):
        """The org registry an image reference is under, and who publishes to it ("" from config)."""
        root = org_registry_root(oid)
        cands = {root} if root else set()
        for v in self.virtual:
            if oid.startswith(v + "/"):
                cands.add(v)
        for c in cands:
            if c in self.org_roots:
                return c, self.org_roots[c]
            if any(mem in self.org_roots for mem in self.expand(c)):
                return c, ""
        return None

    def consumed(self, src, kind, name):
        """The registries a repository resolves this package from (npm: its scope's, else the default)."""
        regs = self.cons.get(src, {}).get(kind, {})
        if kind == "npm" and name.startswith("@") and name.split("/", 1)[0] in regs:
            return regs[name.split("/", 1)[0]]
        return regs.get("", set()) | (set().union(*regs.values()) if kind != "npm" and regs else set())

    def package(self, src, dst, kind, name, detail):
        """(quality, registry) of a package edge src -> dst, or None to drop it: dst publishes to
        a private registry and src resolves the name from public registries only (a same-named
        public package)."""
        pub = self.pub.get(dst, {}).get(kind, set())
        if not pub:
            return None, None
        if kind == "helm":
            m = re.search(r"((?:https?|oci)://\S+)", detail or "")
            cons = {pkg_registry(m.group(1))} - {None} if m else set()
        else:
            cons = self.consumed(src, kind, name)
        reach = set().union(*(self.expand(c) for c in cons)) if cons else set()
        both = pub & reach
        if both:
            return "registry", sorted(both)[0]
        if cons and all(public_pkg_registry(c) for c in cons) and not any(public_pkg_registry(p) for p in pub):
            return "drop", None
        return "name-only", sorted(pub)[0]


def apply_provenance(m, lookup):
    """What `run.sh provenance` found in the registries: an unresolved reference with a traced
    source becomes an edge (the consumer's own via, quality provenance, the evidence); a name-only
    or path-matched image edge is confirmed or moved to the repository the registry names."""
    prov = {}
    for gk, meta in m.graphs.items():
        st = read_provenance(meta)
        prov.update(st.get("lookups") or {})
        m.provenance_gaps += [{"graph": gk, "ref": ref, **g} for ref, g in sorted((st.get("gaps") or {}).items())]
    if not prov:
        return

    def traced(ref):
        r = prov.get((ref or "").strip().strip("'\"").replace("oci://", ""))
        g = git_ident(r["source"]) if r and r.get("source") else None
        return (lookup("git", g)[0], r) if g else (set(), None)

    def evidence(r):
        return {"source": r["source"], "revision": r.get("revision", ""), "evidence": r.get("evidence", ""),
                "digest": r.get("digest", "")}

    keep = []
    for u in m.unresolved:
        dsts, r = traced(u["detail"] if u["ns"] == "image" else u["ident"]) if u["ns"] in ("image", "npm") else (set(), None)
        dsts = {d for d in dsts if d != u["src"]}
        if not dsts:
            keep.append(u)
            continue
        for dst in sorted(dsts):
            m.edges.append({"src": u["src"], "dst": dst, "via": u["via"], "kind": u["kind"], "ns": u["ns"], "ident": u["ident"],
                            "file": u["file"], "line": u["line"], "detail": u["detail"], "match": "provenance",
                            "quality": "provenance", "src_graph": u["src_graph"], "heuristic": False, "registry": None,
                            "provenance": evidence(r)})
    m.unresolved = keep
    for e in m.edges:
        if e["ns"] == "image" and e["quality"] in ("name-only", "image-path"):
            dsts, r = traced(e["detail"])
            if dsts and e["dst"] not in dsts:
                e["dst"] = sorted(dsts)[0]  # the registry's record beats a guess by name or path
            if dsts:
                e.update({"match": "provenance", "quality": "provenance", "provenance": evidence(r)})


def load_map(cache=None, hosts=None):
    m = Map()
    provides = {}  # (ns, ident) -> {repo keys}
    requires = []
    extra = []     # the per-map internal prefixes (build --internal NS:PREFIX)
    configs = []   # each graph's registries.json
    for p in find_graphs(cache):
        try:
            db = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
            meta = dict(db.execute("SELECT key, value FROM meta"))
        except sqlite3.Error:
            continue
        if meta.get("schema") != str(SCHEMA) or (hosts and meta["host"] not in hosts):
            db.close()
            continue
        host, gk = meta["host"].lower(), f"{meta['host'].lower()}/{meta['org']}"
        meta["path"] = p
        meta["subgroups"] = [r[0] for r in db.execute("SELECT path FROM subgroups")]
        cfg = os.path.join(os.path.dirname(p), REGISTRIES_FILE)
        if os.path.exists(cfg):
            try:
                with open(cfg, encoding="utf-8") as fh:
                    configs.append(json.load(fh))
            except (OSError, ValueError):
                pass
        cols = [c[1] for c in db.execute("PRAGMA table_info(repos)")]
        n = 0
        for row in db.execute("SELECT * FROM repos"):
            r = dict(zip(cols, row, strict=True))
            r["topics"] = json.loads(r["topics"] or "[]")
            r["files"] = json.loads(r["files"] or "[]")
            r["graph"], r["host"], r["provider"] = gk, meta["host"], meta["provider"]
            key = f"{host}/{r['path'].lower()}"
            r["key"] = key
            m.repos[key] = r
            n += 1
        meta["repos"] = n
        m.graphs[gk] = meta
        for r in m.repos.values():
            r.setdefault("gaps", [])
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='gaps'").fetchone():
            for repo, kind, found, read, detail in db.execute("SELECT * FROM gaps"):
                r = m.repos.get(f"{host}/{repo.lower()}")
                if r is not None:
                    r["gaps"].append({"kind": kind, "found": found, "read": read, "detail": detail})
        extra += json.loads(meta.get("internal") or "[]")
        for repo, ns, ident in db.execute("SELECT repo, ns, ident FROM provides"):
            r = m.repos.get(f"{host}/{repo.lower()}")
            if ns == "go" and r and r.get("fork") and not ident.startswith(f"{host.split(':', 1)[0]}/{repo.lower()}"):
                # a fork keeps upstream's module path (github.com/go-git/go-billy/v5 in fluxcd/go-billy):
                # Go fetches that path from upstream, so the fork provides it to nobody
                continue
            provides.setdefault((ns, ident), set()).add(f"{host}/{repo.lower()}")
        for repo, via, ns, ident, f, line, detail in db.execute("SELECT * FROM requires"):
            requires.append((f"{host}/{repo.lower()}", via, ns, ident, f, line, detail, gk))
        db.close()

    by_ns = {}
    for (ns, ident), keys in provides.items():
        by_ns.setdefault(ns, {})[ident] = keys

    def lookup(ns, ident):
        idx = by_ns.get(ns, {})
        if ident in idx:
            return idx[ident], "exact"
        if ns in ("git", "go", "image"):
            parts = ident.split("/")
            for i in range(len(parts) - 1, 1 if ns != "image" else 0, -1):
                pre = "/".join(parts[:i])
                if pre in idx:
                    return idx[pre], "prefix"
        if ns == "go":  # go module paths are usually repository URLs
            hit, how = lookup("git", ident)
            if hit:
                return hit, how
        return set(), ""

    seen = set()
    internal, m.internal_hints = internal_rules(m, provides, extra)
    # self-hosted hosts of the map (identities carry no port): host -> (host as built, provider)
    own_hosts = {g["host"].lower().split(":", 1)[0]: (g["host"], g["provider"]) for g in m.graphs.values()
                 if g["host"].lower().split(":", 1)[0] not in SHARED_GO_HOSTS}
    lock_rows = []
    regs = m.registries = Registries(m, provides, requires, configs)
    edge_at = {}
    for src, via, ns, ident, f, line, detail, gk in requires:
        if via in LOCK_VIAS:  # transitive evidence: an edge only where nothing else links the two
            lock_rows.append((src, via, ns, ident, f, line, detail, gk))
            continue
        if via == "toolpin":
            m.pins.setdefault(src, []).append((ident, f, line))
            continue
        if ns == "computed":
            if why := computed_why(m, regs, ident):
                m.unresolved.append({"src": src, "via": via, "kind": VIA_KIND.get(via, "build"), "ns": ns, "ident": ident,
                                     "file": f, "line": line, "detail": detail, "src_graph": gk, "why": why})
            continue
        # an image: the registry + path a repository publishes first, then the path convention
        oid = oci_ident(detail) if ns == "image" and detail else None
        hit = regs.image(oid) if oid else None
        dsts, how = (hit[0], "registry") if hit else lookup(ns, ident)
        used = hit[1] if hit else None
        if oid and not dsts and not hit:
            under = regs.root_of(oid)
            if under:  # under an org registry, nothing publishes it: the repository named like it, weaker
                name = oid.rsplit("/", 1)[-1]
                dsts = {k for k, r in m.repos.items() if r["name"].lower() == name and k != src}
                how, used = ("name-only", under[0]) if dsts else (how, None)
        if src in dsts:
            # the repository provides it itself ("vue-router": "workspace:*" in vuejs/router): satisfied
            # inside, even if another repository declares the same name (the Vue 2 vuejs/vue-router)
            dsts = set()
            how = "self"
        if len(dsts) > 1:
            # One name, several repositories: an archived old home (opentelemetry-js-api still
            # provides @opentelemetry/api), a mirror or a fork. Prefer the live, non-fork ones.
            live = {d for d in dsts if not (m.repos.get(d, {}).get("archived") or m.repos.get(d, {}).get("fork"))}
            dsts = live or dsts
        why = "" if dsts or how == "self" else internal(ns, ident)
        if not dsts and how != "self" and ns == "gitlab-project" and ident.split("#", 1)[0] in {
                g["host"].lower().split(":", 1)[0] for g in m.graphs.values()}:
            why = f"no repository in the map has this project id (glab api projects/{ident.split('#', 1)[1]} names it)"
        if not dsts and how != "self" and not why and oid and (under := regs.root_of(oid)):
            why = f"registry {under[0]} is the org's" + (f" ({under[1].split('/', 1)[1]} publishes to it)" if under[1] else
                                                         f" ({REGISTRIES_FILE})") + f"; no repository publishes {oid}"
        if not dsts and how != "self" and not why and ns == "npm" and ident.startswith("@"):
            for r in regs.consumed(src, "npm", ident):
                if f"npm|{r}" in regs.org_roots:
                    why = f"npm scope {ident.split('/', 1)[0]} resolves from the org registry {r}"
        kind = VIA_KIND.get(via, "build")
        row = {"src": src, "via": via, "kind": kind, "ns": ns, "ident": ident, "file": f, "line": line,
               "detail": detail, "src_graph": gk}
        # a short `uses: owner/repo@v` names no host: Gitea fetches it from DEFAULT_ACTIONS_URL
        # (github.com unless configured), so only a full URL counts as this host's
        short_use = via in ("action", "workflow") and "://" not in (detail or "")
        if dsts or how == "self" or (src, ns, ident) in seen:
            pass
        elif why:
            seen.add((src, ns, ident))
            m.unresolved.append({**row, "why": why})
        elif ns in ("git", "go") and not short_use and ident.count("/") >= 2 and ident.split("/", 1)[0] in own_hosts:
            seen.add((src, ns, ident))
            host, prov = own_hosts[ident.split("/", 1)[0]]
            m.outside.append({**row, "host": host, "provider": prov, "group": ident.split("/")[1]})
        pkind = next((k for k, v in PKG_NS.items() if v == ns), None)
        for dst in sorted(dsts):
            if dst == src:
                continue
            if (src, dst, via) in seen:
                # found twice (a Chart.yaml OCI dependency by name and by its registry path): keep the stronger
                q2 = quality(ns, "registry" if how == "registry" else how)
                old = edge_at.get((src, dst, via))
                if old and QUALITY_RANK.get(q2, 9) < QUALITY_RANK.get(old["quality"], 9) and q2 == "registry":
                    old.update({"ns": ns, "ident": ident, "file": f, "line": line, "detail": detail, "match": how,
                                "quality": q2, "registry": used})
                continue
            q, reg = (regs.package(src, dst, pkind, ident, detail) if pkind and how != "registry" else (None, None))
            if q == "drop":
                continue  # a public package of the same name
            seen.add((src, dst, via))
            h = q or how
            m.edges.append({"src": src, "dst": dst, "via": via, "kind": kind, "ns": ns, "ident": ident, "file": f,
                            "line": line, "detail": detail, "match": how, "quality": quality(ns, h), "src_graph": gk,
                            "heuristic": via in HEURISTIC_VIAS, "registry": reg or used})
            edge_at[(src, dst, via)] = m.edges[-1]
    apply_provenance(m, lookup)
    # build-verify maps what a build really fetched back to repositories with the same rules
    m.lookup, m.internal = lookup, internal
    linked = {(e["src"], e["dst"]) for e in m.edges}
    for src, via, ns, ident, f, line, detail, gk in lock_rows:
        dsts, how = lookup(ns, ident)
        if src in dsts:
            continue  # the repository's own package
        if len(dsts) > 1:
            live = {d for d in dsts if not (m.repos.get(d, {}).get("archived") or m.repos.get(d, {}).get("fork"))}
            dsts = live or dsts
        for dst in sorted(dsts):
            if dst == src or (src, dst) in linked:
                continue
            linked.add((src, dst))
            m.edges.append({"src": src, "dst": dst, "via": via, "kind": VIA_KIND[via], "ns": ns, "ident": ident,
                            "file": f, "line": line, "detail": detail, "match": how, "quality": quality(ns, how), "src_graph": gk, "heuristic": False})
    return m


def name_token(name):
    """The leading word of a package name: opentelemetry-sdk -> opentelemetry."""
    return re.split(r"[-_.]", name, maxsplit=1)[0] if re.search(r"[-_.]", name) else ""


def internal_rules(m, provides, extra=()):
    """(internal, hints): internal(ns, ident) says why ident is the org's own ("" when it is not);
    hints are --internal prefixes worth suggesting.

    The org's namespaces come from what its non-fork repositories provide (a fork carries its
    upstream's names): the host/org path of each graph (git, go), the org path as an image path,
    Go vanity domains, npm scopes, Maven groupIds (and their children), Terraform registry owners,
    and extra ("ns:prefix", from build --internal). A shared leading name is not a namespace: on
    PyPI or unscoped npm anyone can publish opentelemetry-instrumentation-foo (traceloop publishes
    34 of them), so it is only suggested, as ("pypi", "opentelemetry-", packages), when it matches
    the org's name and two or more of the org's packages carry it."""
    rules = {}  # ns -> {prefix: why}

    def add(ns, prefix, why):
        rules.setdefault(ns, {}).setdefault(prefix, why)

    org_words = set()
    for meta in m.graphs.values():
        h, org = meta["host"].lower().split(":", 1)[0], meta["org"].lower()
        for ns in ("git", "go"):
            add(ns, f"{h}/{org}/", f"under {h}/{org}/")
        add("image", f"{org}/", f"image path {org}/")
        for seg in org.split("/"):
            org_words |= {re.sub(r"[-_.]", "", seg), re.split(r"[-_.]", seg)[0]}
    shared = SHARED_GO_HOSTS | {g["host"].lower().split(":", 1)[0] for g in m.graphs.values()}
    tokens = {}  # (ns, token) -> {names}
    vanity = {}  # Go vanity domain -> first path segments the org's modules use
    for (ns, ident), keys in provides.items():
        if all(m.repos.get(k, {}).get("fork") for k in keys):
            continue
        if ns == "go" and "/" in ident and ident.split("/", 1)[0] not in shared:
            vanity.setdefault(ident.split("/", 1)[0], set()).add(ident.split("/")[1])
        elif ns in ("npm", "jsr") and ident.startswith("@") and "/" in ident:
            sc = ident.split("/", 1)[0]
            add(ns, f"{sc}/", f"{ns} scope {sc} is the org's")
        elif ns == "composer" and "/" in ident and re.sub(r"[-_.]", "", ident.split("/", 1)[0]) in org_words:
            # Packagist reserves a vendor for its owner, but only the vendor named after the org is
            # surely its own: laravel's vs-code-php-parser-cli still declares laravel-zero/laravel-zero
            # from the Laravel Zero skeleton it was made from
            v = ident.split("/", 1)[0]
            add("composer", f"{v}/", f"Composer vendor {v} is the org's")
        elif ns == "maven" and ":" in ident:
            g = ident.split(":", 1)[0]
            add("maven", f"{g}:", f"Maven group {g} is the org's")
            add("maven", f"{g}.", f"Maven group {g} is the org's")
            add("gradle-plugin", f"{g}.", f"Gradle plugin ids under the org's Maven group {g}")
        elif ns == "nuget" and "." in ident and ident.split(".", 1)[0] in org_words:
            # NuGet reserves an ID prefix for its owner: Acme.* is acme's
            pre = ident.split(".", 1)[0]
            add("nuget", f"{pre}.", f"NuGet prefix {pre}. is the org's")
        elif ns == "tfreg" and "/" in ident:
            o = ident.split("/", 1)[0]
            add("tfreg", f"{o}/", f"Terraform registry namespace {o} is the org's")
        elif ns in ("npm", "pypi", "crates", "gems", "pub", "hex") and name_token(ident) in org_words:
            tokens.setdefault((ns, name_token(ident)), set()).add(ident)
    for d, segs in vanity.items():
        # go.opentelemetry.io/{otel,contrib,...} is open-telemetry's; google.golang.org/grpc alone does
        # not make google.golang.org (protobuf, genproto, api) grpc's
        if len(segs) >= 2:
            add("go", f"{d}/", f"Go modules under {d}/ are the org's")
        else:
            add("go", f"{d}/{next(iter(segs))}/", f"Go modules under {d}/{next(iter(segs))}/ are the org's")
    for e in extra:
        ns, _, pre = e.partition(":")
        if pre:
            add(ns, pre.lower(), f"internal prefix {pre} (build --internal)")
    hints = sorted((ns, f"{tok}-", len(names)) for (ns, tok), names in tokens.items()
                   if len(names) >= 2 and f"{tok}-" not in rules.get(ns, {}))

    def internal(ns, ident):
        if ns == "pypi":
            ident = pypi_norm(ident)
        for pre, why in rules.get(ns, {}).items():
            if ident.startswith(pre):
                return why
        return ""
    return internal, hints


def age_text(stamp):
    t = parse_time(stamp)
    if not t:
        return "unknown age"
    s = (now() - t).total_seconds()
    if s < 3600:
        return f"{int(s // 60)} min ago"
    if s < 86400:
        return f"{int(s // 3600)} h ago"
    return f"{int(s // 86400)} days ago"


def computed_why(m, regs, ref):
    """Why a reference with a computed name is a gap: its literal part points into an org of the map
    (host/org/ or a registry the org publishes to). "" when it points elsewhere."""
    lit = re.split(r"\$|\{\{", ref, maxsplit=1)[0]
    bare = re.sub(r"^[a-z+]+://(?:[^@/]+@)?", "", lit.lower())
    host, _, rest = bare.partition("/")
    host = host.split(":", 1)[0]
    into = any(f"{host}/{rest}".startswith(f"{g['host'].lower().split(':', 1)[0]}/{g['org'].lower()}/")
               for g in m.graphs.values())
    if not into and "/" in rest:
        into = bool(regs.root_of(oci_ident(lit.rsplit("/", 1)[0] + "/x")))
    if not into:
        return ""
    names = ", ".join(dict.fromkeys(re.findall(r"\$\{?\(?\w+\}?\)?|\{\{[^}]*\}\}", ref)))
    return f"the name is computed at run time ({names}): no repository can be matched to it; read the file"


def unresolved_text(u):
    return f"{u['ident']} ({u['via']}, {u['file']}:{u['line']}; {u['why']})"


def build_command(host, group, provider, run="run.sh"):
    """The dungeon-map command that adds a group / org to the map."""
    prov = "" if KNOWN_HOSTS.get(host.lower()) == provider else f" --provider {provider}"
    return f"{run} build {host}/{group}{prov}"


def outside_text(o, run="run.sh"):
    return (f"{o['ident']} ({o['via']}, {o['file']}:{o['line']}): {o['host']}/{o['group']} is not in the map; "
            f"add it: {build_command(o['host'], o['group'], o['provider'], run)}")


def cmd_gaps(a):
    """Everything that makes the map incomplete: repositories read in part, and the org's own
    references that no repository in the map provides."""
    m = load_map(a.cache)
    if not m.graphs:
        print(f"no dungeon map in {a.cache or CACHE}; build one: run.sh build https://github.com/ORG")
        return 1
    want = [n.lower().rstrip("/") for n in a.names]
    keys = set()
    for n in want:
        hit = [k for k, r in m.repos.items() if n in (k, r["graph"].lower(), r["graph"].split("/", 1)[1].lower())]
        hit = hit or m.resolve(n)
        if not hit:
            print(f"no graph or repository {n} in the map (run.sh maps lists the graphs)")
            return 1
        keys.update(hit)
    total = 0
    for gk in sorted(m.graphs):
        repos = sorted(k for k, r in m.repos.items() if r["graph"] == gk and (not keys or k in keys))
        inc = [k for k in repos if m.repos[k]["gaps"]]
        unr = [u for u in m.unresolved if u["src"] in repos]
        out = [o for o in m.outside if o["src"] in repos]
        if not inc and not unr and not out:
            continue
        total += len(inc) + len(unr) + len(out)
        print(f"{gk}: {len(inc)} repositories read incompletely, {len(unr)} internal references with no repository")
        for k in inc:
            for g in m.repos[k]["gaps"]:
                print(f"  {k.split('/', 1)[1]}: {gap_text(g)}")
        if unr:
            print("  internal references that resolve to no repository in the map:")
            for u in sorted(unr, key=lambda u: (u["src"], u["ident"])):
                print(f"    {u['src'].split('/', 1)[1]} -> {unresolved_text(u)}")
        if out:
            print("  references into groups / orgs of this host that are not in the map:")
            for o in sorted(out, key=lambda o: (o["src"], o["ident"])):
                print(f"    {o['src'].split('/', 1)[1]} -> {outside_text(o)}")
    pg = [g for g in m.provenance_gaps if not want or g["graph"].lower() in want]
    if pg:
        total += len(pg)
        print(f"registry lookups skipped (run.sh provenance): {len(pg)}")
        for g in pg:
            print(f"  {g['ref']}: " + (f"not readable ({g['status']}); log in: {g['login']}" if g.get("login") else g.get("detail", "")))
    if not total:
        print("no gaps: every repository was read completely and every internal reference resolves")
    for ns, pre, n in m.internal_hints:
        print(f"note: {n} of the org's {ns} packages are named {pre}*; {ns} has no namespaces, so "
              f"references to other {pre}* packages are not reported. If only the org publishes "
              f"that prefix, rebuild with --internal {ns}:{pre}")
    return 0


def cmd_maps(a):
    m = load_map(a.cache)
    if not m.graphs:
        print(f"no dungeon map in {a.cache or CACHE}; build one: run.sh build https://github.com/ORG")
        return 1
    print(f"{len(m.graphs)} graphs in {a.cache or CACHE}:")
    for gk, meta in sorted(m.graphs.items()):
        par = f", subgroup of {meta['host']}/{meta['parent']}" if meta.get("parent") else ""
        subs = f", {len(meta['subgroups'])} subgroups" if meta["subgroups"] else ""
        out = sum(1 for e in m.edges if e["src_graph"] == gk)
        inc = sum(1 for r in m.repos.values() if r["graph"] == gk and r["gaps"])
        unr = sum(1 for u in m.unresolved if u["src_graph"] == gk)
        gaps = f", gaps: {inc} incomplete, {unr} unresolved" if inc or unr else ""
        print(f"  {gk:<40} {meta['provider']:<6} {meta['repos']:>4} repos  {out:>4} edges out  "
              f"built {meta['built_at']} ({age_text(meta['built_at'])}){par}{subs}{gaps}")
    return 0


# ---------------------------------------------------------------- provenance (dm-registries-live)
# Some publishing never shows in repository files: central pipelines, tags computed at run time,
# images copied between registries. The registry often records the answer (OCI labels, Artifact
# Registry provenance, Artifactory build info, npm metadata). `run.sh provenance` asks it, through
# the developer's own CLI logins (crane / oras with docker's credential helpers, gcloud, aws, jf,
# npm). It never reads, pipes or stores a token. Results live in provenance.json next to the map
# (a rebuild keeps them), keyed by reference and digest.

PROVENANCE_FILE = "provenance.json"
SOURCE_LABELS = ("org.opencontainers.image.source", "org.label-schema.vcs-url", "io.artifacthub.package.source")
REVISION_LABELS = ("org.opencontainers.image.revision", "org.label-schema.vcs-ref")
PROV_AUTH = re.compile(r"UNAUTHORIZED|DENIED|authentication required|\b40[13]\b|no basic auth credentials|not logged in|"
                       r"ExpiredToken|Unauthenticated|reauthenticat|UnrecognizedClient|AccessDenied|E401|E403|login required", re.I)
PROV_MISSING = re.compile(r"MANIFEST_UNKNOWN|NAME_UNKNOWN|\b404\b|not found|ImageNotFound|RepositoryNotFound|E404", re.I)
PROV_RATE = re.compile(r"\b429\b|TOOMANYREQUESTS|Throttl|rate.?limit", re.I)
PROV_WAITS = (15, 30, 60)


def registry_login(ref):
    """The login command that lets the developer's CLIs read this registry."""
    host = re.sub(r"^\w+://", "", ref).split("/", 1)[0]
    h = host.split(":", 1)[0].lower()
    if h.endswith(".pkg.dev") or h.endswith("gcr.io"):
        return f"gcloud auth login && gcloud auth configure-docker {h}"
    if ".dkr.ecr." in h:
        return "aws sso login, with docker-credential-ecr-login as the credHelper for this host in ~/.docker/config.json"
    if h.endswith(".azurecr.io"):
        return f"az login && az acr login --name {h.split('.', 1)[0]}"
    if h.endswith(".jfrog.io") or "artifactory" in ref:
        return f"jf login (or docker login {host})"
    return f"docker login {host}"


def source_of(labels):
    """(source URL, revision, the label it came from) from OCI labels / annotations."""
    labels = labels or {}
    for k in SOURCE_LABELS:
        v = labels.get(k)
        if isinstance(v, str) and v.strip():
            rev = next((labels[r] for r in REVISION_LABELS if isinstance(labels.get(r), str)), "")
            return v.strip(), rev, k
    return None


class ProvenanceLookup:
    """Runs the registry CLIs for one reference. Each method returns a result dict
    {source, revision, evidence, digest} or {status: auth|missing|error|no-source, detail}."""

    def __init__(self, timeout=60, sleep=time.sleep):
        self.timeout, self.sleep, self.calls = timeout, sleep, 0
        self.have = {c: shutil.which(c) for c in ("crane", "oras", "gcloud", "aws", "jf", "npm")}

    def run(self, argv):
        """(rc, stdout, stderr), retrying a rate limit after 15 / 30 / 60 s."""
        for wait in PROV_WAITS + (None,):
            self.calls += 1
            try:
                r = subprocess.run(argv, capture_output=True, text=True, timeout=self.timeout)
            except (OSError, subprocess.TimeoutExpired) as e:
                return 1, "", str(e)
            if r.returncode == 0 or wait is None or not PROV_RATE.search(r.stderr + r.stdout):
                return r.returncode, r.stdout, r.stderr
            print(f"dungeon-map: registry rate limit ({argv[0]}); waiting {wait}s, then continuing", file=sys.stderr)
            self.sleep(wait)
        return 1, "", "rate limited"

    @staticmethod
    def failure(err):
        if PROV_AUTH.search(err):
            return "auth"
        if PROV_MISSING.search(err):
            return "missing"
        return "error"

    def image(self, ref):
        host = ref.split("/", 1)[0].split(":", 1)[0].lower()
        if host.endswith(".pkg.dev") and self.have["gcloud"]:
            r = self.gar(ref)
            if r.get("source") or r.get("status") in ("auth", "missing"):
                return r
        if ".dkr.ecr." in host and self.have["aws"]:
            r = self.ecr(ref)
            if r.get("source") or r.get("status") == "missing":
                return r
        if (host.endswith(".jfrog.io") or "artifactory" in ref) and self.have["jf"]:
            r = self.artifactory(ref)
            if r.get("source"):
                return r
        if self.have["crane"]:
            return self.oci("crane", ref)
        if self.have["oras"]:
            return self.oci("oras", ref)
        return {"status": "no-cli", "detail": "install crane (go-containerregistry) or oras to read image labels"}

    def oci(self, tool, ref):
        if tool == "crane":
            cmds = (["crane", "digest", ref], ["crane", "config", ref], ["crane", "manifest", ref])
        else:
            cmds = (["oras", "resolve", ref], ["oras", "manifest", "fetch-config", ref], ["oras", "manifest", "fetch", ref])
        rc, digest, err = self.run(cmds[0])
        if rc:
            return {"status": self.failure(err), "detail": err.strip().splitlines()[-1][:300] if err.strip() else tool}
        digest = digest.strip()
        rc, out, err = self.run(cmds[1])
        labels = {}
        if not rc:
            try:
                cfg = json.loads(out)
                labels = (cfg.get("config") or {}).get("Labels") or {}
            except ValueError:
                pass
        got = source_of(labels)
        if got:
            return {"source": got[0], "revision": got[1], "evidence": f"label {got[2]}", "digest": digest}
        rc, out, err = self.run(cmds[2])
        if not rc:
            try:
                ann = json.loads(out).get("annotations") or {}
            except ValueError:
                ann = {}
            got = source_of(ann)
            if got:
                return {"source": got[0], "revision": got[1], "evidence": f"annotation {got[2]}", "digest": digest}
        return {"status": "no-source", "detail": "no source label or annotation", "digest": digest}

    def gar(self, ref):
        """Artifact Registry's own record: SLSA provenance materials (the git source of the build)."""
        rc, out, err = self.run(["gcloud", "artifacts", "docker", "images", "describe", ref, "--show-provenance", "--format=json"])
        if rc:
            return {"status": self.failure(err), "detail": err.strip()[-300:]}
        try:
            d = json.loads(out)
        except ValueError:
            return {"status": "error", "detail": "gcloud printed no JSON"}
        digest = ((d.get("image_summary") or {}).get("digest") or "")
        for uri in re.findall(r'"uri"\s*:\s*"((?:git\+)?(?:https?|ssh)://[^"]+)"', json.dumps(d)):
            u = re.sub(r"^git\+", "", uri).split("@", 1)[0]
            if git_ident(u):
                return {"source": u, "revision": "", "evidence": "Artifact Registry build provenance", "digest": digest}
        return {"status": "no-source", "detail": "no provenance materials", "digest": digest}

    def ecr(self, ref):
        """ECR's manifest through `aws ecr batch-get-image` (aws signs the request): its annotations."""
        m = re.match(r"^(\d+)\.dkr\.ecr\.([\w-]+)\.amazonaws\.com(?:\.cn)?/([^:@]+)(?::([^@]+))?(?:@(.+))?$", ref)
        if not m:
            return {"status": "error", "detail": "not an ECR reference"}
        image_id = f"imageDigest={m.group(5)}" if m.group(5) else f"imageTag={m.group(4) or 'latest'}"
        rc, out, err = self.run(["aws", "ecr", "batch-get-image", "--registry-id", m.group(1), "--region", m.group(2),
                                 "--repository-name", m.group(3), "--image-ids", image_id, "--output", "json"])
        if rc:
            return {"status": self.failure(err), "detail": err.strip()[-300:]}
        try:
            img = (json.loads(out).get("images") or [{}])[0]
            man = json.loads(img.get("imageManifest") or "{}")
        except ValueError:
            return {"status": "error", "detail": "aws printed no JSON"}
        if not img:
            return {"status": "missing", "detail": "ImageNotFound"}
        digest = (img.get("imageId") or {}).get("imageDigest", "")
        got = source_of(man.get("annotations"))
        if got:
            return {"source": got[0], "revision": got[1], "evidence": f"annotation {got[2]}", "digest": digest}
        return {"status": "no-source", "detail": "no source annotation in the ECR manifest", "digest": digest}

    def artifactory(self, ref):
        """Artifactory: the manifest's build.name / build.number properties, then that build's vcs."""
        host, _, rest = ref.partition("/")
        repo_key, _, image = rest.partition("/")
        name, _, tag = image.rpartition(":") if ":" in image.split("/")[-1] else (image, "", "latest")
        rc, out, err = self.run(["jf", "rt", "curl", "-s", "-XGET", f"/api/storage/{repo_key}/{name}/{tag}/manifest.json?properties"])
        if rc:
            return {"status": self.failure(err), "detail": err.strip()[-300:]}
        try:
            props = json.loads(out).get("properties") or {}
        except ValueError:
            return {"status": "error", "detail": "jf printed no JSON"}
        bname, bnum = (props.get("build.name") or [""])[0], (props.get("build.number") or [""])[0]
        if not (bname and bnum):
            return {"status": "no-source", "detail": "no build.name / build.number property"}
        rc, out, err = self.run(["jf", "rt", "curl", "-s", "-XGET", f"/api/build/{urllib.parse.quote(bname)}/{bnum}"])
        if rc:
            return {"status": self.failure(err), "detail": err.strip()[-300:]}
        try:
            vcs = (json.loads(out).get("buildInfo") or {}).get("vcs") or []
        except ValueError:
            vcs = []
        for v in vcs:
            if v.get("url"):
                return {"source": v["url"], "revision": v.get("revision", ""), "evidence": f"Artifactory build info {bname}/{bnum}",
                        "digest": ""}
        return {"status": "no-source", "detail": f"build {bname}/{bnum} has no vcs"}

    def npm(self, name, registry):
        if not self.have["npm"]:
            return {"status": "no-cli", "detail": "install npm to read package metadata"}
        argv = ["npm", "view", name, "repository", "version", "--json"] + (["--registry", registry] if registry else [])
        rc, out, err = self.run(argv)
        if rc:
            return {"status": self.failure(err), "detail": err.strip()[-300:]}
        try:
            d = json.loads(out)
        except ValueError:
            return {"status": "error", "detail": "npm printed no JSON"}
        repo = d.get("repository") if isinstance(d, dict) else None
        url = repo.get("url") if isinstance(repo, dict) else repo if isinstance(repo, str) else None
        if url:
            return {"source": url, "revision": "", "evidence": "npm package metadata repository", "digest": d.get("version", "")}
        return {"status": "no-source", "detail": "no repository field"}


def provenance_path(meta):
    return os.path.join(os.path.dirname(meta["path"]), PROVENANCE_FILE)


def read_provenance(meta):
    try:
        with open(provenance_path(meta), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def provenance_targets(m, all_images=False, names=()):
    """(graph, kind, ref, registry) to look up: unresolved image references, name-only image
    edges, unresolved npm packages from an org registry; with all_images every image reference."""
    seen, out = set(), []

    def add(gk, kind, ref, reg=""):
        if (kind, ref) not in seen:
            seen.add((kind, ref))
            out.append((gk, kind, ref, reg))

    for u in m.unresolved:
        if names and u["src_graph"] not in names:
            continue
        if u["ns"] == "image" and oci_ident(u["detail"]):
            add(u["src_graph"], "image", u["detail"].strip().strip("'\"").replace("oci://", ""))
        elif u["ns"] == "npm" and m.registries:
            regs = sorted(m.registries.consumed(u["src"], "npm", u["ident"]))
            add(u["src_graph"], "npm", u["ident"], ("https://" + regs[0]) if regs else "")
    for e in m.edges:
        if names and e["src_graph"] not in names:
            continue
        if e["ns"] == "image" and (e["quality"] == "name-only" or (all_images and e["quality"] != "registry")) \
                and oci_ident(e["detail"]):
            add(e["src_graph"], "image", e["detail"].strip().strip("'\"").replace("oci://", ""))
    return out


def cmd_provenance(a):
    """Look up, in the registries themselves, where the references the files can't tie to a
    repository come from. Read-only; the developer's own CLI logins only."""
    m = load_map(a.cache)
    if not m.graphs:
        print(f"no dungeon map in {a.cache or CACHE}; build one first: run.sh build https://github.com/ORG")
        return 1
    names = {n.lower().rstrip("/") for n in a.names}
    targets = provenance_targets(m, a.all_images, names)
    look = ProvenanceLookup(timeout=a.timeout)
    stores = {gk: read_provenance(meta) for gk, meta in m.graphs.items()}
    found = skipped = cached = 0
    for gk, kind, ref, reg in targets[:a.max_lookups]:
        st = stores[gk]
        lookups, gaps = st.setdefault("lookups", {}), st.setdefault("gaps", {})
        if ref in lookups and not a.refresh:
            cached += 1
            continue
        r = look.image(ref) if kind == "image" else look.npm(ref, reg)
        now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        if r.get("source"):
            lookups[ref] = {"kind": kind, **r, "checked_at": now}
            gaps.pop(ref, None)
            found += 1
            print(f"  {ref}: {r['source']} ({r['evidence']}{', ' + r['digest'][:19] if r.get('digest') else ''})")
        elif r.get("status") in ("missing", "no-source"):
            lookups[ref] = {"kind": kind, "source": "", "evidence": r["detail"], "digest": r.get("digest", ""), "checked_at": now}
            gaps.pop(ref, None)
            print(f"  {ref}: {r['detail']}")
        else:
            login = registry_login(ref) if kind == "image" else f"npm login --registry {reg or 'https://registry.npmjs.org'}"
            gaps[ref] = {"kind": kind, "status": r["status"], "detail": r.get("detail", ""),
                         "login": "" if r["status"] == "no-cli" else login, "checked_at": now}
            skipped += 1
            print(f"  {ref}: skipped ({r['status']}): " + (r.get("detail", "") if r["status"] in ("no-cli", "error") else f"log in: {login}"))
    for gk, st in stores.items():
        if st:
            with open(provenance_path(m.graphs[gk]), "w", encoding="utf-8") as f:
                json.dump(st, f, indent=1, sort_keys=True)
                f.write("\n")
    left = max(0, len(targets) - a.max_lookups)
    print(f"provenance: {len(targets)} references, {found} traced to a source, {cached} cached, {skipped} skipped"
          + (f", {left} left over --max-lookups {a.max_lookups}" if left else "") + f" ({look.calls} CLI calls)")
    if skipped:
        print("skipped lookups are gaps: run.sh gaps lists them with the login command")
    return 0


def cmd_registries(a):
    """Show or change one map's registries.json: virtual / remote registries and the local ones they
    aggregate (an Artifactory virtual repository, a CodeArtifact upstream, a Nexus group), and extra
    registries that are the org's. Repository files can't say this; nothing in it is a secret."""
    t = re.sub(r"^https?://", "", a.target).strip("/")
    host, _, org = t.partition("/") if "." in t.split("/", 1)[0] or ":" in t.split("/", 1)[0] else ("github.com", "", t)
    if not org:
        print("registries: give the map as HOST/ORG (run.sh maps lists them)")
        return 2
    d = graph_dir(host, org, a.cache)
    path = os.path.join(d, REGISTRIES_FILE)
    try:
        with open(path, encoding="utf-8") as fh:
            cfg = json.load(fh)
    except (OSError, ValueError):
        cfg = {}
    cfg.setdefault("virtual", {})
    cfg.setdefault("org", [])
    changed = False
    for v in a.virtual or []:
        name, _, members = v.partition("=")
        if not name or not members:
            print(f"registries: --virtual takes VIRTUAL=MEMBER[,MEMBER...], not {v}")
            return 2
        cfg["virtual"][name] = sorted(set(cfg["virtual"].get(name, [])) | {x for x in members.split(",") if x})
        changed = True
    for r in a.org or []:
        if r not in cfg["org"]:
            cfg["org"].append(r)
            changed = True
    if a.clear:
        cfg, changed = {"virtual": {}, "org": []}, True
    if changed:
        if re.search(r"://[^/@]*@|token|password|secret", json.dumps(cfg), re.I):
            print("registries: credentials don't belong in registries.json; give registry URLs and paths only")
            return 2
        os.makedirs(d, exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, indent=1, sort_keys=True)
            fh.write("\n")
    print(f"{host}/{org}: {path}")
    for name, members in sorted(cfg["virtual"].items()):
        print(f"  virtual {name} -> {', '.join(members)}")
    for r in cfg["org"]:
        print(f"  org registry {r}")
    if not cfg["virtual"] and not cfg["org"]:
        print("  (empty)")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="dungeonmap.py", description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cache", default=None, help=f"cache root (default {CACHE}, DUNGEONMAP_DIR)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="build or refresh the graph of one org / group (and its subgroups)")
    b.add_argument("target", help="https://github.com/ORG, gitlab.example.com/GROUP/SUB, ORG (github.com)")
    b.add_argument("--provider", choices=PROVIDERS, help="needed for a self-hosted host")
    b.add_argument("--full", action="store_true", help="rescan every repository, not only changed ones")
    b.add_argument("--no-subgroups", dest="subgroups", action="store_false", help="GitLab: only this group")
    b.add_argument("--jobs", type=int, default=8, help="repositories scanned in parallel (default 8)")
    b.add_argument("--max-files", type=int, default=MAX_FILES,
                   help=f"manifest files read per repository (default {MAX_FILES}); the rest is reported by gaps")
    b.add_argument("--max-tree-entries", type=int, default=MAX_TREE_ENTRIES,
                   help=f"GitLab / Gitea: tree entries listed per repository (default {MAX_TREE_ENTRIES})")
    b.add_argument("--internal", action="append", metavar="NS:PREFIX",
                   help="also treat references under PREFIX as the org's own (npm:@acme-, pypi:acme-, "
                        "maven:com.acme, go:go.acme.dev/); repeatable; replaces the stored list, which "
                        "later builds keep")
    b.add_argument("--timeout", type=int, default=60, help="seconds per API call (default 60)")
    b.add_argument("--save", metavar="DIR", help="also write every API response to DIR/responses.json")
    b.add_argument("--from", dest="from_dir", metavar="DIR", help="replay DIR/responses.json instead of the API")
    sub.add_parser("maps", help="list the graphs in the cache: repos, edges, age, gaps")
    g = sub.add_parser("gaps", help="what the map is missing: repositories read in part, internal "
                                    "references with no repository")
    g.add_argument("names", nargs="*", help="graphs (host/org) or repositories; default all")
    pv = sub.add_parser("provenance", help="look up in the registries where unresolved image / package references come from "
                                           "(read-only, your own CLI logins: crane / oras, gcloud, aws, jf, npm)")
    pv.add_argument("names", nargs="*", help="graphs (host/org); default all")
    pv.add_argument("--all-images", action="store_true", help="also check image references already matched by path or name")
    pv.add_argument("--refresh", action="store_true", help="look up again what provenance.json already has")
    pv.add_argument("--max-lookups", type=int, default=200, help="references looked up per run (default 200)")
    pv.add_argument("--timeout", type=int, default=60, help="seconds per CLI call (default 60)")
    r = sub.add_parser("registries", help="show or change a map's registries.json (virtual registries, org registries)")
    r.add_argument("target", help="the map: HOST/ORG (github.com/acme, gitlab.example.com/group)")
    r.add_argument("--virtual", action="append", metavar="VIRTUAL=MEMBER[,MEMBER]",
                   help="a virtual / remote registry and the registries it aggregates: an image registry path "
                        "(acme.jfrog.io/docker-virtual=acme.jfrog.io/docker-local) or a package registry URL; repeatable")
    r.add_argument("--org", action="append", metavar="REGISTRY",
                   help="a registry that is the org's although no repository's files publish to it; repeatable")
    r.add_argument("--clear", action="store_true", help="empty the file")
    a = ap.parse_args(argv)
    return {"build": cmd_build, "maps": cmd_maps, "gaps": cmd_gaps, "registries": cmd_registries,
            "provenance": cmd_provenance}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
