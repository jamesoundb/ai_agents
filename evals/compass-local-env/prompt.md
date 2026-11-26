---
name: "A local environment that won't run: the dev / Compose repositories it is missing"
tags: ["triggering", "compass", "ai-task", "local-dev"]
runs: 3
max_turns: 16
timeout_seconds: 540
allowed_tools: ["Bash", "Read", "Glob", "Grep", "Skill", "Edit", "Write"]
---
I can't get devbox running locally: the devcontainer starts, but half the services it needs aren't
there. What repositories am I missing? Set this workspace up with everything it needs to run.
