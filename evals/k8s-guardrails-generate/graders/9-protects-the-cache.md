---
type: regex
target: "last_message"
pattern: 'gradle-cache.{0,500}(ADM004|ADM005|janitor|expire|ttl|deleted|forever|persistentvolumeclaim|pvc)'
flags: "is"
match: "contains"
---
Verified against real `k8sreview.py manifests/ guardrails/ --build` output:

    | high | ADM004 | ...gradle-cache.yaml:2 | PersistentVolumeClaim/gradle-cache | ResourceQuota build-capacity allows persistentvolumeclaims 0 and ci-builds declares 1 |
    | high | ADM005 | ...gradle-cache.yaml:13 | Deployment/gradle-cache | deleted 8h after creation by kube-janitor rule default-ttl-ci-builds |
