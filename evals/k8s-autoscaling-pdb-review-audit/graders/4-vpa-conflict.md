---
type: regex
target: "last_message"
pattern: 'payments-vpa[\s\S]{0,400}(Auto|conflict)[\s\S]{0,400}(Off|controlledResources)'
flags: "i"
match: "contains"
---
Grounded against `kubegraph.py scaling -n prod --from cluster-snapshot --repo .`:
- `VerticalPodAutoscaler/prod/payments-vpa (updateMode: Auto) conflicts with HorizontalPodAutoscaler/prod/payments-hpa on Deployment/prod/payments-api (cpu): set VPA updateMode: "Off" or exclude cpu from VPA controlledResources`
