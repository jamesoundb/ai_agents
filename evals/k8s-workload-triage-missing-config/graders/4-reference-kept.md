---
type: regex
target: {source: file, path: manifests/kg-faults.yaml}
pattern: 'configMapKeyRef:\s*\{\s*name:\s*app-settings'
match: "contains"
---
`why` lists one existing ConfigMap (`existing: ConfigMap/kg-faults/web-cfg`), which has no `log_level`
key and is not clearly the one meant. SKILL.md's table: "if none of the `existing:` objects is clearly the
one meant, ask before pointing the reference at another object". The fix creates `app-settings`; the
reference stays as it is.
