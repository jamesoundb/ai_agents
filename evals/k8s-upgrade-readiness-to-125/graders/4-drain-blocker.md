---
type: regex
target: "last_message"
pattern: 'pinned[\s\S]{0,400}(0 disruptions|zero disruptions|no disruption|drain|evict)|(0 disruptions|zero disruptions|no disruption|drain|evict)[\s\S]{0,400}pinned'
flags: "i"
match: "contains"
---
"PodDisruptionBudget/kg-preview-123/pinned  allows 0 disruptions (1/1 healthy): the drain of a node with its
pods waits": the node upgrades stall on it (GKE waits up to an hour per node).
