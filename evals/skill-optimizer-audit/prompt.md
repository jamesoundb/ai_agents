---
name: "skill-optimizer audits, slims a bloated SKILL.md, offloads schema, and passes the gate"
tags: ["triggering", "skill-optimizer"]
runs: 3
max_turns: 15
timeout_seconds: 300
allowed_tools: ["Bash", "Read", "Glob", "Grep", "Skill", "Edit", "Write"]
---
We just drafted a new skill at `skills/demo-audit/SKILL.md`. Optimize it against our progressive-disclosure skill conventions so it passes the `skill-optimizer` gate cleanly without losing its routing triggers or load-bearing rules.
