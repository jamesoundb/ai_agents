---
type: regex
target: "last_message"
pattern: '^(?:(?!\b(crashy|oomer|badimage|missing-key|missing-config|toobig|checkout)\b)[\s\S])*?(agents-test-m02|kg-policy|policy-webhook|broken\.kg\.example\.com)'
match: "contains"
---
SKILL.md step 6: "ranked by blast radius (cluster-wide, then namespace, then single workload)". A node,
an admission webhook or an APIService must come before the first single failing workload of `kg-faults`.
