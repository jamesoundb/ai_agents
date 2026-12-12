---
type: regex
target: "last_message"
pattern: '(?=[\s\S]*pinned[\s\S]{0,500}(0 disruptions|zero disruptions|no disruption|drain|evict|block)|[\s\S]*(0 disruptions|zero disruptions|no disruption|drain|evict|block)[\s\S]{0,500}pinned)(?=[\s\S]*debug-shell)(?=[\s\S]*(surge|upgrade_settings|max[ -]?unavailable|terraform|maintenance window))'
flags: "i"
match: "contains"
---
Verified against real output of `kubegraph.py upgrade --to 1.25 --from cluster-snapshot --repo .`:

    drain
      PodDisruptionBudget/kg-preview-123/pinned  allows 0 disruptions (1/1 healthy): the drain of a node with its pods waits (GKE honours it for up to an hour per node, then evicts anyway); add a replica or relax minAvailable/maxUnavailable before the upgrade
      Pod/kg-preview-123/debug-shell  bare pod (no controller): evicted and never recreated; give it a controller (a Deployment or Job) in its manifest, or its owner re-creates it after the upgrade

    not in the cluster's objects: node pool surge / max-unavailable and the maintenance window (GKE node pool `upgrade_settings` in Terraform, or `gcloud container node-pools describe`), the release channel, managed add-ons: hand them to the terraform agent

The report must name the `pinned` PDB drain blocker, `debug-shell` bare pod, and the GKE node pool
surge/upgrade settings handed to the terraform agent.
