#!/usr/bin/env python3
"""gemma_worker.py — local Gemma worker for lightweight ai-task & skill ops (stdlib only).

Offloads routine drafting, summarization, and task choreography to a local Gemma 4
instance (Ollama /api/chat or any OpenAI-compatible /v1/chat/completions server)
so frontier models (Claude/Gemini) do not spend cloud tokens on boilerplate tasks.

Environment variables:
  GEMMA_API_URL   Base URL (default: http://127.0.0.1:11434)
  GEMMA_MODEL     Model name/tag (default: gemma4:e2b)
  GEMMA_TIMEOUT   HTTP timeout in seconds (default: 120)
  GEMMA_THINK     "1" to enable thinking mode (default: "0" for low latency)
  AI_WORKSPACE    Workspace root override (same as ai-task)
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_API_URL = "http://127.0.0.1:11434"
DEFAULT_MODEL = "gemma4:e2b"
DEFAULT_TIMEOUT = 120
SLUG_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")


class GemmaError(RuntimeError):
    """Raised when the local Gemma endpoint or downstream CLI fails."""


def env_bool(name: str, default: bool = False) -> bool:
    val = os.environ.get(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


def discover_workspace(override: str | None = None) -> Path:
    if override:
        p = Path(override).resolve()
        if not (p / ".ai" / "ai_work_logs").is_dir():
            raise GemmaError(f"not an ai-task workspace (missing .ai/ai_work_logs): {p}")
        return p
    env_ws = os.environ.get("AI_WORKSPACE")
    if env_ws:
        p = Path(env_ws).resolve()
        if not (p / ".ai" / "ai_work_logs").is_dir():
            raise GemmaError(f"AI_WORKSPACE is not a workspace: {p}")
        return p
    cur = Path.cwd().resolve()
    while True:
        if (cur / ".ai" / "ai_work_logs").is_dir():
            return cur
        if cur.parent == cur:
            raise GemmaError("not inside an ai-task workspace (no .ai/ai_work_logs found)")
        cur = cur.parent


def find_task_id(ws: Path, key: str) -> str | None:
    tasks_dir = ws / ".tasks"
    if tasks_dir.is_dir():
        for entry in sorted(tasks_dir.iterdir()):
            if not entry.is_dir():
                continue
            name = entry.name
            slug = re.sub(r"^\d{4}-\d{2}-\d{2}-", "", name)
            if name == key or slug == key:
                return name
    logs_dir = ws / ".ai" / "ai_work_logs"
    if logs_dir.is_dir():
        matches = []
        for entry in sorted(logs_dir.glob("*.md")):
            if entry.name == "INDEX.md":
                continue
            stem = entry.stem
            slug = re.sub(r"^\d{4}-\d{2}-\d{2}-", "", stem)
            if stem == key or slug == key:
                matches.append(stem)
        if matches:
            return matches[-1]
    return None


def http_json(url: str, payload: dict | None = None, timeout: int = DEFAULT_TIMEOUT) -> dict:
    if urllib.parse.urlparse(url).scheme not in ("http", "https"):
        raise GemmaError(f"unsupported URL scheme: {url}")
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    try:
        # nosemgrep: bandit.B310-1 -- scheme validated to http/https
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")[:400]
        raise GemmaError(f"HTTP {e.code} from {url}: {body}") from e
    except urllib.error.URLError as e:
        raise GemmaError(f"cannot reach local Gemma server at {url}: {e.reason}") from e
    except json.JSONDecodeError as e:
        raise GemmaError(f"invalid JSON response from {url}: {e}") from e


def call_gemma(
    prompt: str,
    *,
    system: str = "",
    api_url: str = DEFAULT_API_URL,
    model: str = DEFAULT_MODEL,
    timeout: int = DEFAULT_TIMEOUT,
    think: bool = False,
    json_mode: bool = False,
    temperature: float = 0.2,
    num_predict: int = 512,
) -> dict:
    """Call local Gemma via Ollama /api/chat (or OpenAI /v1/chat/completions if URL ends with /v1)."""
    base = api_url.rstrip("/")
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    t0 = time.monotonic()
    if base.endswith("/v1"):
        payload: dict = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": num_predict,
            "stream": False,
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        resp = http_json(f"{base}/chat/completions", payload, timeout=timeout)
        elapsed = time.monotonic() - t0
        choices = resp.get("choices") or []
        content = choices[0]["message"].get("content", "") if choices else ""
        usage = resp.get("usage") or {}
        return {
            "content": content.strip(),
            "model": resp.get("model", model),
            "elapsed_s": round(elapsed, 3),
            "prompt_tokens": usage.get("prompt_tokens", 0),
            "eval_tokens": usage.get("completion_tokens", 0),
            "eval_tok_s": round(usage.get("completion_tokens", 0) / elapsed, 1) if elapsed > 0 and usage.get("completion_tokens") else 0.0,
        }

    payload = {
        "model": model,
        "messages": messages,
        "stream": False,
        "think": think,
        "options": {
            "temperature": temperature,
            "num_predict": num_predict,
        },
    }
    if json_mode:
        payload["format"] = "json"
    resp = http_json(f"{base}/api/chat", payload, timeout=timeout)
    elapsed = time.monotonic() - t0
    msg = resp.get("message") or {}
    content = (msg.get("content") or "").strip()
    eval_count = int(resp.get("eval_count") or 0)
    eval_ns = int(resp.get("eval_duration") or 0)
    prompt_count = int(resp.get("prompt_eval_count") or 0)
    prompt_ns = int(resp.get("prompt_eval_duration") or 0)
    return {
        "content": content,
        "model": resp.get("model", model),
        "elapsed_s": round(elapsed, 3),
        "prompt_tokens": prompt_count,
        "prompt_tok_s": round(prompt_count / (prompt_ns / 1e9), 1) if prompt_ns > 0 else 0.0,
        "eval_tokens": eval_count,
        "eval_tok_s": round(eval_count / (eval_ns / 1e9), 1) if eval_ns > 0 else 0.0,
    }


def extract_json_object(text: str) -> dict:
    """Extract a JSON object from model output, tolerating optional markdown code fences."""
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.S)
    if fence:
        cleaned = fence.group(1)
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    try:
        obj = json.loads(cleaned)
    except json.JSONDecodeError as e:
        raise GemmaError(f"model did not return valid JSON: {text[:300]}") from e
    if not isinstance(obj, dict):
        raise GemmaError(f"expected JSON object, got {type(obj).__name__}")
    return obj


def sanitize_slug(raw: str) -> str:
    s = raw.strip().lower()
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    s = re.sub(r"-{2,}", "-", s)[:48].strip("-")
    if not s or not SLUG_RE.match(s):
        raise GemmaError(f"could not derive a valid slug from: {raw!r}")
    return s


def sanitize_single_line(text: str, max_len: int = 280) -> str:
    line = " ".join(text.strip().strip("\"'`").splitlines()).strip()
    line = re.sub(r"\s+", " ", line)
    if len(line) > max_len:
        line = line[: max_len - 3].rstrip() + "..."
    return line


def run_cmd(cmd: list[str], cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run(cmd, cwd=str(cwd) if cwd else None, text=True, capture_output=True)
    if check and proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip()
        raise GemmaError(f"command failed ({proc.returncode}): {' '.join(cmd)}\n{err}")
    return proc


def read_input_text(prompt_arg: str | None, file_arg: str | None) -> str:
    if file_arg:
        return Path(file_arg).read_text(encoding="utf-8")
    if prompt_arg:
        return prompt_arg
    if not sys.stdin.isatty():
        return sys.stdin.read()
    raise GemmaError("provide --prompt, --file, or stdin")


def truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n...[truncated {len(text) - limit} chars]..."


# --- Subcommands ---


def cmd_status(args: argparse.Namespace) -> int:
    base = args.api_url.rstrip("/")
    info: dict = {"api_url": base, "model": args.model, "ok": False}
    try:
        if base.endswith("/v1"):
            models_resp = http_json(f"{base}/models", timeout=args.timeout)
            names = [m.get("id", "") for m in models_resp.get("data", [])]
            info["version"] = "openai-compatible"
        else:
            ver = http_json(f"{base}/api/version", timeout=args.timeout)
            tags = http_json(f"{base}/api/tags", timeout=args.timeout)
            names = [m.get("name", "") for m in tags.get("models", [])]
            info["version"] = ver.get("version", "unknown")
        info["installed_models"] = names
        info["model_ready"] = any(n == args.model or n.startswith(args.model + ":") for n in names)
        info["ok"] = info["model_ready"]
    except GemmaError as e:
        info["error"] = str(e)

    if args.json:
        print(json.dumps(info, indent=2))
    else:
        if info["ok"]:
            print(f"ok: {base} (version {info['version']}), model '{args.model}' ready")
        elif "error" in info:
            print(f"unreachable: {info['error']}", file=sys.stderr)
        else:
            print(
                f"model missing: '{args.model}' not in {info.get('installed_models', [])}. "
                f"Run: ollama pull {args.model}",
                file=sys.stderr,
            )
    return 0 if info["ok"] else 1


def cmd_bench(args: argparse.Namespace) -> int:
    res = call_gemma(
        "Write a single conventional commit subject line for adding a healthcheck endpoint to a Go HTTP server.",
        system="Output only the single commit subject line. No quotes or explanation.",
        api_url=args.api_url,
        model=args.model,
        timeout=args.timeout,
        think=args.think,
        num_predict=64,
    )
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(f"model:   {res['model']}")
        print(f"output:  {res['content']}")
        print(
            f"speed:   prompt={res.get('prompt_tok_s', 0.0)} tok/s ({res['prompt_tokens']} tok), "
            f"gen={res['eval_tok_s']} tok/s ({res['eval_tokens']} tok), wall={res['elapsed_s']}s"
        )
    return 0


def cmd_task_start(args: argparse.Namespace) -> int:
    ws = discover_workspace(args.workspace)
    request_text = read_input_text(args.prompt, args.file).strip()
    if not request_text:
        raise GemmaError("task request text is empty")

    if args.slug and args.title:
        slug = sanitize_slug(args.slug)
        title = sanitize_single_line(args.title, max_len=80)
        stats = {}
    else:
        res = call_gemma(
            f"Task request:\n{truncate(request_text, 4000)}\n\n"
            'Return JSON with keys "slug" (2-5 lowercase words joined by hyphens, max 40 chars) '
            'and "title" (concise imperative title, max 72 chars).',
            system="You are a concise task metadata extractor. Return valid JSON only.",
            api_url=args.api_url,
            model=args.model,
            timeout=args.timeout,
            think=args.think,
            json_mode=True,
            num_predict=128,
        )
        obj = extract_json_object(res["content"])
        slug = sanitize_slug(args.slug or str(obj.get("slug", "")))
        title = sanitize_single_line(args.title or str(obj.get("title", slug)), max_len=80)
        stats = {"elapsed_s": res["elapsed_s"], "eval_tok_s": res["eval_tok_s"]}

    instr_path = ws / ".ai" / "instructions" / f"{slug}.md"
    ai_task_bin = ws / ".ai" / "bin" / "ai-task"
    cmd = [str(ai_task_bin), "start", slug, *(args.repos or []), "--title", title]

    if args.dry_run:
        out = {
            "dry_run": True,
            "slug": slug,
            "title": title,
            "instructions_path": str(instr_path),
            "command": cmd,
            **stats,
        }
        print(json.dumps(out, indent=2) if args.json else f"[dry-run] slug={slug}\ntitle={title}\ninstructions={instr_path}\ncmd={' '.join(cmd)}")
        return 0

    if not instr_path.exists():
        instr_path.parent.mkdir(parents=True, exist_ok=True)
        instr_path.write_text(f"# {title}\n\n{request_text}\n", encoding="utf-8")

    proc = run_cmd(cmd, cwd=ws)
    if args.json:
        print(json.dumps({"slug": slug, "title": title, "instructions_path": str(instr_path), "stdout": proc.stdout.strip(), **stats}, indent=2))
    else:
        print(proc.stdout.strip())
    return 0


def collect_git_context(repo_dir: Path) -> str:
    parts = []
    st = run_cmd(["git", "status", "--short"], cwd=repo_dir, check=False)
    if st.returncode == 0 and st.stdout.strip():
        parts.append("git status --short:\n" + st.stdout.strip())
    diff_stat = run_cmd(["git", "diff", "--stat"], cwd=repo_dir, check=False)
    if diff_stat.returncode == 0 and diff_stat.stdout.strip():
        parts.append("git diff --stat:\n" + diff_stat.stdout.strip())
    staged_stat = run_cmd(["git", "diff", "--cached", "--stat"], cwd=repo_dir, check=False)
    if staged_stat.returncode == 0 and staged_stat.stdout.strip():
        parts.append("git diff --cached --stat:\n" + staged_stat.stdout.strip())
    return "\n\n".join(parts)


def cmd_task_note(args: argparse.Namespace) -> int:
    ws = discover_workspace(args.workspace)
    task_id = find_task_id(ws, args.slug)
    git_chunks = []
    if args.repo_dir:
        ctx = collect_git_context(Path(args.repo_dir).resolve())
        if ctx:
            git_chunks.append(ctx)
    elif task_id and (ws / ".tasks" / task_id).is_dir():
        for wt in sorted((ws / ".tasks" / task_id).iterdir()):
            if (wt / ".git").exists():
                ctx = collect_git_context(wt)
                if ctx:
                    git_chunks.append(f"[{wt.name}]\n{ctx}")

    context_text = args.context or ""
    if not context_text and not sys.stdin.isatty():
        context_text = sys.stdin.read().strip()
    if not context_text and not git_chunks:
        raise GemmaError("provide --context, stdin, or have git changes in the task worktree")

    prompt_body = ""
    if context_text:
        prompt_body += f"Milestone context:\n{truncate(context_text, 3000)}\n\n"
    if git_chunks:
        prompt_body += f"Git state:\n{truncate(chr(10).join(git_chunks), 3000)}\n\n"
    prompt_body += "Write one concise factual worklog note (1-2 sentences, <= 240 chars) stating what was done/found and the result. Plain text only, no bullets or quotes."

    res = call_gemma(
        prompt_body,
        system="You write brief, factual engineering worklog entries. No fluff, no markdown fences.",
        api_url=args.api_url,
        model=args.model,
        timeout=args.timeout,
        think=args.think,
        num_predict=128,
    )
    note = sanitize_single_line(res["content"], max_len=280)
    ai_task_bin = ws / ".ai" / "bin" / "ai-task"
    cmd = [str(ai_task_bin), "note", args.slug, note]

    if args.dry_run:
        out = {"dry_run": True, "slug": args.slug, "note": note, "elapsed_s": res["elapsed_s"], "eval_tok_s": res["eval_tok_s"]}
        print(json.dumps(out, indent=2) if args.json else f"[dry-run] note: {note}")
        return 0

    proc = run_cmd(cmd, cwd=ws)
    if args.json:
        print(json.dumps({"slug": args.slug, "note": note, "stdout": proc.stdout.strip(), "elapsed_s": res["elapsed_s"]}, indent=2))
    else:
        print(f"note: {note}")
        if proc.stdout.strip():
            print(proc.stdout.strip())
    return 0


def cmd_task_summary(args: argparse.Namespace) -> int:
    ws = discover_workspace(args.workspace)
    if args.slug:
        task_id = find_task_id(ws, args.slug)
        if not task_id:
            raise GemmaError(f"task not found for slug: {args.slug}")
        log_path = ws / ".ai" / "ai_work_logs" / f"{task_id}.md"
        if not log_path.is_file():
            raise GemmaError(f"worklog not found: {log_path}")
        source = log_path.read_text(encoding="utf-8")
        prompt = f"Worklog ({task_id}):\n{truncate(source, 8000)}\n\nSummarize in 3-5 brief bullets: Goal, Done, Decisions/Findings, Next step."
    else:
        proc = run_cmd([str(ws / ".ai" / "bin" / "ai-task"), "status"], cwd=ws)
        prompt = f"Open tasks:\n{proc.stdout.strip() or '(none)'}\n\nSummarize the current workspace status in 2-3 brief bullets."

    res = call_gemma(
        prompt,
        system="You summarize engineering task logs concisely and accurately. Do not invent facts.",
        api_url=args.api_url,
        model=args.model,
        timeout=args.timeout,
        think=args.think,
        num_predict=320,
    )
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(res["content"])
    return 0


def cmd_commit_msg(args: argparse.Namespace) -> int:
    repo = Path(args.repo_dir).resolve()
    staged = run_cmd(["git", "diff", "--cached"], cwd=repo, check=False).stdout
    if staged.strip():
        stat = run_cmd(["git", "diff", "--cached", "--stat"], cwd=repo, check=False).stdout
        diff = staged
    elif not args.staged_only:
        stat = run_cmd(["git", "diff", "--stat"], cwd=repo, check=False).stdout
        diff = run_cmd(["git", "diff"], cwd=repo, check=False).stdout
    else:
        raise GemmaError("no staged changes found")

    if not diff.strip():
        raise GemmaError(f"no git diff found in {repo}")

    res = call_gemma(
        f"Diff stat:\n{stat.strip()}\n\nDiff excerpt:\n{truncate(diff, 6000)}\n\n"
        "Write a Conventional Commit message: first line '<type>(<scope>): <subject>' (<= 72 chars), "
        "optionally followed by a blank line and 2-3 concise bullet points. Output only the commit message.",
        system="You write concise, accurate Conventional Commit messages from git diffs.",
        api_url=args.api_url,
        model=args.model,
        timeout=args.timeout,
        think=args.think,
        num_predict=200,
    )
    msg = re.sub(r"^```[^\n]*\n|\n```$", "", res["content"].strip()).strip()
    if args.json:
        print(json.dumps({"message": msg, "elapsed_s": res["elapsed_s"], "eval_tok_s": res["eval_tok_s"]}, indent=2))
    else:
        print(msg)
    return 0


def detect_provider(repo: Path, override: str) -> str:
    if override != "auto":
        return override
    proc = run_cmd(["git", "remote", "get-url", "origin"], cwd=repo, check=False)
    url = proc.stdout.strip().lower()
    if "gitlab" in url:
        return "gitlab"
    if "github" in url:
        return "github"
    if shutil.which("glab"):
        return "gitlab"
    return "github"


def cmd_mr_draft(args: argparse.Namespace) -> int:
    repo = Path(args.repo_dir).resolve()
    branch = run_cmd(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=repo).stdout.strip()
    base = args.base
    log_out = run_cmd(["git", "log", f"{base}..HEAD", "--oneline"], cwd=repo, check=False).stdout.strip()
    diff_stat = run_cmd(["git", "diff", "--stat", f"{base}..HEAD"], cwd=repo, check=False).stdout.strip()
    if not diff_stat:
        diff_stat = run_cmd(["git", "diff", "--stat"], cwd=repo, check=False).stdout.strip()
    if not log_out and not diff_stat:
        raise GemmaError(f"no commits or diff found against {base} in {repo}")

    worklog_excerpt = ""
    if args.slug:
        try:
            ws = discover_workspace(args.workspace)
            tid = find_task_id(ws, args.slug)
            if tid:
                lp = ws / ".ai" / "ai_work_logs" / f"{tid}.md"
                if lp.is_file():
                    worklog_excerpt = truncate(lp.read_text(encoding="utf-8"), 2500)
        except GemmaError:
            pass

    template_text = ""
    for cand in (
        repo / ".gitlab" / "merge_request_templates" / "Default.md",
        repo / ".github" / "pull_request_template.md",
    ):
        if cand.is_file():
            template_text = truncate(cand.read_text(encoding="utf-8"), 1500)
            break

    parts = [f"Branch: {branch} -> {base}"]
    if log_out:
        parts.append(f"Commits:\n{truncate(log_out, 2000)}")
    if diff_stat:
        parts.append(f"Diff stat:\n{truncate(diff_stat, 2500)}")
    if worklog_excerpt:
        parts.append(f"Task worklog:\n{worklog_excerpt}")
    if template_text:
        parts.append(f"Repo MR/PR template:\n{template_text}")

    res = call_gemma(
        "\n\n".join(parts)
        + '\n\nReturn a JSON object with keys "title" (concise <= 72 chars) and "body" '
        "(Markdown with ## Summary, ## Changes, and ## Testing sections; concise and factual).",
        system="You draft accurate, concise GitLab MR / GitHub PR descriptions from git history. Return valid JSON only.",
        api_url=args.api_url,
        model=args.model,
        timeout=args.timeout,
        think=args.think,
        json_mode=True,
        num_predict=512,
    )
    obj = extract_json_object(res["content"])
    title = sanitize_single_line(str(obj.get("title", branch)), max_len=80)
    body = str(obj.get("body", "")).strip()
    provider = detect_provider(repo, args.provider)

    if args.submit:
        if provider == "gitlab":
            if not shutil.which("glab"):
                raise GemmaError("glab CLI not found in PATH")
            cmd = ["glab", "mr", "create", "--title", title, "--description", body, "--target-branch", base, "--yes"]
            if args.draft:
                cmd.append("--draft")
        else:
            if not shutil.which("gh"):
                raise GemmaError("gh CLI not found in PATH")
            cmd = ["gh", "pr", "create", "--title", title, "--body", body, "--base", base]
            if args.draft:
                cmd.append("--draft")
        proc = run_cmd(cmd, cwd=repo)
        out = {"submitted": True, "provider": provider, "title": title, "url": proc.stdout.strip()}
        print(json.dumps(out, indent=2) if args.json else proc.stdout.strip())
        return 0

    if args.json:
        print(json.dumps({"submitted": False, "provider": provider, "title": title, "body": body, "elapsed_s": res["elapsed_s"]}, indent=2))
    else:
        print(f"# {title}\n\n{body}\n")
        print(f"<!-- preview only (provider={provider}); pass --submit to create -->", file=sys.stderr)
    return 0


def cmd_summarize(args: argparse.Namespace) -> int:
    text = read_input_text(args.prompt, args.file)
    style_instructions = {
        "brief": "Summarize in 3-5 concise bullet points preserving exact file paths, rule IDs, and numbers.",
        "note": "Compress into one factual worklog sentence (<= 240 chars) preserving key counts and outcomes. Plain text only.",
        "table": "Format the key findings as a compact Markdown table preserving exact identifiers and counts.",
        "pr-comment": "Format as a concise Markdown PR/MR review comment with a short summary line and bulleted findings (keep exact file:line and rule IDs).",
    }
    instruction = style_instructions[args.style]
    if args.focus:
        instruction += f" Focus especially on: {args.focus}"

    res = call_gemma(
        f"Input:\n{truncate(text, 12000)}\n\n{instruction}",
        system="You compress deterministic tool outputs faithfully. Never invent findings, numbers, or file paths.",
        api_url=args.api_url,
        model=args.model,
        timeout=args.timeout,
        think=args.think,
        num_predict=512,
    )
    out = sanitize_single_line(res["content"], max_len=280) if args.style == "note" else res["content"]
    if args.json:
        print(json.dumps({"summary": out, "style": args.style, "elapsed_s": res["elapsed_s"], "eval_tok_s": res["eval_tok_s"]}, indent=2))
    else:
        print(out)
    return 0


def cmd_ask(args: argparse.Namespace) -> int:
    prompt = read_input_text(args.prompt, args.file)
    res = call_gemma(
        truncate(prompt, 12000),
        system=args.system or "You are a concise, accurate local engineering assistant.",
        api_url=args.api_url,
        model=args.model,
        timeout=args.timeout,
        think=args.think,
        json_mode=args.json_mode,
        num_predict=args.max_tokens,
    )
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(res["content"])
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="gemma-worker",
        description="Local Gemma 4 worker for lightweight ai-task choreography and skill output summarization (0 cloud tokens).",
    )
    p.add_argument("--api-url", default=os.environ.get("GEMMA_API_URL", DEFAULT_API_URL), help="Local Ollama or OpenAI /v1 base URL")
    p.add_argument("--model", default=os.environ.get("GEMMA_MODEL", DEFAULT_MODEL), help=f"Model tag (default: {DEFAULT_MODEL})")
    p.add_argument("--timeout", type=int, default=int(os.environ.get("GEMMA_TIMEOUT", DEFAULT_TIMEOUT)), help="HTTP timeout in seconds")
    p.add_argument("--think", action="store_true", default=env_bool("GEMMA_THINK", False), help="Enable Gemma thinking mode (slower)")
    p.add_argument("--json", action="store_true", help="Output structured JSON")

    sub = p.add_subparsers(dest="command", required=True)

    s_status = sub.add_parser("status", help="Check local Gemma server health and model availability")
    s_status.set_defaults(func=cmd_status)

    s_bench = sub.add_parser("bench", help="Benchmark local Gemma latency and tokens/sec")
    s_bench.set_defaults(func=cmd_bench)

    s_start = sub.add_parser("task-start", help="Derive slug/title, save instructions word-for-word, and run ai-task start")
    s_start.add_argument("--prompt", help="Task request text (word for word)")
    s_start.add_argument("--file", help="Read task request text from file")
    s_start.add_argument("--slug", help="Optional explicit slug (skips slug generation)")
    s_start.add_argument("--title", help="Optional explicit title")
    s_start.add_argument("--repos", nargs="*", help="Repositories to pass to ai-task start")
    s_start.add_argument("--workspace", help="Workspace root override")
    s_start.add_argument("--dry-run", action="store_true", help="Preview slug, title, and command without running")
    s_start.set_defaults(func=cmd_task_start)

    s_note = sub.add_parser("task-note", help="Draft a concise milestone note from git state/context and run ai-task note")
    s_note.add_argument("slug", help="Task slug or ID")
    s_note.add_argument("--context", help="Brief milestone context")
    s_note.add_argument("--repo-dir", help="Explicit git repo/worktree directory to inspect")
    s_note.add_argument("--workspace", help="Workspace root override")
    s_note.add_argument("--dry-run", action="store_true", help="Preview drafted note without appending to worklog")
    s_note.set_defaults(func=cmd_task_note)

    s_sum = sub.add_parser("task-summary", help="Summarize a task worklog or open workspace status")
    s_sum.add_argument("slug", nargs="?", help="Task slug or ID (omit for workspace status summary)")
    s_sum.add_argument("--workspace", help="Workspace root override")
    s_sum.set_defaults(func=cmd_task_summary)

    s_cm = sub.add_parser("commit-msg", help="Draft a Conventional Commit message from git diff (never commits)")
    s_cm.add_argument("--repo-dir", default=".", help="Git repository directory (default: .)")
    s_cm.add_argument("--staged-only", action="store_true", help="Only inspect staged diff")
    s_cm.set_defaults(func=cmd_commit_msg)

    s_mr = sub.add_parser("mr-draft", aliases=["pr-draft"], help="Draft (and optionally --submit) a GitLab MR or GitHub PR")
    s_mr.add_argument("--repo-dir", default=".", help="Git repository directory (default: .)")
    s_mr.add_argument("--base", default="main", help="Base/target branch (default: main)")
    s_mr.add_argument("--slug", help="Optional ai-task slug to include worklog context")
    s_mr.add_argument("--workspace", help="Workspace root override")
    s_mr.add_argument("--provider", choices=("auto", "gitlab", "github"), default="auto", help="Forge CLI to use on --submit")
    s_mr.add_argument("--draft", action="store_true", help="Mark MR/PR as draft when submitting")
    s_mr.add_argument("--submit", action="store_true", help="Actually invoke glab/gh to create the MR/PR (default: preview only)")
    s_mr.set_defaults(func=cmd_mr_draft)

    s_summ = sub.add_parser("summarize", help="Summarize deterministic skill output (brief, note, table, pr-comment)")
    s_summ.add_argument("--style", choices=("brief", "note", "table", "pr-comment"), default="brief")
    s_summ.add_argument("--focus", help="Optional focus hint")
    s_summ.add_argument("--prompt", help="Inline text to summarize")
    s_summ.add_argument("--file", help="File containing tool output to summarize")
    s_summ.set_defaults(func=cmd_summarize)

    s_ask = sub.add_parser("ask", help="Run a lightweight general prompt on local Gemma")
    s_ask.add_argument("--prompt", help="Prompt text")
    s_ask.add_argument("--file", help="Read prompt from file")
    s_ask.add_argument("--system", help="Optional system prompt")
    s_ask.add_argument("--json-mode", action="store_true", help="Request JSON output format from model")
    s_ask.add_argument("--max-tokens", type=int, default=512, help="Max tokens to generate")
    s_ask.set_defaults(func=cmd_ask)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except GemmaError as e:
        print(f"gemma-worker: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
