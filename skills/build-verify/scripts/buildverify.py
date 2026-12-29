#!/usr/bin/env python3
"""build-verify: check a cloned application against what its build really fetches.

compass reads the dungeon map (manifests read through the provider API) and says which
repositories an application needs. build-verify runs the ecosystems' own resolution-only commands
in the clone (`go list -deps`, lockfiles, `npm install --package-lock-only --ignore-scripts` in a
temporary copy, `pip install --dry-run --only-binary=:all:`, `mvn dependency:list`, submodules,
Dockerfile FROM, `helm template`, `kustomize build`), maps every fetched identity back to the
org's repositories with the map's own rules, and compares the result with compass's closure:

- a miss: the build fetched it, the closure lacks it (with the evidence, the map's likely cause
  and the `ai-task clone` command);
- a removal candidate: in the closure, never fetched by a resolver that checked its edge;
- runtime dependencies (heuristic): environment variables and service names read by the source,
  found through the code-graph skill's graph.

Never runs a repository's own build scripts, Makefiles, npm lifecycle scripts, setup.py or build
plugins: cloned repositories are untrusted. Credentials come only from the developer's own CLI
logins; nothing a resolver prints reaches the output before credentials are stripped from it.
Stdlib only, Python 3.10+.
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
SKILLS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(SKILLS, "compass", "scripts"))
import compass  # noqa: E402
import dungeonmap as dm  # noqa: E402  (compass put its directory on sys.path)

RUN = os.path.join(HERE, "run.sh")
CODE_GRAPH = os.path.join(SKILLS, "code-graph", "scripts", "run.sh")
BEGIN, END = "<!-- build-verify:begin -->", "<!-- build-verify:end -->"
# Directories whose manifests are not the application's own build (vendored code, test data).
SKIP_DIRS = re.compile(r"(^|/)(\.git|node_modules|vendor|third_party|testdata|fixtures|__fixtures__|\.terraform|"
                       r"bower_components|\.venv|venv|site-packages|dist|build|target)(/|$)")
MAX_WALK = 20000  # files walked per repository
TIMEOUT = int(os.environ.get("BUILD_VERIFY_TIMEOUT", "900"))
# What a resolver prints when there is no network at all (a sandbox), as opposed to one failing host.
NO_NET = re.compile(r"(Temporary failure in name resolution|Could not resolve host|getaddrinfo (ENOTFOUND|EAI_AGAIN)|"
                    r"network is unreachable|no such host|Name or service not known|"
                    r"Failed to establish a new connection: \[Errno -[23]\])", re.I)
SECRET = [
    (re.compile(r"(://)[^\s/@'\"]+@"), r"\1"),  # https://user:token@host
    (re.compile(r"(_authToken|_auth|_password|token|password|passwd|secret|apikey|api_key)(\s*[=:]\s*)\S+", re.I),
     r"\1\2***"),
    (re.compile(r"(Authorization:\s*)\S+(\s+\S+)?", re.I), r"\1***"),
    (re.compile(r"\b(ghp|gho|ghu|ghs|ghr|github_pat|glpat|gldt|glrt)[-_][A-Za-z0-9_\-]{8,}"), "***"),
]
TEST_FILE = re.compile(r"((^|/)(tests?|testfiles?|testing|testdata|__tests__|e2e|spec|src/test|src/it)/|"
                       r"(^|/)test_[^/]*\.py$|[-_.](test|tests|spec)\.[a-z]+$|Tests?\.(java|kt|cs|scala|swift)$)")


def redact(text):
    """Credentials out of anything a resolver printed, before it is shown or stored."""
    for pat, rep in SECRET:
        text = pat.sub(rep, text or "")
    return text


def first_line(text, limit=240):
    lines = [ln.strip() for ln in redact(text).splitlines() if ln.strip()]
    pick = next((ln for ln in lines if re.search(r"\b(40[134]|50\d)\b|not found|no matching|cannot", ln, re.I)), None) or \
        next((ln for ln in lines if re.search(r"error|fail", ln, re.I)), None)
    return (pick or (lines[-1] if lines else ""))[:limit]


class NoNetwork(Exception):
    pass


def run(cmd, cwd, env=None, timeout=TIMEOUT):
    """(rc, stdout, stderr) of a resolver; raises NoNetwork when it says there is no network."""
    full = dict(os.environ)
    full.update(env or {})
    try:
        p = subprocess.run(cmd, cwd=cwd, env=full, capture_output=True, text=True, timeout=timeout,
                           stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        return 127, "", f"{cmd[0]}: not installed"
    except subprocess.TimeoutExpired:
        return 124, "", f"{cmd[0]}: timed out after {timeout}s"
    if p.returncode and NO_NET.search(p.stderr or ""):
        raise NoNetwork(f"{os.path.basename(cmd[0])}: {first_line(NO_NET.search(p.stderr).group(0))}")
    return p.returncode, p.stdout, p.stderr


def line_of(text, needle, start=0):
    i = text.find(needle, start)
    return text.count("\n", 0, i) + 1 if i >= 0 else 0


def walk(root, names=None, pattern=None):
    """Repository-relative paths of files named `names` (or matching `pattern`), outside SKIP_DIRS."""
    out, n = [], 0
    for d, dirs, files in os.walk(root):
        rel = os.path.relpath(d, root)
        rel = "" if rel == "." else rel
        dirs[:] = sorted(x for x in dirs if not SKIP_DIRS.search(f"{rel}/{x}".lstrip("/") + "/"))
        for f in sorted(files):
            n += 1
            if n > MAX_WALK:
                return out
            if (names and f in names) or (pattern and pattern.search(f)):
                out.append(f"{rel}/{f}".lstrip("/"))
    return out


def read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def fetch(eco, ns, ident, name, kind, evidence, sure=True, source=None, parent=None, meta_repos=None):
    """One thing the build fetches. ns/ident are the dungeon map's (lowercase, no port)."""
    return {"eco": eco, "ns": ns, "ident": ident, "name": name, "kind": kind, "sure": sure, "evidence": evidence,
            "source": source, "parent": parent, "meta_repos": sorted(meta_repos or [])}


def strip_port(ident):
    head, _, rest = ident.partition("/")
    return head.split(":", 1)[0] + ("/" + rest if rest else "")


class Result:
    """What one ecosystem's resolver did in one repository."""

    def __init__(self, eco, where):
        self.eco, self.where = eco, where
        self.ran = []      # commands / files read, shown under "resolved"
        self.fetches = []
        self.gaps = []     # what it could not resolve, and why
        self.graph_only = set()  # Go: modules in `go list -m all` whose packages are never compiled

    @property
    def clean(self):
        return bool(self.ran) and not self.gaps


# ------------------------------------------------------------------------------------------ Go

GO_PROGRESS = re.compile(r"^go: (downloading|finding|extracting|upgraded|found) ")
GO_FMT = "{{with .Module}}{{.Path}}\t{{.Version}}{{with .Replace}}\t{{.Path}}\t{{.Version}}{{end}}{{end}}"


def go_module_path(text):
    m = re.search(r"^\s*module\s+(\S+)", text, re.M)
    return m.group(1).strip("\"") if m else ""


def resolve_go(repo_dir, label):
    """`go list -deps ./...` per module: the modules whose packages a build compiles; `-test` adds
    what the module's own tests compile (kind dev). Read-only: GOWORK=off, -mod=readonly, no
    go generate, no build. `go list -m all` only labels modules that are in the graph but never
    compiled (a test of a dependency)."""
    res = Result("go", label)
    mods = walk(repo_dir, names={"go.mod"})
    if not mods:
        return None
    for gm in mods:
        d = os.path.join(repo_dir, os.path.dirname(gm))
        main = go_module_path(read(os.path.join(repo_dir, gm)))
        top = os.path.dirname(gm) == ""
        env = {"GOWORK": "off", "GOFLAGS": "" if os.path.isdir(os.path.join(d, "vendor")) else "-mod=readonly"}
        sets = {}
        for kind, extra in (("build", []), ("dev", ["-test"])):
            cmd = ["go", "list", "-e", "-deps", *extra, "-f", GO_FMT, "./..."]
            rc, out, err = run(cmd, d, env)
            shown = f"go list -deps{' -test' if extra else ''} ./... ({gm})"
            if not rc and "matched no packages" in err:  # tools.go behind //go:build tools
                cmd = cmd[:4] + ["-tags", "tools"] + cmd[4:]
                rc, out, err = run(cmd, d, env)
                shown = shown.replace(" ./...", " -tags tools ./...")
            if rc:
                res.gaps.append(f"{shown}: {first_line(err)}")
                break
            res.ran.append(shown)
            mods_seen = {}
            for ln in out.splitlines():
                parts = ln.split("\t")
                if not parts[0] or parts[0] == main:
                    continue
                path, ver = parts[0], parts[1] if len(parts) > 1 else ""
                if len(parts) >= 3:  # replaced: a local directory is the repository itself
                    if parts[2].startswith((".", "/")):
                        continue
                    path, ver = parts[2], parts[3] if len(parts) > 3 else ""
                mods_seen[path] = ver
            if "matched no packages" in err and not out.strip():
                res.ran.append(f"{shown}: no packages")  # a module of tool pins under another build tag
                continue
            errs = [ln for ln in err.splitlines() if ln.strip() and not GO_PROGRESS.match(ln)]
            if errs:
                res.gaps.append(f"{shown}: {first_line(chr(10).join(errs))}")
            sets[kind] = mods_seen
        build = sets.get("build", {})
        for kind, mods_ in sets.items():
            for path, ver in sorted(mods_.items()):
                if kind == "dev" and path in build:
                    continue
                k = kind if top else "dev"  # another module in the repository: its tests, tools
                res.fetches.append(fetch("go", "go", strip_port(path.lower()), f"{path} {ver}".strip(), k,
                                         f"go list -deps{' -test' if kind == 'dev' else ''} ./... ({gm})"))
        if top and sets:
            rc, out, _ = run(["go", "list", "-m", "-f", "{{.Path}}", "all"], d, env)
            if not rc:
                compiled = set(sets.get("build", {})) | set(sets.get("dev", {}))
                res.graph_only |= {strip_port(p.lower()) for p in out.split() if p and p != main and p not in compiled}
    return res


# ------------------------------------------------------------------------------------------ npm

NPM_LOCKS = ("package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock")


def npm_source(url, name):
    """('git', ident) or ('registry', registry identity) or (None, None) for a lockfile's resolved URL."""
    u = (url or "").strip()
    if not u or u.startswith(("file:", "link:", "workspace:", "portal:")):
        return None, None
    m = re.match(r"^https?://codeload\.github\.com/([^/]+)/([^/]+)/", u)
    if m:
        return "git", f"github.com/{m.group(1)}/{m.group(2)}".lower()
    m = re.match(r"^https?://([^/]+)/(.+?)/-/archive/", u)  # GitLab archive tarball
    if m:
        return "git", strip_port(f"{m.group(1)}/{m.group(2)}".lower())
    if u.startswith(("git+", "git://", "git@", "github:", "gitlab:", "bitbucket:")) or re.search(r"\.git(#|$)", u):
        u2 = re.sub(r"^github:", "https://github.com/", re.sub(r"^gitlab:", "https://gitlab.com/", u))
        g = dm.git_ident(u2)
        return ("git", strip_port(g)) if g else (None, None)
    if "/-/" in u:
        prefix = u.split("/-/", 1)[0]
        for enc in (name, name.replace("/", "%2f"), name.replace("/", "%2F")):
            if prefix.lower().endswith("/" + enc.lower()):
                prefix = prefix[: -len(enc) - 1]
                break
        return "registry", dm.pkg_registry(prefix)
    return "registry", dm.pkg_registry(u)


def parse_package_lock(text):
    """[(name, version, resolved, dev, line, parent)] from package-lock.json v1 / v2 / v3."""
    try:
        d = json.loads(text)
    except ValueError:
        return None
    out = []
    pk = d.get("packages")
    if isinstance(pk, dict):
        needs = {}  # name -> first package that depends on it
        for key, v in pk.items():
            for dep in list((v.get("dependencies") or {})) + list((v.get("optionalDependencies") or {})):
                needs.setdefault(dep, key.rsplit("node_modules/", 1)[-1] if key else "")
        for key, v in pk.items():
            if not key or v.get("link") or "node_modules/" not in key:
                continue
            name = v.get("name") or key.rsplit("node_modules/", 1)[-1]
            parent = key.rsplit("/node_modules/", 1)[0].rsplit("node_modules/", 1)[-1] if key.count("node_modules/") > 1 \
                else needs.get(name, "")
            out.append((name, v.get("version", ""), v.get("resolved", ""), bool(v.get("dev")),
                        line_of(text, f'"{key}"'), parent))
        return out

    def tree(deps, parent):
        for name, v in (deps or {}).items():
            out.append((name, v.get("version", ""), v.get("resolved", "") or (v.get("version", "")
                        if "://" in v.get("version", "") or v.get("version", "").startswith("git") else ""),
                        bool(v.get("dev")), line_of(text, f'"{name}": {{'), parent))
            tree(v.get("dependencies"), name)
    tree(d.get("dependencies"), "")
    return out


def parse_pnpm_lock(text):
    """[(name, version, resolved, dev, line, parent)] from pnpm-lock.yaml (v5, v6, v9): the
    `packages:` keys and their `resolution:` (tarball, git repo or integrity only)."""
    out, cur, section = [], None, None
    for i, line in enumerate(text.splitlines(), 1):
        if re.match(r"^\S", line):
            section = line.split(":", 1)[0].strip()
            cur = None
            continue
        if section != "packages":
            continue
        m = re.match(r"^  (['\"]?)(.+?)\1:\s*$", line)
        if m:
            key = m.group(2)
            name, ver, src = pnpm_key(key)
            cur = {"name": name, "version": ver, "resolved": src, "dev": False, "line": i}
            out.append(cur)
            continue
        if cur is None:
            continue
        m = re.match(r"^    (name|version|dev|resolution):\s*(.+)$", line)
        if m:
            k, v = m.group(1), m.group(2).strip()
            if k == "name":
                cur["name"] = v.strip("'\"")
            elif k == "version" and not cur["version"]:
                cur["version"] = v.strip("'\"")
            elif k == "dev":
                cur["dev"] = v == "true"
            elif k == "resolution":
                t = re.search(r"tarball:\s*([^,}\s]+)", v)
                r = re.search(r"repo:\s*([^,}\s]+)", v)
                if t:
                    cur["resolved"] = t.group(1)
                elif r:
                    cur["resolved"] = "git+" + r.group(1)
    return [(c["name"], c["version"], c["resolved"], c["dev"], c["line"], "") for c in out if c["name"]]


def pnpm_key(key):
    """(name, version, resolved URL or '') of a pnpm-lock packages key."""
    k = key.lstrip("/")
    m = re.match(r"^(@?[^@/]+(?:/[^@/]+)?)@(https?://.+|git\+.+|github:.+)$", k)  # v9: name@https://codeload...
    if m:
        return m.group(1), "", m.group(2)
    if re.match(r"^(codeload\.github\.com|github\.com|gitlab\.com)/", k):  # v6: github.com/o/r/sha
        return "", "", "https://" + k
    m = re.match(r"^(@[^/@]+/[^/@]+|[^/@]+)[@/]([^()/]+)", k)  # name@1.0.0(peer) or name/1.0.0
    if m:
        return m.group(1), m.group(2), ""
    return "", "", ""


def parse_yarn_lock(text):
    """[(name, version, resolved, dev, line, parent)] from yarn.lock v1 and berry."""
    out, cur = [], None
    for i, line in enumerate(text.splitlines(), 1):
        if line and not line.startswith((" ", "#")) and line.rstrip().endswith(":"):
            first = line.rstrip(":").split(",")[0].strip().strip('"')
            name = re.match(r"^(@?[^@]+)@", first)
            cur = {"name": name.group(1) if name else first, "version": "", "resolved": "", "line": i}
            out.append(cur)
            continue
        if cur is None:
            continue
        m = re.match(r'^\s+(version|resolved|resolution):?\s+"?([^"]+)"?\s*$', line)
        if m:
            k, v = m.group(1), m.group(2)
            if k == "version":
                cur["version"] = v
            elif k == "resolved":
                cur["resolved"] = v.split("#", 1)[0] if "://" in v and ".git" not in v else v
            elif k == "resolution":
                # berry: name@npm:1.0.0 (default registry), name@https://..., icons@git+http://...#commit=
                spec = v[len(cur["name"]) + 1:] if v.startswith(cur["name"] + "@") else v
                if not spec.startswith("npm:"):
                    cur["resolved"] = spec.split("#commit=", 1)[0]
    return [(c["name"], c["version"], c["resolved"], False, c["line"], "") for c in out if c["name"]]


def npmrc_registries(*texts):
    """{'' or '@scope': registry identity} from .npmrc texts (later wins)."""
    regs = {}
    for t in texts:
        for ln in (t or "").splitlines():
            m = re.match(r"^\s*(@[\w.-]+:)?registry\s*=\s*(\S+)", ln)
            if m:
                regs[(m.group(1) or "").rstrip(":")] = dm.pkg_registry(m.group(2))
    return regs


def lock_fetches(res, rows, lockname, regs, sure):
    for name, ver, resolved, dev, line, parent in rows:
        kind_, src = npm_source(resolved, name)
        ev = f"{lockname}:{line}" if line else lockname
        k = "dev" if dev else "build"
        if kind_ == "git":
            res.fetches.append(fetch("npm", "git", src, f"{name or src} (git)", k, ev, sure, source=resolved, parent=parent))
            continue
        if not name:
            continue
        reg = src if kind_ == "registry" else (regs.get(name.split("/", 1)[0]) if name.startswith("@") else None) \
            or regs.get("") or "registry.npmjs.org"
        res.fetches.append(fetch("npm", "npm", name.lower(), f"{name}@{ver}" if ver else name, k, ev, sure,
                                 source=reg, parent=parent))


def resolve_npm(repo_dir, label):
    """Lockfiles first (what `npm ci` installs); a package.json without one is resolved by
    `npm install --package-lock-only --ignore-scripts` in a temporary copy holding only
    package.json and .npmrc: no lifecycle script runs, nothing is written into the clone. Git
    dependencies are taken from package.json's text, never handed to npm (preparing a git
    dependency runs its scripts)."""
    pkgs = walk(repo_dir, names={"package.json"})
    if not pkgs:
        return None
    res = Result("npm", label)
    locks = walk(repo_dir, names=set(NPM_LOCKS))
    lock_dirs = {os.path.dirname(x) for x in locks}
    home_rc = read(os.path.expanduser("~/.npmrc"))
    for lk in locks:
        text = read(os.path.join(repo_dir, lk))
        b = os.path.basename(lk)
        regs = npmrc_registries(home_rc, read(os.path.join(repo_dir, os.path.dirname(lk), ".npmrc")))
        rows = parse_package_lock(text) if b in ("package-lock.json", "npm-shrinkwrap.json") else \
            parse_pnpm_lock(text) if b == "pnpm-lock.yaml" else parse_yarn_lock(text)
        if rows is None:
            res.gaps.append(f"{lk}: not valid JSON")
            continue
        res.ran.append(f"{lk} ({len(rows)} packages)")
        lock_fetches(res, rows, lk, regs, sure=b != "yarn.lock" and not (b == "pnpm-lock.yaml" and "lockfileVersion: '9" in text))
    for pj in pkgs:
        d = os.path.dirname(pj)
        if any(d == ld or d.startswith(ld + "/") or ld == "" for ld in lock_dirs):
            continue  # a lockfile at or above it (a workspace root) resolved it
        text = read(os.path.join(repo_dir, pj))
        try:
            pkg = json.loads(text)
        except ValueError:
            res.gaps.append(f"{pj}: not valid JSON")
            continue
        if pkg.get("workspaces"):
            res.gaps.append(f"{pj}: npm workspaces without a lockfile are not resolved (commit the lockfile)")
            continue
        sections = ("dependencies", "optionalDependencies", "devDependencies")
        clean = {s: {} for s in sections}
        for s in sections:
            for name, spec in (pkg.get(s) or {}).items():
                spec = str(spec)
                kind = "dev" if s == "devDependencies" else "build"
                if spec.startswith(("file:", "link:", "workspace:", "portal:")) or spec.startswith(("./", "../")):
                    continue
                if re.match(r"^(git\+|git://|github:|gitlab:|bitbucket:|https?://.+\.git)", spec) or \
                        re.match(r"^[\w.-]+/[\w.-]+(#.*)?$", spec):
                    g = dm.git_ident(re.sub(r"^github:|^([\w.-]+/[\w.-]+)", lambda mm: "https://github.com/" +
                                            (mm.group(1) or ""), spec, count=1)) if not spec.startswith(("git", "http")) \
                        else dm.git_ident(spec)
                    if g:
                        res.fetches.append(fetch("npm", "git", strip_port(g), f"{name} (git)", kind,
                                                 f"{pj}:{line_of(text, json.dumps(name))}", source=spec))
                    continue
                if spec.startswith(("http://", "https://")):
                    continue  # a tarball URL: fetched as is, names no package of the org
                clean[s][name] = spec
        if not any(clean.values()):
            res.ran.append(f"{pj} (no registry dependencies)")
            continue
        tmp = tempfile.mkdtemp(prefix="build-verify-npm-")
        try:
            body = {"name": "build-verify-probe", "version": "0.0.0", "private": True}
            body.update({s: v for s, v in clean.items() if v})
            with open(os.path.join(tmp, "package.json"), "w", encoding="utf-8") as fh:
                json.dump(body, fh)
            rc_text = read(os.path.join(repo_dir, d, ".npmrc"))
            if rc_text:
                shutil.copy(os.path.join(repo_dir, d, ".npmrc"), os.path.join(tmp, ".npmrc"))
            cmd = ["npm", "install", "--package-lock-only", "--ignore-scripts", "--no-audit", "--no-fund"]
            rc, _, err = run(cmd, tmp)
            shown = f"npm install --package-lock-only --ignore-scripts ({pj}, no lockfile)"
            lock = read(os.path.join(tmp, "package-lock.json"))
            if rc or not lock:
                res.gaps.append(f"{shown}: {first_line(err) or 'no package-lock.json written'}")
                continue
            res.ran.append(shown)
            rows = [r[:4] + (0,) + r[5:] for r in parse_package_lock(lock) or []]  # no line in the clone
            lock_fetches(res, rows, f"npm install --package-lock-only ({pj})", npmrc_registries(home_rc, rc_text), sure=True)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return res


# ------------------------------------------------------------------------------------------ Python

PY_DEV = re.compile(r"(dev|test|lint|doc|typing|type|ci|check)", re.I)


def toml_load(text):
    try:
        import tomllib
    except ImportError:  # Python 3.10
        return None
    try:
        return tomllib.loads(text)
    except ValueError:
        return None


def req_name(spec):
    m = re.match(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)", spec or "")
    return dm.pypi_norm(m.group(1)) if m else ""


def direct_url(spec):
    """The VCS / URL part of a requirement (`x @ git+https://...`, `git+https://...#egg=x`), or ''."""
    m = re.search(r"((?:git|hg|svn|bzr)\+[a-z]+://\S+|https?://\S+)", spec or "")
    return m.group(1) if m else ""


def python_requirements(repo_dir):
    """{kind: [(spec, evidence)]} and gaps from requirements files, pyproject.toml, setup.cfg."""
    reqs, gaps, lockfiles = {"build": [], "dev": []}, [], []
    for f in walk(repo_dir, pattern=re.compile(r"^(requirements[^/]*\.(txt|in)|pyproject\.toml|setup\.cfg|setup\.py|"
                                               r"poetry\.lock|uv\.lock|Pipfile\.lock)$")):
        b, text = os.path.basename(f), read(os.path.join(repo_dir, f))
        if b in ("poetry.lock", "uv.lock", "Pipfile.lock"):
            lockfiles.append(f)
            continue
        if b.startswith("requirements"):
            kind = "dev" if PY_DEV.search(b) or re.search(r"(^|/)(docs?|tests?|ci|tools|scripts)/", f) else "build"
            for i, ln in enumerate(text.splitlines(), 1):
                s = ln.split(" #", 1)[0].strip()
                if not s or s.startswith("#") or (s.startswith("-") and not s.startswith(("-e ", "--editable"))):
                    if s.startswith(("-i ", "--index-url", "--extra-index-url")):
                        reqs[kind].append((s, f"{f}:{i}"))
                    continue
                reqs[kind].append((re.sub(r"^(-e|--editable)\s+", "", s), f"{f}:{i}"))
        elif b == "pyproject.toml":
            d = toml_load(text)
            if d is None:
                gaps.append(f"{f}: not read (needs Python 3.11+ for tomllib, or invalid TOML)")
                continue
            proj = d.get("project") or {}
            for spec in proj.get("dependencies") or []:
                reqs["build"].append((spec, f"{f}:{line_of(text, spec)}"))
            for grp, specs in (proj.get("optional-dependencies") or {}).items():
                for spec in specs:
                    reqs["dev" if PY_DEV.search(grp) else "build"].append((spec, f"{f}:{line_of(text, spec)}"))
            for specs in (d.get("dependency-groups") or {}).values():
                for spec in specs:
                    if isinstance(spec, str):
                        reqs["dev"].append((spec, f"{f}:{line_of(text, spec)}"))
            poetry = ((d.get("tool") or {}).get("poetry") or {})
            for sect, kind in (("dependencies", "build"), ("dev-dependencies", "dev")):
                for name, v in (poetry.get(sect) or {}).items():
                    if name.lower() == "python":
                        continue
                    if isinstance(v, dict) and v.get("git"):
                        reqs[kind].append((f"{name} @ git+{v['git']}", f"{f}:{line_of(text, name)}"))
                    elif isinstance(v, str):
                        reqs[kind].append((f"{name}{'' if v == '*' else poetry_spec(v)}", f"{f}:{line_of(text, name)}"))
        elif b == "setup.cfg":
            m = re.search(r"^install_requires\s*=\s*\n((?:[ \t]+\S.*\n?)+)", text, re.M)
            for spec in (m.group(1).split("\n") if m else []):
                if spec.strip():
                    reqs["build"].append((spec.strip(), f"{f}:{line_of(text, spec.strip())}"))
        elif b == "setup.py":
            others = [x for x in ("pyproject.toml", "setup.cfg") if os.path.exists(os.path.join(repo_dir, os.path.dirname(f), x))]
            if not others:
                gaps.append(f"{f}: not read (running setup.py executes the repository's code); its dependencies "
                            f"are not resolved")
    return reqs, gaps, lockfiles


def poetry_spec(v):
    v = v.strip()
    if v.startswith("^"):
        return f">={v[1:]}"
    if v.startswith("~") and not v.startswith("~="):
        return f">={v[1:]}"
    return v if re.match(r"^[<>=!~]", v) else f"=={v}"


def resolve_python_locks(res, repo_dir, lockfiles):
    for f in lockfiles:
        text, b = read(os.path.join(repo_dir, f)), os.path.basename(f)
        # a package without a source comes from PyPI, unless the project names indexes of its own
        own_index = re.search(r"^\[\[tool\.(poetry\.source|uv\.index)\]\]", read(os.path.join(repo_dir, os.path.dirname(f),
                                                                                           "pyproject.toml")), re.M)
        default = None if own_index else "pypi.org"
        n = 0
        if b == "Pipfile.lock":
            try:
                d = json.loads(text)
            except ValueError:
                res.gaps.append(f"{f}: not valid JSON")
                continue
            for sect, kind in (("default", "build"), ("develop", "dev")):
                for name, v in (d.get(sect) or {}).items():
                    n += 1
                    if v.get("git"):
                        g = dm.git_ident(v["git"])
                        if g:
                            res.fetches.append(fetch("python", "git", strip_port(g), f"{name} (git)", kind,
                                                     f"{f}:{line_of(text, json.dumps(name))}"))
                        continue
                    res.fetches.append(fetch("python", "pypi", dm.pypi_norm(name), f"{name}{v.get('version', '')}", kind,
                                             f"{f}:{line_of(text, json.dumps(name))}", source=default))
        else:
            d = toml_load(text)
            if d is None:
                res.gaps.append(f"{f}: not read (needs Python 3.11+ for tomllib, or invalid TOML)")
                continue
            for p in d.get("package") or []:
                n += 1
                src = p.get("source") or {}
                name = p.get("name", "")
                ev = f"{f}:{line_of(text, f'name = {json.dumps(name)}')}"
                kind = "dev" if p.get("category") == "dev" else "build"
                git = src.get("git") or (src.get("url") if src.get("type") == "git" else None)
                if git:
                    g = dm.git_ident(git)
                    if g:
                        res.fetches.append(fetch("python", "git", strip_port(g), f"{name} (git)", kind, ev))
                    continue
                if src.get("editable") or src.get("virtual") or src.get("directory") or src.get("path") or \
                        src.get("type") in ("directory", "file"):
                    continue
                reg = src.get("registry") or src.get("url")
                res.fetches.append(fetch("python", "pypi", dm.pypi_norm(name), f"{name} {p.get('version', '')}".strip(),
                                         kind, ev, source=dm.pkg_registry(reg) if reg else default))
        res.ran.append(f"{f} ({n} packages)")


def _urlopen_http(url, timeout=20):
    if urllib.parse.urlparse(url).scheme not in ("http", "https"):
        raise ValueError(f"unsupported URL scheme: {url}")
    # nosemgrep: bandit.B310-1 -- scheme validated to http/https
    return urllib.request.urlopen(url, timeout=timeout)


def pypi_project_urls(name, version):
    """Code-host repositories a PyPI release names as its source (the index's JSON API, read-only)."""
    try:
        url = f"https://pypi.org/pypi/{urllib.parse.quote(name)}/{urllib.parse.quote(version)}/json"
        with _urlopen_http(url, timeout=20) as r:
            info = json.load(r).get("info") or {}
    except (OSError, ValueError):
        return set()
    urls = list((info.get("project_urls") or {}).values()) + [info.get("home_page") or ""]
    return {strip_port(g) for g in (code_repo(u) for u in urls) if g}


def code_repo(url):
    """host/owner/name of a URL on a code host (GitHub, GitLab, Bitbucket, Codeberg), else None."""
    m = re.match(r"^https?://(www\.)?(github\.com|gitlab\.com|bitbucket\.org|codeberg\.org)/([^/#?]+)/([^/#?]+)", url or "")
    return f"{m.group(2)}/{m.group(3)}/{m.group(4)}".lower().removesuffix(".git") if m else None


def resolve_python(repo_dir, label):
    """Lockfiles (poetry.lock, uv.lock, Pipfile.lock) as they are; otherwise the requirements are
    resolved by `pip install --dry-run --ignore-installed --only-binary=:all: --report` in a
    temporary directory: wheels only, so no sdist's setup.py ever runs. A package published only as
    an sdist is recorded as fetched; its own dependencies are a gap. VCS / URL requirements are
    taken from the text."""
    reqs, gaps, lockfiles = python_requirements(repo_dir)
    if not any(reqs.values()) and not gaps and not lockfiles:
        return None
    res = Result("python", label)
    res.gaps += gaps
    if lockfiles:
        resolve_python_locks(res, repo_dir, lockfiles)
        return res
    build_names = set()
    for kind in ("build", "dev"):
        specs, options = [], []
        for spec, ev in reqs[kind]:
            if spec.startswith("-"):
                options.append(spec)
                continue
            url = direct_url(spec)
            if url:
                g = dm.git_ident(url) if re.match(r"^(git|hg)\+", url) or url.endswith(".git") else None
                if g:
                    res.fetches.append(fetch("python", "git", strip_port(g), f"{req_name(spec) or g} (git)", kind, ev))
                continue
            if spec.startswith((".", "/")) or not req_name(spec):
                continue
            specs.append((spec, ev))
        if not specs:
            continue
        evidence = {req_name(s): ev for s, ev in specs}
        sdist = []
        for _ in range(10):
            tmp = tempfile.mkdtemp(prefix="build-verify-pip-")
            try:
                with open(os.path.join(tmp, "requirements.txt"), "w", encoding="utf-8") as fh:
                    fh.write("\n".join(options + [s for s, _ in specs if req_name(s) not in sdist]) + "\n")
                rep = os.path.join(tmp, "report.json")
                # the developer's python3 on PATH: the interpreter the project is installed with
                cmd = ["python3", "-m", "pip", "install", "--dry-run", "--ignore-installed", "--only-binary=:all:",
                       "--quiet", "--disable-pip-version-check", "--report", rep, "-r", "requirements.txt"]
                rc, _, err = run(cmd, tmp)
                if rc:
                    m = re.search(r"No matching distribution found for ([A-Za-z0-9._-]+)", err)
                    nm = dm.pypi_norm(m.group(1)) if m else ""
                    if nm and nm in evidence and nm not in sdist:
                        sdist.append(nm)  # sdist only: record it, resolve the rest without it
                        continue
                    res.gaps.append(f"pip install --dry-run --only-binary=:all: ({kind}): {first_line(err)}")
                    break
                try:
                    report = json.load(open(rep, encoding="utf-8"))
                except (OSError, ValueError):
                    res.gaps.append(f"pip install --dry-run ({kind}): no report")
                    break
                res.ran.append(f"pip install --dry-run --only-binary=:all: --report ({kind}: "
                               f"{', '.join(sorted({ev.split(':')[0] for _, ev in specs}))})")
                for item in report.get("install") or []:
                    md = item.get("metadata") or {}
                    name = dm.pypi_norm(md.get("name", ""))
                    if kind == "dev" and name in build_names:
                        continue
                    if kind == "build":
                        build_names.add(name)
                    urls = [u.split(",", 1)[-1].strip() for u in md.get("project_url") or []] + [md.get("home_page") or ""]
                    dl = (item.get("download_info") or {}).get("url", "")
                    res.fetches.append(fetch("python", "pypi", name, f"{md.get('name')} {md.get('version', '')}", kind,
                                             evidence.get(name, f"pip install --dry-run ({kind}), transitive"),
                                             source=dm.pkg_registry(dl.rsplit("/", 1)[0]) if dl else None,
                                             meta_repos={c for c in (code_repo(u) for u in urls) if c}))
                break
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
        for nm in sdist:
            spec = next(s for s, _ in specs if req_name(s) == nm)
            ver = re.search(r"==\s*([\w.]+)", spec)
            metas = pypi_project_urls(nm, ver.group(1)) if ver else set()
            res.fetches.append(fetch("python", "pypi", nm, spec.strip(), kind, evidence[nm], source="pypi.org",
                                     meta_repos=metas))
            res.gaps.append(f"{nm} ({evidence[nm]}): published only as an sdist; building its metadata runs its "
                            f"setup.py, so its own dependencies are not resolved")
    return res


# ------------------------------------------------------------------------------------------ Maven / Gradle

def resolve_maven(repo_dir, label):
    """`mvn dependency:list` on the reactor, unless the build loads code of its own first (build
    extensions, .mvn/jvm.config or maven.config): then it is a gap. Never the wrapper (mvnw
    downloads and runs whatever its properties name)."""
    if not os.path.exists(os.path.join(repo_dir, "pom.xml")):
        return None
    res = Result("maven", label)
    risky = [p for p in (".mvn/extensions.xml", ".mvn/jvm.config", ".mvn/maven.config") if os.path.exists(os.path.join(repo_dir, p))]
    risky += [p for p in walk(repo_dir, names={"pom.xml"}) if "<extensions>true</extensions>" in read(os.path.join(repo_dir, p))]
    if risky:
        res.gaps.append(f"mvn not run: the build loads its own code before resolving ({', '.join(risky[:3])}); "
                        f"run `mvn dependency:list` yourself in a checkout you trust")
        return res
    tmp = tempfile.mkdtemp(prefix="build-verify-mvn-")
    try:
        out_file = os.path.join(tmp, "deps.txt")
        cmd = ["mvn", "-B", "-q", "-ntp", "dependency:list", f"-DoutputFile={out_file}", "-DappendOutput=true",
               "-DincludeScope=test"]
        rc, out, err = run(cmd, repo_dir)
        if rc:
            res.gaps.append(f"mvn dependency:list: {first_line(out + err)}")
            return res
        res.ran.append("mvn dependency:list (pom.xml)")
        seen = set()
        for ln in read(out_file).splitlines():
            m = re.match(r"^\s+([\w.\-]+):([\w.\-]+):[\w.\-]+(?::[\w.\-]+)?:([\w.\-]+):(compile|runtime|provided|test|system|import)",
                         ln)
            if not m or (m.group(1), m.group(2)) in seen:
                continue
            seen.add((m.group(1), m.group(2)))
            res.fetches.append(fetch("maven", "maven", dm.maven_id(m.group(1), m.group(2)),
                                     f"{m.group(1)}:{m.group(2)}:{m.group(3)}", "dev" if m.group(4) == "test" else "build",
                                     "mvn dependency:list"))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return res


def resolve_gradle(repo_dir, label):
    """Gradle resolves only by running the build scripts (code), so only its lockfiles are read."""
    scripts = walk(repo_dir, pattern=re.compile(r"^(build|settings)\.gradle(\.kts)?$"))
    if not scripts:
        return None
    res = Result("gradle", label)
    locks = walk(repo_dir, pattern=re.compile(r"^(.*-)?gradle\.lockfile$"))
    if not locks:
        res.gaps.append("Gradle has no lockfiles (gradle.lockfile); resolving runs the build scripts, which is "
                        "running the repository's code: not done. Run `gradle dependencies` yourself in a checkout "
                        "you trust, or commit dependency locks")
        return res
    for lk in locks:
        text = read(os.path.join(repo_dir, lk))
        res.ran.append(lk)
        for i, ln in enumerate(text.splitlines(), 1):
            m = re.match(r"^([\w.\-]+):([\w.\-]+):([\w.\-]+)=(.*)$", ln.strip())
            if not m:
                continue
            confs = m.group(4)
            kind = "dev" if all("test" in c.lower() for c in confs.split(",") if c) else "build"
            res.fetches.append(fetch("gradle", "maven", dm.maven_id(m.group(1), m.group(2)),
                                     f"{m.group(1)}:{m.group(2)}:{m.group(3)}", kind, f"{lk}:{i}"))
    return res


# ------------------------------------------------------------------------------------------ Cargo (Rust)

def _cargo_source(src):
    """(ns, ident_or_registry) for a Cargo package source string."""
    if not src:
        return None, None
    if src.startswith("git+"):
        u = src[4:].split("?", 1)[0].split("#", 1)[0]
        g = dm.git_ident(u)
        return ("git", strip_port(g)) if g else (None, None)
    reg = dm.pkg_registry(src)
    if reg in ("github.com/rust-lang/crates.io-index", "index.crates.io", "crates.io"):
        reg = "crates.io"
    return "crates", reg


def parse_cargo_lock(text, lockname):
    """[fetch] from a Cargo.lock file (TOML)."""
    data = toml_load(text)
    if not isinstance(data, dict):
        return []
    out, seen = [], set()
    for p in data.get("package") or []:
        if not isinstance(p, dict):
            continue
        name, ver, src = p.get("name"), p.get("version") or "", p.get("source") or ""
        if not name or not src:
            continue  # workspace or local path package
        ns, val = _cargo_source(src)
        if not ns:
            continue
        ident = val if ns == "git" else dm.crate_name(name)
        key = (ns, ident)
        if key in seen:
            continue
        seen.add(key)
        out.append(fetch("cargo", ns, ident, f"{name}@{ver}" if ver else name, "build",
                         lockname, sure=False, source=None if ns == "git" else val))
    return out


def _cargo_copy_ignore(src, names):
    """Ignore heavy/VCS dirs and non-regular special files (FIFOs, sockets, devices) when copying a
    clone for unlocked `cargo metadata`."""
    ignored = set()
    for name in names:
        if name in (".git", "target", "node_modules", ".ast-graph"):
            ignored.add(name)
            continue
        try:
            st = os.lstat(os.path.join(src, name))
        except OSError:
            ignored.add(name)
            continue
        if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode) or stat.S_ISLNK(st.st_mode)):
            ignored.add(name)
    return ignored


def resolve_cargo(repo_dir, label):
    """`cargo metadata --format-version 1` (never runs build.rs or proc macros; runs in a temp copy
    when Cargo.lock is absent so nothing is written into the clone); falls back to Cargo.lock when
    `cargo` is unavailable."""
    manifests = walk(repo_dir, names={"Cargo.toml"})
    if not manifests:
        return None
    res = Result("cargo", label)
    # Skip member Cargo.toml files inside a workspace whose root Cargo.toml is also present
    ws_dirs = set()
    for p in manifests:
        if "[workspace]" in read(os.path.join(repo_dir, p)):
            ws_dirs.add(os.path.dirname(p))
    roots = [p for p in manifests if not any(
        d != os.path.dirname(p) and (d == "" or os.path.dirname(p).startswith(d + "/")) for d in ws_dirs)]
    seen = set()
    for mf in roots:
        mpath = os.path.join(repo_dir, mf)
        lk = os.path.join(os.path.dirname(mf), "Cargo.lock").lstrip("/")
        has_lock = os.path.exists(os.path.join(repo_dir, lk))
        tmp = None
        try:
            if has_lock:
                run_dir, run_mpath = repo_dir, mpath
                cmd = ["cargo", "metadata", "--format-version", "1", "--manifest-path", run_mpath, "--locked"]
            else:
                tmp = tempfile.mkdtemp(prefix="build-verify-cargo-")
                copy_dir = os.path.join(tmp, "repo")
                try:
                    shutil.copytree(repo_dir, copy_dir, symlinks=True, ignore=_cargo_copy_ignore)
                except (OSError, shutil.Error) as e:
                    res.gaps.append(f"cargo metadata ({mf}): could not copy into temp dir ({first_line(str(e))})")
                    continue
                run_dir, run_mpath = copy_dir, os.path.join(copy_dir, mf)
                cmd = ["cargo", "metadata", "--format-version", "1", "--manifest-path", run_mpath]
            try:
                rc, out, err = run(cmd, run_dir)
            except NoNetwork:
                if not has_lock:
                    raise
                rc, out, err = 1, "", "offline"
        finally:
            if tmp:
                shutil.rmtree(tmp, ignore_errors=True)
        if not rc:
            try:
                data = json.loads(out)
            except ValueError:
                data = None
            if isinstance(data, dict):
                res.ran.append(f"cargo metadata ({mf})")
                ws = set(data.get("workspace_members") or [])
                pkgs = {p["id"]: p for p in data.get("packages") or [] if isinstance(p, dict) and p.get("id")}
                nodes = {n["id"]: n for n in ((data.get("resolve") or {}).get("nodes") or []) if isinstance(n, dict)}
                # BFS from workspace members over non-dev edges to distinguish build vs dev-only
                build_ids = set(ws)
                q = list(ws)
                while q:
                    cur = q.pop(0)
                    for dep in (nodes.get(cur) or {}).get("deps") or []:
                        dk = dep.get("dep_kinds") or []
                        if not dk or any(k.get("kind") != "dev" for k in dk if isinstance(k, dict)):
                            pid = dep.get("pkg")
                            if pid and pid not in build_ids:
                                build_ids.add(pid)
                                q.append(pid)
                for pid, p in pkgs.items():
                    if pid in ws:
                        continue
                    src = p.get("source") or ""
                    if not src:
                        continue
                    ns, val = _cargo_source(src)
                    if not ns:
                        continue
                    ident = val if ns == "git" else dm.crate_name(p.get("name") or "")
                    kind = "build" if pid in build_ids else "dev"
                    k = (ns, ident, kind)
                    if k in seen:
                        continue
                    seen.add(k)
                    ver = p.get("version") or ""
                    res.fetches.append(fetch("cargo", ns, ident, f"{p.get('name')}@{ver}" if ver else p.get("name"),
                                             kind, f"cargo metadata ({mf})",
                                             source=None if ns == "git" else val))
                continue
        if has_lock:
            res.ran.append(lk)
            for f in parse_cargo_lock(read(os.path.join(repo_dir, lk)), lk):
                k = (f["ns"], f["ident"], f["kind"])
                if k not in seen:
                    seen.add(k)
                    res.fetches.append(f)
        else:
            res.gaps.append(f"cargo metadata ({mf}): {first_line(out + err)}")
    return res


# ------------------------------------------------------------------------------------------ Bundler (Ruby)

def parse_gemfile_lock(text, lockname):
    """[fetch] from Gemfile.lock / gems.locked."""
    out, seen = [], set()
    sect, remotes, in_specs = "", [], False
    for i, raw in enumerate((text or "").splitlines(), 1):
        if not raw.strip():
            in_specs = False
            continue
        if not raw[0].isspace():
            sect, remotes, in_specs = raw.strip(), [], False
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        s = raw.strip()
        if indent == 2:
            if s.startswith("remote:"):
                remotes.append(s.split(":", 1)[1].strip())
            elif s == "specs:":
                in_specs = True
                if sect == "GIT" and remotes:
                    remote = remotes[-1]
                    g = dm.git_ident(remote)
                    if g and ("git", strip_port(g)) not in seen:
                        seen.add(("git", strip_port(g)))
                        out.append(fetch("bundler", "git", strip_port(g), remote, "build",
                                         f"{lockname}:{i}", sure=False))
            else:
                in_specs = False
        elif in_specs and indent == 4:
            m = re.match(r"^([\w.\-]+)\s*\(([^)]+)\)", s)
            if not m:
                continue
            name, ver = m.group(1), m.group(2)
            if sect == "GEM":
                regs = [dm.pkg_registry(r) for r in remotes if dm.pkg_registry(r)]
                if len(regs) > 1 and any(not dm.public_pkg_registry(r) for r in regs):
                    src = None  # mixed public + private remotes in one GEM block: source is ambiguous
                else:
                    src = regs[0] if regs else "rubygems.org"
                k = ("gems", name.lower())
                if k not in seen:
                    seen.add(k)
                    out.append(fetch("bundler", "gems", name.lower(), f"{name}@{ver}", "build",
                                     f"{lockname}:{i}", sure=False, source=src))
            elif sect == "GIT" and remotes:
                g = dm.git_ident(remotes[-1])
                if g and ("git", strip_port(g)) not in seen:
                    seen.add(("git", strip_port(g)))
                    out.append(fetch("bundler", "git", strip_port(g), f"{name}@{ver}", "build",
                                     f"{lockname}:{i}", sure=False))
    return out


def resolve_bundler(repo_dir, label):
    """Gemfile is Ruby code, so only Gemfile.lock / gems.locked are read."""
    files = walk(repo_dir, names={"Gemfile", "gems.rb", "Gemfile.lock", "gems.locked"})
    if not files:
        return None
    res = Result("bundler", label)
    locks = [f for f in files if os.path.basename(f) in ("Gemfile.lock", "gems.locked")]
    lock_dirs = {os.path.dirname(f) for f in locks}
    manifests = [f for f in files if os.path.basename(f) in ("Gemfile", "gems.rb")]
    for mf in manifests:
        if os.path.dirname(mf) not in lock_dirs:
            res.gaps.append(f"{mf}: no lockfile (Gemfile.lock); resolving runs Gemfile (Ruby code): "
                            "not done. Run `bundle lock` in a checkout you trust")
    for lk in locks:
        res.ran.append(lk)
        res.fetches.extend(parse_gemfile_lock(read(os.path.join(repo_dir, lk)), lk))
    return res


# ------------------------------------------------------------------------------------------ Composer (PHP)

def resolve_composer(repo_dir, label):
    """Reads composer.lock (packages = build, packages-dev = dev); never runs composer plugins/scripts."""
    jsons = walk(repo_dir, names={"composer.json"})
    if not jsons:
        return None
    res = Result("composer", label)
    seen = set()
    for cj in jsons:
        lk = os.path.join(os.path.dirname(cj), "composer.lock").lstrip("/")
        lk_abs = os.path.join(repo_dir, lk)
        if not os.path.exists(lk_abs):
            res.gaps.append(f"{cj}: no composer.lock; run `composer update --lock --no-scripts` in a checkout you trust")
            continue
        try:
            lock = json.loads(read(lk_abs))
        except ValueError:
            lock = None
        if not isinstance(lock, dict):
            res.gaps.append(f"{lk}: invalid JSON")
            continue
        # VCS repositories declared in composer.json
        vcs_repos = set()
        try:
            cj_data = json.loads(read(os.path.join(repo_dir, cj)))
            repos = (cj_data.get("repositories") if isinstance(cj_data, dict) else None) or []
            for r in (repos.values() if isinstance(repos, dict) else repos):
                if isinstance(r, dict) and r.get("type") in ("vcs", "git", "github", "gitlab") and r.get("url"):
                    g = dm.git_ident(r["url"])
                    if g:
                        vcs_repos.add(strip_port(g))
        except ValueError:
            pass
        res.ran.append(lk)
        for sect, kind in (("packages", "build"), ("packages-dev", "dev")):
            for p in lock.get(sect) or []:
                if not isinstance(p, dict):
                    continue
                name = p.get("name") or ""
                if "/" not in name:
                    continue
                ver = p.get("version") or ""
                src_url = (p.get("source") or {}).get("url") or ""
                dist_url = (p.get("dist") or {}).get("url") or ""
                g = dm.git_ident(src_url) if src_url else None
                g_id = strip_port(g) if g else None
                meta = [g_id] if g_id else None
                dist_reg = dm.pkg_registry(dist_url) if dist_url else None
                dist_host = dist_reg.split("/", 1)[0] if dist_reg else ""
                if g_id and g_id in vcs_repos:
                    if ("git", g_id, kind) not in seen:
                        seen.add(("git", g_id, kind))
                        res.fetches.append(fetch("composer", "git", g_id, f"{name}@{ver}", kind, lk))
                    src_reg = None
                elif dist_host in ("", "api.github.com", "github.com", "codeload.github.com", "gitlab.com", "bitbucket.org"):
                    src_reg = "packagist.org"
                else:
                    src_reg = dist_reg
                if ("composer", name.lower(), kind) not in seen:
                    seen.add(("composer", name.lower(), kind))
                    res.fetches.append(fetch("composer", "composer", name.lower(), f"{name}@{ver}" if ver else name,
                                             kind, lk, source=src_reg, meta_repos=meta))
    return res


# ------------------------------------------------------------------------------------------ .NET (NuGet / Paket)

def _nuget_default_source(repo_dir):
    """'api.nuget.org' unless a NuGet.Config in the repository configures a custom source."""
    cfgs = walk(repo_dir, pattern=re.compile(r"^nuget\.config$", re.I))
    custom = False
    for c in cfgs:
        for m in re.finditer(r'value\s*=\s*"([^"]+)"', read(os.path.join(repo_dir, c))):
            reg = dm.pkg_registry(m.group(1))
            if reg and not dm.public_pkg_registry(reg):
                custom = True
    return None if custom else "api.nuget.org"


def parse_paket_lock(text, lockname):
    """[fetch] from paket.lock."""
    out, seen = [], set()
    sect, remote = "", ""
    for i, raw in enumerate((text or "").splitlines(), 1):
        if not raw.strip():
            continue
        if not raw[0].isspace():
            sect, remote = raw.strip().upper(), ""
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        s = raw.strip()
        if indent == 2 and s.startswith("remote:"):
            remote = s.split(":", 1)[1].strip()
        elif indent == 4:
            if sect == "NUGET":
                m = re.match(r"^([\w.\-]+)\s*\(([^)]+)\)", s)
                if m:
                    k = ("nuget", dm.nuget_id(m.group(1)))
                    if k not in seen:
                        seen.add(k)
                        out.append(fetch("dotnet", "nuget", k[1], f"{m.group(1)}@{m.group(2)}", "build",
                                         f"{lockname}:{i}", sure=False,
                                         source=dm.pkg_registry(remote) or "api.nuget.org"))
            elif sect in ("GIT", "GITHUB"):
                u = remote or s.split()[0]
                if sect == "GITHUB" and "://" not in u:
                    u = f"github.com/{u}"
                g = dm.git_ident(u)
                if g and ("git", strip_port(g)) not in seen:
                    seen.add(("git", strip_port(g)))
                    out.append(fetch("dotnet", "git", strip_port(g), s, "build", f"{lockname}:{i}", sure=False))
    return out


def resolve_dotnet(repo_dir, label):
    """Reads packages.lock.json, obj/project.assets.json, or paket.lock; never runs `dotnet restore`
    (MSBuild targets can execute arbitrary repository code)."""
    projs = walk(repo_dir, pattern=re.compile(r"\.(cs|fs|vb)proj$"))
    cpm = walk(repo_dir, names={"Directory.Packages.props"})
    locks = walk(repo_dir, names={"packages.lock.json", "project.assets.json", "paket.lock"})
    if not projs and not cpm and not locks:
        return None
    res = Result("dotnet", label)
    if not locks:
        res.gaps.append(".NET has no lockfile (packages.lock.json, obj/project.assets.json, or paket.lock); "
                        "`dotnet restore` can run MSBuild targets (repository code): not done. "
                        "Run `dotnet restore --use-lock-file` in a checkout you trust")
        return res
    has_paket = any(os.path.basename(lk) == "paket.lock" for lk in locks)
    if not has_paket:
        covered_dirs = {os.path.dirname(lk) if os.path.basename(lk) == "packages.lock.json"
                        else os.path.dirname(os.path.dirname(lk)) for lk in locks}
        for pf in projs:
            if os.path.dirname(pf) not in covered_dirs:
                res.gaps.append(f"{pf}: no packages.lock.json or obj/project.assets.json; "
                                "run `dotnet restore --use-lock-file` in a checkout you trust")
    default_src = _nuget_default_source(repo_dir)
    seen = set()
    for lk in locks:
        b = os.path.basename(lk)
        text = read(os.path.join(repo_dir, lk))
        if b == "paket.lock":
            res.ran.append(lk)
            for f in parse_paket_lock(text, lk):
                k = (f["ns"], f["ident"])
                if k not in seen:
                    seen.add(k)
                    res.fetches.append(f)
            continue
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if not isinstance(data, dict):
            res.gaps.append(f"{lk}: invalid JSON")
            continue
        res.ran.append(lk)
        if b == "packages.lock.json":
            for tfm_deps in (data.get("dependencies") or {}).values():
                if not isinstance(tfm_deps, dict):
                    continue
                for name, info in tfm_deps.items():
                    if not isinstance(info, dict) or info.get("type") == "Project":
                        continue
                    nid = dm.nuget_id(name)
                    if ("nuget", nid) in seen:
                        continue
                    seen.add(("nuget", nid))
                    ver = info.get("resolved") or info.get("requested") or ""
                    res.fetches.append(fetch("dotnet", "nuget", nid, f"{name}@{ver}" if ver else name,
                                             "build", lk, sure=False, source=default_src))
        elif b == "project.assets.json":
            for lib_key, info in (data.get("libraries") or {}).items():
                if not isinstance(info, dict) or info.get("type") != "package":
                    continue
                name, _, ver = lib_key.partition("/")
                nid = dm.nuget_id(name)
                if ("nuget", nid) in seen:
                    continue
                seen.add(("nuget", nid))
                res.fetches.append(fetch("dotnet", "nuget", nid, f"{name}@{ver}" if ver else name,
                                         "build", lk, sure=False, source=default_src))
    return res


# ------------------------------------------------------------------------------------------ CMake (C/C++)

def resolve_cmake(repo_dir, label):
    """Static cross-file resolution of CMakeLists.txt and *.cmake (including CPM package-lock.cmake):
    expands set() variables across files for FetchContent / ExternalProject / CPM and records
    find_package(). Never runs cmake (CMakeLists.txt can execute_process)."""
    lists = walk(repo_dir, names={"CMakeLists.txt"})
    if not lists:
        return None
    res = Result("cmake", label)
    cmake_files = sorted(set(lists + walk(repo_dir, pattern=re.compile(r"\.cmake$"))))
    # First pass: repo-wide set(VAR val) table
    global_vars = {}
    codes = {}
    for cf in cmake_files:
        code = dm._strip_hash_comments(read(os.path.join(repo_dir, cf)))
        codes[cf] = code
        for m in re.finditer(r"\bset\s*\(\s*(\w+)\s+\"?([^\s\")]+)\"?", code, re.I):
            global_vars.setdefault(m.group(1), m.group(2))
    res.ran.append(f"{len(cmake_files)} CMake file(s)")
    def expand(v, table):
        cur = v.strip().strip('"')
        for _ in range(5):
            nxt = re.sub(r"\$\{(\w+)\}", lambda mm: table.get(mm.group(1), mm.group(0)), cur)
            if nxt == cur:
                break
            cur = nxt
        return cur

    seen = set()
    for cf in cmake_files:
        code = codes[cf]
        local_vars = dict(global_vars)
        for m in re.finditer(r"\bset\s*\(\s*(\w+)\s+\"?([^\s\")]+)\"?", code, re.I):
            local_vars[m.group(1)] = m.group(2)

        for m in dm.CMAKE_FETCH.finditer(code):
            body, n = m.group(2), dm._ln(code, m.start())
            args = re.findall(r'"[^"]*"|\S+', body)
            url, raw_arg = None, None
            for k in ("GIT_REPOSITORY", "URL", "GITHUB_REPOSITORY", "GITLAB_REPOSITORY"):
                if k in args and args.index(k) + 1 < len(args):
                    raw_arg = args[args.index(k) + 1]
                    n = dm._ln(code, m.start(2) + body.find(raw_arg, body.find(k)))
                    url = expand(raw_arg, local_vars)
                    if "${" in url:
                        res.gaps.append(f"{cf}:{n}: unexpanded variable in {m.group(1)} ({url})")
                        url = None
                        break
                    if k == "GITHUB_REPOSITORY":
                        url = f"github.com/{url}"
                    elif k == "GITLAB_REPOSITORY":
                        url = f"gitlab.com/{url}"
                    break
            if not url and raw_arg is None and args and m.group(1).lower().startswith("cpm"):
                first = expand(args[0], local_vars)
                if "${" in first:
                    res.gaps.append(f"{cf}:{n}: unexpanded variable in {m.group(1)} ({first})")
                else:
                    short = re.match(r'^(gh|gl|bb):([\w.\-]+/[\w.\-]+)', first)
                    if short:
                        host = {"gh": "github.com", "gl": "gitlab.com", "bb": "bitbucket.org"}[short.group(1)]
                        url = f"{host}/{short.group(2)}"
            g = dm.source_ident(url) if url else None
            if g and ("git", strip_port(g)) not in seen:
                seen.add(("git", strip_port(g)))
                res.fetches.append(fetch("cmake", "git", strip_port(g), url, "build", f"{cf}:{n}"))
        for m in re.finditer(r"\bfind_package\s*\(\s*([\w.\-+]+)", code, re.I):
            name = m.group(1).lower()
            if ("cmake", name) not in seen:
                seen.add(("cmake", name))
                res.fetches.append(fetch("cmake", "cmake", name, m.group(1), "build", f"{cf}:{dm._ln(code, m.start())}"))
    return res


# ------------------------------------------------------------------------------------------ Conan (C/C++)

def resolve_conan(repo_dir, label):
    """Reads conan.lock (v1 and v2 JSON); falls back to direct requires in conanfile.txt with a
    gap for transitive deps. Never runs conanfile.py (Python code)."""
    files = walk(repo_dir, names={"conanfile.txt", "conanfile.py", "conan.lock"})
    if not files:
        return None
    res = Result("conan", label)
    by_dir = {}
    for f in files:
        by_dir.setdefault(os.path.dirname(f), {})[os.path.basename(f)] = f
    seen = set()
    for _d, group in sorted(by_dir.items()):
        lk = group.get("conan.lock")
        if lk:
            try:
                data = json.loads(read(os.path.join(repo_dir, lk)))
            except ValueError:
                data = None
            if not isinstance(data, dict):
                res.gaps.append(f"{lk}: invalid JSON")
                continue
            res.ran.append(lk)
            # Conan v2 lockfile
            for sect in ("requires", "build_requires", "python_requires"):
                for ref in data.get(sect) or []:
                    if isinstance(ref, str) and "/" in ref:
                        name = ref.split("/", 1)[0].lower()
                        if ("conan", name, "build") not in seen:
                            seen.add(("conan", name, "build"))
                            res.fetches.append(fetch("conan", "conan", name, ref.split("#", 1)[0], "build", lk))
            # Conan v1 lockfile
            for node in ((data.get("graph_lock") or {}).get("nodes") or {}).values():
                ref = node.get("ref") if isinstance(node, dict) else None
                if isinstance(ref, str) and "/" in ref:
                    name = ref.split("/", 1)[0].lower()
                    if ("conan", name, "build") not in seen:
                        seen.add(("conan", name, "build"))
                        res.fetches.append(fetch("conan", "conan", name, ref.split("#", 1)[0], "build", lk))
            continue
        if "conanfile.py" in group:
            res.gaps.append(f"{group['conanfile.py']}: no lockfile (conan.lock); resolving conanfile.py runs "
                            "Python code: not done. Run `conan lock create` in a checkout you trust")
            continue
        cf = group.get("conanfile.txt")
        if cf:
            res.ran.append(cf)
            sect = ""
            for i, line in enumerate(read(os.path.join(repo_dir, cf)).splitlines(), 1):
                s = line.split("#", 1)[0].strip()
                if s.startswith("["):
                    sect = s.strip("[]")
                elif s and sect in ("requires", "tool_requires", "build_requires", "test_requires"):
                    name = s.split("/", 1)[0].lower()
                    kind = "dev" if sect == "test_requires" else "build"
                    if ("conan", name, kind) not in seen:
                        seen.add(("conan", name, kind))
                        res.fetches.append(fetch("conan", "conan", name, s, kind, f"{cf}:{i}"))
            res.gaps.append(f"{cf}: no conan.lock; only direct requirements were read (transitive dependencies unchecked)")
    return res


# ------------------------------------------------------------------------------------------ vcpkg (C/C++)

def resolve_vcpkg(repo_dir, label):
    """Reads vcpkg.json, vcpkg-configuration.json, and vcpkg_installed/vcpkg/status if present."""
    files = walk(repo_dir, names={"vcpkg.json", "vcpkg-configuration.json"})
    if not files:
        return None
    res = Result("vcpkg", label)
    seen = set()

    def read_registries(cfg, ev):
        if not isinstance(cfg, dict):
            return
        regs = list(cfg.get("registries") or [])
        if isinstance(cfg.get("default-registry"), dict):
            regs.append(cfg["default-registry"])
        for r in regs:
            if isinstance(r, dict) and r.get("kind") == "git":
                loc = r.get("repository") or r.get("location") or ""
                g = dm.git_ident(loc)
                if g and ("git", strip_port(g)) not in seen:
                    seen.add(("git", strip_port(g)))
                    res.fetches.append(fetch("vcpkg", "git", strip_port(g), loc, "build", ev))

    for vf in files:
        try:
            data = json.loads(read(os.path.join(repo_dir, vf)))
        except ValueError:
            data = None
        if not isinstance(data, dict):
            res.gaps.append(f"{vf}: invalid JSON")
            continue
        res.ran.append(vf)
        if os.path.basename(vf) == "vcpkg.json":
            for dep in (data.get("dependencies") or []) + (data.get("overrides") or []):
                name = dep if isinstance(dep, str) else (dep.get("name") if isinstance(dep, dict) else None)
                if name and ("vcpkg", name.lower()) not in seen:
                    seen.add(("vcpkg", name.lower()))
                    res.fetches.append(fetch("vcpkg", "vcpkg", name.lower(), name, "build", vf))
            read_registries(data.get("vcpkg-configuration"), vf)
        else:
            read_registries(data, vf)
    status = os.path.join(repo_dir, "vcpkg_installed", "vcpkg", "status")
    if os.path.exists(status):
        res.ran.append("vcpkg_installed/vcpkg/status")
        for m in re.finditer(r"^Package:\s*(\S+)", read(status), re.M):
            name = m.group(1).lower()
            if ("vcpkg", name) not in seen:
                seen.add(("vcpkg", name))
                res.fetches.append(fetch("vcpkg", "vcpkg", name, m.group(1), "build", "vcpkg_installed/vcpkg/status"))
    else:
        res.gaps.append("vcpkg has no vcpkg_installed/vcpkg/status; only direct dependencies in vcpkg.json "
                        "were read (transitive dependencies unchecked)")
    return res


# ------------------------------------------------------------------------------------------ SwiftPM (Swift)

def resolve_swiftpm(repo_dir, label):
    """Package.swift is executable Swift code, so only Package.resolved (v1/v2/v3 JSON) is read."""
    files = walk(repo_dir, names={"Package.swift", "Package.resolved"})
    if not files:
        return None
    res = Result("swiftpm", label)
    locks = [f for f in files if os.path.basename(f) == "Package.resolved"]
    lock_dirs = {os.path.dirname(f) for f in locks}
    for pf in [f for f in files if os.path.basename(f) == "Package.swift"]:
        if os.path.dirname(pf) not in lock_dirs:
            res.gaps.append(f"{pf}: no Package.resolved; resolving runs Package.swift (Swift code): "
                            "not done. Run `swift package resolve` in a checkout you trust")
    if not locks:
        return res
    seen = set()
    for lk in locks:
        try:
            data = json.loads(read(os.path.join(repo_dir, lk)))
        except ValueError:
            data = None
        if not isinstance(data, dict):
            res.gaps.append(f"{lk}: invalid JSON")
            continue
        res.ran.append(lk)
        pins = data.get("pins") if isinstance(data.get("pins"), list) else ((data.get("object") or {}).get("pins") or [])
        for pin in pins:
            if not isinstance(pin, dict):
                continue
            url = pin.get("location") or pin.get("repositoryURL") or ""
            g = dm.git_ident(url)
            if not g or strip_port(g) in seen:
                continue
            seen.add(strip_port(g))
            name = pin.get("identity") or pin.get("package") or url
            st = pin.get("state") or {}
            ver = st.get("version") or (st.get("revision") or "")[:8]
            res.fetches.append(fetch("swiftpm", "git", strip_port(g), f"{name}@{ver}" if ver else name,
                                     "build", lk, sure=False))
    return res


# ------------------------------------------------------------------------------------------ Pub (Dart / Flutter)

def parse_pubspec_lock(text, lockname):
    """[fetch] from pubspec.lock (YAML)."""
    out, seen = [], set()
    in_pkgs, cur, info, in_desc = False, None, {}, False

    def flush():
        if not cur:
            return
        src_type = info.get("source", "")
        ver = info.get("version", "")
        dep_type = info.get("dependency", "")
        url = info.get("url", "")
        kind = "dev" if dep_type == "direct dev" else "build"
        sure = dep_type in ("direct main", "direct dev", "direct overridden")
        if src_type == "git" and url:
            g = dm.git_ident(url)
            if g and ("git", strip_port(g)) not in seen:
                seen.add(("git", strip_port(g)))
                out.append(fetch("pub", "git", strip_port(g), f"{cur}@{ver}" if ver else cur, kind, lockname, sure=sure))
        elif src_type == "hosted":
            reg = dm.pkg_registry(url) or "pub.dev"
            if ("pub", cur.lower()) not in seen:
                seen.add(("pub", cur.lower()))
                out.append(fetch("pub", "pub", cur.lower(), f"{cur}@{ver}" if ver else cur,
                                 kind, lockname, sure=sure, source=reg))

    for raw in (text or "").splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        if indent == 0:
            flush()
            cur, info, in_desc = None, {}, False
            in_pkgs = (s == "packages:")
            continue
        if not in_pkgs:
            continue
        if indent == 2 and s.endswith(":"):
            flush()
            cur, info, in_desc = s[:-1].strip().strip("'\""), {}, False
        elif indent == 4 and cur and ":" in s:
            k, _, v = s.partition(":")
            k, v = k.strip(), v.strip().strip("'\"")
            if k == "description":
                in_desc = True
                if v:
                    info["url"] = v
            else:
                in_desc = False
                info[k] = v
        elif indent >= 6 and cur and in_desc and ":" in s:
            k, _, v = s.partition(":")
            if k.strip() == "url":
                info["url"] = v.strip().strip("'\"")
    flush()
    return out


def resolve_pub(repo_dir, label):
    """Reads pubspec.lock alongside pubspec.yaml."""
    specs = walk(repo_dir, names={"pubspec.yaml"})
    if not specs:
        return None
    res = Result("pub", label)
    for pf in specs:
        lk = os.path.join(os.path.dirname(pf), "pubspec.lock").lstrip("/")
        lk_abs = os.path.join(repo_dir, lk)
        if not os.path.exists(lk_abs):
            res.gaps.append(f"{pf}: no pubspec.lock; run `dart pub get` or `flutter pub get` in a checkout you trust")
            continue
        res.ran.append(lk)
        res.fetches.extend(parse_pubspec_lock(read(lk_abs), lk))
    return res


# ------------------------------------------------------------------------------------------ Mix (Elixir)

def parse_mix_lock(text, lockname):
    """[fetch] from mix.lock (Elixir map literal, single-line or multi-line)."""
    out, seen = [], set()
    src_text = text or ""
    for m in re.finditer(r'"([^"]+)"\s*(?::|=>)\s*\{', src_text):
        key_name = m.group(1)
        line_no = src_text.count("\n", 0, m.start()) + 1
        # Extract the balanced {...} tuple (skipping quoted strings)
        pos, depth, in_str, esc = m.end() - 1, 0, False, False
        end = -1
        for j in range(pos, len(src_text)):
            ch = src_text[j]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = j + 1
                    break
        if end < 0:
            continue
        tup = src_text[pos:end]
        mh = re.match(r'^\{\s*:hex\s*,\s*:(\w+)\s*,\s*"([^"]+)"(.*)\}$', tup, re.S)
        if mh:
            pkg, ver, tail = mh.group(1).lower(), mh.group(2), mh.group(3)
            # 7th tuple element after the deps list [...] is the Hex repository ("hexpm" for public Hex.pm)
            rm = re.search(r'\]\s*,\s*"([^"]+)"(?:\s*,\s*"[^"]*")?\s*$', tail, re.S)
            repo_name = rm.group(1) if rm else "hexpm"
            src = "hex.pm" if repo_name == "hexpm" else None
            if ("hex", pkg) not in seen:
                seen.add(("hex", pkg))
                out.append(fetch("mix", "hex", pkg, f"{pkg}@{ver}", "build", f"{lockname}:{line_no}", sure=False, source=src))
            continue
        mg = re.match(r'^\{\s*:git\s*,\s*"([^"]+)"\s*,\s*"([^"]+)"', tup, re.S)
        if mg:
            url, rev = mg.group(1), mg.group(2)
            g = dm.git_ident(url)
            if g and ("git", strip_port(g)) not in seen:
                seen.add(("git", strip_port(g)))
                out.append(fetch("mix", "git", strip_port(g), f"{key_name}@{rev[:8]}", "build", f"{lockname}:{line_no}", sure=False))
    return out


def resolve_mix(repo_dir, label):
    """mix.exs is executable Elixir code, so only mix.lock is read."""
    specs = walk(repo_dir, names={"mix.exs"})
    if not specs:
        return None
    res = Result("mix", label)
    locks = walk(repo_dir, names={"mix.lock"})
    if not locks:
        res.gaps.append("Mix has no lockfile (mix.lock); resolving runs mix.exs (Elixir code): "
                        "not done. Run `mix deps.get` in a checkout you trust")
        return res
    for lk in locks:
        res.ran.append(lk)
        res.fetches.extend(parse_mix_lock(read(os.path.join(repo_dir, lk)), lk))
    return res


# ------------------------------------------------------------------------------------------ sbt (Scala)

def resolve_sbt(repo_dir, label):
    """build.sbt is executable Scala code, so only build.sbt.lock (sbt-dependency-lock JSON) is read."""
    specs = walk(repo_dir, names={"build.sbt"})
    if not specs:
        return None
    res = Result("sbt", label)
    locks = walk(repo_dir, names={"build.sbt.lock"})
    if not locks:
        res.gaps.append("sbt has no lockfile (build.sbt.lock); resolving runs build.sbt (Scala code): "
                        "not done. Generate build.sbt.lock with sbt-dependency-lock in a checkout you trust")
        return res
    seen = set()
    for lk in locks:
        try:
            data = json.loads(read(os.path.join(repo_dir, lk)))
        except ValueError:
            data = None
        if not isinstance(data, dict):
            res.gaps.append(f"{lk}: invalid JSON")
            continue
        res.ran.append(lk)
        items = []
        if isinstance(data.get("configurations"), dict):
            for cfg, body in data["configurations"].items():
                kind = "dev" if cfg.lower() in ("test", "it", "integrationtest") else "build"
                for art in (body.get("artifacts") if isinstance(body, dict) else None) or []:
                    if isinstance(art, dict):
                        items.append((art.get("org"), art.get("name"), art.get("version") or "", kind))
        for dep in data.get("dependencies") or []:
            if isinstance(dep, dict):
                cfgs = dep.get("configurations") or []
                kind = "dev" if cfgs and all(c.lower() in ("test", "it", "integrationtest") for c in cfgs) else "build"
                items.append((dep.get("org"), dep.get("name"), dep.get("version") or "", kind))
        for org, name, ver, kind in items:
            if not org or not name:
                continue
            base = re.sub(r"_(?:2\.\d+|3(?:\.\d+)?)$", "", name)
            mid = dm.maven_id(org, base)
            if (mid, kind) in seen:
                continue
            seen.add((mid, kind))
            res.fetches.append(fetch("sbt", "maven", mid, f"{org}:{name}:{ver}" if ver else f"{org}:{name}", kind, lk))
    return res


# ------------------------------------------------------------------------------------------ submodules

def git(args, cwd, timeout=600):
    # hooks off: a clone's own hooks never run; ext:: transport off
    return run(["git", "-c", "core.hooksPath=/dev/null", "-c", "protocol.ext.allow=never", *args], cwd, timeout=timeout)


def parse_gitmodules(text):
    """[(name, path, url, line)]."""
    out, cur = [], None
    for i, ln in enumerate((text or "").splitlines(), 1):
        m = re.match(r'^\s*\[submodule\s+"(.+)"\]', ln)
        if m:
            cur = {"name": m.group(1), "path": "", "url": "", "line": i}
            out.append(cur)
            continue
        m = re.match(r"^\s*(path|url)\s*=\s*(.+?)\s*$", ln)
        if m and cur is not None:
            cur[m.group(1)] = m.group(2)
    return [(c["name"], c["path"], c["url"], c["line"]) for c in out if c["url"]]


def join_url(base, rel):
    """A relative submodule URL (../x.git) against its superproject's remote URL."""
    if not rel.startswith(("./", "../")):
        return rel
    b = base.rstrip("/").removesuffix(".git")
    while rel.startswith(("../", "./")):
        if rel.startswith("../"):
            b = b.rsplit("/", 1)[0]
            rel = rel[3:]
        else:
            rel = rel[2:]
    return f"{b}/{rel}"


class Submodules:
    """Every submodule a recursive checkout fetches, read at the pinned commits: from a checked-out
    submodule, the workspace's clone of that repository, or a temporary blobless bare clone (read
    only, hooks off). Third-party submodules are recorded, their own submodules not followed."""

    def __init__(self, m, ws_dirs):
        self.m, self.ws_dirs = m, ws_dirs  # ws_dirs: repo key -> workspace clone
        self.tmp = None

    def close(self):
        if self.tmp:
            shutil.rmtree(self.tmp, ignore_errors=True)

    def reader(self, ident, url, sha, checked_out):
        """(git dir, rev, note) to read a submodule's own .gitmodules, or (None, None, why)."""
        if checked_out and os.path.exists(os.path.join(checked_out, ".git")):
            return checked_out, "HEAD", ""
        key = next(iter(self.m.lookup("git", ident)[0]), None)
        clone = self.ws_dirs.get(key)
        if clone:
            rc, _, _ = git(["cat-file", "-e", f"{sha}^{{commit}}"], clone)
            return (clone, sha, "") if not rc else (clone, "HEAD", f"read at HEAD of {clone}: pinned {sha[:12]} not fetched")
        if not key and not self.m.internal("git", ident):
            return None, None, ""  # third party: its submodules are not the org's
        self.tmp = self.tmp or tempfile.mkdtemp(prefix="build-verify-git-")
        dest = os.path.join(self.tmp, hashlib.sha256(url.encode()).hexdigest()[:12] + ".git")
        if not os.path.isdir(dest):
            rc, _, err = git(["clone", "--bare", "--filter=blob:none", "--quiet", url, dest], self.tmp)
            if rc:
                return None, None, f"temporary clone failed: {first_line(err)}"
        return dest, sha, ""

    def walk(self, res, gitdir, rev, url, ident, prefix, depth=0):
        rc, text, _ = git(["show", f"{rev}:.gitmodules"], gitdir)
        if rc:
            return
        for _name, path, sub_url, line in parse_gitmodules(text):
            full = join_url(url, sub_url)
            g = dm.git_ident(full) or dm.git_ident(sub_url, base=ident)
            if not g:
                continue
            g = strip_port(g)
            rc, out, _ = git(["ls-tree", rev, "--", path], gitdir)
            sha = out.split()[2] if not rc and out.split() and out.split()[1] == "commit" else ""
            where = f"{prefix}{path}"
            res.fetches.append(fetch("submodule", "git", g, f"{where} -> {sub_url}", "build",
                                     f"{prefix}.gitmodules:{line}" + (f" at {sha[:12]}" if sha else "")))
            if depth >= 5 or not sha:
                continue
            checked = os.path.join(gitdir, path) if rev == "HEAD" and not gitdir.endswith(".git") else None
            gd, r, note = self.reader(g, full, sha, checked)
            if note:
                res.gaps.append(f"submodule {where}: {note}")
            if gd:
                self.walk(res, gd, r, full, g, f"{where}/", depth + 1)


def resolve_submodules(repo_dir, label, m, ws_dirs, origin_url):
    if not os.path.exists(os.path.join(repo_dir, ".gitmodules")):
        return None
    res = Result("submodule", label)
    sm = Submodules(m, ws_dirs)
    try:
        sm.walk(res, repo_dir, "HEAD", origin_url, strip_port(dm.git_ident(origin_url) or ""), "")
    finally:
        sm.close()
    res.ran.append(f".gitmodules, recursively ({len(res.fetches)} submodules)")
    return res


# ------------------------------------------------------------------------------------------ Dockerfile

def dockerfile_images(text):
    """[(image reference, line, unresolved variable or '')] a `docker build` pulls: FROM and
    COPY --from=<image>, with ARG defaults substituted; build stages excluded."""
    args, stages, out = {}, set(), []
    lines, buf, start = [], "", 0
    for i, ln in enumerate(text.splitlines(), 1):
        if not buf:
            start = i
        if ln.rstrip().endswith("\\"):
            buf += ln.rstrip()[:-1] + " "
            continue
        lines.append((start, buf + ln))
        buf = ""

    def sub(v):
        return re.sub(r"\$\{?(\w+)(?::?-([^}]*))?\}?", lambda mm: args.get(mm.group(1)) or mm.group(2) or mm.group(0), v)
    for n, ln in lines:
        s = ln.strip()
        m = re.match(r"^ARG\s+(\w+)(?:=(\S+))?", s, re.I)
        if m:
            args.setdefault(m.group(1), (m.group(2) or "").strip("\"'"))
            continue
        m = re.match(r"^FROM\s+(?:--platform=\S+\s+)?(\S+)(?:\s+AS\s+(\S+))?", s, re.I)
        ref = m.group(1) if m else None
        if not m:
            m2 = re.match(r"^COPY\s+.*--from=(\S+)", s, re.I)
            ref = m2.group(1) if m2 else None
        if not ref:
            continue
        if m and m.group(2):
            stages.add(m.group(2).lower())
        if ref.lower() in stages or ref.lower() == "scratch" or ref.isdigit():
            continue
        r = sub(ref)
        out.append((r, n, r if "$" in r else ""))
    return out


def resolve_docker(repo_dir, label):
    files = walk(repo_dir, pattern=re.compile(r"^(Dockerfile|Containerfile)(\..+)?$|\.(Dockerfile|dockerfile)$"))
    if not files:
        return None
    res = Result("docker", label)
    for f in files:
        res.ran.append(f)
        for ref, line, var in dockerfile_images(read(os.path.join(repo_dir, f))):
            if var:
                res.gaps.append(f"{f}:{line}: image {var} is computed by a build argument without a default")
                continue
            oid = dm.oci_ident(ref)
            if oid:
                res.fetches.append(fetch("docker", "image", oid, ref, "build", f"{f}:{line}"))
    return res


# ------------------------------------------------------------------------------------------ deploy

IMAGE_LINE = re.compile(r"""^\s*-?\s*["']?image["']?\s*:\s*["']?([^"'\s#,}]+)""")


def rendered_images(text, evidence):
    out = []
    for ln in text.splitlines():
        m = IMAGE_LINE.match(ln)
        if m and dm.oci_ident(m.group(1)):
            out.append(fetch("deploy", "image", dm.oci_ident(m.group(1)), m.group(1), "deploy", evidence))
    return out


def env_values(repo_dir, rel_file, sets):
    """Variables for a manifest's ${VAR}: --set, then KEY=VALUE env files (.env, *.env) in its
    directory and the directories above it inside the repository, nearest first."""
    vals, src = dict(sets), {k: "--set" for k in sets}
    d = os.path.dirname(rel_file)
    while True:
        full = os.path.join(repo_dir, d)
        for f in sorted(os.listdir(full)) if os.path.isdir(full) else []:
            if f == ".env" or f.endswith(".env"):
                for ln in read(os.path.join(full, f)).splitlines():
                    m = re.match(r"^\s*(?:export\s+)?(\w+)\s*=\s*['\"]?([^'\"#\s]*)", ln)
                    if m and m.group(1) not in vals:
                        vals[m.group(1)] = m.group(2)
                        src[m.group(1)] = os.path.join(d, f)
        if not d:
            break
        d = os.path.dirname(d)
    return vals, src


def helmfile_releases(text):
    """(repositories {name: url}, [release dict]) of a helmfile.yaml, line-based."""
    repos = {r.get("name"): r.get("url") for _, r in dm.yaml_list_of_maps(text, "repositories")}
    rels, cur, in_rel, list_key = [], None, False, None
    for i, ln in enumerate(text.splitlines(), 1):
        if re.match(r"^releases\s*:", ln):
            in_rel = True
            continue
        if in_rel and re.match(r"^\S", ln):
            in_rel = False
        if not in_rel or not ln.strip() or ln.lstrip().startswith("#"):
            continue
        m = re.match(r"^(\s*)-\s+(\w+)\s*:\s*(.*)$", ln)
        if m and (cur is None or len(m.group(1)) <= cur["_ind"]):
            cur = {"_ind": len(m.group(1)), "line": i, "values": [], m.group(2): m.group(3).strip("'\" ")}
            rels.append(cur)
            list_key = None
            continue
        m = re.match(r"^\s*(\w+)\s*:\s*(.*)$", ln)
        if m and cur is not None:
            if m.group(2).strip():
                cur[m.group(1)] = m.group(2).strip("'\" ")
                list_key = None
            else:
                list_key = m.group(1)
            continue
        m = re.match(r"^\s*-\s+(\S+)\s*$", ln)
        if m and cur is not None and list_key == "values":
            cur["values"].append(m.group(1).strip("'\""))
    return repos, rels


def find_chart(m, ws_dirs, name):
    """A chart's source directory in the workspace: the clone of a repository the map says
    provides the chart, then its directory whose Chart.yaml has that name."""
    for key in sorted(m.lookup("helm", name.lower())[0]):
        d = ws_dirs.get(key)
        if not d:
            continue
        for cy in walk(d, names={"Chart.yaml"}):
            if re.search(rf"^name:\s*['\"]?{re.escape(name)}['\"]?\s*$", read(os.path.join(d, cy)), re.M | re.I):
                return key, os.path.join(d, os.path.dirname(cy))
    return None, None


def resolve_deploy(repo_dir, label, m, app_key, ws_dirs, sets):
    """Render the environment's definitions the way the deployer does, read-only: helmfile
    releases through `helm template` (never the helmfile binary: its templates can exec), charts
    in the repository, `kustomize build` / `kubectl kustomize` without plugins or exec functions,
    and manifests whose image is computed (${VAR}) with the values from --set or env files."""
    res = Result("deploy", label)
    helmfiles = walk(repo_dir, pattern=re.compile(r"^helmfile\.ya?ml(\.gotmpl)?$"))
    kusts = walk(repo_dir, names={"kustomization.yaml", "kustomization.yml", "Kustomization"})
    computed = [u for u in m.unresolved if u["src"] == app_key and u["ns"] == "computed" and u["kind"] == "deploy"]
    if not (helmfiles or kusts or computed):
        return None
    for hf in helmfiles:
        if hf.endswith(".gotmpl"):
            res.gaps.append(f"{hf}: a Go-templated helmfile is not rendered (its templates can run commands)")
            continue
        text = read(os.path.join(repo_dir, hf))
        repos, rels = helmfile_releases(text)
        res.ran.append(f"{hf} ({len(rels)} releases)")
        for rel in rels:
            chart, ver = rel.get("chart", ""), rel.get("version", "")
            ev = f"{hf}:{rel['line']}"
            values = [os.path.join(repo_dir, os.path.dirname(hf), v) for v in rel["values"]]
            values = [v for v in values if os.path.exists(v)]
            name = chart.rsplit("/", 1)[-1]
            repo_url = repos.get(chart.split("/", 1)[0]) if "/" in chart and not chart.startswith(("oci://", ".", "/")) else None
            if chart.startswith((".", "/")):
                cdir, how = os.path.join(repo_dir, os.path.dirname(hf), chart), f"chart {chart} in the repository"
            else:
                key, cdir = find_chart(m, ws_dirs, name)
                how = f"chart {name} from the workspace clone of {compass.short(m, key)}" if cdir else ""
                res.fetches.append(fetch("deploy", "helm", name.lower(), f"{chart} {ver}".strip(), "deploy", ev,
                                         source=repo_url or chart))
            cmd = ["helm", "template", rel.get("name", "release"), cdir or (name if repo_url else chart)]
            if not cdir and repo_url:
                cmd += ["--repo", repo_url]
            if not cdir and ver:
                cmd += ["--version", ver]
            if rel.get("namespace"):
                cmd += ["--namespace", rel["namespace"]]
            for v in values:
                cmd += ["-f", v]
            rc, out, err = run(cmd, repo_dir)
            shown = f"helm template {rel.get('name', '')} ({how or chart}{', ' + ver if ver else ''})"
            if rc:
                res.gaps.append(f"{shown}: {first_line(err)}")
                continue
            res.ran.append(shown)
            if cdir and ver:
                cv = re.search(r"^version:\s*['\"]?([^'\"\s]+)", read(os.path.join(cdir, "Chart.yaml")), re.M)
                if cv and cv.group(1) != ver:
                    res.gaps.append(f"{shown}: rendered the workspace chart at version {cv.group(1)}, the release "
                                    f"asks for {ver}")
            res.fetches += rendered_images(out, f"{shown} ({ev})")
    # kustomize: remote resources are fetched; the overlays nothing else includes are rendered
    tool = shutil.which("kustomize")
    tool_cmd = ["kustomize", "build"] if tool else ["kubectl", "kustomize"]
    included = set()
    for k in kusts:
        d = os.path.dirname(k)
        for ref, line in kustomize_refs(read(os.path.join(repo_dir, k))):
            if "://" in ref or re.match(r"^(github\.com|gitlab\.com|git@)", ref):
                g = remote_resource_repo(ref)
                if g:
                    res.fetches.append(fetch("deploy", "git", g, ref, "deploy", f"{k}:{line}", source=ref))
            else:
                included.add(os.path.normpath(os.path.join(d, ref)))
    for k in kusts:
        d = os.path.dirname(k)
        if os.path.normpath(d or ".") in included:
            continue
        rc, out, err = run(tool_cmd + [os.path.join(repo_dir, d) if d else repo_dir], repo_dir)
        shown = f"{' '.join(tool_cmd)} {d or '.'}"
        if rc:
            res.gaps.append(f"{shown}: {first_line(err)}")
            continue
        res.ran.append(shown)
        res.fetches += rendered_images(out, shown)
    for u in computed:
        vals, src = env_values(repo_dir, u["file"], sets)
        names = re.findall(r"\$\{?(\w+)", u["ident"])
        missing = [n for n in names if n not in vals]
        if missing:
            res.gaps.append(f"{u['file']}:{u['line']}: {u['ident']} needs {', '.join(missing)} (give --set NAME=value)")
            continue
        ref = re.sub(r"\$\{?(\w+)\}?", lambda mm, v=vals: v[mm.group(1)], u["ident"])
        res.ran.append(f"{u['file']}:{u['line']} with " + ", ".join(f"{n}={vals[n]} ({src[n]})" for n in names))
        oid = dm.oci_ident(ref)
        if oid:
            res.fetches.append(fetch("deploy", "image", oid, ref, "deploy", f"{u['file']}:{u['line']}"))
    return res if res.ran or res.gaps else None


def kustomize_refs(text):
    """[(entry, line)] of resources / bases / components."""
    out, inside = [], False
    for i, ln in enumerate(text.splitlines(), 1):
        if re.match(r"^(resources|bases|components)\s*:", ln):
            inside = True
            continue
        if inside and re.match(r"^\S", ln):
            inside = False
        m = re.match(r"^\s*-\s+['\"]?([^'\"#\s]+)", ln) if inside else None
        if m:
            out.append((m.group(1), i))
    return out


def remote_resource_repo(ref):
    """The repository a remote kustomize resource comes from: a git URL, a release asset or raw file."""
    m = re.match(r"^https?://github\.com/([^/]+)/([^/]+)/releases/download/", ref)
    if m:
        return f"github.com/{m.group(1)}/{m.group(2)}".lower()
    m = re.match(r"^https?://raw\.githubusercontent\.com/([^/]+)/([^/]+)/", ref)
    if m:
        return f"github.com/{m.group(1)}/{m.group(2)}".lower()
    m = re.match(r"^https?://([^/]+)/(.+?)/-/(raw|releases|archive)/", ref)
    if m:
        return strip_port(f"{m.group(1)}/{m.group(2)}".lower())
    g = dm.git_ident(ref)
    return strip_port(g) if g and (ref.startswith(("git", "ssh")) or ".git" in ref or "//" in ref.split("://", 1)[-1]) else None


# ------------------------------------------------------------------------------------------ mapping

PKG_KIND = {"npm": "npm", "pypi": "pypi", "maven": "maven", "helm": "helm",
            "nuget": "nuget", "crates": "crates", "gems": "gems", "composer": "composer",
            "pub": "pub", "hex": "hex", "conan": "conan", "vcpkg": "vcpkg"}


def repo_idents(m, key):
    """The git identities of a repository: its key, clone and web URLs."""
    r = m.repos[key]
    return {strip_port(x) for x in (dm.git_ident(r.get("clone_https")), dm.git_ident(r.get("web_url")), key) if x}


def namesake(m, f, d):
    """Why the package the build fetched is not repository d's, though d provides that name: the
    package's own metadata names another repository, or the build fetched it from a public
    registry while d publishes only elsewhere, or d is a fork (its upstream publishes the name)."""
    short = compass.short(m, d)
    if f["meta_repos"]:
        if set(f["meta_repos"]) & repo_idents(m, d):
            return ""
        return f"{f['name']} names {', '.join(f['meta_repos'])} as its source, not {short}"
    src, regs = f["source"], m.registries
    pub = regs.pub.get(d, {}).get(PKG_KIND[f["ns"]], set()) if regs else set()
    if src and pub:
        if src in pub or any(src in regs.expand(p) for p in pub):
            return ""
        if dm.public_pkg_registry(src) and not any(dm.public_pkg_registry(p) for p in pub):
            return f"the build fetched {f['name']} from {src}; {short} publishes it to {', '.join(sorted(pub))}"
    if src and dm.public_pkg_registry(src) and m.repos[d].get("fork"):
        return f"the build fetched {f['name']} from {src}; {short} is a fork, its upstream publishes that name"
    if src and dm.public_pkg_registry(src) and f["ns"] in ("pypi", "npm"):
        # only the name matched: ask the public registry which repository the package comes from
        f["meta_repos"] = sorted(public_meta_repos(f))
        if f["meta_repos"] and not set(f["meta_repos"]) & repo_idents(m, d):
            return f"{f['name']} names {', '.join(f['meta_repos'])} as its source on {src}, not {short}"
    return ""


_META = {}


def public_meta_repos(f):
    """Code-host repositories a public PyPI / npm release names (the registry's JSON API, read-only)."""
    name = f["ident"]
    ver = re.search(r"[ @=]=?\s*v?(\d[\w.\-+]*)\s*$", f["name"])
    ver = ver.group(1) if ver else ""
    key = (f["ns"], name, ver)
    if key not in _META:
        if f["ns"] == "pypi":
            _META[key] = pypi_project_urls(name, ver) if ver else set()
        else:
            try:
                url = f"https://registry.npmjs.org/{name.replace('/', '%2f')}/{ver or 'latest'}"
                with _urlopen_http(url, timeout=20) as r:
                    repo = json.load(r).get("repository") or {}
                repo = repo.get("url", "") if isinstance(repo, dict) else str(repo)
                g = dm.git_ident(re.sub(r"^github:", "https://github.com/", repo)) if repo else None
                _META[key] = {strip_port(g)} if g else set()
            except (OSError, ValueError):
                _META[key] = set()
    return _META[key]


def map_fetch(m, f, app):
    """(repository keys, how, {key: namesake reason}, provided by the app itself)."""
    ns, ident, regs = f["ns"], f["ident"], m.registries
    if ns == "image":
        hit = regs.image(ident) if regs else None
        if hit:
            dsts, how = set(hit[0]), "registry"
        else:
            path = dm.image_path(f["name"]) or ident.split("/", 1)[-1]
            dsts, how = m.lookup("image", path)
            dsts = set(dsts)
            if not dsts and regs and regs.root_of(ident):  # under an org registry: the repository named like it
                name = ident.rsplit("/", 1)[-1]
                dsts, how = {k for k, r in m.repos.items() if r["name"].lower() == name}, "name-only"
    else:
        dsts, how = m.lookup(ns, ident)
        dsts = set(dsts)
    own = app in dsts
    dsts.discard(app)
    if len(dsts) > 1:  # an archived old home, a mirror or a fork give way to the live repository
        live = {d for d in dsts if not (m.repos[d].get("archived") or m.repos[d].get("fork"))}
        dsts = live or dsts
    names = {}
    if ns in ("npm", "pypi", "maven", "nuget", "crates", "gems", "composer", "pub", "hex"):
        names = {d: w for d in sorted(dsts) if (w := namesake(m, f, d))}
        dsts -= set(names)
    return dsts, how, names, own


def org_package_registry(m, f):
    """(registry root, who publishes there) when a package came from a registry the org publishes
    to (a repository's publishing config, or registries.json `org`), else None."""
    regs, src = m.registries, f["source"]
    if not regs or not src or dm.public_pkg_registry(src):
        return None
    kind = PKG_KIND[f["ns"]]
    for c in {src} | set(regs.expand(src)):
        for key, who in regs.org_roots.items():
            k = key.split("|", 1)[1] if "|" in key else key
            if ("|" not in key or key.startswith(f"{kind}|")) and (c == k or c.startswith(k + "/")):
                return k, who
    return None


def outside_why(m, f):
    """Why a fetched identity that no repository provides is the org's, or ''. A package from a
    private registry the map does not know is marked f["private"]: a proxy of the public registry
    serves third-party packages too, so it is reported as unchecked, not as a miss."""
    if f["ns"] in ("npm", "pypi", "maven", "nuget", "crates", "gems", "composer", "pub", "hex") and f["source"] and not dm.public_pkg_registry(f["source"]):
        hit = org_package_registry(m, f)
        if hit:
            return f"fetched from {f['source']}, a registry the org publishes to ({hit[1] or dm.REGISTRIES_FILE})"
        if not m.internal(f["ns"], f["ident"]):
            f["private"] = True
    if f["ns"] == "image":
        under = m.registries.root_of(f["ident"]) if m.registries else None
        return f"registry {under[0]} is the org's" if under else ""
    why = m.internal(f["ns"], f["ident"])
    if why:
        return why
    if f["ns"] in ("git", "go"):
        host = f["ident"].split("/", 1)[0]
        hosts = {g["host"].lower().split(":", 1)[0]: g for g in m.graphs.values()
                 if g["host"].lower().split(":", 1)[0] not in dm.SHARED_GO_HOSTS}
        if host in hosts and f["ident"].count("/") >= 2:
            g, group = hosts[host], f["ident"].split("/")[1]
            return (f"on {host}, the map's host, in {group}, a group the map does not have; add it: "
                    f"{dm.build_command(g['host'], group, g['provider'], compass.shown(compass.DM_RUN))}")
    return ""


def derive_clone(m, ident):
    """What `ai-task clone` takes for an identity no repository in the map provides."""
    segs = ident.split("/")
    host = segs[0]
    groups = sorted({k.split("/", 1)[1].rsplit("/", 1)[0] for k in m.repos if k.split("/", 1)[0].split(":")[0] == host},
                    key=len, reverse=True)
    rest = "/".join(segs[1:])
    path = next((f"{g}/{rest[len(g) + 1:].split('/')[0]}" for g in groups if rest.startswith(g + "/")), "/".join(segs[1:3]))
    path = re.sub(r"/v\d+$", "", path)
    if host == "github.com":
        return path
    sample = next((r for k, r in m.repos.items() if k.split("/", 1)[0].split(":")[0] == host and r.get("clone_https")), None)
    if sample and sample["path"] in sample["clone_https"]:
        return sample["clone_https"].replace(sample["path"], path)
    return f"https://{host}/{path}.git"


def edge_checked(e, ecos, covered):
    """Whether a resolver that ran cleanly would have fetched what this map edge points at."""
    fam = dm.VIA_FAMILY.get(e["via"])
    if fam in ("go", "python") or e["via"] in ("npm", "npm-lock"):
        return {"go": "go", "python": "python"}.get(fam, "npm") in ecos
    if e["via"] in ("maven", "gradle", "sbt", "cargo", "conan", "vcpkg", "swiftpm", "pub", "mix", "composer"):
        return e["via"] in ecos
    if e["via"] == "gems":
        return "bundler" in ecos
    if e["via"] in ("nuget", "paket"):
        return "dotnet" in ecos
    if e["via"] == "submodule":
        return "submodule" in ecos
    if e["src"] not in covered:
        return False
    if e["via"] in ("cmake", "cmake-fetch"):
        return "cmake" in ecos
    if e["via"] == "image" and re.search(r"(Dockerfile|Containerfile)[^/]*$|\.[Dd]ockerfile$", e["file"] or ""):
        return "docker" in ecos
    return dm.VIA_KIND.get(e["via"]) == "deploy" and "deploy" in ecos


def chain_edges(via, k):
    out = []
    while k in via:
        out.append(via[k])
        k = via[k]["src"]
    return list(reversed(out))


def analyse(m, app, kinds, results):
    other = {}
    order, via, _ = compass.closure(m, [app], set(kinds), other=other)
    closure = set(order)
    keys = {app} | closure
    fetched, fetched_any, namesakes, unmapped, third, private = {}, {}, {}, [], 0, {}
    for res in results:
        for f in res.fetches:
            dsts, how, names, own = map_fetch(m, f, app)
            f["repos"], f["how"] = sorted(dsts), how
            for d, why in names.items():
                namesakes.setdefault(d, []).append(why)
            if not dsts:
                why = "" if own or names else outside_why(m, f)
                if why:
                    unmapped.append((f, why))
                elif f.get("private") and f["kind"] in kinds:
                    private.setdefault(f["source"], []).append(f)
                elif not own and not names:
                    third += 1
                continue
            for d in dsts:
                fetched_any.setdefault(d, []).append(f)
                if f["kind"] in kinds:
                    fetched.setdefault(d, []).append(f)
    misses = []
    for d, fs in sorted(fetched.items()):
        if d in closure:
            continue
        misses.append({"repo": d, "name": compass.short(m, d), "fetches": fs,
                       "cause": miss_cause(m, keys, d, fs, kinds, other, via),
                       "clone": compass.clone_spec(m.repos[d])})
    seen = set()
    for f, why in unmapped:
        if f["kind"] not in kinds or (f["ns"], f["ident"]) in seen:
            continue
        seen.add((f["ns"], f["ident"]))
        clone = derive_clone(m, f["ident"]) if f["ns"] in ("git", "go") else None
        misses.append({"repo": None, "name": f["ident"], "fetches": [f], "clone": clone,
                       "cause": f"no repository in the map provides {f['ident']} ({why})" +
                                ("" if "add it:" in why else "; the map is stale or capped: rebuild it, or find the "
                                 f"repository that publishes {f['name']} (compass find)")})
    # removal candidates: along chains of edges a clean resolver checked, never fetched
    ecos = {r.eco for r in results if r.clean}
    covered = {app}
    cands = []
    for c in order:
        if c in fetched:
            continue
        e = via[c]
        if c in namesakes:
            cands.append({"repo": c, "name": compass.short(m, c), "edge": compass.edge_text(m, e),
                          "why": "; ".join(sorted(set(namesakes[c])))})
            continue
        if not all(edge_checked(x, ecos, covered) for x in chain_edges(via, c)):
            continue
        graph_only = next((r for r in results if r.eco == "go" and e["ns"] in ("go", "git") and e["ident"] in r.graph_only),
                          None)
        if graph_only:
            why = f"{e['ident']} is in the module graph (go list -m all) but none of its packages is compiled " \
                  f"(a test of a dependency needs it)"
        elif c in fetched_any:
            ks = sorted({f["kind"] for f in fetched_any[c]})
            why = f"fetched only as {', '.join(ks)} ({fetched_any[c][0]['evidence']}), not for {', '.join(kinds)}"
        else:
            eco = {"go": "go", "python": "python"}.get(dm.VIA_FAMILY.get(e["via"]), e["via"])
            why = f"no resolver fetched it ({eco} resolved cleanly)"
        cands.append({"repo": c, "name": compass.short(m, c), "edge": compass.edge_text(m, e), "why": why})
    unknown = []
    graph = m.graphs[m.repos[app]["graph"]]
    for reg, fs in sorted(private.items()):
        names = sorted({f["ident"] for f in fs})
        ns = fs[0]["ns"]
        unknown.append(f"{len(names)} {ns} packages came from {reg}, a private registry the map does not know as the "
                       f"org's ({', '.join(names[:5])}{', ...' if len(names) > 5 else ''}): if the org publishes there, "
                       f"tell the map ({compass.shown(compass.DM_RUN)} registries {graph['host']}/{graph['org']} --org {reg}) "
                       f"or build with --internal {ns}:{names[0]}, and check again")
    return {"order": order, "via": via, "fetched": fetched, "misses": misses, "candidates": cands,
            "third_party": third, "namesakes": namesakes, "unknown_registries": unknown}


def miss_cause(m, keys, d, fs, kinds, other, via):
    """The likely reason the map's closure lacks a repository the build fetched."""
    ins = [e for e in m.edges if e["dst"] == d and e["src"] in keys]
    for e in ins:
        if e["kind"] not in kinds:
            return (f"the map has it as {e['kind']}: {compass.short(m, e['src'])} -> {compass.edge_text(m, e)}; ask "
                    f"compass with --kinds {','.join(list(kinds) + [e['kind']])}")
    for e in ins:
        fam = dm.VIA_FAMILY.get(e["via"])
        if e["src"] in other:
            return (f"compass reached {compass.short(m, e['src'])} through another ecosystem and did not follow its "
                    f"{fam or e['via']} edges ({compass.edge_text(m, e)}); --all-ecosystems follows them")
    parent = next((f["parent"] for f in fs if f.get("parent")), "")
    if parent:
        pk = sorted(m.lookup(fs[0]["ns"], parent.lower())[0]) if fs[0]["ns"] in ("npm", "pypi") else []
        if pk:
            return (f"{parent} requires it in the version the build fetched; {compass.short(m, pk[0])}'s default branch, "
                    f"which the map reads, does not declare it (the published version differs from the branch)")
        return f"required by {parent}, which no repository in the map provides"
    for f in fs:
        for u in m.unresolved:
            if u["src"] in keys and u["ns"] == "computed" and f["evidence"].startswith(f"{u['file']}:{u['line']}"):
                return (f"the map saw only a computed name at {u['file']}:{u['line']} ({u['ident']}), which it cannot "
                        f"resolve to a repository; rendered with the environment's values it is {f['name']}")
    unres = [u for u in m.unresolved if u["src"] in keys and u.get("ident") in {f["ident"] for f in fs}]
    if unres:
        return f"the map left it unresolved: {dm.unresolved_text(unres[0])} ({unres[0].get('why')})"
    gaps = [(k, g) for k in sorted(keys) for g in m.repos[k].get("gaps") or []]
    if gaps:
        return "the map read these repositories incompletely, so the edge may be in what it skipped: " + \
            "; ".join(f"{compass.short(m, k)}: {dm.gap_text(g)}" for k, g in gaps[:3])
    return f"no edge in the map leads to it: an extractor missed {fs[0]['evidence']} (worth an issue on dungeon-map)"


# ------------------------------------------------------------------------------------------ runtime (code-graph)

CODE_EXT = re.compile(r"\.(go|py|js|jsx|mjs|cjs|ts|tsx|java|kt|kts|scala|rs|rb|cs|php|swift|c|cc|cpp|h|hpp)$")
# (receiver hints, call names) of calls that read configuration or open a connection
ENV_CALLS = [({"os"}, {"Getenv", "LookupEnv"}), ({"os", "os.environ", "environ"}, {"getenv", "get"}),
             ({"System"}, {"getenv"}), ({"env", "std::env"}, {"var", "var_os"}), ({None, ""}, {"getenv"})]
NET_CALLS = [({"grpc"}, {"Dial", "DialContext", "NewClient", "insecure_channel", "secure_channel"}),
             ({"http"}, {"Get", "Post", "Head", "NewRequest", "NewRequestWithContext"}),
             ({"requests", "httpx", "session", "client", "axios"}, {"get", "post", "put", "delete", "request", "create"}),
             ({"net"}, {"Dial", "DialTimeout"}), ({"redis"}, {"NewClient", "Redis", "from_url", "createClient"}),
             ({"sql"}, {"Open"}), ({"amqp", "pika"}, {"Dial", "BlockingConnection"}), ({"nats"}, {"Connect", "connect"}),
             ({None, ""}, {"fetch"}), ({"mongo", "pymongo"}, {"Connect", "MongoClient"})]
ENV_READ = re.compile(r"""(?:Getenv|LookupEnv|getenv|environ\.get|environ\[|process\.env\.|process\.env\[|System\.getenv|"""
                      r"""env::var|ENV\[|ENV\.fetch)\(?\s*["'`]?([A-Z][A-Z0-9_]{2,})""")
ENDPOINT = re.compile(r"""["'`](?:(https?|grpcs?|amqps?|redis|rediss|postgres(?:ql)?|mysql|mongodb|nats|kafka|wss?)://)?"""
                      r"""(?:[^@/"'`\s]+@)?([a-z][a-z0-9-]*(?:\.[a-z0-9-]+)*)(?::(\d{2,5}))?(?:/[^"'`\s]*)?["'`]""")
NOT_A_SERVICE = re.compile(r"^(localhost|0\.0\.0\.0|127\.\d+\.\d+\.\d+|host\.docker\.internal|.*example\.(com|org|net)|"
                           r"(.*\.)?(github\.com|githubusercontent\.com|gitlab\.com|googleapis\.com|golang\.org|go\.dev|"
                           r"w3\.org|json-schema\.org|schema\.org|npmjs\.org|pypi\.org|docker\.io|gcr\.io|k8s\.io|"
                           r"kubernetes\.io|apache\.org|mozilla\.org|microsoft\.com|amazonaws\.com))$")
ENV_SUFFIX = re.compile(r"_(URL|URI|ADDR|ADDRESS|HOST|HOSTNAME|ENDPOINT|SERVICE|SVC|DSN|SERVER|TARGET)$")


def line_endpoints(ln):
    """[(endpoint, service name or '')] in a source line's string literals: a URL or host:port
    that names a service (a single-label or cluster-local host, or a host with a port)."""
    out = []
    for scheme, host, port in ENDPOINT.findall(ln):
        if not (scheme or port) or NOT_A_SERVICE.match(host) or re.fullmatch(r"[\d.]+", host):
            continue
        if not scheme and int(port) not in (80, 443) and int(port) < 1024:
            continue  # font-weight:700, a CSS or key:value string
        local = ".svc" in host or "." not in host or host.endswith((".local", ".internal", ".cluster"))
        if not local and not port:
            continue  # a public site or an XML namespace: not a repository of the org
        svc = host.split(".svc", 1)[0].split(".")[0] if (".svc" in host or "." not in host) else ""
        out.append((f"{scheme + '://' if scheme else ''}{host}{':' + port if port else ''}", svc))
    return out


def code_graph(app_dir, tmp):
    """The path of a code-graph graph of the clone: its own .ast-graph, refreshed, else one built
    into tmp (nothing written into the clone). (None, why) when the engine is not available."""
    own = os.path.join(app_dir, ".ast-graph", "graph.db")
    out = own if os.path.exists(own) else os.path.join(tmp, "graph.db")
    cmd = [CODE_GRAPH, "build", "--root", app_dir] + ([] if out == own else ["--out", out])
    rc, _, err = run(cmd, app_dir, timeout=1800)
    if rc or not os.path.exists(out):
        return None, f"code-graph build failed: {first_line(err)} (set it up: {CODE_GRAPH} --setup)"
    return out, ""


def graph_files(db_path):
    """{path: parsed refs} from a code graph's parse cache."""
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = db.execute("SELECT path, blob FROM parsed").fetchall()
    except sqlite3.Error as e:
        raise ValueError(f"code-graph's graph has no readable parse cache ({e}); its format changed") from e
    finally:
        db.close()
    out = {}
    for path, blob in rows:
        try:
            out[path] = json.loads(blob).get("refs") or []
        except (ValueError, AttributeError):
            out[path] = []
    return out


def call_kind(ref):
    hint = ref.get("hint")
    for table, kind in ((ENV_CALLS, "env"), (NET_CALLS, "net")):
        for hints, names in table:
            if ref.get("name") in names and (hint in hints or (hint and hint.split(".")[-1] in hints)):
                return kind
    return None


def own_service(m, app, name):
    """A service named after the application itself (argocd-repo-server in argoproj/argo-cd)."""
    flat = lambda x: re.sub(r"[-_.]", "", x.lower())  # noqa: E731
    return len(name) > 3 and flat(name).startswith(flat(m.repos[app]["name"]))


def service_repos(m, app, name):
    """Repositories of the app's org named like a service (pricing, pricing-svc, pricing-service)."""
    n = re.sub(r"[-_](svc|service|server|srv)$", "", name.lower().replace("_", "-"))
    if len(n) < 3:
        return []
    graph = m.repos[app]["graph"]
    want = {n, f"{n}-svc", f"{n}-service", f"{n}-server", f"{n}-api", f"{n}-stub"}
    return sorted(k for k, r in m.repos.items() if r["graph"] == graph and k != app and r["name"].lower() in want)


def runtime_pass(m, app, app_dir):
    """Runtime dependencies in the source, through the code-graph skill (heuristic): calls that read
    an environment variable or open a connection (from the graph's call references), and endpoint
    literals in the files it indexed. Service names are matched to the org's repositories by name."""
    tmp = tempfile.mkdtemp(prefix="build-verify-graph-")
    try:
        db, why = code_graph(app_dir, tmp)
        files = graph_files(db) if db else None
    except ValueError as e:
        db, why = None, str(e)
    if not db:
        shutil.rmtree(tmp, ignore_errors=True)
        return None, why
    found = {}  # (signal) -> {"signal", "evidence": [...], "test": bool, "repos": [...], "own": bool}
    hosts = {g["host"].lower().split(":", 1)[0] for g in m.graphs.values()}

    def add(signal, name, where, test, repos=None):
        hit = found.setdefault(signal, {"signal": signal, "evidence": [], "test": True,
                                        "repos": repos if repos is not None else service_repos(m, app, name) if name else [],
                                        "own": bool(name) and repos is None and own_service(m, app, name)})
        if len(hit["evidence"]) < 3:
            hit["evidence"].append(where)
        hit["test"] = hit["test"] and test
    # functions of the repository that read an environment variable named by their argument
    # (func env(name, def string) { os.Getenv(name) ... }): their calls with a literal are env reads
    wrappers = set()
    for path, refs in files.items():
        lines = None
        for ref in refs:
            if ref.get("kind") == "call" and call_kind(ref) == "env" and "::" in (ref.get("src") or ""):
                lines = lines if lines is not None else read(os.path.join(app_dir, path)).splitlines()
                text = lines[ref["line"] - 1] if 0 < ref.get("line", 0) <= len(lines) else ""
                if not ENV_READ.search(text):
                    wrappers.add(ref["src"].split("::", 1)[1].split("@", 1)[0].rsplit(".", 1)[-1])
    calls = 0
    for path, refs in sorted(files.items()):
        if not CODE_EXT.search(path) or SKIP_DIRS.search(path):
            continue
        lines = read(os.path.join(app_dir, path)).splitlines()
        test = bool(TEST_FILE.search(path))
        for ref in refs:
            if ref.get("kind") != "call":
                continue
            wrapped = ref.get("name") in wrappers and not ref.get("hint")
            if not (call_kind(ref) or wrapped):
                continue
            calls += 1
            text = " ".join(lines[ref["line"] - 1: ref["line"] + 1]) if 0 < ref.get("line", 0) <= len(lines) else ""
            names = ENV_READ.findall(text) if call_kind(ref) == "env" else \
                re.findall(rf"\b{re.escape(ref['name'])}\(\s*[\"'`]([A-Z][A-Z0-9_]{{2,}})", text) if wrapped else []
            for var in names:
                if ENV_SUFFIX.search(var):
                    add(f"env {var}", ENV_SUFFIX.sub("", var), f"{path}:{ref['line']}", test)
        for i, ln in enumerate(lines, 1):
            s = ln.strip()
            if s.startswith(("//", "#", "*", "/*")):
                continue  # a comment names no dependency
            for var in ENV_READ.findall(ln):
                if ENV_SUFFIX.search(var) and f"env {var}" not in found:
                    add(f"env {var}", ENV_SUFFIX.sub("", var), f"{path}:{i}", test)
            for label, svc in line_endpoints(ln):
                add(f"endpoint {label}", svc, f"{path}:{i}", test)
            for url in re.findall(r"""["'`]((?:https?|ssh|git)://[^"'`\s]+|git@[\w.\-]+:[^"'`\s]+)["'`]""", ln):
                g = dm.git_ident(url)
                if g and strip_port(g).split("/", 1)[0] in hosts:  # an org repository named in the source
                    keys = sorted(k for k in m.lookup("git", strip_port(g))[0] if k != app)
                    if keys:
                        add(f"repository {compass.short(m, keys[0])}", "", f"{path}:{i}", test, repos=keys)
    shutil.rmtree(tmp, ignore_errors=True)
    return {"files": len(files), "calls": calls, "found": sorted(found.values(), key=lambda x: x["signal"])}, ""


# ------------------------------------------------------------------------------------------ report

def resolve_all(m, app, app_dir, ws_dirs, origin, kinds, sets):
    label = compass.short(m, app)
    results = []
    for fn in (resolve_go, resolve_npm, resolve_python, resolve_maven, resolve_gradle,
               resolve_cargo, resolve_bundler, resolve_composer, resolve_dotnet,
               resolve_cmake, resolve_conan, resolve_vcpkg, resolve_swiftpm,
               resolve_pub, resolve_mix, resolve_sbt, resolve_docker):
        r = fn(app_dir, label)
        if r:
            results.append(r)
    r = resolve_submodules(app_dir, label, m, ws_dirs, origin)
    if r:
        results.append(r)
    if "deploy" in kinds:
        r = resolve_deploy(app_dir, label, m, app, ws_dirs, sets)
        if r:
            results.append(r)
    return results


NOT_RESOLVED = {}  # files of ecosystems build-verify has no resolver for


def unsupported(app_dir):
    out = []
    for pat, eco in NOT_RESOLVED.items():
        hits = walk(app_dir, pattern=re.compile("^" + re.escape(pat).replace(r"\*", ".*") + "$"))
        if hits:
            out.append(f"{eco}: not resolved by build-verify ({hits[0]}{' and more' if len(hits) > 1 else ''}); "
                       f"compass's edges for it are unchecked")
    return out


def plural(n, one, many):
    return f"{n} {one if n == 1 else many}"


def report(m, app, kinds, results, a, rt, rt_why, extra_gaps):
    out = [f"build-verify {compass.short(m, app)} (kinds: {', '.join(kinds)})"]
    out.append("\nresolved:")
    for r in results:
        for ran in r.ran:
            out.append(f"  {r.eco:<9} {ran}")
    if not any(r.ran for r in results):
        out.append("  nothing (no manifest of a supported ecosystem)")
    gaps = [f"{r.eco}: {g}" for r in results for g in r.gaps] + a["unknown_registries"] + extra_gaps
    org = {d: fs for d, fs in a["fetched"].items()}
    out.append(f"\nfetched from the org ({plural(len(org), 'repository', 'repositories')}; "
               f"{plural(a['third_party'], 'third-party identity', 'third-party identities')}):")
    for d in sorted(org, key=lambda k: compass.short(m, k)):
        f = org[d][0]
        state = "in the closure" if d in a["order"] else "NOT in the closure"
        more = f" (+{len(org[d]) - 1})" if len(org[d]) > 1 else ""
        out.append(f"  {compass.short(m, d):<34} {f['name']} ({f['evidence']}){more}  {state}")
    if a["misses"]:
        out.append(f"\nmisses ({len(a['misses'])}): the build fetches them, compass's closure lacks them")
        for x in a["misses"]:
            f = x["fetches"][0]
            out.append(f"  {x['name']}: {f['name']} ({f['evidence']})" +
                       ("" if f["sure"] else " [the lockfile does not say build or dev]"))
            out.append(f"      cause: {x['cause']}")
            if x["clone"]:
                out.append(f"      clone: .ai/bin/ai-task clone {x['clone']}")
    if a["candidates"]:
        out.append(f"\nremoval candidates ({len(a['candidates'])}): in the closure, never fetched")
        for c in a["candidates"]:
            out.append(f"  {c['name']}: {c['why']}")
            out.append(f"      map edge: {c['edge']}")
    if rt:
        hits = [x for x in rt["found"] if x["repos"]]
        own = [x for x in rt["found"] if not x["repos"] and x.get("own")]
        rest = [x for x in rt["found"] if not x["repos"] and not x.get("own")]
        out.append(f"\nruntime (heuristic, code-graph: {rt['files']} files, {rt['calls']} config / connection calls):")
        for x in hits:
            state = ", ".join(f"{compass.short(m, k)} ({'in the closure' if k in a['order'] else 'not in the closure'})"
                              for k in x["repos"])
            out.append(f"  {x['signal']} -> {state}  ({', '.join(x['evidence'])}{'; tests only' if x['test'] else ''})")
        outside = sorted({k for x in hits for k in x["repos"] if k not in a["order"] and k != app})
        for k in outside:
            out.append(f"      clone if a local run needs it: .ai/bin/ai-task clone {compass.clone_spec(m.repos[k])}")
        if own:
            out.append(f"  the application's own services: {', '.join(x['signal'].split(' ', 1)[1] for x in own[:8])}"
                       + (f" and {len(own) - 8} more" if len(own) > 8 else ""))
        shown_rest = [x for x in rest if not x["test"]]
        if shown_rest:
            out.append("  no repository matched: " + "; ".join(f"{x['signal']} ({x['evidence'][0]})" for x in shown_rest[:12]) +
                       (f"; {len(shown_rest) - 12} more" if len(shown_rest) > 12 else ""))
        if len(rest) > len(shown_rest):
            out.append(f"  ({len(rest) - len(shown_rest)} more in test code only, no repository matched)")
        if not rt["found"]:
            out.append("  nothing found")
    elif rt_why:
        gaps.append(f"runtime: {rt_why}")
    if gaps:
        out.append(f"\nnot resolved ({len(gaps)}):")
        out += [f"  - {g}" for g in gaps]
    if a["misses"]:
        verdict = f"verdict: {plural(len(a['misses']), 'miss', 'misses')}; clone them (commands above) and fix the map's cause"
    elif gaps:
        verdict = "verdict: no misses in what was resolved; the parts listed under 'not resolved' are unchecked"
    else:
        verdict = "verdict: verified (everything the build fetches from the org is in compass's closure)"
    out.append("\n" + verdict)
    return "\n".join(out), verdict


def seed_block(m, app, kinds, a, verdict, rt):
    lines = [BEGIN, f"## build-verify ({datetime.date.today().isoformat()}, kinds {', '.join(kinds)})", "",
             f"- {verdict.removeprefix('verdict: ')}"]
    fetched = sorted(compass.short(m, d) for d in a["fetched"])
    lines.append("- Fetched from the org: " + (", ".join(fetched) if fetched else "nothing"))
    for x in a["misses"]:
        lines.append(f"- Missing from compass's closure: {x['name']} ({x['fetches'][0]['evidence']}): {x['cause']}")
    for c in a["candidates"]:
        lines.append(f"- In the closure but not fetched: {c['name']}: {c['why']}")
    for x in (rt or {}).get("found", []):
        if x["repos"]:
            lines.append(f"- Runtime (heuristic): {x['signal']} -> {', '.join(compass.short(m, k) for k in x['repos'])} "
                         f"({x['evidence'][0]})")
    lines.append(END)
    return "\n".join(lines) + "\n"


def write_seed(root, m, app, block, ssh):
    fname = compass.clone_name(compass.clone_spec(m.repos[app], ssh))
    p = os.path.join(root, ".ai", "instructions", "reference", f"{fname}.md")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    text = read(p) or f"# {fname}\n\nLiving reference: architecture, setup, gotchas. Not a worklog.\n"
    if BEGIN in text and END in text:
        pre, rest = text.split(BEGIN, 1)
        text = pre + block + rest.split(END, 1)[1].lstrip("\n")
    else:
        text = text.rstrip("\n") + "\n\n" + block
    with open(p, "w", encoding="utf-8") as fh:
        fh.write(text)
    return p


def cmd_check(a):
    m = compass.load(a)
    if not m:
        return 1
    kinds = [k.strip() for k in a.kinds.split(",") if k.strip()]
    bad = [k for k in kinds if k not in dm.EDGE_KINDS]
    if bad:
        print(f"build-verify: --kinds takes {', '.join(dm.EDGE_KINDS)}: {', '.join(bad)}", file=sys.stderr)
        return 2
    app = compass.need_one(m, a.app)
    if not app:
        return 1
    root = compass.find_workspace(a.workspace)
    ws_dirs = {}
    if root:
        order, _, _ = compass.closure(m, [app], set(kinds))
        for k, state, name, _ in compass.workspace_state(m, root, [app] + order, a.ssh):
            if state == "have":
                ws_dirs[k] = os.path.join(root, name)
    app_dir = os.path.abspath(a.dir) if a.dir else ws_dirs.get(app)
    if not app_dir or not os.path.isdir(app_dir):
        where = f"workspace {root}" if root else "no ai-task workspace (.ai/) here or above"
        print(f"build-verify: {compass.short(m, app)} is not cloned ({where}); clone it first "
              f"(compass deps {compass.short(m, app)} --handoff) or give its checkout with --dir")
        return 1
    # the URL as configured (get-url applies url.*.insteadOf rewrites; git applies them itself when cloning)
    rc, url, _ = run(["git", "-C", app_dir, "config", "--get", "remote.origin.url"], app_dir)
    origin = url.strip() if not rc else (m.repos[app].get("clone_https") or "")
    sets = dict(s.split("=", 1) for s in a.set if "=" in s)
    try:
        results = resolve_all(m, app, app_dir, ws_dirs, origin, kinds, sets)
        rt, rt_why = (runtime_pass(m, app, app_dir) if not a.no_runtime else (None, ""))
    except NoNetwork as e:
        print(f"build-verify: no network access ({e}); run it where the network is reachable: "
              f"{compass.shown(RUN)} check {compass.short(m, app)} --kinds {','.join(kinds)}")
        return 3
    a_ = analyse(m, app, kinds, results)
    extra = unsupported(app_dir)
    if "ci" in kinds:
        extra.append("ci: what CI jobs pull (job images, checkouts, actions) is not resolved by build-verify; "
                     "compass's ci edges are unchecked")
    text, verdict = report(m, app, kinds, results, a_, rt, rt_why, extra)
    if a.json:
        print(json.dumps({"app": compass.short(m, app), "kinds": kinds, "verdict": verdict,
                          "resolved": [{"eco": r.eco, "ran": r.ran, "gaps": r.gaps} for r in results],
                          "fetched": {compass.short(m, d): [f["name"] for f in fs] for d, fs in a_["fetched"].items()},
                          "misses": [{"name": x["name"], "cause": x["cause"], "clone": x["clone"],
                                      "evidence": x["fetches"][0]["evidence"]} for x in a_["misses"]],
                          "candidates": [{"name": c["name"], "why": c["why"]} for c in a_["candidates"]],
                          "runtime": rt}, indent=1))
    else:
        print(text)
    if a.seed:
        if not root:
            print("build-verify: --seed needs an ai-task workspace (.ai/)")
            return 1
        p = write_seed(root, m, app, seed_block(m, app, kinds, a_, verdict, rt), a.ssh)
        print(f"\nseeded {compass.shown(p)}")
    return 1 if a_["misses"] else 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="build-verify", description=__doc__.split("\n\n")[0])
    ap.add_argument("--cache", help="dungeon map directory (default ~/.cache/dungeon-map, DUNGEONMAP_DIR)")
    ap.add_argument("--host", action="append", help="only maps of this host (repeatable)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="resolve the cloned application and compare with compass's closure")
    c.add_argument("app", help="the application's repository (as compass names it)")
    c.add_argument("--kinds", default="build", help="edge kinds, as for compass deps (default build; dev adds tests, "
                                                    "deploy renders the environment)")
    c.add_argument("--workspace", help="the ai-task workspace (default: the one around the working directory)")
    c.add_argument("--dir", help="the application's checkout, when it is not the workspace clone (a task worktree)")
    c.add_argument("--set", action="append", default=[], metavar="NAME=VALUE",
                   help="a variable a deploy manifest computes its image from (repeatable)")
    c.add_argument("--no-runtime", action="store_true", help="skip the code-graph runtime pass")
    c.add_argument("--json", action="store_true")
    c.add_argument("--seed", action="store_true", help="write the result into the workspace's reference notes")
    c.add_argument("--ssh", action="store_true", help="clone commands with SSH URLs")
    a = ap.parse_args(argv)
    a.max_age_days = compass.MAX_AGE_DAYS
    return cmd_check(a)


if __name__ == "__main__":
    sys.exit(main())
