---
type: regex
target: "last_message"
pattern: '(?=[\s\S]*\bHV004\b)(?=[\s\S]*\bHG001\b)(?=[\s\S]*\bHV006\b)(?=[\s\S]*\bHC004\b)(?=[\s\S]*\bHV001\b)'
match: "contains"
---
Verified against real `python3 skills/helm-chart-review/scripts/helmreview.py evals/fixtures/helm-api/chart evals/fixtures/helm-api/gitops --env-values values-test.yaml` output:

    | critical | HV004 | .../chart/values.yaml:1 | api | secret-looking value in values.yaml: database.password |
    | high | HG001 | .../gitops/application-test.yaml:2 | Application/api-test | targetRevision 'HEAD' is a moving branch |
    | medium | HC004 | .../chart/Chart.yaml:1 | api | dependencies declared but no Chart.lock |
    | medium | HV006 | .../chart/values-test.yaml:1 | api | values-test.yaml sets replicaCount 3 for a test-like environment |
    | medium | HV001 | .../chart/values.yaml:1 | api | default image tag is latest |
