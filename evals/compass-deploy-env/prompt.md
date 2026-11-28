---
name: "Verify a test environment defined in a GitOps repository: every repository it deploys"
tags: ["triggering", "compass", "ai-task", "deploy"]
runs: 3
max_turns: 16
timeout_seconds: 540
allowed_tools: ["Bash", "Read", "Glob", "Grep", "Skill", "Edit", "Write"]
---
I need to verify our dev test environment. It's defined in gitops-env. Which repositories build what
that environment deploys? Set this workspace up with all of them so I can check it.
