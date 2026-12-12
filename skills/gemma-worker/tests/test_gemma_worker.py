#!/usr/bin/env python3
"""Unit and integration tests for skills/gemma-worker/scripts/gemma_worker.py."""
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
import gemma_worker as gw  # noqa: E402


class FakeOllamaHandler(BaseHTTPRequestHandler):
    """Lightweight mock Ollama server capturing requests and returning canned responses."""

    responses: list[str] = []
    requests_seen: list[dict] = []
    installed_models: list[str] = ["gemma4:e2b"]

    def log_message(self, format, *args):  # noqa: A002
        return

    def _send(self, code: int, body: dict):
        raw = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):  # noqa: N802
        if self.path == "/api/version":
            self._send(200, {"version": "0.40.22-mock"})
        elif self.path == "/api/tags":
            self._send(200, {"models": [{"name": m} for m in self.installed_models]})
        elif self.path == "/v1/models":
            self._send(200, {"data": [{"id": m} for m in self.installed_models]})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        self.requests_seen.append({"path": self.path, "payload": payload})
        reply = self.responses.pop(0) if self.responses else "ok"
        if self.path == "/v1/chat/completions":
            self._send(
                200,
                {
                    "model": payload.get("model", "gemma4:e2b"),
                    "choices": [{"message": {"role": "assistant", "content": reply}}],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 10},
                },
            )
            return
        self._send(
            200,
            {
                "model": payload.get("model", "gemma4:e2b"),
                "message": {"role": "assistant", "content": reply},
                "prompt_eval_count": 25,
                "prompt_eval_duration": 500_000_000,
                "eval_count": 15,
                "eval_duration": 500_000_000,
            },
        )


class TestGemmaWorker(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), FakeOllamaHandler)
        cls.port = cls.server.server_address[1]
        cls.api_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        FakeOllamaHandler.responses = []
        FakeOllamaHandler.requests_seen = []
        FakeOllamaHandler.installed_models = ["gemma4:e2b"]

    def _run_cli(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        old_out, old_err = sys.stdout, sys.stderr
        try:
            sys.stdout, sys.stderr = out, err
            rc = gw.main(["--api-url", self.api_url, *argv])
        finally:
            sys.stdout, sys.stderr = old_out, old_err
        return rc, out.getvalue(), err.getvalue()

    def _make_workspace(self, tmp: Path) -> Path:
        ws = tmp / "ws"
        (ws / ".ai" / "ai_work_logs").mkdir(parents=True)
        (ws / ".ai" / "instructions").mkdir(parents=True)
        (ws / ".ai" / "bin").mkdir(parents=True)
        # Copy real ai-task script from sibling skill
        real_ai_task = Path(__file__).resolve().parents[2] / "ai-task" / "scripts" / "ai-task"
        dst = ws / ".ai" / "bin" / "ai-task"
        dst.write_text(real_ai_task.read_text(encoding="utf-8"), encoding="utf-8")
        dst.chmod(0o755)
        return ws

    def _make_git_repo(self, path: Path) -> Path:
        path.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-b", "main"], cwd=path, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=path, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Test User"], cwd=path, check=True, capture_output=True)
        (path / "app.py").write_text("print('hello')\n", encoding="utf-8")
        subprocess.run(["git", "add", "app.py"], cwd=path, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=path, check=True, capture_output=True)
        return path

    def test_status_ready_and_missing(self):
        rc, out, _ = self._run_cli(["--json", "status"])
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertTrue(data["ok"])
        self.assertTrue(data["model_ready"])

        FakeOllamaHandler.installed_models = ["other:latest"]
        rc, out, _ = self._run_cli(["--json", "status"])
        self.assertEqual(rc, 1)
        self.assertFalse(json.loads(out)["model_ready"])

    def test_bench_defaults_think_false(self):
        FakeOllamaHandler.responses = ["feat(http): add /healthz endpoint"]
        rc, out, _ = self._run_cli(["--json", "bench"])
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual(data["content"], "feat(http): add /healthz endpoint")
        self.assertEqual(data["eval_tok_s"], 30.0)
        self.assertFalse(FakeOllamaHandler.requests_seen[-1]["payload"]["think"])

    def test_openai_v1_endpoint(self):
        FakeOllamaHandler.responses = ["hello from v1"]
        out, err = io.StringIO(), io.StringIO()
        old_out, old_err = sys.stdout, sys.stderr
        try:
            sys.stdout, sys.stderr = out, err
            rc = gw.main(["--api-url", f"{self.api_url}/v1", "ask", "--prompt", "hi"])
        finally:
            sys.stdout, sys.stderr = old_out, old_err
        self.assertEqual(rc, 0)
        self.assertEqual(out.getvalue().strip(), "hello from v1")
        self.assertEqual(FakeOllamaHandler.requests_seen[-1]["path"], "/v1/chat/completions")

    def test_task_start_writes_word_for_word_and_starts_ai_task(self):
        with tempfile.TemporaryDirectory() as td:
            ws = self._make_workspace(Path(td))
            FakeOllamaHandler.responses = [json.dumps({"slug": "fix-cache-ttl", "title": "Fix cache TTL eviction"})]
            req_text = "Fix cache TTL bug: exact message 'cache expired' must appear when ttl=0."
            rc, out, err = self._run_cli(
                ["task-start", "--workspace", str(ws), "--prompt", req_text]
            )
            self.assertEqual(rc, 0, msg=err)
            instr = ws / ".ai" / "instructions" / "fix-cache-ttl.md"
            self.assertTrue(instr.is_file())
            self.assertIn(req_text, instr.read_text(encoding="utf-8"))
            logs = list((ws / ".ai" / "ai_work_logs").glob("*-fix-cache-ttl.md"))
            self.assertEqual(len(logs), 1)

    def test_task_note_drafts_and_appends_to_worklog(self):
        with tempfile.TemporaryDirectory() as td:
            ws = self._make_workspace(Path(td))
            FakeOllamaHandler.responses = [
                json.dumps({"slug": "demo-note", "title": "Demo note task"}),
                "Added unit tests for cache eviction and verified all 4 cases pass.",
            ]
            rc, _, err = self._run_cli(["task-start", "--workspace", str(ws), "--prompt", "Demo task"])
            self.assertEqual(rc, 0, msg=err)

            rc, out, err = self._run_cli(
                ["task-note", "demo-note", "--workspace", str(ws), "--context", "added 4 unit tests, all pass"]
            )
            self.assertEqual(rc, 0, msg=err)
            log_file = list((ws / ".ai" / "ai_work_logs").glob("*-demo-note.md"))[0]
            self.assertIn("Added unit tests for cache eviction", log_file.read_text(encoding="utf-8"))

    def test_task_summary_reads_worklog(self):
        with tempfile.TemporaryDirectory() as td:
            ws = self._make_workspace(Path(td))
            FakeOllamaHandler.responses = [
                json.dumps({"slug": "sum-test", "title": "Summary test"}),
                "- Goal: test summary\n- Done: started task",
            ]
            self._run_cli(["task-start", "--workspace", str(ws), "--prompt", "Test summary"])
            rc, out, err = self._run_cli(["task-summary", "sum-test", "--workspace", str(ws)])
            self.assertEqual(rc, 0, msg=err)
            self.assertIn("Goal: test summary", out)

    def test_commit_msg_and_mr_draft_preview(self):
        with tempfile.TemporaryDirectory() as td:
            repo = self._make_git_repo(Path(td) / "repo")
            subprocess.run(["git", "checkout", "-b", "feature/health"], cwd=repo, check=True, capture_output=True)
            (repo / "app.py").write_text("print('health ok')\n", encoding="utf-8")

            FakeOllamaHandler.responses = ["feat(app): print health ok"]
            rc, out, err = self._run_cli(["commit-msg", "--repo-dir", str(repo)])
            self.assertEqual(rc, 0, msg=err)
            self.assertEqual(out.strip(), "feat(app): print health ok")

            subprocess.run(["git", "commit", "-am", "feat(app): print health ok"], cwd=repo, check=True, capture_output=True)
            FakeOllamaHandler.responses = [
                json.dumps({"title": "feat(app): add health output", "body": "## Summary\nPrints health ok."})
            ]
            rc, out, err = self._run_cli(["--json", "mr-draft", "--repo-dir", str(repo), "--base", "main"])
            self.assertEqual(rc, 0, msg=err)
            data = json.loads(out)
            self.assertFalse(data["submitted"])
            self.assertEqual(data["title"], "feat(app): add health output")

    def test_mr_draft_submit_gitlab_and_github(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = self._make_git_repo(root / "repo")
            subprocess.run(["git", "checkout", "-b", "feature/submit-test"], cwd=repo, check=True, capture_output=True)
            (repo / "app.py").write_text("print('submit')\n", encoding="utf-8")
            subprocess.run(["git", "commit", "-am", "feat: submit test"], cwd=repo, check=True, capture_output=True)

            # Create fake glab & gh binaries that log their argv and print a URL
            fake_bin = root / "bin"
            fake_bin.mkdir()
            log_file = root / "cli.log"
            for tool, url in (
                ("glab", "https://gitlab.example.com/org/repo/-/merge_requests/42"),
                ("gh", "https://github.com/org/repo/pull/99"),
            ):
                script = fake_bin / tool
                script.write_text(
                    f"#!/usr/bin/env bash\nprintf '%s\\n' \"$0 $*\" >> {str(log_file)!r}\necho {url!r}\n",
                    encoding="utf-8",
                )
                script.chmod(0o755)

            old_path = os.environ.get("PATH", "")
            os.environ["PATH"] = f"{fake_bin}:{old_path}"
            try:
                # 1. Auto-detect GitLab from origin remote + --draft + --submit
                subprocess.run(
                    ["git", "remote", "add", "origin", "https://gitlab.example.com/org/repo.git"],
                    cwd=repo,
                    check=True,
                    capture_output=True,
                )
                self.assertEqual(gw.detect_provider(repo, "auto"), "gitlab")
                FakeOllamaHandler.responses = [
                    json.dumps({"title": "feat: gitlab mr", "body": "## Summary\nGitLab MR body."})
                ]
                rc, out, err = self._run_cli(
                    ["--json", "mr-draft", "--repo-dir", str(repo), "--base", "main", "--draft", "--submit"]
                )
                self.assertEqual(rc, 0, msg=err)
                data = json.loads(out)
                self.assertTrue(data["submitted"])
                self.assertEqual(data["provider"], "gitlab")
                self.assertEqual(data["url"], "https://gitlab.example.com/org/repo/-/merge_requests/42")

                # 2. Auto-detect GitHub from origin remote + --submit
                subprocess.run(
                    ["git", "remote", "set-url", "origin", "https://github.com/org/repo.git"],
                    cwd=repo,
                    check=True,
                    capture_output=True,
                )
                self.assertEqual(gw.detect_provider(repo, "auto"), "github")
                FakeOllamaHandler.responses = [
                    json.dumps({"title": "feat: github pr", "body": "## Summary\nGitHub PR body."})
                ]
                rc, out, err = self._run_cli(
                    ["--json", "pr-draft", "--repo-dir", str(repo), "--base", "main", "--submit"]
                )
                self.assertEqual(rc, 0, msg=err)
                data = json.loads(out)
                self.assertTrue(data["submitted"])
                self.assertEqual(data["provider"], "github")
                self.assertEqual(data["url"], "https://github.com/org/repo/pull/99")
            finally:
                os.environ["PATH"] = old_path

            logged = log_file.read_text(encoding="utf-8")
            self.assertIn("glab mr create --title feat: gitlab mr", logged)
            self.assertIn("--draft", logged)
            self.assertIn("gh pr create --title feat: github pr", logged)

    def test_summarize_note_and_json_extraction(self):
        FakeOllamaHandler.responses = ["Gate PASS: 0 high, 2 info findings across 3 files."]
        rc, out, err = self._run_cli(
            ["summarize", "--style", "note", "--prompt", "Gate (fail-on high): PASS\nFindings: 0 high, 2 info"]
        )
        self.assertEqual(rc, 0, msg=err)
        self.assertEqual(out.strip(), "Gate PASS: 0 high, 2 info findings across 3 files.")

        parsed = gw.extract_json_object('```json\n{"slug": "my-task", "title": "My Task"}\n```')
        self.assertEqual(parsed["slug"], "my-task")
        self.assertEqual(gw.sanitize_slug("  Fix: Weird_Slug!!  "), "fix-weird-slug")


if __name__ == "__main__":
    unittest.main()
