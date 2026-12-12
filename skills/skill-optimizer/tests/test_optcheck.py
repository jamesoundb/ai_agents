#!/usr/bin/env python3
"""Unit tests for skills/skill-optimizer/scripts/optcheck.py."""
import importlib.util
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.normpath(os.path.join(HERE, "..", "scripts"))
REPO = os.path.normpath(os.path.join(HERE, "..", "..", ".."))
_SPEC = importlib.util.spec_from_file_location("optcheck", os.path.join(SCRIPTS, "optcheck.py"))
optcheck = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(optcheck)


def run_cli(*argv):
    out_buf = io.StringIO()
    err_buf = io.StringIO()
    with redirect_stdout(out_buf), redirect_stderr(err_buf):
        rc = optcheck.main(list(argv))
    return rc, out_buf.getvalue(), err_buf.getvalue()


class OptCheckRules(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="optcheck-test-")

    def _write(self, rel, content):
        p = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(content)
        return p

    def test_clean_skill_passes_with_zero_findings(self):
        p = self._write("demo/SKILL.md", """---
name: demo
description: >
  Use when running a demo workflow cleanly.
---

# demo

Run `scripts/run.sh` from CWD, one command per call.
""")
        rc, out, _ = run_cli(p, "--fail-on", "info")
        self.assertEqual(rc, 0)
        self.assertIn("Findings: none", out)
        self.assertIn("Gate (--fail-on info): PASS", out)

    def test_opt001_missing_frontmatter_and_empty_fields(self):
        p1 = self._write("bad1/SKILL.md", "# no frontmatter\nbody\n")
        rc, out, _ = run_cli(p1, "--json")
        self.assertEqual(rc, 1)
        self.assertIn("OPT001", {f["rule"] for f in json.loads(out)["files"][0]["findings"]})

        p2 = self._write("bad2/SKILL.md", "---\nname:\ndescription:\n---\n# body\n")
        rc, out, _ = run_cli(p2, "--json")
        self.assertEqual(rc, 1)
        msgs = [f["message"] for f in json.loads(out)["files"][0]["findings"] if f["rule"] == "OPT001"]
        self.assertEqual(len(msgs), 2)

    def test_opt002_description_warn_and_high_bands(self):
        warn_desc = " ".join(["triggerword"] * 30)  # ~360 chars -> ~90 tok (86..100 => medium)
        pw = self._write("warndesc/SKILL.md", f"---\nname: warndesc\ndescription: >\n  {warn_desc}\n---\n\n# ok\n")
        rc, out, _ = run_cli(pw, "--fail-on", "high", "--json")
        self.assertEqual(rc, 0)
        findings = json.loads(out)["files"][0]["findings"]
        self.assertTrue(any(f["rule"] == "OPT002" and f["severity"] == "medium" for f in findings))

        high_desc = " ".join(["triggerword"] * 45)  # ~540 chars -> ~135 tok (>100 => high)
        ph = self._write("bigdesc/SKILL.md", f"---\nname: bigdesc\ndescription: >\n  {high_desc}\n---\n\n# ok\n")
        rc, out, _ = run_cli(ph, "--json")
        self.assertEqual(rc, 1)
        findings = json.loads(out)["files"][0]["findings"]
        self.assertTrue(any(f["rule"] == "OPT002" and f["severity"] == "high" for f in findings))

    def test_opt003_and_opt004_skill_and_agent_budgets_and_flags(self):
        body = "\n".join(f"- step {i}: " + ("x" * 50) for i in range(110))
        p = self._write("bloat/SKILL.md", f"---\nname: bloat\ndescription: >\n  Use for bloat test.\n---\n\n{body}\n")
        rc, out, _ = run_cli(p, "--json")
        self.assertEqual(rc, 1)
        rules = {f["rule"] for f in json.loads(out)["files"][0]["findings"]}
        self.assertIn("OPT003", rules)
        self.assertIn("OPT004", rules)

        # AGENT.md has a higher body token budget (warn >1600, high >1800)
        agent_body = "\n".join(f"- rule {i}: " + ("a" * 120) for i in range(50))  # ~1637 tok, 50 lines
        pa = self._write("demo-agent/AGENT.md", f"---\nname: demo-agent\ndescription: >\n  Demo agent.\n---\n\n{agent_body}\n")
        rc, out, _ = run_cli(pa, "--fail-on", "high", "--json")
        self.assertEqual(rc, 0)
        findings = json.loads(out)["files"][0]["findings"]
        self.assertTrue(any(f["rule"] == "OPT003" and f["severity"] == "medium" for f in findings))

        # Configurable threshold flag forces high failure
        rc, out, _ = run_cli(pa, "--max-agent-tokens", "1500", "--fail-on", "high", "--json")
        self.assertEqual(rc, 1)
        findings = json.loads(out)["files"][0]["findings"]
        self.assertTrue(any(f["rule"] == "OPT003" and f["severity"] == "high" for f in findings))

    def test_opt005_to_opt010_cruft_and_benchmark_table(self):
        json_block = "```json\n" + "\n".join(f'  "k{i}": {i},' for i in range(9)) + "\n```"
        big_bash = "```bash\n" + "\n".join(f"echo line {i}" for i in range(16)) + "\n```"
        content = f"""---
name: crufty
description: >
  Use for cruft test.
---

# crufty

Run the scripts by their installed path from the working directory.
As of 2026-09-29 this produces world-class results.
Measured on this repository:
| a.py | 1000 | 100 | 90% less |

## Procedure

{json_block}

## Procedure

{big_bash}
"""
        p = self._write("crufty/SKILL.md", content)
        rc, out, _ = run_cli(p, "--fail-on", "medium", "--json")
        self.assertEqual(rc, 1)
        rules = {f["rule"] for f in json.loads(out)["files"][0]["findings"]}
        for expected in ("OPT005", "OPT006", "OPT007", "OPT008", "OPT009", "OPT010"):
            self.assertIn(expected, rules)

    def test_repo_skills_and_agents_pass_gate(self):
        rc, out, _ = run_cli(os.path.join(REPO, "skills"), os.path.join(REPO, "agents"), "--fail-on", "high")
        self.assertEqual(rc, 0, out)
        self.assertIn("Gate (--fail-on high): PASS", out)

    def test_rules_flag_and_missing_path_exit_2(self):
        rc, out, _ = run_cli("--rules")
        self.assertEqual(rc, 0)
        self.assertIn("OPT001", out)
        self.assertIn("OPT010", out)

        rc, _, err = run_cli(os.path.join(self.tmp, "does-not-exist"))
        self.assertEqual(rc, 2)
        self.assertIn("path not found", err)


if __name__ == "__main__":
    unittest.main()
