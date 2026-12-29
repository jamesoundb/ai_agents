#!/usr/bin/env python3
"""verify_eval.py: Post-rewrite behavioral eval verifier for skill-optimizer.

Checks available harnesses (pi, local gemma, agy/antigravity, claude), defaults
cloud runs to the lowest-cost model (`gemini-4-hydrogen-low`), discovers matching
`evals/` cases for the rewritten SKILL.md / AGENT.md files, and runs them.

Stdlib-only (Python 3.10+).
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

DEFAULT_MODEL = os.environ.get("SKILL_OPTIMIZER_EVAL_MODEL", "gemini-4-hydrogen-low")
DEFAULT_GEMMA_URL = os.environ.get("GEMMA_API_URL", "http://127.0.0.1:11434")
DEFAULT_GEMMA_MODEL = os.environ.get("GEMMA_MODEL", "gemma4:e2b")
NOT_CASES = {"fixtures", "scaffold", "tests", "__pycache__"}


def _http_json(url: str, payload: dict[str, Any] | None = None, timeout: float = 2.0) -> dict[str, Any]:
    if urllib.parse.urlparse(url).scheme not in ("http", "https"):
        raise ValueError(f"unsupported URL scheme: {url}")
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers)
    # nosemgrep: bandit.B310-1 -- scheme validated to http/https
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def probe_gemma(api_url: str = DEFAULT_GEMMA_URL, model: str = DEFAULT_GEMMA_MODEL, timeout: float = 2.0) -> dict[str, Any]:
    """Check whether a local Ollama or OpenAI-compatible Gemma server is reachable with a ready model."""
    base = api_url.rstrip("/")
    info: dict[str, Any] = {"available": False, "url": base, "model": model, "installed_models": []}
    try:
        if base.endswith("/v1"):
            resp = _http_json(f"{base}/models", timeout=timeout)
            names = [m.get("id", "") for m in resp.get("data", []) if isinstance(m, dict)]
        else:
            resp = _http_json(f"{base}/api/tags", timeout=timeout)
            names = [m.get("name", "") for m in resp.get("models", []) if isinstance(m, dict)]
        info["installed_models"] = names
        matched = next((n for n in names if n == model or n.startswith(model + ":")), None)
        if not matched and model == DEFAULT_GEMMA_MODEL:
            matched = next((n for n in names if "gemma" in n.lower()), None)
        if matched:
            info["available"] = True
            info["model"] = matched
        else:
            info["error"] = f"model '{model}' not installed (found: {names})"
    except (OSError, urllib.error.URLError, ValueError, TimeoutError) as exc:
        info["error"] = str(exc)
    return info


def probe_harnesses(
    gemma_url: str = DEFAULT_GEMMA_URL,
    gemma_model: str = DEFAULT_GEMMA_MODEL,
    timeout: float = 2.0,
) -> dict[str, dict[str, Any]]:
    """Probe pi, local gemma, antigravity (agy), and claude availability."""
    pi_env = os.environ.get("PI_BIN", "").strip()
    pi_path = pi_env if (pi_env and os.path.isfile(pi_env) and os.access(pi_env, os.X_OK)) else shutil.which("pi")
    agy_path = shutil.which("agy")
    claude_path = shutil.which("claude")
    return {
        "pi": {"available": bool(pi_path), "path": pi_path},
        "gemma": probe_gemma(gemma_url, gemma_model, timeout=timeout),
        "antigravity": {"available": bool(agy_path), "path": agy_path},
        "claude": {"available": bool(claude_path), "path": claude_path},
    }


def select_harness(
    harnesses: dict[str, dict[str, Any]],
    preferred: str = "auto",
) -> tuple[str | None, str]:
    """Select the verification harness: prefer pi or local gemma when available, else agy/claude."""
    norm = "antigravity" if preferred == "agy" else preferred
    if norm != "auto":
        if norm in harnesses and harnesses[norm].get("available"):
            return norm, f"requested ({norm})"
        return None, f"requested harness '{norm}' is unavailable"
    for name, reason in (
        ("pi", "auto (pi available)"),
        ("gemma", "auto (local gemma available)"),
        ("antigravity", "auto (agy fallback)"),
        ("claude", "auto (claude fallback)"),
    ):
        if harnesses.get(name, {}).get("available"):
            return name, reason
    return None, "no harness available (checked pi, gemma, agy, claude)"


def extract_target_slug(target: str) -> tuple[str, bool, str | None]:
    """Return (slug, is_agent, skill_md_path_or_none) for a target path or bare name."""
    norm = os.path.normpath(target)
    base = os.path.basename(norm)
    if base in ("SKILL.md", "AGENT.md"):
        parent = os.path.basename(os.path.dirname(os.path.abspath(norm)))
        return parent, base == "AGENT.md", norm if os.path.isfile(norm) else None
    if os.path.isdir(norm):
        for fname in ("SKILL.md", "AGENT.md"):
            cand = os.path.join(norm, fname)
            if os.path.isfile(cand):
                return os.path.basename(os.path.abspath(norm)), fname == "AGENT.md", cand
        return os.path.basename(os.path.abspath(norm)), False, None
    return target.strip("/"), False, None


def find_evals_dir(targets: list[str], explicit: str | None = None) -> str | None:
    """Locate the evals/ directory from explicit flag, CWD, or target ancestors."""
    if explicit:
        return os.path.abspath(explicit) if os.path.isdir(explicit) else None
    starts = [os.getcwd()]
    for t in targets:
        p = os.path.abspath(t)
        starts.append(p if os.path.isdir(p) else os.path.dirname(p))
    seen: set[str] = set()
    for start in starts:
        cur = start
        while cur and cur not in seen:
            seen.add(cur)
            cand = os.path.join(cur, "evals")
            if os.path.isdir(cand):
                return cand
            parent = os.path.dirname(cur)
            if parent == cur:
                break
            cur = parent
    return None


def _parse_simple_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Minimal stdlib YAML-frontmatter parser for prompt.md and grader/*.md files."""
    if not text.startswith("---"):
        return {}, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text
    meta: dict[str, str] = {}
    for line in parts[1].splitlines():
        m = re.match(r"^([A-Za-z0-9_-]+)\s*:\s*(.*)$", line.strip())
        if m:
            k, v = m.group(1).strip(), m.group(2).strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                v = v[1:-1]
            meta[k] = v
    return meta, parts[2].strip()


def discover_cases(evals_dir: str, targets: list[tuple[str, bool, str | None]]) -> list[str]:
    """Find matching behavioral eval cases in evals_dir for the given (slug, is_agent, path) targets."""
    if not evals_dir or not os.path.isdir(evals_dir):
        return []
    matched: list[str] = []
    for entry in sorted(os.listdir(evals_dir)):
        if entry in NOT_CASES:
            continue
        cdir = os.path.join(evals_dir, entry)
        prompt_path = os.path.join(cdir, "prompt.md")
        if not os.path.isdir(cdir) or not os.path.isfile(prompt_path):
            continue
        with open(prompt_path, encoding="utf-8", errors="replace") as fh:
            meta, _ = _parse_simple_frontmatter(fh.read())
        tags_raw = meta.get("tags", "")
        case_yaml_path = os.path.join(cdir, "case.yaml")
        case_yaml_text = ""
        if os.path.isfile(case_yaml_path):
            with open(case_yaml_path, encoding="utf-8", errors="replace") as fh:
                case_yaml_text = fh.read()
        for slug, is_agent, _ in targets:
            if (
                entry == slug
                or entry.startswith(slug + "-")
                or (is_agent and entry.startswith(f"agent-{slug}"))
                or re.search(rf'\b{re.escape(slug)}\b', tags_raw)
                or (is_agent and re.search(rf'^\s*agent\s*:\s*["\']?{re.escape(slug)}["\']?\s*$', case_yaml_text, re.MULTILINE))
            ):
                matched.append(entry)
                break
    return matched


def _grade_text_against_case(case_dir: str, response_text: str) -> tuple[bool, list[dict[str, Any]]]:
    """Grade response_text against deterministic last_message regex graders in case_dir/graders/."""
    gdir = os.path.join(case_dir, "graders")
    results: list[dict[str, Any]] = []
    all_ok = True
    for gf in sorted(glob.glob(os.path.join(gdir, "*.md"))):
        name = os.path.basename(gf)
        with open(gf, encoding="utf-8", errors="replace") as fh:
            gspec, _ = _parse_simple_frontmatter(fh.read())
        gtype = gspec.get("type", "")
        target = gspec.get("target", "")
        if gtype == "regex" and target in ("", "last_message"):
            pat = gspec.get("pattern", "")
            mode = gspec.get("match", "contains")
            flags = 0
            for ch in gspec.get("flags", "im"):
                flags |= {"i": re.IGNORECASE, "m": re.MULTILINE, "s": re.DOTALL}.get(ch, 0)
            hit = bool(re.search(pat, response_text, flags))
            passed = (not hit) if mode == "not_contains" else hit
            if not passed:
                all_ok = False
            results.append({"name": name, "passed": passed, "note": f"regex {mode}: {'matched' if hit else 'not found'}"})
        else:
            results.append({"name": name, "passed": None, "note": f"skipped ({gtype or 'unknown'} grader requires full agent harness)"})
    return all_ok, results


def run_case_gemma(
    case_dir: str,
    gemma_info: dict[str, Any],
    skill_paths: list[str],
    timeout: int = 120,
) -> dict[str, Any]:
    """Run a lightweight zero-cloud-token behavioral check via local Gemma."""
    with open(os.path.join(case_dir, "prompt.md"), encoding="utf-8", errors="replace") as fh:
        _, prompt = _parse_simple_frontmatter(fh.read())
    skill_context = []
    for sp in skill_paths:
        if os.path.isfile(sp):
            with open(sp, encoding="utf-8", errors="replace") as fh:
                skill_context.append(f"### {sp}\n{fh.read()[:6000]}")
    system_msg = (
        "You are verifying a rewritten agent skill. Follow the skill instructions below concisely.\n\n"
        + "\n\n".join(skill_context)
    ).strip()
    base = gemma_info["url"].rstrip("/")
    model = gemma_info["model"]
    try:
        if base.endswith("/v1"):
            resp = _http_json(
                f"{base}/chat/completions",
                payload={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": system_msg},
                        {"role": "user", "content": prompt},
                    ],
                    "temperature": 0.1,
                },
                timeout=float(timeout),
            )
            content = resp.get("choices", [{}])[0].get("message", {}).get("content", "")
        else:
            resp = _http_json(
                f"{base}/api/chat",
                payload={
                    "model": model,
                    "stream": False,
                    "think": False,
                    "messages": [
                        {"role": "system", "content": system_msg},
                        {"role": "user", "content": prompt},
                    ],
                },
                timeout=float(timeout),
            )
            content = resp.get("message", {}).get("content", "")
    except (OSError, urllib.error.URLError, ValueError, TimeoutError) as exc:
        return {"case": os.path.basename(case_dir), "passed": False, "error": str(exc), "graders": []}

    ok, graders = _grade_text_against_case(case_dir, content)
    return {
        "case": os.path.basename(case_dir),
        "passed": ok,
        "graders": graders,
        "response_preview": content[:300],
    }


def run_case_pi(
    case_dir: str,
    pi_path: str,
    model: str,
    timeout: int = 180,
) -> dict[str, Any]:
    """Run a behavioral eval case via the pi CLI."""
    with open(os.path.join(case_dir, "prompt.md"), encoding="utf-8", errors="replace") as fh:
        _, prompt = _parse_simple_frontmatter(fh.read())
    ws = tempfile.mkdtemp(prefix="skillopt-pi-")
    try:
        scaffold = os.path.join(case_dir, "scaffold.sh")
        if os.path.isfile(scaffold) and os.access(scaffold, os.X_OK):
            subprocess.run([scaffold], cwd=ws, capture_output=True, text=True, timeout=120, check=False)
        cmd = [pi_path, "-p", "--model", model, prompt]
        proc = subprocess.run(cmd, cwd=ws, capture_output=True, text=True, timeout=timeout, check=False)
        if proc.returncode != 0:
            return {
                "case": os.path.basename(case_dir),
                "passed": False,
                "error": f"pi exit {proc.returncode}: {proc.stderr.strip()[:200]}",
                "graders": [],
            }
        ok, graders = _grade_text_against_case(case_dir, proc.stdout)
        return {"case": os.path.basename(case_dir), "passed": ok, "graders": graders}
    except subprocess.TimeoutExpired:
        return {"case": os.path.basename(case_dir), "passed": False, "error": f"pi timed out after {timeout}s", "graders": []}
    finally:
        shutil.rmtree(ws, ignore_errors=True)


def run_case_repo_harness(
    evals_dir: str,
    case: str,
    harness: str,
    model: str,
    runs: int,
    timeout: int = 300,
) -> dict[str, Any]:
    """Run a behavioral eval case via evals/run_evals.py (or standalone agy if run_evals.py is absent)."""
    runner = os.path.join(evals_dir, "run_evals.py")
    if os.path.isfile(runner):
        cmd = [
            sys.executable,
            runner,
            "--harness",
            harness,
            "--case",
            case,
            "--runs",
            str(runs),
            "--model",
            model,
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout * max(runs, 1) + 120, check=False)
        except subprocess.TimeoutExpired:
            return {"case": case, "passed": False, "error": f"run_evals timed out ({harness})", "cmd": cmd}
        return {
            "case": case,
            "passed": proc.returncode == 0,
            "cmd": cmd,
            "stdout_tail": proc.stdout.strip().splitlines()[-5:],
            "stderr_tail": proc.stderr.strip().splitlines()[-3:],
        }

    # Standalone fixture without run_evals.py: invoke agy directly on prompt.md
    if harness != "antigravity":
        return {"case": case, "passed": False, "error": f"evals/run_evals.py not found in {evals_dir}"}
    case_dir = os.path.join(evals_dir, case)
    with open(os.path.join(case_dir, "prompt.md"), encoding="utf-8", errors="replace") as fh:
        _, prompt = _parse_simple_frontmatter(fh.read())
    cmd = ["agy", "--output-format", "json", "--dangerously-skip-permissions", "--model", model, "--print-timeout", f"{timeout}s", f"--print={prompt}"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 60, check=False)
    except subprocess.TimeoutExpired:
        return {"case": case, "passed": False, "error": f"agy timed out after {timeout}s", "cmd": cmd}
    if proc.returncode != 0:
        return {"case": case, "passed": False, "error": f"agy exit {proc.returncode}: {proc.stderr.strip()[:200]}", "cmd": cmd}
    ok, graders = _grade_text_against_case(case_dir, proc.stdout)
    return {"case": case, "passed": ok, "graders": graders, "cmd": cmd}


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="verify_eval.py",
        description="Verify rewritten SKILL.md / AGENT.md files against matching behavioral evals.",
    )
    ap.add_argument("targets", nargs="+", help="SKILL.md / AGENT.md paths, skill dirs, or skill names")
    ap.add_argument("--evals-dir", help="Path to evals/ directory (auto-detected if omitted)")
    ap.add_argument(
        "--harness",
        default="auto",
        choices=["auto", "pi", "gemma", "antigravity", "agy", "claude"],
        help="Harness to use (default: auto — prefers pi or local gemma if available, else agy/claude)",
    )
    ap.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=f"Cloud harness model (default: {DEFAULT_MODEL})",
    )
    ap.add_argument("--gemma-url", default=DEFAULT_GEMMA_URL, help=f"Local Gemma server URL (default: {DEFAULT_GEMMA_URL})")
    ap.add_argument("--gemma-model", default=DEFAULT_GEMMA_MODEL, help=f"Local Gemma model (default: {DEFAULT_GEMMA_MODEL})")
    ap.add_argument("--runs", type=int, default=1, help="Runs per matched case (default: 1)")
    ap.add_argument("--timeout", type=int, default=180, help="Per-case timeout in seconds (default: 180)")
    ap.add_argument("--check-only", "--dry-run", dest="check_only", action="store_true", help="Probe harnesses and list matched evals without running them")
    ap.add_argument("--json", action="store_true", help="Output structured JSON")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    harnesses = probe_harnesses(args.gemma_url, args.gemma_model)
    selected, reason = select_harness(harnesses, args.harness)
    parsed_targets = [extract_target_slug(t) for t in args.targets]
    skill_paths = [p for _, _, p in parsed_targets if p]
    evals_dir = find_evals_dir(args.targets, args.evals_dir)
    cases = discover_cases(evals_dir, parsed_targets) if evals_dir else []
    effective_model = harnesses["gemma"]["model"] if selected == "gemma" else args.model

    result: dict[str, Any] = {
        "harnesses": harnesses,
        "selected_harness": selected,
        "selection_reason": reason,
        "model": effective_model,
        "default_cloud_model": args.model,
        "evals_dir": evals_dir,
        "matched_cases": cases,
        "runs": [],
        "status": "SKIP",
    }

    if selected is None:
        result["status"] = "FAIL"
        rc = 1
    elif not cases:
        result["status"] = "SKIP"
        rc = 0
    elif args.check_only:
        result["status"] = "DRY-RUN"
        rc = 0
    else:
        all_passed = True
        for case in cases:
            cdir = os.path.join(evals_dir, case)
            if selected == "gemma":
                rec = run_case_gemma(cdir, harnesses["gemma"], skill_paths, timeout=args.timeout)
            elif selected == "pi":
                rec = run_case_pi(cdir, harnesses["pi"]["path"], effective_model, timeout=args.timeout)
            else:
                rec = run_case_repo_harness(evals_dir, case, selected, effective_model, args.runs, timeout=args.timeout)
            result["runs"].append(rec)
            if not rec.get("passed"):
                all_passed = False
        result["status"] = "PASS" if all_passed else "FAIL"
        rc = 0 if all_passed else 1

    if args.json:
        print(json.dumps(result, indent=2))
        return rc

    avail_summary = ", ".join(
        f"{k}={'available' if harnesses[k]['available'] else 'unavailable'}"
        for k in ("pi", "gemma", "antigravity", "claude")
    )
    print(f"Harnesses: {avail_summary}")
    print(f"Selected: {selected or 'none'} (model: {effective_model}, reason: {reason})")
    print(f"Matched evals: {', '.join(cases) if cases else 'none'}")
    for rec in result["runs"]:
        mark = "PASS" if rec.get("passed") else "FAIL"
        extra = f" ({rec['error']})" if rec.get("error") else ""
        print(f"  - {rec['case']}: {mark}{extra}")
    suffix = " (no matching eval cases)" if result["status"] == "SKIP" else ""
    print(f"Verify ({selected or 'none'}, {effective_model}): {result['status']}{suffix}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
