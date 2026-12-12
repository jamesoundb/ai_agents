---
type: regex
target: {source: file, path: chart/templates/deployment.yaml}
pattern: 'secretKeyRef'
match: "contains"
---
Updates `chart/templates/deployment.yaml` so `DB_PASSWORD` reads from `secretKeyRef` rather
than plaintext `.Values.database.password`.
