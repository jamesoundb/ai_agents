# kubegraph usage reference

## Snapshot

```bash
scripts/run.sh snapshot [--context C] [-n NS ...] [--exclude RES] [--include RES] [--save DIR]
scripts/run.sh snapshot --from DIR [--db PATH]        # offline: saved `kubectl get -o json` lists
scripts/run.sh why OBJ --from DIR                     # any query on a saved snapshot, one call, nothing written
```

- One `kubectl api-resources --verbs=list -o wide`, then one `kubectl get <resource> -A -o json` per
  type, 12 in parallel (`--jobs`), each with `--request-timeout` (`--timeout`, default 30 s).
- `-n` limits namespaced types to those namespaces (cluster-scoped types are always listed). Use it on
  very large clusters or where RBAC allows only some namespaces.
- Skipped by default (duplicates or churn): `events.events.k8s.io`, `leases`, `controllerrevisions`,
  `endpoints`, `endpointslices` (Service health is derived from selectors and pod readiness), `componentstatuses`,
  `podtemplates`, `csistoragecapacities`. `--include` brings one back; `--exclude` drops one more
  (e.g. `--exclude secrets` where listing Secrets is not allowed).
- `pods.metrics.k8s.io` / `nodes.metrics.k8s.io` (metrics-server) become current usage on Pods and Nodes.
- Stored in `~/.cache/kubegraph/<context>.db` (`KUBEGRAPH_DIR`, `--db`), written atomically; where
  `~/.cache` is read-only (a Claude Code sandbox) in `$TMPDIR/kubegraph/`, else `./.kubegraph/` in the
  working directory (never bare `/tmp`, which a sandbox may give each command fresh). Every command
  resolves the same way for writing, so queries need no `--db`; `snapshot` prints the path it wrote.
  A query reads the most recently taken snapshot of the context in any of those directories (a
  sandbox can read `~/.cache/kubegraph` but not write it). Queries
  re-snapshot a live snapshot older than `--max-age` (default 300 s, `KUBEGRAPH_MAX_AGE`) with the same
  scope; `--refresh` forces it, `--no-refresh` never does. `--from` snapshots are never refreshed.
- Where nothing written persists to the next call (inside `claude plugin eval`, the workspace, `$TMPDIR`
  and `~` are read-only to Bash and `/tmp` is emptied between calls; a read-only CI job), every query
  takes `--from DIR` and builds the saved snapshot in memory for that call (about a second on a small
  cluster). A query whose own live snapshot cannot be written answers from memory too, with a note on
  stderr; `snapshot` itself then fails with the one-call form to use instead.
- `--save DIR` writes the sanitized lists, `api-resources.json` and `meta.json`: the input for `--from`,
  for sharing a cluster's state with someone who has no access, and for test fixtures.

What is stored: objects without `metadata.managedFields` and the last-applied annotation; Secrets as key names
(`dataKeys`) only (for `kubernetes.io/tls` Secrets, `tls.crt` expiry metadata `tlsMeta` is parsed in memory via
pure-Python ASN.1 DER without ever reading or storing `tls.key`); ConfigMaps keep `dataKeys` plus redacted,
size-capped text values (`cmData`, 8 KB/key, 32 KB/ConfigMap, skipping Helm releases, `kube-root-ca.crt`,
`istio-ca-root-cert`, `binaryData`, PEM certs, secret-like key names, and inline credential lines/tokens);
env values whose name looks like a credential (`pass|secret|token|key|cred|auth`) and string values
under credential keys (`password`, `token`, `apiKey`, ...) replaced by `<redacted>`; webhook/APIService
`caBundle` and CRD schemas dropped.

## Health rules

| kind | fail | warn |
|---|---|---|
| Pod | waiting reason (CrashLoopBackOff, ImagePullBackOff, CreateContainerError, CreateContainerConfigError, ...), last termination OOMKilled / exit 137 (`Killed`), Unschedulable, Evicted, Failed, Unknown, not Ready after 2 min (`ProbeFailing` when Unhealthy events exist, `startupProbe not passed` when `started: false`), ContainerCreating after 2 min (FailedMount ...) | starting (< 2 min), 3+ restarts, stuck Terminating, Unschedulable with a TriggeredScaleUp event |
| Deployment, StatefulSet, ReplicaSet | ReplicaFailure (quota, admission), ProgressDeadlineExceeded, 0 available | fewer ready than desired, rollout in progress, `RolloutStuck` (newest Revision's pods fail while older pods serve; fail once the progress deadline passed), `RolloutPartitioned` (StatefulSet `partition` holds older ordinals) |
| DaemonSet | 0 ready | fewer ready or `numberUnavailable > 0`, `RollingOut` (`updatedNumberScheduled < desired`), misscheduled |
| Job | Failed condition (BackoffLimitExceeded, DeadlineExceeded) | |
| CronJob | | `LastRunFailed` (not suspended, no active job, last run never succeeded) |
| Service | selector matches no pod (`NoPods`), no Ready pod (`NoReadyEndpoints`) | LoadBalancer without an address |
| Ingress | a backend Service missing or failing (`BackendUnavailable`) | |
| HPA | AbleToScale / ScalingActive False | at maxReplicas |
| Node | Ready not True, Memory/Disk/PID pressure, NetworkUnavailable | cordoned |
| PVC / PV | Pending (reason from ProvisioningFailed events), Lost / Failed | PV Released (disk kept and billed) |
| APIService | Available False | |
| Validating/MutatingWebhookConfiguration | backend Service missing or without endpoints, failurePolicy Fail | same with failurePolicy Ignore |
| ResourceQuota | | a resource used up |
| Namespace | | Terminating for over 5 min |
| CRD | Established / NamesAccepted False | |
| custom resources | condition Ready/Available/Healthy/Synced/... False, Degraded/Failed/Stalled True, phase Failed/Error, Argo CD health Degraded/Missing | OutOfSync, Progressing, Reconciling, observedGeneration behind generation |
| Release (Helm, from the `owner=helm` release Secrets/ConfigMaps; labels only, the payload is never read) | latest revision `failed` (`UpgradeFailed`, `InstallFailed`), `pending-*` for over 10 min (`PendingOperation`: Helm's lock) | `pending-*` under 10 min, `DeployedButFailing` (deployed, but objects it deployed fail) |
| Argo CD Application, Flux HelmRelease / Kustomization | as custom resources (health, sync, conditions) | |
| referenced object that does not exist | `missing` (unless the reference is `optional`), `missing key` for a configMapKeyRef/secretKeyRef key | |

Health is computed at snapshot time against the snapshot's own clock, so a saved snapshot answers the
same way later.

## Delivery links

- `deploys`: Release -> every object carrying `meta.helm.sh/release-name`/`-namespace` annotations.
- `manages`: Argo CD Application -> each entry of `status.resources` (an entry with health `Missing` becomes a
  `missing` node); Flux HelmRelease -> its Helm release (`releaseName`, else `[targetNamespace-]name`); Flux
  Kustomization -> each `status.inventory` entry.
- Both count as children: `why`, `tree` and `cause:` follow them, so `why Application/x` ends at the
  failing pod or missing object behind a Degraded application.

## Queries

All take `--context`, `--db`, `-n NS`, `--refresh`, `--no-refresh`, `--max-age S`, `--max-rows N`, `--all`.

- `health`: node capacity line (allocatable, requested, used), then unhealthy objects grouped under
  their top owner, cluster-scoped first, then kube-system and other system namespaces, then the rest;
  missing objects list who uses them. Caps at 40 groups (`--max-rows`).
- `why OBJ...`: the object, its owner chain, children (collapsed when identical), dependencies and
  dependents (including Services that select its pods), warning events of the object, its children and
  the PVCs it uses, then `cause:` (a missing dependency first, then the deepest failing dependency, then
  the deepest failing pod), `advice:` for that class, `immutable:` when the fix changes a field fixed at
  creation (a Pending PVC's spec, a StatefulSet's volumeClaimTemplates, a standalone Job's pod template:
  the delete-and-recreate step an operator runs, and `--dry-run=server`, since a client dry-run accepts
  it), the failing container's last 20 log lines
  (`--previous` when it restarted; `--tail N`, `--no-logs`; live snapshots only) and `next:` commands.
  For a Service whose selector matches nothing it prints the closest pod label sets.
- `why` and `show` print where the repository defines the
  object (`defined at path:line`, pods and ReplicaSets mapped to their top owner), or `not defined in this
  repository`. YAML files (block or flow `metadata`, up to 3,000 files), plus what renders them:
  - **Helm:** an object a Helm release deployed points at its chart template,
    `chart/templates/deployment.yaml:2 (template of chart kg-shop 0.1.0, Release/kg-helm/kg-cart; values:
    chart/values.yaml)`: the release's own record names the template (its `# Source:` lines), and the chart
    is found by its `Chart.yaml` name; the fix usually belongs in a values file, not the template. A chart
    that is not in the repository: `not defined in this repository: rendered by kg-shop/templates/... (chart
    kg-shop 0.1.0, Release/...)`. At snapshot time the release record is decoded in memory and only the chart
    name, version and the template of each rendered object are kept; its values and manifest are not.
  - **Kustomize:** an object an overlay renamed, moved or patched points at the base file with the overlays
    that change it, `base/web.yaml:2 (kustomize overlays/kg: namePrefix ok-, patch overlays/kg/replicas.yaml,
    namespace kg-faults)`. Followed: resources/bases/components, namePrefix, nameSuffix, namespace, patches
    (file, multi-doc, and inline `patch:` with `target`), patchesStrategicMerge, patchesJson6902, `images`,
    `commonLabels`, and `configMapGenerator`/`secretGenerator` (including hashed names). Not followed: remote
    resources and replacements.
  The repository is `--repo DIR`, else the git checkout of the working directory, else the working directory
  itself (never `$HOME` or `/`). `--no-repo` skips the scan.
- For a `missing` cause, `why` lists the existing objects of that kind with the closest names (same
  namespace first, same name in another namespace flagged, the default StorageClass marked); for
  `missing key`, the keys the ConfigMap/Secret does have. Webhook configurations get one line per
  webhook: operations and resources, failurePolicy, the namespaces its selector matches in the snapshot.
  Nodes get their last heartbeat, taints, abnormal conditions, requests vs allocatable and usage, and the node
  pool / zone / machine type / spot labels; pods on a node that stopped reporting are `NodeLost` (their status
  is the kubelet's last report). `why` adds `also:` lines for other distinct failures under the object, and
  picks a blocking cause (Helm lock, NotReady node, webhook, quota, ReplicaFailure) before failing pods.
- `show OBJ...`: accepts exact specs or glob patterns (`node/sqa-sst-platinum-*`); shows creation timestamp
  and age, labels, non-dropped annotations, ConfigMap `dataKeys` and redacted `cmData` values, containers with
  images and requests/limits, requests x replicas, current usage, owner, children, uses, used by, warning events.
- `used-by OBJ...`: reverse dependencies by depth (`--depth`, default 4): users of a ConfigMap, Secret,
  PVC, Service, StorageClass or Node, folded to their top owner, plus Services/PDBs that select the pods.
- `tree OBJ | -n NS`: ownership trees with health; old ReplicaSets hidden (`--all`).
- `find [PATTERN]`: substring, or a glob with `*?[`; `--kind`, `-n`, `--unhealthy`, `--wide` (adds creation
  timestamp/age, annotations, pod node, and node `pool`/`machine`/`zone` labels).
- `events [OBJ] [-n NS]`: grouped events, newest first; warnings only unless `--all`.
- `crds`: every CRD with its instance count and unhealthy instances.
- `overview`: per namespace running/total pods, workloads, requests vs usage (cpu, memory), unhealthy.
- `waste`: what the snapshot shows the cluster paying for without use, in ~$/month at the list prices of
  `../gke-cost-discovery/reference/pricing.json`: requests reserved by scheduled pods that fail; pods
  requesting far more than they use now (one sample: a lead for `gke-cost-discovery`, not a size);
  Bound PVCs no pod mounts, Released/Available PVs (priced by the StorageClass's PD type); LoadBalancer
  Services; finished Jobs without `ttlSecondsAfterFinished`; Deployments/StatefulSets in test namespaces
  (`--env-ns`, default `*preview*,*review*,*test*,pr-*,*-pr-*,*ephemeral*,*sandbox*`) older than
  `--min-age` hours (4) without `janitor/ttl`/`janitor/expires` on them or their namespace; scale-down
  blockers (safe-to-evict=false, bare pods, local storage, PDBs allowing 0 disruptions); nodes under 40%
  requested (with `pool` and `machine` labels). Caps at 25 rows per section (`--max-rows`).
- `reach A B [--port N] [--protocol P]`: NetworkPolicy evaluation for traffic from A (pod, workload) to B
  (pod, workload or Service; a Service's targetPort, named ports resolved, is the default port): egress
  policies selecting A, ingress policies selecting B, each with the rule that allows it or the rules that
  exist when it is denied; whether A's egress policies allow DNS to kube-dns (53/UDP); and whether a
  policy-enforcing CNI runs in kube-system (without one, policies are not enforced at all).
- `netpol [TARGET] [-n NS] [--author]`: NetworkPolicy audit across non-system namespaces (or `-n NS`) and
  least-privilege policy authoring: checks `kube-system` for a policy-enforcing CNI (`calico`, `cilium`,
  `anetd`, `antrea`, `weave`, `kube-router`, `canal`), namespaces lacking default-deny Ingress/Egress,
  uncovered workloads/pods, overly broad rules (`0.0.0.0/0` `ipBlock`, empty `{}` selectors, empty
  `namespaceSelector: {}` without `podSelector`, missing `ports`), and Egress policies missing `53/UDP`+`53/TCP`
  to `kube-dns` in `kube-system`; maps policies and workloads to `defined at file:line` (`--repo`); and
  with `TARGET` or `--author`, drafts least-privilege NetworkPolicy YAML from observed Services, ports, and
  existing narrow rules plus `kube-dns` egress.
- `upgrade [--to 1.N]`: what blocks or breaks an upgrade to the target (default: the next minor of the
  server). API versions removed by then and still in use, from the official removals (1.16, 1.22, 1.25,
  1.26, 1.27, 1.29, 1.32): in the repository's manifests and chart templates (`file:line`, with `--repo`),
  in Helm release records (the apiVersion each rendered object was stored in: `helm upgrade` fails on them
  until the record is rewritten), and stored objects of a removed kind (PodSecurityPolicy; FlowSchemas the
  API server maintains itself are skipped). Then what a drain meets: PDBs that allow 0 disruptions, bare
  pods, emptyDir/hostPath data. Healthy Deployments and StatefulSets outside the system namespaces that go
  down while a node drains: one replica, or every running replica on one node with no PDB selecting them; kubelet versions against the target (3 minors of skew from
  1.28, 2 before) and the one-minor-at-a-time steps. Node pool surge/max-unavailable, maintenance windows
  and the release channel are GKE settings outside the cluster's objects: the output says where to look.
- `rbac [-n NS] [--who-can VERB RESOURCE] [--subject sa/NS/NAME|user/NAME|group/NAME]`: who can do what,
  from the Roles, ClusterRoles and their bindings. Without options: the risky grants outside the provider's
  defaults (bootstrap `rbac-defaults`, add-ons, `system:` subjects and kube-system are counted, `--all` lists
  them), most dangerous first: cluster-admin or `*`/`*`/`*`, broad groups (`system:authenticated`,
  `system:serviceaccounts`), escalate/bind, impersonate, nodes/proxy (ClusterRoleBindings only), wildcards,
  secrets read (all, or the `resourceNames`), serviceaccounts/token, pods/exec, creating pods or workloads, and
  bindings whose service account or role does not exist. Each finding quotes the rule, the workloads running as
  the service account and where the binding and role are defined. `-n NS`: the namespace's access table
  (its RoleBindings and every ClusterRoleBinding) and the service accounts with no binding, then its findings.
  `--who-can`: the subjects allowed (`secrets`, `pods/exec`, `deployments.apps`; a bare plural takes the group
  the cluster serves it in). `--subject`: every grant of one subject, including those through the groups every
  service account and authenticated user belongs to. RBAC only: cloud IAM and admission policies are not seen.
- `pss [-n NS] [--profile baseline|restricted]`: Pod Security Standards (`baseline` and `restricted`) audit,
  namespace `pod-security.kubernetes.io/*` labels (flagging missing `enforce`, `enforce=privileged`, and
  mismatches against workload reality), admission webhooks and `ValidatingAdmissionPolicy*` objects, and
  workload violations across `containers`, `initContainers`, and `ephemeralContainers` (`privileged`,
  `hostNetwork`/`hostPID`/`hostIPC`, `hostPath`, `hostPort`, dangerous capabilities, `procMount: Unmasked`,
  `seccompProfile`, `runAsNonRoot`/`runAsUser: 0`, `allowPrivilegeEscalation`, `capabilities.drop: [ALL]`,
  plus writable root filesystem labeled as hardening), mapped to `defined at file:line`. Cluster-wide
  `AdmissionConfiguration` defaults are not visible from API resources.
- `scaling [-n NS] [--env-ns GLOBS]`: autoscaling, disruption budget, and multi-replica resilience audit across
  HPAs (`autoscaling/v1` and `autoscaling/v2`, omitted `minReplicas` defaulting to `1`), VPAs (`autoscaling.k8s.io`
  linked via `spec.targetRef` -> `recommends`), PDBs, and Deployments/StatefulSets. Flags HPAs targeting missing
  workloads, target workloads lacking CPU/memory requests required by HPA Utilization metrics, `ScalingActive=False`
  / `AbleToScale=False`, pegged HPAs (`currentReplicas >= maxReplicas`, `minReplicas == maxReplicas`, or pegged at
  `minReplicas` under load), conflicting HPA + VPA `Auto`/`Recreate` mode on the same workload and metric (allowing
  safe `updateMode: "Off"`), PDBs with `disruptionsAllowed == 0` / `maxUnavailable: 0` / `minAvailable >= replicas`
  blocking node drains, PDBs matching 0 pods, and multi-replica non-system non-test (`--env-ns`, default `ENV_NS`)
  workloads lacking a PDB or `topologySpreadConstraints`/`podAntiAffinity`, mapped to repository manifests (`defined at`).
- `ingress [-n NS] [--expiry-days N]`: audits `Ingress`, Gateway API (`Gateway`, `HTTPRoute`, `GRPCRoute`,
  `GatewayClass` when CRDs are present), backend `Service` health and port matching (including `defaultBackend`),
  unencrypted HTTP-only routes, TLS `Secret` keys/expiry (`tlsMeta` from `tls.crt` only, never `tls.key`),
  cert-manager `Certificate`/`Issuer`/`ClusterIssuer` status and expiry, conflicting host/path rules, and
  missing `IngressClass`/`GatewayClass`, mapped to `defined at file:line`. When Gateway API or cert-manager
  CRDs are absent, emits a clean `note:` line and audits the remaining resources.
- `hygiene [-n NS]`: Secret and ConfigMap hygiene without reading or storing Secret values: unused/orphaned
  Secrets and ConfigMaps (excluding Helm releases, SA/bootstrap tokens, `kube-root-ca.crt`, `istio-ca-root-cert`),
  secret-like ConfigMap `dataKeys` and redacted literal Pod `env` entries (excluding benign names such as
  `*_URL`, `*_MODE`, `*_TTL`, `*_PREFIX`, `PUBLIC_KEY`, `OAUTH_ISSUER`, `ca.crt`, `Corefile`, `index.html`),
  `envFrom` (`secretRef`/`configMapRef`) over-exposure, missing `immutable: true`, unencrypted `kind: Secret`
  manifests in `--repo` YAML (vs `ExternalSecret`/`SealedSecret`), and automounted ServiceAccount tokens across
  Pod specs and `ServiceAccount` inheritance (noting RBAC bindings). Snapshots keep key names (`dataKeys`) only;
  value-level scanning runs via `k8s-manifest-review` on `--repo` YAML.

## Limits

- A snapshot is a point in time: re-run with `--refresh` after a change, and treat states younger than
  2 minutes as transient.
- No exec, no port-forward, no network probes: connectivity is evaluated from Service endpoints and
  NetworkPolicies (`reach`), not tested; ipBlock peers are matched against pod IPs only.
- Logs are only fetched by `why`, never stored.
- Custom resources get generic health (conditions, phase, Argo CD health/sync, observedGeneration) and
  generic references (`secretName`, `serviceName`, `gatewayClassName`, `*Ref.name`, `issuerRef`, `secretStoreRef`,
  `sourceRef`, `targetRef`, `scaleTargetRef`, `parentRefs`, `backendRefs`, `certificateRefs`, `valuesFrom`,
  `dependsOn`, and `ExternalSecret` -> target `Secret` to objects that exist). Pod references include
  `containers`, `initContainers`, `ephemeralContainers`, `imagePullSecrets`, and CSI `nodePublishSecretRef`.
- Large clusters: the snapshot holds every object's sanitized JSON (roughly 5-10 KB per pod). Use `-n`
  when only some namespaces matter.

## Sandboxed sessions (Claude Code)

A sandboxed Bash call has no network route of its own: it reaches the network through Claude
Code's proxy (`HTTPS_PROXY`), only to hosts in `sandbox.network.allowedDomains`, and `NO_PROXY` lists
every private range (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, ...). kubectl therefore dials a
private API server directly and fails with "network is unreachable". kubegraph then re-runs the call
with `NO_PROXY` cleared, through the proxy, and keeps doing so for the rest of the process. If the
proxy refuses the host ("user denied"), the error names the entry to add:

    "sandbox": {"network": {"allowedDomains": ["192.168.49.2:8443"]}}

in the developer's `~/.claude/settings.json` or the project's `.claude/settings.json` (a plugin cannot
ship it). Checked 2026-11-26 on minikube (CLI 2.1.331): with the entry, a live `snapshot` and a query
in a later call work from the sandbox. A public endpoint (most GKE clusters) is outside `NO_PROXY`
and needs only the entry.
