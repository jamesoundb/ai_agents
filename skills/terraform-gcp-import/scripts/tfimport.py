#!/usr/bin/env python3
"""tfimport.py -- SQLite index and import-block renderer for terraform-provider-google docs.

Stdlib only (Python 3.10+). Sparse-fetches website/docs/r and website/docs/d from
hashicorp/terraform-provider-google (or google-beta) without cloning the full Go source tree,
or indexes a local directory (--from DIR) offline.

Commands:
  build   [--provider google|google-beta] [--repo URL] [--ref main] [--from DIR]
  status  [--provider google|google-beta]
  search  QUERY [--kind resource|data_source|all] [--subcategory SUB] [--limit N]
  show    RESOURCE_TYPE [--raw]
  render  RESOURCE_TYPE --to ADDRESS [--var k=v ...] [--format N] [--identity] [--out FILE]
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "1"

PROVIDER_REPOS = {
    "google": "https://github.com/hashicorp/terraform-provider-google.git",
    "google-beta": "https://github.com/hashicorp/terraform-provider-google-beta.git",
}

REGISTRY_BASE = {
    "google": "https://registry.terraform.io/providers/hashicorp/google/latest/docs",
    "google-beta": "https://registry.terraform.io/providers/hashicorp/google-beta/latest/docs",
}

PLACEHOLDER_RE = re.compile(r"\{\{([a-zA-Z0-9_]+)\}\}")
FENCE_RE = re.compile(r"```([a-zA-Z0-9_-]*)\n(.*?)```", re.DOTALL)
IMPORT_BLOCK_RE = re.compile(r"import\s*\{.*?\n\}", re.DOTALL)
TO_ATTR_RE = re.compile(r'^\s*to\s*=\s*([a-zA-Z0-9_]+)\.([a-zA-Z0-9_-]+)', re.MULTILINE)
ID_ATTR_RE = re.compile(r'^\s*id\s*=\s*"([^"]+)"', re.MULTILINE)
IDENTITY_BLOCK_RE = re.compile(r'identity\s*=\s*\{(.*?)\}', re.DOTALL)
IDENTITY_KV_RE = re.compile(r'^\s*([a-zA-Z0-9_]+)\s*=\s*"([^"]*)"', re.MULTILINE)
TF_IMPORT_CMD_RE = re.compile(
    r'^\s*\$?\s*terraform\s+import\s+([a-zA-Z0-9_]+)\.[a-zA-Z0-9_-]+\s+(.+?)\s*$',
    re.MULTILINE,
)
BULLET_FMT_RE = re.compile(r'^\s*[-*]\s+`?([^`\n]+?)`?\s*$', re.MULTILINE)
NON_IMPORTABLE_RE = re.compile(
    r"(does not support import|cannot be imported|can not be imported|not importable|"
    r"import is not supported|importing is not supported)",
    re.IGNORECASE,
)


def default_cache_dir() -> Path:
    env = os.environ.get("TFIMPORT_DIR")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".cache" / "terraform-gcp-import"


def db_path_for(cache_dir: Path, provider: str) -> Path:
    return cache_dir / provider / "docs.db"


def repo_path_for(cache_dir: Path, provider: str) -> Path:
    return cache_dir / provider / "repo"


def init_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS entries (
            name TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            doc_path TEXT NOT NULL,
            subcategory TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '',
            importable INTEGER NOT NULL DEFAULT 0,
            import_note TEXT NOT NULL DEFAULT '',
            formats_json TEXT NOT NULL DEFAULT '[]',
            import_blocks_json TEXT NOT NULL DEFAULT '[]',
            identity_blocks_json TEXT NOT NULL DEFAULT '[]',
            placeholders_json TEXT NOT NULL DEFAULT '[]',
            doc_url TEXT NOT NULL DEFAULT '',
            raw_import_section TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX IF NOT EXISTS idx_entries_kind ON entries(kind);
        CREATE INDEX IF NOT EXISTS idx_entries_subcat ON entries(subcategory);
        """
    )
    return conn


# ---------------------------------------------------------------------------
# Markdown parsing
# ---------------------------------------------------------------------------

def parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Extract YAML-like frontmatter fields (subcategory, description, page_title) without PyYAML."""
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end == -1:
        return {}, text
    fm_block = text[3:end]
    body = text[end + 4:]

    meta: dict[str, str] = {}
    lines = fm_block.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        m = re.match(r"^([a-zA-Z0-9_]+)\s*:\s*(.*)$", line)
        if m:
            key = m.group(1)
            val = m.group(2).strip()
            if val in ("|-", "|", ">-", ">"):
                block_lines: list[str] = []
                i += 1
                while i < len(lines) and (lines[i].startswith(" ") or lines[i].startswith("\t") or not lines[i].strip()):
                    block_lines.append(lines[i].strip())
                    i += 1
                meta[key] = " ".join(x for x in block_lines if x).strip()
                continue
            meta[key] = val.strip('"').strip("'")
        i += 1
    return meta, body


def extract_import_section(body: str) -> str:
    """Return the content of the '## Import' section (up to the next level-2 heading)."""
    m = re.search(r"^##\s+Import\b[^\n]*\n(.*?)(?=^##\s+|\Z)", body, re.MULTILINE | re.DOTALL)
    if not m:
        return ""
    return m.group(1).strip()


def _clean_format_candidate(raw: str) -> str:
    s = raw.strip().strip('"').strip("'").strip("`").strip()
    # Strip trailing comments or explanations after two spaces
    if "  " in s:
        s = s.split("  ", 1)[0].strip()
    return s


def _looks_like_format(s: str) -> bool:
    """Filter out prose bullets from accepted import ID format bullets."""
    if not s or len(s) > 220:
        return False
    if "{{" in s and "}}" in s:
        return True
    if "/" in s and " " not in s and not s.startswith("http"):
        return True
    return False


def _extract_placeholders(formats: list[str]) -> list[str]:
    seen: list[str] = []
    for fmt in formats:
        for ph in PLACEHOLDER_RE.findall(fmt):
            if ph not in seen:
                seen.append(ph)
    return seen


def _dedupe_preserve(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _extract_notes(section: str) -> str:
    notes: list[str] = []
    if NON_IMPORTABLE_RE.search(section):
        for line in section.splitlines():
            if NON_IMPORTABLE_RE.search(line):
                notes.append(line.strip())
                break
    for line in section.splitlines():
        s = line.strip()
        if s.startswith("->") or s.startswith("~>") or s.startswith("**Note"):
            notes.append(s.removeprefix("->").removeprefix("~>").strip())
    return " | ".join(_dedupe_preserve(notes))[:500]


def parse_doc_file(
    path: Path,
    kind: str,
    rel_doc_path: str,
    provider: str,
) -> list[dict[str, Any]]:
    """Parse one website/docs/{r,d}/*.html.markdown file into one or more index entries.

    Multi-resource docs (such as *_iam.html.markdown documenting _policy/_binding/_member)
    produce one entry per distinct google_* resource type found in their Import section,
    plus the primary stem if it isn't already covered.
    """
    text = path.read_text(encoding="utf-8", errors="replace")
    fm, body = parse_frontmatter(text)
    stem = path.name
    for suffix in (".html.markdown", ".html.md", ".markdown", ".md"):
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
            break

    subcat = fm.get("subcategory", "")
    desc = fm.get("description", "")
    reg_kind = "resources" if kind == "resource" else "data-sources"
    doc_url = f"{REGISTRY_BASE.get(provider, REGISTRY_BASE['google'])}/{reg_kind}/{stem}"

    if kind == "data_source":
        return [
            {
                "name": f"data.google_{stem}",
                "kind": "data_source",
                "doc_path": rel_doc_path,
                "subcategory": subcat,
                "description": desc,
                "importable": 0,
                "import_note": "Data sources are read-only and cannot be imported.",
                "formats": [],
                "import_blocks": [],
                "identity_blocks": [],
                "placeholders": [],
                "doc_url": doc_url,
                "raw_import_section": "",
            }
        ]

    primary_name = f"google_{stem}"
    section = extract_import_section(body)
    if not section:
        return [
            {
                "name": primary_name,
                "kind": "resource",
                "doc_path": rel_doc_path,
                "subcategory": subcat,
                "description": desc,
                "importable": 0,
                "import_note": "No Import section in official documentation.",
                "formats": [],
                "import_blocks": [],
                "identity_blocks": [],
                "placeholders": [],
                "doc_url": doc_url,
                "raw_import_section": "",
            }
        ]

    note = _extract_notes(section)

    # Extract import { ... } blocks and terraform import commands directly from section
    # (tolerant of stray/unclosed code fences in upstream provider docs).
    per_res_id_blocks: dict[str, list[str]] = {}
    per_res_identity_blocks: dict[str, list[str]] = {}
    per_res_formats: dict[str, list[str]] = {}

    for blk in IMPORT_BLOCK_RE.findall(section):
        to_m = TO_ATTR_RE.search(blk)
        res_type = to_m.group(1) if to_m else primary_name
        if not res_type.startswith("google_"):
            res_type = primary_name
        if IDENTITY_BLOCK_RE.search(blk):
            per_res_identity_blocks.setdefault(res_type, []).append(blk.strip())
        else:
            per_res_id_blocks.setdefault(res_type, []).append(blk.strip())
            id_m = ID_ATTR_RE.search(blk)
            if id_m:
                per_res_formats.setdefault(res_type, []).append(id_m.group(1).strip())

    for m in TF_IMPORT_CMD_RE.finditer(section):
        res_type = m.group(1).strip()
        raw_id = _clean_format_candidate(m.group(2))
        if res_type.startswith("google_") and raw_id:
            per_res_formats.setdefault(res_type, []).append(raw_id)

    # Extract bulleted accepted formats (remove import blocks first so only prose/bullets remain)
    section_no_blocks = IMPORT_BLOCK_RE.sub("", section)
    bullet_formats: list[str] = []
    for m in BULLET_FMT_RE.finditer(section_no_blocks):
        cand = _clean_format_candidate(m.group(1))
        if _looks_like_format(cand):
            bullet_formats.append(cand)

    discovered = set(per_res_formats.keys()) | set(per_res_id_blocks.keys()) | set(per_res_identity_blocks.keys())
    # Decide whether this doc is a multi-resource doc (e.g. *_iam.html.markdown)
    if len(discovered) > 1 or (len(discovered) == 1 and primary_name not in discovered):
        target_names = sorted(discovered)
    else:
        target_names = [primary_name]

    entries: list[dict[str, Any]] = []
    is_single = len(target_names) == 1
    for res_name in target_names:
        fmts: list[str] = []
        # For single-resource docs, prefer bulleted accepted formats first (canonical order),
        # then any formats from import blocks / terraform import commands.
        if is_single:
            fmts.extend(bullet_formats)
        fmts.extend(per_res_formats.get(res_name, []))
        if not fmts and bullet_formats:
            fmts.extend(bullet_formats)
        fmts = _dedupe_preserve(fmts)

        id_blocks = _dedupe_preserve(per_res_id_blocks.get(res_name, []))
        identity_blocks = _dedupe_preserve(per_res_identity_blocks.get(res_name, []))
        placeholders = _extract_placeholders(fmts)

        has_non_importable = bool(NON_IMPORTABLE_RE.search(section)) and not fmts and not id_blocks
        importable = 0 if has_non_importable else (1 if (fmts or id_blocks or identity_blocks) else 0)

        entries.append(
            {
                "name": res_name,
                "kind": "resource",
                "doc_path": rel_doc_path,
                "subcategory": subcat,
                "description": desc,
                "importable": importable,
                "import_note": note,
                "formats": fmts,
                "import_blocks": id_blocks,
                "identity_blocks": identity_blocks,
                "placeholders": placeholders,
                "doc_url": doc_url,
                "raw_import_section": section,
            }
        )
    return entries


# ---------------------------------------------------------------------------
# Sparse fetch from GitHub (or local --from directory)
# ---------------------------------------------------------------------------

def sparse_sync_docs(repo_dir: Path, repo_url: str, ref: str) -> str:
    """Shallow sparse-checkout of website/docs/{r,d} only. Returns commit SHA."""
    if (repo_dir / ".git").is_dir():
        subprocess.run(
            ["git", "-C", str(repo_dir), "fetch", "--depth", "1", "origin", ref],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        subprocess.run(
            ["git", "-C", str(repo_dir), "checkout", "--force", "FETCH_HEAD"],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
    else:
        repo_dir.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                "git", "clone", "--depth", "1", "--filter=blob:none", "--sparse",
                "--branch", ref, repo_url, str(repo_dir),
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        subprocess.run(
            ["git", "-C", str(repo_dir), "sparse-checkout", "set", "website/docs/r", "website/docs/d"],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
    sha = subprocess.check_output(
        ["git", "-C", str(repo_dir), "rev-parse", "HEAD"], text=True
    ).strip()
    return sha


def locate_docs_root(source_dir: Path) -> tuple[Path, Path]:
    """Accept either a repo root (with website/docs/{r,d}) or a docs dir (with r/ and d/)."""
    if (source_dir / "website" / "docs" / "r").is_dir():
        return source_dir / "website" / "docs" / "r", source_dir / "website" / "docs" / "d"
    if (source_dir / "r").is_dir():
        return source_dir / "r", source_dir / "d"
    raise FileNotFoundError(
        f"Expected 'website/docs/r' or 'r/' under {source_dir}"
    )


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def cmd_build(args: argparse.Namespace) -> int:
    cache_dir = Path(args.cache).expanduser() if args.cache else default_cache_dir()
    provider = args.provider
    repo_url = args.repo or PROVIDER_REPOS.get(provider, PROVIDER_REPOS["google"])
    db_path = db_path_for(cache_dir, provider)

    if args.from_dir:
        source_dir = Path(args.from_dir).expanduser().resolve()
        commit_sha = "local"
        ref = "local"
    else:
        source_dir = repo_path_for(cache_dir, provider)
        ref = args.ref
        try:
            commit_sha = sparse_sync_docs(source_dir, repo_url, ref)
        except subprocess.CalledProcessError as exc:
            print(f"error: git sparse fetch failed: {exc.stderr.strip()}", file=sys.stderr)
            return 2

    try:
        r_dir, d_dir = locate_docs_root(source_dir)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    conn = init_db(db_path)
    cur = conn.cursor()
    cur.execute("DELETE FROM entries")

    res_count = 0
    importable_count = 0
    ds_count = 0

    for doc_file in sorted(r_dir.glob("*.markdown")) + sorted(r_dir.glob("*.md")):
        rel = f"website/docs/r/{doc_file.name}"
        for entry in parse_doc_file(doc_file, "resource", rel, provider):
            cur.execute(
                """
                INSERT OR REPLACE INTO entries (
                    name, kind, doc_path, subcategory, description, importable,
                    import_note, formats_json, import_blocks_json, identity_blocks_json,
                    placeholders_json, doc_url, raw_import_section
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    entry["name"],
                    entry["kind"],
                    entry["doc_path"],
                    entry["subcategory"],
                    entry["description"],
                    entry["importable"],
                    entry["import_note"],
                    json.dumps(entry["formats"]),
                    json.dumps(entry["import_blocks"]),
                    json.dumps(entry["identity_blocks"]),
                    json.dumps(entry["placeholders"]),
                    entry["doc_url"],
                    entry["raw_import_section"],
                ),
            )
            res_count += 1
            if entry["importable"]:
                importable_count += 1

    if d_dir.is_dir():
        for doc_file in sorted(d_dir.glob("*.markdown")) + sorted(d_dir.glob("*.md")):
            rel = f"website/docs/d/{doc_file.name}"
            for entry in parse_doc_file(doc_file, "data_source", rel, provider):
                cur.execute(
                    """
                    INSERT OR REPLACE INTO entries (
                        name, kind, doc_path, subcategory, description, importable,
                        import_note, formats_json, import_blocks_json, identity_blocks_json,
                        placeholders_json, doc_url, raw_import_section
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        entry["name"],
                        entry["kind"],
                        entry["doc_path"],
                        entry["subcategory"],
                        entry["description"],
                        entry["importable"],
                        entry["import_note"],
                        json.dumps(entry["formats"]),
                        json.dumps(entry["import_blocks"]),
                        json.dumps(entry["identity_blocks"]),
                        json.dumps(entry["placeholders"]),
                        entry["doc_url"],
                        entry["raw_import_section"],
                    ),
                )
                ds_count += 1

    built_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    meta_rows = {
        "schema_version": SCHEMA_VERSION,
        "provider": provider,
        "repo_url": repo_url if not args.from_dir else str(source_dir),
        "ref": ref,
        "commit_sha": commit_sha,
        "built_at": built_at,
        "resource_count": str(res_count),
        "importable_count": str(importable_count),
        "datasource_count": str(ds_count),
    }
    cur.executemany(
        "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
        meta_rows.items(),
    )
    conn.commit()
    conn.close()

    if args.json:
        print(json.dumps({**meta_rows, "db_path": str(db_path)}, indent=2))
    else:
        print(
            f"indexed {provider} ({commit_sha[:12]}): "
            f"{res_count} resources ({importable_count} importable), "
            f"{ds_count} data sources -> {db_path}"
        )
    return 0


def open_existing_db(args: argparse.Namespace) -> sqlite3.Connection:
    cache_dir = Path(args.cache).expanduser() if args.cache else default_cache_dir()
    db_path = db_path_for(cache_dir, args.provider)
    if not db_path.is_file():
        print(
            f"error: no index for provider '{args.provider}' at {db_path}. "
            f"Run: run.sh build --provider {args.provider}",
            file=sys.stderr,
        )
        sys.exit(2)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def cmd_status(args: argparse.Namespace) -> int:
    cache_dir = Path(args.cache).expanduser() if args.cache else default_cache_dir()
    db_path = db_path_for(cache_dir, args.provider)
    if not db_path.is_file():
        if args.json:
            print(json.dumps({"indexed": False, "provider": args.provider, "db_path": str(db_path)}))
        else:
            print(f"not indexed: {args.provider} (expected {db_path})")
        return 1
    conn = sqlite3.connect(str(db_path))
    meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
    conn.close()
    if args.json:
        print(json.dumps({"indexed": True, "db_path": str(db_path), **meta}, indent=2))
    else:
        print(
            f"{meta.get('provider', args.provider)}: "
            f"{meta.get('resource_count', '?')} resources "
            f"({meta.get('importable_count', '?')} importable), "
            f"{meta.get('datasource_count', '?')} data sources | "
            f"commit {meta.get('commit_sha', '?')[:12]} | "
            f"built {meta.get('built_at', '?')} | {db_path}"
        )
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    conn = open_existing_db(args)
    q = args.query.strip().lower()
    tokens = [t for t in re.split(r"[\s_-]+", q) if t]

    kind_filter = None if args.kind == "all" else args.kind
    sub_filter = f"%{args.subcategory.lower()}%" if args.subcategory else None
    rows = conn.execute(
        "SELECT name, kind, subcategory, description, importable, formats_json FROM entries "
        "WHERE (? IS NULL OR kind = ?) AND (? IS NULL OR lower(subcategory) LIKE ?)",
        (kind_filter, kind_filter, sub_filter, sub_filter),
    ).fetchall()
    conn.close()

    scored: list[tuple[int, sqlite3.Row]] = []
    for row in rows:
        name_l = row["name"].lower()
        sub_l = row["subcategory"].lower()
        desc_l = row["description"].lower()
        hay = f"{name_l} {sub_l} {desc_l}"
        if not all(tok in hay for tok in tokens):
            continue
        score = 0
        if q == name_l or f"google_{q}" == name_l:
            score += 100
        elif q in name_l:
            score += 50
        elif all(tok in name_l for tok in tokens):
            score += 30
        elif all(tok in sub_l for tok in tokens):
            score += 15
        else:
            score += 5
        if row["kind"] == "resource":
            score += 2
        scored.append((score, row))

    scored.sort(key=lambda item: (-item[0], item[1]["name"]))
    top = scored[: args.limit]

    if args.json:
        out = [
            {
                "name": r["name"],
                "kind": r["kind"],
                "subcategory": r["subcategory"],
                "importable": bool(r["importable"]),
                "canonical_format": (json.loads(r["formats_json"]) or [""])[0],
                "description": r["description"],
            }
            for _, r in top
        ]
        print(json.dumps(out, indent=2))
        return 0

    if not top:
        print(f"no matches for '{args.query}'")
        return 1

    print(f"Matches ({len(top)} of {len(scored)}):")
    for _, r in top:
        fmts = json.loads(r["formats_json"])
        tag = "importable" if r["importable"] else ("data-source" if r["kind"] == "data_source" else "not-importable")
        fmt_hint = f"  format: {fmts[0]}" if fmts else ""
        print(f"  {r['name']}  [{tag}] ({r['subcategory']}){fmt_hint}")
    return 0


def _resolve_entry(conn: sqlite3.Connection, raw_name: str) -> sqlite3.Row | None:
    name = raw_name.strip()
    candidates = [name]
    if not name.startswith("google_") and not name.startswith("data."):
        candidates.append(f"google_{name}")
    for cand in candidates:
        row = conn.execute("SELECT * FROM entries WHERE name = ?", (cand,)).fetchone()
        if row:
            return row
    return None


def cmd_show(args: argparse.Namespace) -> int:
    conn = open_existing_db(args)
    row = _resolve_entry(conn, args.resource_type)
    if not row:
        all_names = [r[0] for r in conn.execute("SELECT name FROM entries").fetchall()]
        conn.close()
        suggestions = difflib.get_close_matches(args.resource_type, all_names, n=5, cutoff=0.5)
        if not suggestions and not args.resource_type.startswith("google_"):
            suggestions = difflib.get_close_matches(f"google_{args.resource_type}", all_names, n=5, cutoff=0.5)
        msg = f"error: '{args.resource_type}' not found in {args.provider} index"
        if suggestions:
            msg += f". Did you mean: {', '.join(suggestions)}"
        print(msg, file=sys.stderr)
        return 1

    conn.close()
    formats = json.loads(row["formats_json"])
    import_blocks = json.loads(row["import_blocks_json"])
    identity_blocks = json.loads(row["identity_blocks_json"])
    placeholders = json.loads(row["placeholders_json"])

    if args.json:
        payload = {
            "name": row["name"],
            "kind": row["kind"],
            "subcategory": row["subcategory"],
            "description": row["description"],
            "doc_path": row["doc_path"],
            "doc_url": row["doc_url"],
            "importable": bool(row["importable"]),
            "import_note": row["import_note"],
            "formats": formats,
            "placeholders": placeholders,
            "import_blocks": import_blocks,
            "identity_blocks": identity_blocks,
        }
        if args.raw:
            payload["raw_import_section"] = row["raw_import_section"]
        print(json.dumps(payload, indent=2))
        return 0

    print(f"Resource:    {row['name']} ({row['kind']})")
    print(f"Subcategory: {row['subcategory']}")
    print(f"Importable:  {'yes' if row['importable'] else 'no'}")
    print(f"Registry:    {row['doc_url']}")
    print(f"Doc path:    {row['doc_path']}")
    if row["import_note"]:
        print(f"Note:        {row['import_note']}")

    if formats:
        print("\nAccepted import ID formats (0 = canonical):")
        for idx, fmt in enumerate(formats):
            print(f"  [{idx}] {fmt}")
    if placeholders:
        print(f"\nPlaceholders: {', '.join(placeholders)}")

    if import_blocks:
        print("\nOfficial import block (Terraform 1.5+):")
        print(import_blocks[0])

    if identity_blocks:
        print("\nOfficial identity import block (Terraform 1.12+):")
        print(identity_blocks[0])

    if args.raw and row["raw_import_section"]:
        print("\n--- Raw ## Import section ---")
        print(row["raw_import_section"])
    return 0


def _validate_to_address(resource_type: str, to_addr: str) -> bool:
    """Ensure --to ends with <resource_type>.<name> (optionally with [index] and module.<m> prefix)."""
    pattern = rf"^(?:module\.[a-zA-Z0-9_-]+(?:\[[^\]]+\])?\.)*{re.escape(resource_type)}\.[a-zA-Z0-9_-]+(?:\[[^\]]+\])?$"
    return bool(re.match(pattern, to_addr))


def _parse_vars(var_list: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in var_list:
        if "=" not in item:
            raise ValueError(f"invalid --var '{item}' (expected key=value)")
        k, v = item.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def cmd_render(args: argparse.Namespace) -> int:
    conn = open_existing_db(args)
    row = _resolve_entry(conn, args.resource_type)
    conn.close()
    if not row:
        print(f"error: '{args.resource_type}' not found in {args.provider} index", file=sys.stderr)
        return 2
    if row["kind"] != "resource" or not row["importable"]:
        note = f" ({row['import_note']})" if row["import_note"] else ""
        print(f"error: '{row['name']}' is not importable{note}", file=sys.stderr)
        return 2

    res_name = row["name"]
    if not _validate_to_address(res_name, args.to):
        print(
            f"error: --to '{args.to}' does not target resource type '{res_name}' "
            f"(expected e.g. {res_name}.main or module.net.{res_name}.main)",
            file=sys.stderr,
        )
        return 2

    try:
        vars_map = _parse_vars(args.var or [])
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.identity:
        identity_blocks = json.loads(row["identity_blocks_json"])
        if not identity_blocks:
            print(
                f"error: '{res_name}' does not document a Terraform 1.12+ identity import block; "
                f"omit --identity to render an id import block.",
                file=sys.stderr,
            )
            return 2
        id_m = IDENTITY_BLOCK_RE.search(identity_blocks[0])
        if not id_m:
            print(f"error: could not parse identity block for '{res_name}'", file=sys.stderr)
            return 2
        attrs = IDENTITY_KV_RE.findall(id_m.group(1))
        missing_req: list[str] = []
        rendered_attrs: list[tuple[str, str]] = []
        for k, default_v in attrs:
            if k in vars_map:
                rendered_attrs.append((k, vars_map[k]))
            elif "required" in default_v.lower() and not args.allow_placeholders:
                missing_req.append(k)
            elif "optional" not in default_v.lower():
                if args.allow_placeholders:
                    rendered_attrs.append((k, default_v))
                else:
                    missing_req.append(k)
        if missing_req:
            print(
                f"error: missing required --var values for identity block of '{res_name}': "
                + ", ".join(missing_req),
                file=sys.stderr,
            )
            return 2
        pad = max((len(k) for k, _ in rendered_attrs), default=0)
        lines = ["import {", f"  to = {args.to}", "  identity = {"]
        for k, v in rendered_attrs:
            lines.append(f'    {k.ljust(pad)} = "{v}"')
        lines.extend(["  }", "}"])
        hcl = "\n".join(lines) + "\n"
    else:
        formats = json.loads(row["formats_json"])
        if not formats:
            print(f"error: no import ID formats found for '{res_name}'", file=sys.stderr)
            return 2
        if args.format < 0 or args.format >= len(formats):
            print(
                f"error: --format {args.format} out of range (0..{len(formats) - 1} for '{res_name}')",
                file=sys.stderr,
            )
            return 2
        template = formats[args.format]
        needed = _dedupe_preserve(PLACEHOLDER_RE.findall(template))
        missing = [k for k in needed if k not in vars_map]
        if missing and not args.allow_placeholders:
            print(
                f"error: missing required --var values for format '{template}': "
                + ", ".join(missing),
                file=sys.stderr,
            )
            return 2

        def _repl(m: re.Match[str]) -> str:
            key = m.group(1)
            return vars_map.get(key, m.group(0))

        resolved_id = PLACEHOLDER_RE.sub(_repl, template)
        hcl = f'import {{\n  to = {args.to}\n  id = "{resolved_id}"\n}}\n'

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        mode = "a" if out_path.exists() and out_path.stat().st_size > 0 else "w"
        with out_path.open(mode, encoding="utf-8") as fh:
            if mode == "a":
                fh.write("\n")
            fh.write(hcl)
        if args.json:
            print(json.dumps({"written": str(out_path), "hcl": hcl}, indent=2))
        else:
            print(f"wrote import block to {out_path}")
    else:
        if args.json:
            print(json.dumps({"resource": res_name, "to": args.to, "hcl": hcl}, indent=2))
        else:
            sys.stdout.write(hcl)
    return 0


def build_parser() -> argparse.ArgumentParser:
    # Shared options accepted both before and after the subcommand.
    sub_common = argparse.ArgumentParser(add_help=False)
    sub_common.add_argument(
        "--cache",
        default=argparse.SUPPRESS,
        help="Override cache directory (default: ~/.cache/terraform-gcp-import or $TFIMPORT_DIR)",
    )
    sub_common.add_argument(
        "--provider",
        default=argparse.SUPPRESS,
        choices=sorted(PROVIDER_REPOS.keys()),
        help="Provider docs to index/query (default: google)",
    )

    p = argparse.ArgumentParser(
        prog="tfimport.py",
        description="Index terraform-provider-google official docs and render Terraform import blocks.",
    )
    p.add_argument("--cache", help="Override cache directory (default: ~/.cache/terraform-gcp-import or $TFIMPORT_DIR)")
    p.add_argument(
        "--provider",
        default="google",
        choices=sorted(PROVIDER_REPOS.keys()),
        help="Provider docs to index/query (default: google)",
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    pb = sub.add_parser("build", parents=[sub_common], help="Sparse-fetch and index website/docs/{r,d} into SQLite")
    pb.add_argument("--repo", help="Override GitHub repo URL")
    pb.add_argument("--ref", default="main", help="Git branch/tag to fetch (default: main)")
    pb.add_argument("--from", dest="from_dir", help="Index a local docs directory offline (no network)")
    pb.add_argument("--json", action="store_true")
    pb.set_defaults(func=cmd_build)

    ps = sub.add_parser("status", parents=[sub_common], help="Show cached index status and commit SHA")
    ps.add_argument("--json", action="store_true")
    ps.set_defaults(func=cmd_status)

    pq = sub.add_parser("search", parents=[sub_common], help="Search resources and data sources by name/subcategory/description")
    pq.add_argument("query", help="Search terms (e.g. 'compute address', 'storage bucket iam')")
    pq.add_argument("--kind", choices=("resource", "data_source", "all"), default="resource")
    pq.add_argument("--subcategory", help="Filter by GCP subcategory")
    pq.add_argument("--limit", type=int, default=25)
    pq.add_argument("--json", action="store_true")
    pq.set_defaults(func=cmd_search)

    pw = sub.add_parser("show", parents=[sub_common], help="Show official import formats, placeholders, and blocks for a resource")
    pw.add_argument("resource_type", help="Terraform resource type (e.g. google_compute_address)")
    pw.add_argument("--raw", action="store_true", help="Include raw ## Import markdown section")
    pw.add_argument("--json", action="store_true")
    pw.set_defaults(func=cmd_show)

    pr = sub.add_parser("render", parents=[sub_common], help="Render a validated HCL import { ... } block")
    pr.add_argument("resource_type", help="Terraform resource type (e.g. google_compute_address)")
    pr.add_argument("--to", required=True, help="Target Terraform resource address (e.g. google_compute_address.main)")
    pr.add_argument("--var", action="append", default=[], help="Placeholder value as key=value (repeatable)")
    pr.add_argument("--format", type=int, default=0, help="Format index from 'show' (default: 0, canonical)")
    pr.add_argument("--identity", action="store_true", help="Render Terraform 1.12+ identity block instead of id")
    pr.add_argument("--allow-placeholders", action="store_true", help="Keep unsubstituted {{...}} placeholders")
    pr.add_argument("--out", help="Write/append the rendered import block to a .tf file (e.g. imports.tf)")
    pr.add_argument("--json", action="store_true")
    pr.set_defaults(func=cmd_render)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
