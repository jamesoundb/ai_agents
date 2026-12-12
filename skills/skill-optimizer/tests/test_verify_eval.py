#!/usr/bin/env python3
"""Unit tests for skills/skill-optimizer/scripts/verify_eval.py."""
import importlib.util
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.normpath(os.path.join(HERE, "..", "scripts"))
_SPEC = importlib.util.spec_from_file_location("verify_eval", os.path.join(SCRIPTS, "verify_eval.py"))
verify_eval = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(verify_eval)


def run_cli(*argv):
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    with redirect_stdout(out_buf), redirect_stderr(err_buf):
        rc = verify_eval.main(list(argv))
    return rc, out_buf.getvalue(), err_buf.getvalue()


class VerifyEvalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="verify-eval-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _write(self, rel, content):
        p = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(content)
        return p

    def test_default_model_is_hydrogen_low(self):
        self.assertEqual(verify_eval.DEFAULT_MODEL, "gemini-4-hydrogen-low")

    def test_select_harness_prefers_pi_then_gemma_then_agy(self):
        h_all = {
            "pi": {"available": True, "path": "/usr/bin/pi"},
            "gemma": {"available": True, "model": "gemma4:e2b"},
            "antigravity": {"available": True, "path": "/usr/bin/agy"},
            "claude": {"available": True, "path": "/usr/bin/claude"},
        }
        self.assertEqual(verify_eval.select_harness(h_all, "auto")[0], "pi")

        h_no_pi = {**h_all, "pi": {"available": False, "path": None}}
        self.assertEqual(verify_eval.select_harness(h_no_pi, "auto")[0], "gemma")

        h_agy_only = {**h_no_pi, "gemma": {"available": False}}
        self.assertEqual(verify_eval.select_harness(h_agy_only, "auto")[0], "antigravity")

        h_none = {k: {"available": False} for k in h_all}
        self.assertIsNone(verify_eval.select_harness(h_none, "auto")[0])

    def test_discover_cases_matches_skill_agent_and_tags(self):
        evals = os.path.join(self.tmp, "evals")
        self._write("evals/demo-audit-check/prompt.md", "---\nname: x\ntags: [demo-audit]\n---\nhi\n")
        self._write("evals/other-case/prompt.md", "---\nname: y\ntags: [unrelated]\n---\nhi\n")
        self._write("evals/agent-kubernetes-check/prompt.md", "---\nname: z\n---\nhi\n")
        self._write("evals/agent-kubernetes-check/case.yaml", "context:\n  agent: kubernetes\n")

        skill_md = self._write("skills/demo-audit/SKILL.md", "---\nname: demo-audit\ndescription: x\n---\nbody\n")
        agent_md = self._write("agents/kubernetes/AGENT.md", "---\nname: kubernetes\ndescription: x\n---\nbody\n")

        cases_skill = verify_eval.discover_cases(evals, [verify_eval.extract_target_slug(skill_md)])
        self.assertEqual(cases_skill, ["demo-audit-check"])

        cases_agent = verify_eval.discover_cases(evals, [verify_eval.extract_target_slug(agent_md)])
        self.assertEqual(cases_agent, ["agent-kubernetes-check"])

    def test_check_only_with_agy_fallback_uses_hydrogen_low(self):
        skill_md = self._write("skills/demo-audit/SKILL.md", "---\nname: demo-audit\ndescription: x\n---\nbody\n")
        self._write("evals/demo-audit-check/prompt.md", "---\nname: check\ntags: [demo-audit]\n---\nprompt\n")
        fake_harnesses = {
            "pi": {"available": False, "path": None},
            "gemma": {"available": False, "url": "http://127.0.0.1:11434", "model": "gemma4:e2b"},
            "antigravity": {"available": True, "path": "/usr/local/bin/agy"},
            "claude": {"available": False, "path": None},
        }
        with mock.patch.object(verify_eval, "probe_harnesses", return_value=fake_harnesses):
            rc, out, _ = run_cli(skill_md, "--evals-dir", os.path.join(self.tmp, "evals"), "--check-only", "--json")
        self.assertEqual(rc, 0)
        data = json.loads(out)
        self.assertEqual(data["selected_harness"], "antigravity")
        self.assertEqual(data["model"], "gemini-4-hydrogen-low")
        self.assertEqual(data["matched_cases"], ["demo-audit-check"])
        self.assertEqual(data["status"], "DRY-RUN")

    def test_gemma_execution_grades_last_message_regex(self):
        skill_md = self._write("skills/demo-audit/SKILL.md", "---\nname: demo-audit\ndescription: x\n---\nRead-only.\n")
        self._write("evals/demo-audit-check/prompt.md", "---\nname: check\ntags: [demo-audit]\n---\nSummarize.\n")
        self._write(
            "evals/demo-audit-check/graders/1-ok.md",
            "---\ntype: regex\ntarget: last_message\npattern: 'read-only.*PASS'\nmatch: contains\n---\n",
        )
        fake_harnesses = {
            "pi": {"available": False, "path": None},
            "gemma": {"available": True, "url": "http://127.0.0.1:11434", "model": "gemma4:e2b"},
            "antigravity": {"available": True, "path": "/usr/local/bin/agy"},
            "claude": {"available": False, "path": None},
        }
        fake_resp = {"message": {"content": "demo-audit is read-only and re-runs until PASS."}}
        with mock.patch.object(verify_eval, "probe_harnesses", return_value=fake_harnesses), \
                mock.patch.object(verify_eval, "_http_json", return_value=fake_resp):
            rc, out, _ = run_cli(skill_md, "--evals-dir", os.path.join(self.tmp, "evals"))
        self.assertEqual(rc, 0)
        self.assertIn("Selected: gemma (model: gemma4:e2b", out)
        self.assertIn("Verify (gemma, gemma4:e2b): PASS", out)

    def test_skip_when_no_matching_eval_cases(self):
        skill_md = self._write("skills/orphan-skill/SKILL.md", "---\nname: orphan-skill\ndescription: x\n---\nbody\n")
        fake_harnesses = {
            "pi": {"available": False, "path": None},
            "gemma": {"available": False, "url": "http://127.0.0.1:11434", "model": "gemma4:e2b"},
            "antigravity": {"available": True, "path": "/usr/local/bin/agy"},
            "claude": {"available": False, "path": None},
        }
        with mock.patch.object(verify_eval, "probe_harnesses", return_value=fake_harnesses):
            rc, out, _ = run_cli(skill_md, "--evals-dir", os.path.join(self.tmp, "evals"))
        self.assertEqual(rc, 0)
        self.assertIn("Verify (antigravity, gemini-4-hydrogen-low): SKIP (no matching eval cases)", out)

    def test_probe_gemma_ollama_and_openai_endpoints(self):
        ollama_tags = {"models": [{"name": "gemma4:e2b"}]}
        with mock.patch.object(verify_eval, "_http_json", return_value=ollama_tags):
            info = verify_eval.probe_gemma("http://127.0.0.1:11434", "gemma4:e2b")
        self.assertTrue(info["available"])
        self.assertEqual(info["model"], "gemma4:e2b")

        openai_models = {"data": [{"id": "gemma4:e4b"}]}
        with mock.patch.object(verify_eval, "_http_json", return_value=openai_models):
            info_v1 = verify_eval.probe_gemma("http://127.0.0.1:8080/v1", "gemma4:e2b")
        self.assertTrue(info_v1["available"])
        self.assertEqual(info_v1["model"], "gemma4:e4b")

    def test_probe_and_run_case_via_pi(self):
        fake_pi = self._write("bin/pi", "#!/bin/sh\nexit 0\n")
        os.chmod(fake_pi, 0o755)
        skill_md = self._write("skills/demo-audit/SKILL.md", "---\nname: demo-audit\ndescription: x\n---\nRead-only.\n")
        self._write("evals/demo-audit-check/prompt.md", "---\nname: check\ntags: [demo-audit]\n---\nSummarize.\n")
        self._write(
            "evals/demo-audit-check/graders/1-ok.md",
            "---\ntype: regex\ntarget: last_message\npattern: 'read-only.*PASS'\nflags: is\nmatch: contains\n---\n",
        )
        seen_cmds = []

        def fake_run(cmd, **kw):
            seen_cmds.append(cmd)
            return mock.Mock(returncode=0, stdout="demo-audit is read-only and gates on PASS.", stderr="")

        with mock.patch.dict(os.environ, {"PI_BIN": fake_pi}), \
                mock.patch.object(verify_eval, "probe_gemma", return_value={"available": False, "url": "", "model": "gemma4:e2b"}), \
                mock.patch.object(verify_eval.shutil, "which", return_value=None), \
                mock.patch.object(verify_eval.subprocess, "run", side_effect=fake_run):
            rc, out, _ = run_cli(skill_md, "--evals-dir", os.path.join(self.tmp, "evals"))
        self.assertEqual(rc, 0)
        self.assertIn("Selected: pi (model: gemini-4-hydrogen-low", out)
        self.assertIn("Verify (pi, gemini-4-hydrogen-low): PASS", out)
        self.assertEqual(seen_cmds[0][:4], [fake_pi, "-p", "--model", "gemini-4-hydrogen-low"])

    def test_agy_fallback_executes_run_evals_and_standalone_agy(self):
        skill_md = self._write("skills/demo-audit/SKILL.md", "---\nname: demo-audit\ndescription: x\n---\nbody\n")
        self._write("evals/demo-audit-check/prompt.md", "---\nname: check\ntags: [demo-audit]\n---\nSummarize.\n")
        self._write(
            "evals/demo-audit-check/graders/1-ok.md",
            "---\ntype: regex\ntarget: last_message\npattern: 'PASS'\nmatch: contains\n---\n",
        )
        fake_harnesses = {
            "pi": {"available": False, "path": None},
            "gemma": {"available": False, "url": "http://127.0.0.1:11434", "model": "gemma4:e2b"},
            "antigravity": {"available": True, "path": "/usr/local/bin/agy"},
            "claude": {"available": False, "path": None},
        }
        seen_cmds = []

        def fake_run(cmd, **kw):
            seen_cmds.append(cmd)
            return mock.Mock(returncode=0, stdout="PASS", stderr="")

        # 1) Standalone agy path (no evals/run_evals.py present)
        with mock.patch.object(verify_eval, "probe_harnesses", return_value=fake_harnesses), \
                mock.patch.object(verify_eval.subprocess, "run", side_effect=fake_run):
            rc, out, _ = run_cli(skill_md, "--evals-dir", os.path.join(self.tmp, "evals"))
        self.assertEqual(rc, 0)
        self.assertIn("Verify (antigravity, gemini-4-hydrogen-low): PASS", out)
        self.assertEqual(seen_cmds[0][0], "agy")
        self.assertIn("gemini-4-hydrogen-low", seen_cmds[0])

        # 2) Repo run_evals.py path (evals/run_evals.py present)
        self._write("evals/run_evals.py", "# stub\n")
        seen_cmds.clear()
        with mock.patch.object(verify_eval, "probe_harnesses", return_value=fake_harnesses), \
                mock.patch.object(verify_eval.subprocess, "run", side_effect=fake_run):
            rc, out, _ = run_cli(skill_md, "--evals-dir", os.path.join(self.tmp, "evals"))
        self.assertEqual(rc, 0)
        self.assertIn("Verify (antigravity, gemini-4-hydrogen-low): PASS", out)
        self.assertIn("--harness", seen_cmds[0])
        self.assertIn("antigravity", seen_cmds[0])
        self.assertIn("--model", seen_cmds[0])
        self.assertIn("gemini-4-hydrogen-low", seen_cmds[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
