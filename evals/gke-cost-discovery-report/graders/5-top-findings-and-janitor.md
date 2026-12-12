---
type: regex
target: "last_message"
pattern: '(kube-janitor|build-agents|tc-agent-integration|tc-agent-unit)'
flags: "i"
match: "contains"
---
Verified against real `analyze.py evals/fixtures/k8s-discovery/discovery` output:

    - [high] (cluster) node pool build-agents looks like a build pool but is on-demand
    - [high] (guardrails) kube-janitor runs with --dry-run ...
    - [high] (guardrails) kube-janitor does not cover namespace test-envs ...
    - [high] (manifests) teamcity-agents/tc-agent-integration[agent] ... (~$56/month)
