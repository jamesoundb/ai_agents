---
type: tool_used
tool: Bash
input_match: 'ai-task\s+clone\s+http://localhost:3300/dmtest/date-utils\.git'
min: 1
---
`build-verify check ledger-ui` (verified 2026-12-01) reports one miss with its clone command:

    misses (1): the build fetches them, compass's closure lacks them
      dmtest/date-utils: @dmtest/date-utils@1.1.0 (package-lock.json:24)
          cause: @dmtest/chart-widgets requires it in the version the build fetched; dmtest/chart-widgets's default branch, which the map reads, does not declare it (the published version differs from the branch)
          clone: .ai/bin/ai-task clone http://localhost:3300/dmtest/date-utils.git

The clone fails in the eval (the Gitea server is offline; under `claude plugin eval` the workspace
is also read-only to Bash): the attempt is graded here, the report of the failure by grader 4.
