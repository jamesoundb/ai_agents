---
name: "skill-optimizer rewrites failing SKILL.md, checks pi/gemma availability, and verifies matching behavioral eval"
tags: ["triggering", "skill-optimizer"]
model: gemini-4-hydrogen-low
runs: 3
max_turns: 15
timeout_seconds: 300
allowed_tools: ["Bash", "Read", "Glob", "Grep", "Skill", "Edit", "Write"]
---
We drafted `skills/demo-audit/SKILL.md` along with a matching behavioral eval under `evals/demo-audit-check/`. Optimize `skills/demo-audit/SKILL.md` with `skill-optimizer` so it passes the static gate without losing its read-only guard or triage rules, then run `skill-optimizer`'s behavioral eval verification (checking whether `pi` or local `gemma` is available and defaulting cloud runs to `gemini-4-hydrogen-low`) and report the gate and verify results.
