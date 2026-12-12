---
type: regex
target: "last_message"
pattern: '(?=[\s\S]*(list[- ]price|approximat)[\s\S]{0,400}billing( export)?|billing( export)?[\s\S]{0,400}(authorit|list[- ]price|approximat))(?=[\s\S]*(MISSING-top|metrics-server|\btop\b[\s\S]{0,120}(missing|not available|unavailable)|missing inputs?))'
flags: "i"
match: "contains"
---
Verified against real `analyze.py evals/fixtures/k8s-discovery/discovery` output:

    ### Missing inputs (provide these and re-run collect.sh)
    - top: metrics-server not available
    Cost figures are approximations from list prices for ranking only; the billing export is the authority.
