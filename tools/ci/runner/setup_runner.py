#!/usr/bin/env python3
"""Set up a GitLab project runner for this repository on a developer's machine (docs/ci-runner.md).

Creates the runner through `glab api` (the new runner workflow: a runner authentication token, not
the deprecated registration token), writes gitlab-runner's config.toml, a seccomp profile for the
job containers and systemd user units, then starts the runner. Run it again to apply a changed
setting: it keeps the runner it registered the first time instead of creating another.

The token goes from the API response straight into config.toml (mode 0600, in a 0700 directory).
It is never printed, logged, passed on a command line or put in an environment variable.
"""
import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
DEFAULT_TAG = "ai-agents-local"          # project CI/CD variable RUNNER_TAG (overrides .gitlab-ci.yml default)
# Job images come from Google's Docker Hub mirror (.gitlab-ci.yml PYTHON_IMAGE, BASH32_IMAGE) and
# GitLab's official security-products registry (Secret Detection, SAST); the runner refuses any
# other image, so a branch cannot run an arbitrary image on this machine.
ALLOWED_IMAGES = ["mirror.gcr.io/library/*", "registry.gitlab.com/security-products/*"]
# Docker's own default profile, for the daemon's version: the job containers get exactly Docker's
# syscall filter plus one rule (see seccomp_profile).
MOBY_PROFILE = "https://raw.githubusercontent.com/moby/moby/v{version}/profiles/seccomp/default.json"


def die(msg):
    sys.exit(f"setup_runner: {msg}")


def run(cmd, **kw):
    """Run a command, return its stdout. Stdout is captured, so an API answer never reaches the terminal."""
    r = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if r.returncode != 0:
        # stderr only: glab's error messages carry no token, the response body (stdout) might
        die(f"{' '.join(cmd[:3])} ... failed ({r.returncode}): {r.stderr.strip()[:500]}")
    return r.stdout


def project_path():
    """jamesoundb/ai_agents, from the remote on gitlab.com (SSH or HTTPS form). The checkout may
    have others (a GitHub mirror as origin), and the pipeline runs on GitLab."""
    found = {m.group(1) for url in run(["git", "-C", ROOT, "remote", "-v"]).split()
             if (m := re.fullmatch(r"(?:https://|git@)gitlab\.com[:/](.+?)(?:\.git)?/?", url))}
    if len(found) != 1:
        die(f"{len(found)} gitlab.com projects among the remotes ({', '.join(sorted(found))}); "
            "pass --project GROUP/NAME")
    return found.pop()


def default_image():
    """The pinned PYTHON_IMAGE from .gitlab-ci.yml (every job sets an image; this is only the fallback)."""
    with open(os.path.join(ROOT, ".gitlab-ci.yml")) as f:
        m = re.search(r"^\s*PYTHON_IMAGE:\s*(\S+)", f.read(), re.M)
    if not m:
        die(".gitlab-ci.yml has no PYTHON_IMAGE")
    return m.group(1)


def seccomp_profile(base_file):
    """Docker's default seccomp profile plus unshare(2).

    tools/ci/setup_check.sh case 2 builds offline under `unshare -rn` (a user + network namespace).
    Docker's default profile allows unshare only with CAP_SYS_ADMIN, which unprivileged jobs don't
    have. Allowing unshare alone gives jobs user namespaces and nothing else: no capability is
    added, and clone / clone3 / setns keep Docker's rules. A mount namespace without a user
    namespace is still refused (EPERM), because the kernel's capability checks still apply.
    """
    if base_file:
        with open(base_file) as f:
            profile = json.load(f)
    else:
        version = run(["docker", "version", "--format", "{{.Server.Version}}"]).strip()
        url = MOBY_PROFILE.format(version=urllib.parse.quote(version, safe=""))
        if urllib.parse.urlparse(url).scheme != "https":
            die(f"unsupported URL scheme: {url}")
        # nosemgrep: bandit.B310-1 -- scheme validated to https
        with urllib.request.urlopen(url, timeout=30) as r:
            profile = json.load(r)
    if profile.get("defaultAction") != "SCMP_ACT_ERRNO" or not profile.get("syscalls"):
        die("the base seccomp profile is not Docker's default (defaultAction SCMP_ACT_ERRNO)")
    profile["syscalls"].append({
        "names": ["unshare"],
        "action": "SCMP_ACT_ALLOW",
        "comment": "ai_agents runner: user namespaces for tools/ci/setup_check.sh case 2",
    })
    return profile


def write_private(path, text, mode=0o600):
    """Write atomically, created with `mode` (never briefly world-readable)."""
    d = os.path.dirname(path)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-")
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def existing_runner(config):
    """(id, token, obtained_at) of the runner a previous run registered, or None."""
    if not os.path.exists(config):
        return None
    with open(config) as f:
        text = f.read()
    rid = re.search(r"^\s*id\s*=\s*(\d+)", text, re.M)
    tok = re.search(r'^\s*token\s*=\s*"([^"]+)"', text, re.M)
    at = re.search(r"^\s*token_obtained_at\s*=\s*(\S+)", text, re.M)
    if not (rid and tok):
        die(f"{config} exists but holds no registered runner; move it away and run again")
    return int(rid.group(1)), tok.group(1), at.group(1) if at else now()


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def create_runner(glab, project, tag, description):
    """POST /user/runners: a locked project runner that only takes jobs tagged `tag`."""
    enc = urllib.parse.quote(project, safe="")
    pid = json.loads(run([glab, "api", f"projects/{enc}"]))["id"]
    answer = json.loads(run([
        glab, "api", "-X", "POST", "user/runners",
        "-f", "runner_type=project_type", "-F", f"project_id={pid}",
        "-f", f"description={description}", "-f", f"tag_list={tag}",
        "-F", "run_untagged=false", "-F", "locked=true", "-f", "access_level=not_protected",
    ]))
    if not str(answer.get("token", "")).startswith("glrt-"):
        die("GitLab answered without a runner authentication token")
    return answer["id"], answer["token"], now()


def toml_str(s):
    return json.dumps(s)  # a JSON string is a valid TOML basic string


def config_toml(runner, name, concurrent, image, seccomp):
    rid, token, obtained = runner
    return f"""# Written by tools/ci/runner/setup_runner.py; run it again rather than editing this file.
concurrent = {concurrent}
check_interval = 0
shutdown_timeout = 30

[[runners]]
  name = {toml_str(name)}
  url = "https://gitlab.com"
  id = {rid}
  token = {toml_str(token)}
  token_obtained_at = {obtained}
  token_expires_at = 0001-01-01T00:00:00Z
  executor = "docker"
  # job requests in flight; at 1 a long poll holds back the next job (gitlab-runner warns)
  request_concurrency = {min(concurrent, 4)}
  [runners.docker]
    image = {toml_str(image)}
    privileged = false
    allowed_images = {json.dumps(ALLOWED_IMAGES)}
    allowed_services = []
    # images are pinned by digest, so a local copy is always the right one
    pull_policy = ["if-not-present"]
    security_opt = [{toml_str("seccomp=" + seccomp)}]
    volumes = ["/cache"]
    disable_cache = false
    shm_size = 0
"""


def units(binary, home):
    service = f"""[Unit]
Description=GitLab runner for ai_agents (tools/ci/runner/setup_runner.py)
After=network-online.target

[Service]
ExecStart={binary} run --config {home}/config.toml --working-directory {home}
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
"""
    # Cache volumes (pip, Trivy database) grow without bound; removing them weekly costs one slower
    # pipeline. Only volumes the runner created, and only ones no container is using.
    prune = f"""[Unit]
Description=Remove unused GitLab runner cache volumes

[Service]
Type=oneshot
ExecStart={shutil.which("docker") or "/usr/bin/docker"} volume prune --all --force --filter label=com.gitlab.gitlab-runner.managed=true
"""
    timer = """[Unit]
Description=Weekly clean-up of GitLab runner cache volumes

[Timer]
OnCalendar=weekly
Persistent=true

[Install]
WantedBy=timers.target
"""
    return {"gitlab-runner.service": service, "gitlab-runner-prune.service": prune,
            "gitlab-runner-prune.timer": timer}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--project", help="GROUP/NAME on gitlab.com (default: from the origin remote)")
    ap.add_argument("--tag", default=DEFAULT_TAG, help=f"runner tag the jobs ask for (default {DEFAULT_TAG})")
    ap.add_argument("--concurrent", type=int, default=4, help="jobs at once (default 4)")
    ap.add_argument("--home", default=os.path.expanduser("~/.gitlab-runner"), help="config directory")
    ap.add_argument("--runner-bin", default=shutil.which("gitlab-runner"), help="gitlab-runner binary")
    ap.add_argument("--glab", default=shutil.which("glab") or os.path.expanduser("~/.local/bin/glab"))
    ap.add_argument("--seccomp-base", help="Docker's default seccomp profile as a file (default: download it)")
    ap.add_argument("--no-start", action="store_true", help="write the files, don't start the service")
    a = ap.parse_args()

    if not a.runner_bin or not os.access(a.runner_bin, os.X_OK):
        die("gitlab-runner is not installed; see docs/ci-runner.md, or pass --runner-bin")
    home = os.path.abspath(a.home)
    os.makedirs(home, mode=0o700, exist_ok=True)
    os.chmod(home, 0o700)
    config = os.path.join(home, "config.toml")
    seccomp = os.path.join(home, "seccomp-userns.json")
    project = a.project or project_path()

    write_private(seccomp, json.dumps(seccomp_profile(a.seccomp_base), indent=1) + "\n", 0o644)
    runner = existing_runner(config)
    if runner:
        print(f"setup_runner: keeping runner {runner[0]} from {config}")
    else:
        runner = create_runner(a.glab, project, a.tag, f"{project} on {socket.gethostname()}")
        print(f"setup_runner: created runner {runner[0]} for {project}, tag {a.tag}")
    write_private(config, config_toml(runner, f"{project} on {socket.gethostname()}",
                                      a.concurrent, default_image(), seccomp))

    unit_dir = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"),
                            "systemd", "user")
    os.makedirs(unit_dir, exist_ok=True)
    for name, text in units(os.path.abspath(a.runner_bin), home).items():
        write_private(os.path.join(unit_dir, name), text, 0o644)
    print(f"setup_runner: wrote {config}, {seccomp} and the units in {unit_dir}")
    if a.no_start:
        return
    run(["systemctl", "--user", "daemon-reload"])
    run(["systemctl", "--user", "enable", "--now", "gitlab-runner.service", "gitlab-runner-prune.timer"])
    run(["systemctl", "--user", "restart", "gitlab-runner.service"])  # picks up a changed config
    print("setup_runner: gitlab-runner.service is running (journalctl --user -u gitlab-runner)")
    linger = subprocess.run(["loginctl", "show-user", os.environ.get("USER", ""), "-p", "Linger"],
                            capture_output=True, text=True).stdout.strip()
    if linger == "Linger=no":
        print("setup_runner: the runner stops when you log out; `loginctl enable-linger` keeps it running")


if __name__ == "__main__":
    main()
