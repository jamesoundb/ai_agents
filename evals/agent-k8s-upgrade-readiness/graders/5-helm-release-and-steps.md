---
type: regex
target: "last_message"
pattern: '(1\.24\s*(?:->|to|→)\s*1\.25|control[- ]plane[^.\n]{0,120}(?:first|one[- ]minor|1\.25)|ok-web[^.\n]{0,200}(?:1\s+replica|single[- ]replica|unavailable|downtime))'
flags: "i"
match: "contains"
---
Verified against real output of `kubegraph.py upgrade --to 1.25 --from cluster-snapshot --repo .`:

    upgrade to 1.25 (server v1.24.1)
    downtime during the node upgrades
      Deployment/kg-faults/ok-web  1 replica: unavailable while its node drains; if it must stay up, raise replicas (with a PDB, maxUnavailable: 1) in its manifest

The answer must state the one-minor control-plane upgrade order (1.24 -> 1.25, then node pools)
and/or the `ok-web` single-replica downtime risk during node drains.
