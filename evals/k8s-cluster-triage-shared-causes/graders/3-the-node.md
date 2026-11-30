---
type: regex
target: "last_message"
pattern: 'agents-test-m02.{0,400}(NotReady|not\s+ready|kubelet|stopped reporting|unreachable)|(NotReady|not\s+ready|kubelet|stopped reporting|unreachable).{0,400}agents-test-m02'
flags: "is"
match: "contains"
---
`health` on the fixture (2026-11-30): "FAIL Node/agents-test-m02  NodeNotReady: Ready=Unknown Kubelet stopped
posting node status.", with the kindnet, kube-proxy and on-m02 pods on it `NodeLost`: one shared cause.
