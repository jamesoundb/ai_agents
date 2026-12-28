# Running the pipeline on your own GitLab runner

Every job in `.gitlab-ci.yml` asks for a runner tagged `$RUNNER_TAG`, which defaults to
`saas-linux-small-amd64` (gitlab.com's shared SaaS runners) so mirrors and forks work out of the
box. To run pipelines on a project runner on your own machine instead — avoiding the 400 monthly
compute minutes on gitlab.com's free plan (where running out fails every job with
`ci_quota_exceeded`) — set an **unprotected** project CI/CD variable `RUNNER_TAG` to
`ai-agents-local`.

## What the runner is

- **Scope:** a project runner for this project only (locked, so it can't be assigned to another
  project). It takes only jobs tagged `ai-agents-local`, never untagged ones.
- **Executor:** Docker. Containers are unprivileged, the host's Docker socket isn't mounted, and
  only `mirror.gcr.io/library/*` (the pinned `PYTHON_IMAGE` and `BASH32_IMAGE`) and
  `registry.gitlab.com/security-products/*` (GitLab Secret Detection and SAST) images are allowed.
- **Seccomp:** Docker's default profile for the daemon's version, plus `unshare(2)`. With it,
  `tools/ci/setup_check.sh` case 2 (an offline build under `unshare -rn`) runs as it does on shared
  runners. No capability is added: a mount namespace without a user namespace is still refused.
- **Service:** `gitlab-runner run`, as a systemd user service. A weekly timer removes the runner's
  unused cache volumes (pip and the Trivy database); the next pipeline downloads them again.
- **Token:** the runner authentication token (`glrt-...`) lives only in `~/.gitlab-runner/config.toml`
  (mode 0600, in a 0700 directory). The set-up script takes it from the API response and writes it
  there, without printing it or passing it on a command line.

## Set it up

You need Docker (your user in the `docker` group), `glab` signed in to gitlab.com as a Maintainer of
the project (`glab auth login`, in the browser), and systemd.

1. Install `gitlab-runner` into `~/.local/bin`, checking the download against GitLab's checksums:

   ```bash
   d=$(mktemp -d) && cd "$d"
   base=https://gitlab-runner-downloads.s3.amazonaws.com/latest
   curl -fsSLO "$base/release.sha256" && curl -fsSLO "$base/binaries/gitlab-runner-linux-amd64"
   grep 'binaries/gitlab-runner-linux-amd64$' release.sha256 | sed 's#binaries/##' | sha256sum -c -
   install -m 755 gitlab-runner-linux-amd64 ~/.local/bin/gitlab-runner
   ```

2. Create the runner, write its configuration and start it:

   ```bash
   python3 tools/ci/runner/setup_runner.py              # --concurrent N (default 4), --no-start
   ```

   Running it again applies changed settings and keeps the same runner. To start over, delete the
   runner in GitLab (Settings -> CI/CD -> Runners) and remove `~/.gitlab-runner/config.toml`.

3. Point the project's pipelines at the runner: in GitLab, go to **Settings -> CI/CD -> Variables**
   and add `RUNNER_TAG` = `ai-agents-local` with **Protect variable unchecked** (so feature-branch
   and MR pipelines receive it, not just `main` and tags).

4. Optional: `loginctl enable-linger` keeps the runner running after you log out.

Check it: the runner shows as online under Settings -> CI/CD -> Runners, and a job log starts with
`Running on runner-... via <your hostname>`. Logs: `journalctl --user -u gitlab-runner`.

## When the runner is offline

While `RUNNER_TAG` is set to `ai-agents-local`, jobs wait in `pending` until a runner with that tag
comes online; they don't switch over by themselves. To fall back to gitlab.com's shared runners
(this uses compute minutes), delete or override the project CI/CD variable `RUNNER_TAG`
(Settings -> CI/CD -> Variables) and retry the pipeline. Re-add `RUNNER_TAG=ai-agents-local` to go
back.

## Security notes

- The runner runs code from this project's branches on your machine. Only project members with
  Developer access or higher can push branches here. A merge request from a fork runs its pipeline
  in the fork's project, with the fork's runners, unless a maintainer starts it in this project.
  Read a fork's changes before doing that.
- Every job's container is unprivileged and has no access to the Docker daemon, but it can reach
  your network like any other container.
