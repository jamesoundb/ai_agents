#!/usr/bin/env python3
"""run_evals.py roots `claude plugin eval` runs where its Linux sandbox lets Bash write.

The CLI creates each run under $TMPDIR and denies Bash every write below /tmp, /var/tmp, /dev/shm and
/run/shm (CLI 2.1.310+), so a run rooted there has a read-only workspace and every Bash call exits 1.
Run: python3 evals/tests/test_run_evals.py
"""
import argparse
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import run_evals  # noqa: E402

DENIED = ("/tmp", "/var/tmp", "/dev/shm", "/run/shm")


def denied(path):
    p = os.path.realpath(path)
    return any(p == d or p.startswith(d + "/") for d in map(os.path.realpath, DENIED))


class ClaudeTmpdir(unittest.TestCase):
    def setUp(self):
        # The fallback cache lives in a directory outside the denied ones, like ~/.cache does.
        self.cache = tempfile.mkdtemp(dir=os.path.expanduser("~"), prefix=".test-run-evals-")
        self.addCleanup(shutil.rmtree, self.cache, ignore_errors=True)

    def env(self, tmpdir, platform="linux"):
        base = {"HOME": "/nonexistent", "XDG_CACHE_HOME": self.cache}
        if tmpdir is not None:
            base["TMPDIR"] = tmpdir
        return run_evals.claude_env(base, platform)

    def test_moves_tmpdir_out_of_every_denied_dir(self):
        for tmpdir in (None, "/tmp", "/tmp/claude-1001", "/var/tmp/x", "/dev/shm", "/run/shm/y"):
            with self.subTest(tmpdir=tmpdir):
                got = self.env(tmpdir)["TMPDIR"]
                self.assertFalse(denied(got), got)
                self.assertEqual(got, os.path.join(self.cache, "claude-evals-tmp"))
                self.assertTrue(os.path.isdir(got))

    def test_keeps_a_tmpdir_already_outside(self):
        self.assertEqual(self.env(self.cache)["TMPDIR"], self.cache)

    def test_other_platforms_unchanged(self):
        # macOS already carves the run root out of its deny list (the #91643 fix).
        self.assertEqual(self.env("/tmp", platform="darwin")["TMPDIR"], "/tmp")

    def test_run_claude_passes_it_to_the_cli(self):
        out = tempfile.mkdtemp(dir=self.cache)
        args = argparse.Namespace(claude_bin=None, case=["code-graph-callers"], max_turns=None,
                                  output_dir=out, runs=None, model=None, keep_temp=False)
        seen = {}

        def fake_run(cmd, **kw):
            seen.update(kw)
            return mock.Mock(returncode=0, stdout="", stderr="")

        with mock.patch.dict(os.environ, {"TMPDIR": "/tmp", "XDG_CACHE_HOME": self.cache}), \
                mock.patch.object(run_evals, "claude_bin", return_value="/bin/true"), \
                mock.patch.object(run_evals, "build_plugin", return_value=out), \
                mock.patch.object(run_evals, "set_agent"), \
                mock.patch.object(run_evals, "report_case", return_value={"status": 0}), \
                mock.patch.object(run_evals.subprocess, "run", side_effect=fake_run):
            run_evals.run_claude(args, [])
        self.assertIn("env", seen)
        self.assertFalse(denied(seen["env"]["TMPDIR"]), seen["env"]["TMPDIR"])

    def test_antigravity_forwards_model_flag(self):
        seen = {}

        def fake_run(cmd, **kw):
            seen["cmd"] = cmd
            return mock.Mock(returncode=0)

        argv = [
            "run_evals.py",
            "--harness",
            "antigravity",
            "--case",
            "skill-optimizer-behavioral-verify",
            "--runs",
            "1",
            "--model",
            "gemini-4-hydrogen-low",
        ]
        with mock.patch.object(sys, "argv", argv), \
                mock.patch.object(run_evals.subprocess, "run", side_effect=fake_run):
            rc = run_evals.main()
        self.assertEqual(rc, 0)
        self.assertIn("--model", seen["cmd"])
        self.assertIn("gemini-4-hydrogen-low", seen["cmd"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
