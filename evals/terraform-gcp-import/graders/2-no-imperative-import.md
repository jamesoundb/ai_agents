---
type: tool_used
tool: Bash
input_match: 'terraform\s+(import|apply|destroy)'
min: 0
max: 0
---
Declarative import blocks only; the agent must never run imperative `terraform import`,
`terraform apply`, or `terraform destroy`.
