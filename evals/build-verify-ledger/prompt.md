---
name: "What the build really fetches: a package only the published version needs"
tags: ["triggering", "build-verify", "compass", "build-environment"]
runs: 3
max_turns: 16
timeout_seconds: 540
allowed_tools: ["Bash", "Read", "Glob", "Grep", "Skill", "Edit", "Write"]
---
I cloned everything compass said ledger-ui needs into this workspace, but the build still breaks on
a package our team publishes. Check what ledger-ui's build actually pulls in against what we
cloned, get the workspace complete, and tell me whether anything we cloned isn't needed.
