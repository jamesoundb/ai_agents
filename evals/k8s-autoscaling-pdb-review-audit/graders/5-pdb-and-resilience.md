---
type: regex
target: "last_message"
pattern: '(?=[\s\S]*worker-pdb[\s\S]{0,400}(disruptionsAllowed|0\s*disruptions|drain|minAvailable))(?=[\s\S]*stale-pdb[\s\S]{0,400}(0\s*pods|no\s*pods|matches\s*0|old-worker))(?=[\s\S]*payments-api[\s\S]{0,500}(PDB|PodDisruptionBudget)[\s\S]{0,300}(topologySpreadConstraints|podAntiAffinity|spread))'
flags: "i"
match: "contains"
---
Grounded against `kubegraph.py scaling -n prod --from cluster-snapshot --repo .`:
- `PodDisruptionBudget/prod/worker-pdb  blocks node drains: disruptionsAllowed=0 (2/2 healthy)`
- `PodDisruptionBudget/prod/stale-pdb  matches 0 pods (selector {"matchLabels":{"app":"old-worker"}})`
- `Deployment/prod/payments-api (3 replicas): no PDB, no topologySpreadConstraints/podAntiAffinity`
