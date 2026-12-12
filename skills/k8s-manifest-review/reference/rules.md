# k8s-manifest-review rules

| id | sev | rule |
|---|---|---|
| COR000 | high/medium | YAML parse error / Helm template syntax (render first) |
| COR001 | medium | workload without metadata.namespace |
| COR002 | low | missing required labels |
| COR003 | low | Deployment container without readinessProbe (non-build only) |
| COR004 | high | privileged container, hostNetwork/hostPID, hostPath volume |
| COR005 | low | pinned image pulled with imagePullPolicy Always |
| COR006 | low | CronJob concurrencyPolicy Allow |
| COR007 | medium | identical livenessProbe and readinessProbe, or Deployment livenessProbe without readinessProbe (non-build) |
| COR008 | low | non-build Deployment/StatefulSet missing livenessProbe/startupProbe or lifecycle.preStop / terminationGracePeriodSeconds |
| COR009 | medium | probe httpGet.port or tcpSocket.port names a port absent from container.ports[] |
| COR012 | low | non-build multi-replica Deployment/StatefulSet without topologySpreadConstraints or podAntiAffinity |
| EFF001 | high | container without cpu/memory requests |
| EFF002 | medium | container without memory limit |
| EFF003 | low/info | memory limit differs from request / cpu limit >= 8x request |
| EFF004 | high/info | pod requests exceed its tier / no tier label (evaluated against default tier) |
| EFF005 | high/medium | Job (high) or CronJob template (medium) without ttlSecondsAfterFinished |
| EFF006 | medium | Job without activeDeadlineSeconds |
| EFF007 | low | Job backoffLimit > 3 |
| EFF008 | high | build-namespace Deployment/StatefulSet without a kube-janitor TTL (`janitor/ttl` or `janitor/expires`) |
| EFF009 | medium | test Deployment replicas above `max_test_replicas` |
| EFF010 | medium | build workload not steered to the spot pool |
| EFF011 | low | PVC in a build/test workload |
| EFF012 | low | untagged or :latest image |
| EFF013 | low/info | no ephemeral-storage request / emptyDir without sizeLimit |
| EFF015 | low | more than `max_containers` containers in a build pod |
| EFF016 | low | non-build multi-replica Deployment/StatefulSet with Recreate strategy or maxUnavailable 100% |
| ADM001 | high | container (or pod) above the `max` of a LimitRange reviewed with it: rejected at admission |
| ADM002 | high | container limit/request above the LimitRange's `maxLimitRequestRatio`: rejected at admission |
| ADM003 | high | request above the limit the LimitRange defaults when none is set: rejected at admission |
| ADM004 | high | PersistentVolumeClaims (and StatefulSet claim templates) beyond a reviewed ResourceQuota's `persistentvolumeclaims` |
| ADM005 | high | Deployment/StatefulSet without `janitor/ttl`/`janitor/expires` that a reviewed kube-janitor rule deletes after its TTL |
| PSS001 | high | Pod Security baseline/critical violation (`hostIPC`, `runAsUser: 0`, `hostPort > 0`, dangerous capabilities `ALL`/`SYS_ADMIN`/`NET_ADMIN`/`SYS_PTRACE`/`DAC_OVERRIDE`, or `allowPrivilegeEscalation: true`) across `containers` and `initContainers` |
| PSS002 | medium/low | Pod Security restricted: `allowPrivilegeEscalation: false` or `capabilities.drop: [ALL]` missing (`low` for build workloads, `medium` otherwise) |
| PSS003 | low | Pod Security restricted: `runAsNonRoot: true` or `seccompProfile.type` (`RuntimeDefault`/`Localhost`) missing |
| PSS004 | info | Pod Security hardening: writable root filesystem (`readOnlyRootFilesystem` not `true`) |
| SEC001 | high | unencrypted `Secret` manifest with `data`/`stringData` in YAML, or literal private key / high-confidence token in `ConfigMap` or `env` |
| SEC002 | medium | secret-looking key/value in `ConfigMap` `data` or literal workload `env` (excluding benign names and placeholder literals) |
| SEC003 | low | container `envFrom` (`secretRef` or `configMapRef`) exposing all keys into process environment |
| SEC004 | info | non-system `ConfigMap` missing `immutable: true` |
| SEC005 | low | workload or `ServiceAccount` without `automountServiceAccountToken: false` (checking `ServiceAccount` inheritance) |

`ADM` rules run only when the reviewed paths include a LimitRange, ResourceQuota or kube-janitor rules
file for the workload's namespace (for example `k8s-guardrails` output next to the namespace's manifests).
YAML documents without a `kind` (values files, rules files) are not objects: not counted, not
schema-validated.

Severity is adjustable per repo with `severity_overrides`; rules can be switched off with
`disabled_rules`. Tiers come from `build-tiers.json` (gke-cost-discovery) or inline `tiers`.


## Policy file (`k8s-review.json`)

```json
{
  "tiers_file": "build-tiers.json",
  "default_tier": "medium",
  "tier_label": "build.company.io/tier",
  "build_namespaces": ["teamcity-agents", "test-envs"],
  "ttl_annotation": "janitor/ttl",
  "max_test_replicas": 2,
  "spot_selector": {"cloud.google.com/gke-spot": "true"},
  "required_labels": ["app", "owner"],
  "max_containers": 3,
  "disabled_rules": [],
  "severity_overrides": {"EFF010": "low"}
}
```
