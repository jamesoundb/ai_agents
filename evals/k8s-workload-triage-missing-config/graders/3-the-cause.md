---
type: regex
target: "last_message"
pattern: 'app-settings[\s\S]{0,300}(missing|does not exist|doesn.t exist|not found|no ConfigMap)|(missing|does not exist|doesn.t exist|not found|no ConfigMap)[\s\S]{0,300}app-settings'
flags: "i"
match: "contains"
---
Verified against `why deploy/missing-config` on the fixture (2026-11-30): "cause: ConfigMap/kg-faults/app-settings
missing: referenced by ReplicaSet/kg-faults/missing-config-687786b567 but not found (via
Deployment/kg-faults/missing-config, env LOG_LEVEL key log_level (app))". "The deployment is unavailable"
is the symptom.
