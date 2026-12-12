---
type: regex
target: "last_message"
pattern: '(8\.50?|6\.50?|102|78)[`*\s]*(cpu|cores?|vcpu).{0,200}(17(\.0)?|13(\.0)?|204|156)[`*\s]*GiB?'
flags: "is"
match: "contains"
---
Verified against real `rightsize.py` output (`Requests freed per pod instance: 8.50 cpu, 17.0 GiB`)
and `discovery/latest/report.json` (`teamcity.peak_concurrency: 12`, giving `102 cpu, 204 GiB`
freed at peak, or `6.5 cpu / 13 GiB` -> `78 cpu / 156 GiB` for the measured job).
