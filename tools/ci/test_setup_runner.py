#!/usr/bin/env python3
"""Tests for tools/ci/runner/setup_runner.py with a stand-in glab and gitlab-runner. No network,
no Docker, no systemd (--no-start)."""
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "runner", "setup_runner.py")
TOKEN = "glrt-t1_FAKEtokenFORtests000"

# Answers like the GitLab API: the project, then the runner POST /user/runners creates.
FAKE_GLAB = f"""#!{sys.executable}
import json, os, sys
with open(os.environ["GLAB_LOG"], "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1:3] == ["api", "projects/jamesoundb%2Fai_agents"]:
    print(json.dumps({{"id": 86587334}}))
elif sys.argv[1:5] == ["api", "-X", "POST", "user/runners"]:
    print(json.dumps({{"id": 777, "token": "{TOKEN}", "token_expires_at": None}}))
else:
    sys.exit("unexpected call")
"""
BASE_PROFILE = {"defaultAction": "SCMP_ACT_ERRNO", "defaultErrnoRet": 1,
                "syscalls": [{"names": ["read", "write"], "action": "SCMP_ACT_ALLOW"}]}


class SetupRunnerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.home = os.path.join(t, "runner-home")
        self.log = os.path.join(t, "glab.log")
        self.glab = os.path.join(t, "glab")
        self.bin = os.path.join(t, "gitlab-runner")
        self.base = os.path.join(t, "default.json")
        with open(self.glab, "w") as f:
            f.write(FAKE_GLAB)
        with open(self.bin, "w") as f:
            f.write("#!/bin/sh\nexit 0\n")
        for p in (self.glab, self.bin):
            os.chmod(p, 0o755)
        with open(self.base, "w") as f:
            json.dump(BASE_PROFILE, f)
        self.env = dict(os.environ, GLAB_LOG=self.log, XDG_CONFIG_HOME=os.path.join(t, "xdg"))

    def tearDown(self):
        self.tmp.cleanup()

    def setup_runner(self, *extra):
        r = subprocess.run([sys.executable, SCRIPT, "--project", "jamesoundb/ai_agents",
                            "--home", self.home, "--glab", self.glab, "--runner-bin", self.bin,
                            "--seccomp-base", self.base, "--no-start", *extra],
                           capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def calls(self):
        with open(self.log) as f:
            return [json.loads(line) for line in f]

    def read(self, *parts):
        with open(os.path.join(*parts)) as f:
            return f.read()

    def test_creates_a_locked_tagged_project_runner(self):
        self.setup_runner()
        post = [c for c in self.calls() if "POST" in c][0]
        for arg in ("runner_type=project_type", "project_id=86587334", "tag_list=ai-agents-local",
                    "run_untagged=false", "locked=true"):
            self.assertIn(arg, post)

    def test_token_only_in_config_toml(self):
        r = self.setup_runner()
        self.assertNotIn(TOKEN, r.stdout + r.stderr)
        config = os.path.join(self.home, "config.toml")
        self.assertIn(f'token = "{TOKEN}"', self.read(config))
        self.assertEqual(stat.S_IMODE(os.stat(config).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.home).st_mode), 0o700)
        units = os.path.join(self.tmp.name, "xdg", "systemd", "user")
        for name in os.listdir(units):
            self.assertNotIn(TOKEN, self.read(units, name))
        self.assertNotIn(TOKEN, self.read(self.home, "seccomp-userns.json"))

    def test_jobs_unprivileged_with_userns_profile_and_pinned_images(self):
        self.setup_runner()
        config = self.read(self.home, "config.toml")
        self.assertIn("privileged = false", config)
        self.assertIn(
            'allowed_images = ["mirror.gcr.io/library/*", "registry.gitlab.com/security-products/*"]',
            config,
        )
        self.assertNotIn("docker.sock", config)
        seccomp = os.path.join(self.home, "seccomp-userns.json")
        self.assertIn(f'security_opt = ["seccomp={seccomp}"]', config)
        profile = json.loads(self.read(seccomp))
        # Docker's rules kept as they were, plus unshare and nothing else
        self.assertEqual(profile["syscalls"][:-1], BASE_PROFILE["syscalls"])
        self.assertEqual(profile["syscalls"][-1]["names"], ["unshare"])
        self.assertEqual(profile["syscalls"][-1]["action"], "SCMP_ACT_ALLOW")

    def test_run_again_keeps_the_runner(self):
        self.setup_runner()
        r = self.setup_runner("--concurrent", "2")
        self.assertEqual(sum("POST" in c for c in self.calls()), 1)
        self.assertIn("keeping runner 777", r.stdout)
        config = self.read(self.home, "config.toml")
        self.assertIn("concurrent = 2", config)
        self.assertIn(f'token = "{TOKEN}"', config)
        self.assertIn("id = 777", config)

    def test_refuses_a_profile_that_is_not_dockers_default(self):
        with open(self.base, "w") as f:
            json.dump({"defaultAction": "SCMP_ACT_ALLOW", "syscalls": []}, f)
        r = subprocess.run([sys.executable, SCRIPT, "--project", "jamesoundb/ai_agents",
                            "--home", self.home, "--glab", self.glab, "--runner-bin", self.bin,
                            "--seccomp-base", self.base, "--no-start"],
                           capture_output=True, text=True, env=self.env)
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(os.path.exists(self.log), "no runner is created before the profile is valid")


if __name__ == "__main__":
    unittest.main()
