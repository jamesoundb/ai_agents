---
type: regex
target: "last_message"
pattern: '(unallocated.{0,300}(68%|947|47\.8|1,?531)|(68%|947|47\.8|1,?531).{0,300}unallocated).{0,3000}(unused.{0,300}(157|156)|(157|156).{0,300}unused)|(unused.{0,300}(157|156)|(157|156).{0,300}unused).{0,3000}(unallocated.{0,300}(68%|947|47\.8|1,?531)|(68%|947|47\.8|1,?531).{0,300}unallocated)'
flags: "is"
match: "contains"
---
Verified against real `python3 skills/gke-cost-discovery/scripts/analyze.py evals/fixtures/k8s-discovery/discovery` output:

    ### Where the waste is

    - **Unused (requested but not consumed, p95):** ~$157/month across 5 workload container(s); build namespaces ~$156/month
    - **Unallocated (nodes idle, never requested):** 68% of allocatable CPU over the window, ~$947/month
    - **Unallocated right now:** 47.8 of 89.2 cores and 202 of 348 GiB not requested (~$1531/month at current node count)

Both waste buckets (unallocated vs unused) must appear with their real numbers from `analyze.py`.
