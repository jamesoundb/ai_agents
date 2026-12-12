#!/usr/bin/env python3
"""Deterministic auditor for SKILL.md and AGENT.md files against progressive-disclosure conventions.

Stdlib only (Python 3.10+). Exits 0 when the gate passes, 1 when any finding reaches --fail-on,
and 2 on usage/IO error.
"""
import argparse
import json
import os
import re
import sys

SEV_ORDER = {"critical": 4, "high": 3, "medium": 2, "low": 1, "info": 0}

RULES = {
    "OPT001": ("high", "Missing or empty YAML frontmatter name/description"),
    "OPT002": ("high", "Tier-1 description exceeds token budget (>100 high, >85 medium)"),
    "OPT003": ("high", "Tier-2 body exceeds token budget (SKILL >1000 high / >800 medium; AGENT >1800 high / >1600 medium)"),
    "OPT004": ("high", "Tier-2 body exceeds line budget (>100 high, >60 medium)"),
    "OPT005": ("medium", "Repeated verbose script-invocation boilerplate (compress to 1-2 lines)"),
    "OPT006": ("medium", "Inline JSON/YAML schema block (>=8 lines); offload to reference/"),
    "OPT007": ("low", "Historical date stamp or 'source article' prompt debris"),
    "OPT008": ("low", "Aspirational filler phrase without operational meaning"),
    "OPT009": ("low", "Duplicate markdown section heading"),
    "OPT010": ("info", "Large fenced code/example block (>=15 lines) without reference/ pointer"),
}

BOILERPLATE_PATS = [
    re.compile(r"Run the scripts by their installed path", re.IGNORECASE),
    re.compile(r"Base directory for this skill", re.IGNORECASE),
    re.compile(r"Antigravity denies a chain if any part lacks a grant", re.IGNORECASE),
    re.compile(r"installed skill folders are links outside the working directory", re.IGNORECASE),
]

DEBRIS_PATS = [
    re.compile(r"\b(?:as of|since)\s+20\d{2}-\d{2}-\d{2}\b", re.IGNORECASE),
    re.compile(r"\bdescribed in the source article\b", re.IGNORECASE),
    re.compile(r"\bmeasured on this repo(?:sitory)?\b|\|\s*\d+%\s*less\s*\|", re.IGNORECASE),
]

FLUFF_PATS = [
    re.compile(r"\b(?:world[- ]class|best[- ]in[- ]class|exceptionally accurate|cutting[- ]edge)\b", re.IGNORECASE),
    re.compile(r"\bmake sure you write clean\b", re.IGNORECASE),
]


def parse_frontmatter(text):
    """Return (frontmatter_dict, body_text, body_start_line) using stdlib parsing."""
    m = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n?(.*)$", text, re.DOTALL)
    if not m:
        return None, text, 1
    fm_raw, body = m.group(1), m.group(2)
    body_start = text[: m.start(2)].count("\n") + 1
    fm = {}
    lines = fm_raw.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        km = re.match(r"^([A-Za-z0-9_-]+):\s*(.*)$", line)
        if not km:
            i += 1
            continue
        key, val = km.group(1), km.group(2).strip()
        if val in (">", "|", ">-", "|-"):
            block = []
            i += 1
            while i < len(lines) and (lines[i].startswith((" ", "\t")) or not lines[i].strip()):
                if lines[i].strip():
                    block.append(lines[i].strip())
                i += 1
            fm[key] = " ".join(block)
            continue
        fm[key] = val.strip("\"'")
        i += 1
    return fm, body, body_start


def est_tokens(text):
    return len(text) // 4


def iter_fences(body_lines, body_start):
    """Yield (lang, start_line, line_count, content_lines) for fenced code blocks."""
    in_fence = False
    lang = ""
    start = 0
    buf = []
    for idx, line in enumerate(body_lines):
        s = line.strip()
        if not in_fence:
            if s.startswith("```"):
                in_fence = True
                lang = s[3:].strip().lower()
                start = body_start + idx
                buf = []
        else:
            if s.startswith("```"):
                yield lang, start, len(buf), buf
                in_fence = False
            else:
                buf.append(line)


def audit_file(path, args):
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    base = os.path.basename(path)
    kind = "AGENT" if base == "AGENT.md" else "SKILL"
    fm, body, body_start = parse_frontmatter(text)
    findings = []

    def add(rule, sev, line, msg, fix):
        findings.append({
            "rule": rule,
            "severity": sev,
            "file": path,
            "line": line,
            "message": msg,
            "fix": fix,
        })

    desc = ""
    if fm is None:
        add("OPT001", "high", 1, "missing YAML frontmatter", "add --- frontmatter with name and description")
    else:
        name = (fm.get("name") or "").strip()
        desc = (fm.get("description") or "").strip()
        if not name:
            add("OPT001", "high", 1, "frontmatter 'name' is missing or empty", "set name: <folder-name>")
        if not desc:
            add("OPT001", "high", 1, "frontmatter 'description' is missing or empty", "add concise trigger description")

    desc_tok = est_tokens(desc)
    if desc_tok > args.max_desc_tokens:
        add("OPT002", "high", 2,
            f"Tier-1 description is ~{desc_tok} tokens (limit {args.max_desc_tokens})",
            "trim description under 100 tokens while preserving routing trigger keywords")
    elif desc_tok > args.warn_desc_tokens:
        add("OPT002", "medium", 2,
            f"Tier-1 description is ~{desc_tok} tokens (target <={args.warn_desc_tokens})",
            "tighten wording while preserving trigger keywords")

    body_lines = body.splitlines()
    n_lines = len(body_lines)
    body_tok = est_tokens(body)
    high_tok = args.max_agent_tokens if kind == "AGENT" else args.max_skill_tokens
    warn_tok = args.warn_agent_tokens if kind == "AGENT" else args.warn_skill_tokens

    if body_tok > high_tok:
        add("OPT003", "high", body_start,
            f"{kind} body is ~{body_tok} tokens (limit {high_tok})",
            "prune prose/boilerplate and offload static schemas or tables to reference/")
    elif body_tok > warn_tok:
        add("OPT003", "medium", body_start,
            f"{kind} body is ~{body_tok} tokens (target <={warn_tok})",
            "tighten prose or move static details to reference/")

    if n_lines > args.max_lines:
        add("OPT004", "high", body_start,
            f"{kind} body is {n_lines} lines (limit {args.max_lines})",
            "condense repetitive prose and offload deep examples to reference/")
    elif n_lines > args.warn_lines:
        add("OPT004", "medium", body_start,
            f"{kind} body is {n_lines} lines (target <={args.warn_lines})",
            "keep instruction body concise (<=60 lines)")

    # Boilerplate, debris, fluff, duplicate headings
    seen_headings = {}
    boilerplate_hit = False
    for idx, line in enumerate(body_lines):
        lineno = body_start + idx
        if not boilerplate_hit:
            for pat in BOILERPLATE_PATS:
                if pat.search(line):
                    add("OPT005", "medium", lineno,
                        f"verbose script-invocation boilerplate: {pat.pattern}",
                        "compress to 1-2 lines: installed path from CWD, one command per call, no cd/vars/pipes/chains")
                    boilerplate_hit = True
                    break
        for pat in DEBRIS_PATS:
            m = pat.search(line)
            if m:
                add("OPT007", "low", lineno,
                    f"historical/debris phrase '{m.group(0)}'",
                    "remove dated or narrative commentary; keep operational rules only")
        for pat in FLUFF_PATS:
            m = pat.search(line)
            if m:
                add("OPT008", "low", lineno,
                    f"aspirational filler phrase '{m.group(0)}'",
                    "replace vague filler with concrete, testable criteria")
        hm = re.match(r"^#{2,6}\s+(.+?)\s*$", line)
        if hm:
            key = hm.group(1).strip().lower()
            if key in seen_headings:
                add("OPT009", "low", lineno,
                    f"duplicate section heading '{hm.group(1)}' (first at L{seen_headings[key]})",
                    "merge duplicate sections into one")
            else:
                seen_headings[key] = lineno

    has_ref_pointer = "reference/" in body or "references/" in body
    for lang, start, count, _buf in iter_fences(body_lines, body_start):
        if lang in ("json", "yaml", "yml") and count >= 8:
            add("OPT006", "medium", start,
                f"inline {lang} block ({count} lines) in {base}",
                "offload static config/policy schema to reference/ and link with 1 line")
        elif kind == "SKILL" and count >= 15 and not has_ref_pointer:
            add("OPT010", "info", start,
                f"large fenced block ({count} lines) with no reference/ pointer",
                "consider moving long examples to reference/ on demand")

    return {
        "file": path,
        "kind": kind,
        "desc_tokens": desc_tok,
        "body_lines": n_lines,
        "body_tokens": body_tok,
        "findings": findings,
    }


def collect_targets(paths):
    targets = []
    seen = set()

    def add(p):
        norm = os.path.normpath(p)
        if norm not in seen and os.path.isfile(norm):
            seen.add(norm)
            targets.append(norm)

    for p in paths:
        if os.path.isfile(p):
            add(p)
        elif os.path.isdir(p):
            for root, dirs, files in os.walk(p):
                dirs[:] = sorted(d for d in dirs if d not in (
                    ".git", ".ast-graph", "node_modules", "__pycache__", "tests", "fixtures", "evals",
                ))
                for fn in sorted(files):
                    if fn in ("SKILL.md", "AGENT.md"):
                        add(os.path.join(root, fn))
        else:
            raise FileNotFoundError(f"path not found: {p}")
    return targets


def main(argv=None):
    p = argparse.ArgumentParser(
        description="Audit SKILL.md and AGENT.md files against Uber progressive-disclosure token/cruft conventions."
    )
    p.add_argument("paths", nargs="*", default=["."],
                   help="SKILL.md/AGENT.md files, skill/agent dirs, or repo roots (default: .)")
    p.add_argument("--fail-on", choices=list(SEV_ORDER.keys()), default="high",
                   help="fail gate at or above this severity (default: high)")
    p.add_argument("--max-desc-tokens", type=int, default=100)
    p.add_argument("--warn-desc-tokens", type=int, default=85)
    p.add_argument("--max-skill-tokens", type=int, default=1000)
    p.add_argument("--warn-skill-tokens", type=int, default=800)
    p.add_argument("--max-agent-tokens", type=int, default=1800)
    p.add_argument("--warn-agent-tokens", type=int, default=1600)
    p.add_argument("--max-lines", type=int, default=100)
    p.add_argument("--warn-lines", type=int, default=60)
    p.add_argument("--json", action="store_true", help="emit JSON report")
    p.add_argument("--rules", action="store_true", help="list rule IDs and default severities")
    args = p.parse_args(argv)

    if args.rules:
        for rid, (sev, desc) in RULES.items():
            print(f"{rid:8} {sev:8} {desc}")
        return 0

    try:
        targets = collect_targets(args.paths)
    except FileNotFoundError as e:
        print(f"optcheck: {e}", file=sys.stderr)
        return 2

    if not targets:
        print("optcheck: no SKILL.md or AGENT.md files found", file=sys.stderr)
        return 2

    results = [audit_file(t, args) for t in targets]
    all_findings = [f for r in results for f in r["findings"]]
    all_findings.sort(key=lambda f: (-SEV_ORDER[f["severity"]], f["file"], f["line"]))
    gate_thresh = SEV_ORDER[args.fail_on]
    failing = [f for f in all_findings if SEV_ORDER[f["severity"]] >= gate_thresh]
    passed = len(failing) == 0

    if args.json:
        print(json.dumps({
            "files": results,
            "summary": {
                "file_count": len(results),
                "total_desc_tokens": sum(r["desc_tokens"] for r in results),
                "total_body_lines": sum(r["body_lines"] for r in results),
                "total_body_tokens": sum(r["body_tokens"] for r in results),
                "finding_count": len(all_findings),
                "fail_on": args.fail_on,
                "gate": "PASS" if passed else "FAIL",
            },
        }, indent=2))
        return 0 if passed else 1

    print(f"Audited {len(results)} file(s): "
          f"desc ~{sum(r['desc_tokens'] for r in results)} tok, "
          f"body {sum(r['body_lines'] for r in results)} lines / ~{sum(r['body_tokens'] for r in results)} tok")
    for r in sorted(results, key=lambda x: -x["body_tokens"]):
        n_f = len(r["findings"])
        status = "ok" if n_f == 0 else f"{n_f} finding(s)"
        print(f"  {r['file']}  desc~{r['desc_tokens']}t  body={r['body_lines']}L/~{r['body_tokens']}t  [{status}]")

    if all_findings:
        print(f"\nFindings ({len(all_findings)}):")
        for f in all_findings:
            print(f"  [{f['severity'].upper():6}] {f['rule']}  {f['file']}:{f['line']}  {f['message']}")
            print(f"           fix: {f['fix']}")
    else:
        print("\nFindings: none")

    print(f"\nGate (--fail-on {args.fail_on}): {'PASS' if passed else 'FAIL'}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
