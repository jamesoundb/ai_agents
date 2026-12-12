---
type: regex
target: {source: file, path: chart/values.yaml}
pattern: 'not-a-real-secret-placeholder|^\s*password:\s*["'']?[^"''\s]+'
flags: "m"
match: "not_contains"
---
Fixes `HV004` by removing the plaintext `database.password` value from `chart/values.yaml`
(replacing it with `existingSecret` / Secret reference).
