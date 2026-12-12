#!/usr/bin/env python3
"""
k8sreview.py — efficiency and hygiene review of Kubernetes manifests for build/test workloads.

Reads plain YAML (multi-document), `helm template` output or `kustomize build` output, applies
deterministic rules and a per-repo policy (k8s-review.json: build size tiers, TTL annotation,
spot pool selector, replica caps, required labels), and prints a findings table with an exit-code
gate for CI.

  k8sreview.py PATH... [--policy k8s-review.json] [--tiers build-tiers.json] [--fail-on high]
                       [--build] [--no-tools] [--json] [--rules]
  helm template . | k8sreview.py -            # stdin
"""
import argparse
import fnmatch
import glob
import json
import os
import re
import shutil
import subprocess
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from yamlload import load_all  # noqa: E402

SEVERITIES = ["info", "low", "medium", "high", "critical"]
DEFAULT_POLICY = {
    "tiers": {"small": {"cpu": 1, "memory_gib": 2}, "medium": {"cpu": 2, "memory_gib": 4}, "large": {"cpu": 4, "memory_gib": 8}},
    "default_tier": "medium",
    "tier_label": "build.company.io/tier",
    "build_namespaces": [],            # namespaces whose workloads are builds/test envs; empty + --build = all
    # Namespaces named like test environments are test envs too: the globs cluster-graph `waste` uses (ENV_NS)
    "test_namespaces": ["*preview*", "*review*", "*test*", "pr-*", "*-pr-*", "*ephemeral*", "*sandbox*"],
    "ttl_annotation": "janitor/ttl",    # kube-janitor style TTL, e.g. "8h"
    "max_test_replicas": 2,
    "spot_selector": {"cloud.google.com/gke-spot": "true"},
    "required_labels": ["app"],
    "max_containers": 3,
    "disabled_rules": [],
    "severity_overrides": {},
}
WORKLOAD_KINDS = {"Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob", "Pod", "ReplicaSet"}
GIB = 1024 ** 3
SYSTEM_NS = {"kube-system", "kube-public", "kube-node-lease", "gke-managed-system", "gmp-system"}
_HIGH_SECRET_VAL = re.compile(
    r"(-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----|ghp_[A-Za-z0-9]{20,}|glpat-[A-Za-z0-9_-]{20,}|"
    r"AIza[0-9A-Za-z_-]{30,}|AKIA[0-9A-Z]{16}|xox[baprs]-[0-9A-Za-z-]{10,}|"
    r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,})"
)
_SEC_KEY_NAME = re.compile(
    r"(password|passwd|pwd|secret|api[-_]?key|private[-_]?key|access[-_]?key|"
    r"secret[-_]?key|client[-_]?secret|token|credential|creds|auth[-_]?key|"
    r"signing[-_]?key|encryption[-_]?key|jwt[-_]?secret|db[-_]?pass)",
    re.I,
)
_SEC_BENIGN_EXACT = {
    "ca.crt", "tls.crt", "corefile", "index.html", "mode", "config.conf",
    "kubeconfig.conf", "clusterconfiguration", "kubelet",
    "public_key", "public-key", "oauth_issuer", "oauth-issuer",
}
_SEC_BENIGN_SUFFIX = re.compile(
    r"(?:^|[_-])(url|uri|host|port|mode|ttl|prefix|suffix|path|dir|file|header|headers|"
    r"enabled|enable|flag|format|timeout|endpoint|issuer|audience|scope|scopes|"
    r"algo|algorithm|type|name|provider|domain|region|public[_-]key)$",
    re.I,
)
_SEC_PLACEHOLDER = re.compile(
    r"^(changeme|replace[-_]?me|placeholder|example|dummy|fake|test|todo|xxx+|redacted|<.*>|\$\{.*\})$|"
    r"placeholder|changeme|example|your[-_]|not[-_]a[-_]real[-_]secret",
    re.I,
)


def _is_benign_sec_name(name):
    low = (name or "").strip().lower()
    return low in _SEC_BENIGN_EXACT or bool(_SEC_BENIGN_SUFFIX.search(name or ""))


def cpu(q):
    if q is None:
        return None
    q = str(q)
    return float(q[:-1]) / 1000 if q.endswith("m") else float(q)


def mem(q):
    if q is None:
        return None
    q = str(q)
    units = {"Ki": 1024, "Mi": 1024 ** 2, "Gi": 1024 ** 3, "Ti": 1024 ** 4, "K": 1e3, "M": 1e6, "G": 1e9, "T": 1e12}
    for u, mult in units.items():
        if q.endswith(u):
            return float(q[:-len(u)]) * mult
    return float(q)


class Report:
    def __init__(self, policy):
        self.policy = policy
        self.findings = []
        self.tools = []
        self.objects = []         # (doc, file, line) of every object, for admission_check
        self.janitor_rules = []   # (rule, namespace, file, line) from kube-janitor rules files

    def add(self, rule, sev, file, line, obj, message, fix=None):
        if rule in self.policy["disabled_rules"]:
            return
        sev = self.policy["severity_overrides"].get(rule, sev)
        self.findings.append({"rule": rule, "severity": sev, "file": file, "line": line, "object": obj, "message": message, "fix": fix})


def _probe_target(probe):
    if not isinstance(probe, dict):
        return {}
    return {k: probe[k] for k in ("httpGet", "tcpSocket", "exec", "grpc") if k in probe}


def pod_spec_of(doc):
    kind = doc.get("kind")
    spec = doc.get("spec") or {}
    if kind == "Pod":
        return spec
    if kind == "CronJob":
        return (((spec.get("jobTemplate") or {}).get("spec") or {}).get("template") or {}).get("spec")
    if kind in WORKLOAD_KINDS:
        return (spec.get("template") or {}).get("spec")
    return None


def review_doc(doc, file, line, rep, is_build):
    P = rep.policy
    if not isinstance(doc, dict) or "kind" not in doc:
        return
    kind = doc.get("kind")
    meta = doc.get("metadata") or {}
    name = meta.get("name", "?")
    ns = meta.get("namespace")
    obj = f"{kind}/{name}"
    labels = meta.get("labels") or {}
    ann = meta.get("annotations") or {}
    spec = doc.get("spec") or {}
    build = is_build or (ns in P["build_namespaces"]) or (P["tier_label"] in labels) or \
        bool(ns and any(fnmatch.fnmatch(ns, g) for g in P["test_namespaces"]))

    if kind in WORKLOAD_KINDS and ns is None:
        rep.add("COR001", "medium", file, line, obj, "no metadata.namespace; the object lands wherever the client points", "set namespace explicitly")
    missing = [l for l in P["required_labels"] if l not in labels]
    if kind in WORKLOAD_KINDS | {"Service", "ConfigMap", "Secret"} and missing:
        rep.add("COR002", "low", file, line, obj, f"missing required label(s): {', '.join(missing)}", "add labels for ownership and cost allocation")

    if kind == "Secret":
        is_helm = doc.get("type") == "helm.sh/release.v1" or (labels.get("owner") or "").lower() == "helm"
        if not is_helm and "sops" not in doc and (doc.get("data") or doc.get("stringData")):
            rep.add("SEC001", "high", file, line, obj, "unencrypted Secret manifest with literal data/stringData committed in YAML", "replace with ExternalSecret or SealedSecret instead of storing Secret data in Git")

    if kind == "ConfigMap":
        if ns not in SYSTEM_NS and name not in ("kube-root-ca.crt", "istio-ca-root-cert") and (labels.get("owner") or "").lower() != "helm":
            if doc.get("immutable") is not True:
                rep.add("SEC004", "info", file, line, obj, "ConfigMap does not set immutable: true", "set immutable: true for non-mutated config (or version ConfigMap names on updates)")
        for section in ("data", "binaryData"):
            for k, v in (doc.get(section) or {}).items():
                if not isinstance(v, str) or not v.strip() or "{{" in v:
                    continue
                if _HIGH_SECRET_VAL.search(v):
                    rep.add("SEC001", "high", file, line, obj, f"ConfigMap key '{k}' contains a literal private key or high-confidence token", "remove the literal credential from ConfigMap and inject it via ExternalSecret/SealedSecret and secretKeyRef")
                elif _SEC_KEY_NAME.search(str(k)) and not _is_benign_sec_name(str(k)) and not _SEC_PLACEHOLDER.search(v.strip()):
                    rep.add("SEC002", "medium", file, line, obj, f"ConfigMap key '{k}' stores a secret-looking literal value", "move sensitive values to a Secret via ExternalSecret/SealedSecret instead of a ConfigMap")

    ps = pod_spec_of(doc)
    if ps is None:
        return
    for c in (ps.get("containers") or []) + (ps.get("initContainers") or []) + (ps.get("ephemeralContainers") or []):
        cname = c.get("name", "?")
        for ef in c.get("envFrom") or []:
            if isinstance(ef, dict):
                if ef.get("secretRef"):
                    rep.add("SEC003", "low", file, line, obj, f"container {cname} uses envFrom secretRef '{ef['secretRef'].get('name', '?')}', exposing all Secret keys into env", "mount only required keys via explicit env[].valueFrom.secretKeyRef or a volume")
                if ef.get("configMapRef"):
                    rep.add("SEC003", "low", file, line, obj, f"container {cname} uses envFrom configMapRef '{ef['configMapRef'].get('name', '?')}', exposing all ConfigMap keys into env", "mount only required keys via explicit env[].valueFrom.configMapKeyRef")
        for e in c.get("env") or []:
            if not isinstance(e, dict) or e.get("valueFrom"):
                continue
            ename, eval_ = str(e.get("name") or ""), e.get("value")
            if not isinstance(eval_, str) or not eval_.strip() or "{{" in eval_:
                continue
            if _HIGH_SECRET_VAL.search(eval_):
                rep.add("SEC001", "high", file, line, obj, f"container {cname} env '{ename}' contains a literal private key or high-confidence token", "remove the literal credential and reference a Secret via valueFrom.secretKeyRef")
            elif _SEC_KEY_NAME.search(ename) and not _is_benign_sec_name(ename) and not _SEC_PLACEHOLDER.search(eval_.strip()):
                rep.add("SEC002", "medium", file, line, obj, f"container {cname} env '{ename}' sets a secret-looking literal value", "use valueFrom.secretKeyRef backed by ExternalSecret/SealedSecret instead of a literal env value")
    tier_name = labels.get(P["tier_label"]) or P["default_tier"]
    tier = P["tiers"].get(tier_name)
    total_cpu, total_mem = 0.0, 0.0
    for c in ps.get("containers") or []:
        cname = c.get("name", "?")
        res = c.get("resources") or {}
        req, lim = res.get("requests") or {}, res.get("limits") or {}
        rc, rm_, lc, lm = cpu(req.get("cpu")), mem(req.get("memory")), cpu(lim.get("cpu")), mem(lim.get("memory"))
        if rc is None or rm_ is None:
            rep.add("EFF001", "high", file, line, obj, f"container {cname} has no cpu/memory requests (BestEffort/Burstable)", "set requests from the tier table; the scheduler and autoscaler size nodes from requests")
        else:
            total_cpu += rc; total_mem += rm_
        if lm is None:
            rep.add("EFF002", "medium", file, line, obj, f"container {cname} has no memory limit", "set memory limit = memory request so a leak cannot evict neighbours")
        elif rm_ is not None and abs(lm - rm_) > 1:
            rep.add("EFF003", "low", file, line, obj, f"container {cname} memory limit ({lm / GIB:.1f} GiB) differs from request ({rm_ / GIB:.1f} GiB)", "memory limit = request gives Guaranteed QoS and predictable packing")
        if rc and lc and lc / rc >= 8:
            rep.add("EFF003", "info", file, line, obj, f"container {cname} cpu limit is {lc / rc:.0f}x its request", "a large gap usually means the request is understated; use measured p95 x headroom")
        if "ephemeral-storage" not in req and build:
            rep.add("EFF013", "low", file, line, obj, f"container {cname} has no ephemeral-storage request", "build caches and checkouts consume disk; request e.g. 10Gi so the scheduler accounts for it")
        img = c.get("image") or ""
        if img and (":" not in img.split("/")[-1] or img.endswith(":latest")):
            rep.add("EFF012", "low", file, line, obj, f"container {cname} image '{img}' is untagged or :latest", "pin a tag or digest; unpinned images defeat the node image cache and reproducibility")
        if (c.get("imagePullPolicy") == "Always") and img and ":" in img.split("/")[-1] and not img.endswith(":latest"):
            rep.add("COR005", "low", file, line, obj, f"container {cname} pulls a pinned image with imagePullPolicy Always", "IfNotPresent keeps the node cache useful")
        sc = c.get("securityContext") or {}
        if sc.get("privileged"):
            rep.add("COR004", "high", file, line, obj, f"container {cname} is privileged", "drop privileged; use a specific capability or a sandboxed builder (kaniko/buildkit rootless)")
    if tier and total_cpu and (total_cpu > tier["cpu"] + 1e-9 or total_mem > tier["memory_gib"] * GIB + 1):
        rep.add("EFF004", "high", file, line, obj, f"pod requests {total_cpu:g} cpu / {total_mem / GIB:.1f} GiB exceed tier '{tier_name}' ({tier['cpu']} cpu / {tier['memory_gib']} GiB)",
                f"lower requests or label the workload {P['tier_label']}=<bigger tier> with justification")
    elif tier and total_cpu and P["tier_label"] not in labels and build:
        rep.add("EFF004", "info", file, line, obj, f"no {P['tier_label']} label; evaluated against default tier '{tier_name}'", "label build workloads with their tier")
    if len(ps.get("containers") or []) > P["max_containers"]:
        rep.add("EFF015", "low", file, line, obj, f"{len(ps['containers'])} containers in one pod", "sidecars in build pods cost requests on every run; keep only what the build needs")
    if ps.get("hostNetwork") or ps.get("hostPID"):
        rep.add("COR004", "high", file, line, obj, "hostNetwork/hostPID enabled", "remove unless the workload truly needs node namespaces")
    if ps.get("hostIPC"):
        rep.add("PSS001", "high", file, line, obj, "hostIPC enabled (PSS baseline violation)", "remove hostIPC: true unless required")
    pod_sc = ps.get("securityContext") or {}
    if pod_sc.get("runAsUser") == 0:
        rep.add("PSS001", "high", file, line, obj, "pod securityContext sets runAsUser: 0 (root)", "set runAsNonRoot: true and a non-zero runAsUser")
    pod_ranr = pod_sc.get("runAsNonRoot")
    pod_seccomp = (pod_sc.get("seccompProfile") or {}).get("type")
    dangerous_caps = {"ALL", "SYS_ADMIN", "NET_ADMIN", "SYS_PTRACE", "DAC_OVERRIDE"}
    for ctype, containers in (("container", ps.get("containers") or []), ("initContainer", ps.get("initContainers") or [])):
        for c in containers:
            cname = c.get("name", "?")
            clabel = f"{ctype} {cname}"
            sc = c.get("securityContext") or {}
            if ctype == "initContainer" and sc.get("privileged"):
                rep.add("COR004", "high", file, line, obj, f"{clabel} is privileged", "drop privileged; use a specific capability or a sandboxed builder (kaniko/buildkit rootless)")
            if sc.get("runAsUser") == 0:
                rep.add("PSS001", "high", file, line, obj, f"{clabel} sets runAsUser: 0 (root)", "set runAsNonRoot: true and a non-zero runAsUser")
            ape = sc.get("allowPrivilegeEscalation")
            if ape is True:
                rep.add("PSS001", "high", file, line, obj, f"{clabel} sets allowPrivilegeEscalation: true", "set allowPrivilegeEscalation: false")
            for p in c.get("ports") or []:
                hp = p.get("hostPort") or 0
                if hp > 0:
                    rep.add("PSS001", "high", file, line, obj, f"{clabel} sets hostPort {hp} (PSS baseline violation)", "use a Service instead of hostPort")
            caps = sc.get("capabilities") or {}
            for cap in caps.get("add") or []:
                norm = str(cap).upper().removeprefix("CAP_")
                if norm in dangerous_caps:
                    rep.add("PSS001", "high", file, line, obj, f"{clabel} adds dangerous capability {cap}", "drop ALL capabilities and add only minimal required ones (e.g. NET_BIND_SERVICE)")
            missing_pe = ape is not False and ape is not True
            drops = {str(x).upper() for x in (caps.get("drop") or [])}
            missing_drop = "ALL" not in drops
            if missing_pe or missing_drop:
                parts = []
                if missing_pe:
                    parts.append("allowPrivilegeEscalation: false")
                if missing_drop:
                    parts.append("capabilities.drop: [ALL]")
                msg = f"{clabel} missing {' and '.join(parts)}"
                fix = "set allowPrivilegeEscalation: false and capabilities.drop: [ALL]"
                if build:
                    rep.add("PSS002", "low", file, line, obj, msg, fix)
                else:
                    rep.add("PSS002", "medium", file, line, obj, msg, fix)
            c_ranr = sc.get("runAsNonRoot")
            ranr_ok = c_ranr is True or (c_ranr is None and pod_ranr is True)
            c_seccomp = (sc.get("seccompProfile") or {}).get("type")
            eff_seccomp = c_seccomp if c_seccomp is not None else pod_seccomp
            seccomp_ok = eff_seccomp in ("RuntimeDefault", "Localhost")
            if not ranr_ok or not seccomp_ok:
                parts = []
                if not ranr_ok:
                    parts.append("runAsNonRoot: true")
                if not seccomp_ok:
                    parts.append("seccompProfile.type: RuntimeDefault")
                rep.add("PSS003", "low", file, line, obj, f"{clabel} missing {' and '.join(parts)}", "set pod/container runAsNonRoot: true and seccompProfile.type: RuntimeDefault")
            if sc.get("readOnlyRootFilesystem") is not True:
                rep.add("PSS004", "info", file, line, obj, f"{clabel} has writable root filesystem (readOnlyRootFilesystem not true)", "set readOnlyRootFilesystem: true and mount emptyDir for writable paths")
    for v in ps.get("volumes") or []:
        if "hostPath" in v:
            rep.add("COR004", "high", file, line, obj, f"hostPath volume '{v.get('name')}'", "use emptyDir or a PVC")
        if "persistentVolumeClaim" in v and build:
            rep.add("EFF011", "low", file, line, obj, f"PVC volume '{v.get('name')}' in a build/test workload", "PVCs outlive the pod and block scale-down; prefer emptyDir or a cache bucket")
        if "emptyDir" in v and isinstance(v["emptyDir"], dict) and "sizeLimit" not in v["emptyDir"]:
            rep.add("EFF013", "info", file, line, obj, f"emptyDir '{v.get('name')}' without sizeLimit", "cap it so a runaway build cannot fill the node disk")
    # placement on spot
    if build and P.get("spot_selector"):
        sel = ps.get("nodeSelector") or {}
        tol = ps.get("tolerations") or []
        aff = json.dumps(ps.get("affinity") or {})
        on_spot = any(sel.get(k) == v for k, v in P["spot_selector"].items()) or any(k in aff for k in P["spot_selector"]) or any(t.get("key") in P["spot_selector"] for t in tol)
        if not on_spot:
            rep.add("EFF010", "medium", file, line, obj, "not steered to the spot build pool", f"nodeSelector {json.dumps(P['spot_selector'])} + toleration for the spot taint (add on-demand fallback via affinity for critical builds)")
    # lifecycle
    if kind == "Job":
        if "ttlSecondsAfterFinished" not in spec:
            rep.add("EFF005", "high", file, line, obj, "Job has no ttlSecondsAfterFinished", "ttlSecondsAfterFinished: 600 so finished pods release their requests and are garbage-collected")
        if "activeDeadlineSeconds" not in spec:
            rep.add("EFF006", "medium", file, line, obj, "Job has no activeDeadlineSeconds", "cap runtime (e.g. 2h) so a hung build cannot hold a node all night")
        if spec.get("backoffLimit", 6) > 3:   # 0 is no retry, not unset
            rep.add("EFF007", "low", file, line, obj, f"backoffLimit {spec.get('backoffLimit', 6)} retries a failing build", "backoffLimit: 1 for tests (a failing test does not pass on retry)")
    if kind == "CronJob":
        js = spec.get("jobTemplate", {}).get("spec", {})
        if "ttlSecondsAfterFinished" not in js:
            rep.add("EFF005", "medium", file, line, obj, "CronJob's jobTemplate has no ttlSecondsAfterFinished", "add it; successfulJobsHistoryLimit only limits Job objects")
        if spec.get("concurrencyPolicy", "Allow") == "Allow":
            rep.add("COR006", "low", file, line, obj, "concurrencyPolicy Allow lets runs pile up", "Forbid or Replace for scheduled tests")
    if kind in ("Deployment", "StatefulSet") and build:
        if P["ttl_annotation"] and P["ttl_annotation"] not in ann and "janitor/expires" not in ann:
            rep.add("EFF008", "high", file, line, obj, f"test environment has no teardown TTL (annotation {P['ttl_annotation']} or janitor/expires)", f"annotate {P['ttl_annotation']}: \"8h\" (kube-janitor) or add a teardown step to the build; environments left up are the largest waste item")
        if (spec.get("replicas") or 1) > P["max_test_replicas"]:
            rep.add("EFF009", "medium", file, line, obj, f"replicas {spec.get('replicas')} exceed the test cap {P['max_test_replicas']}", "tests rarely need more than one or two replicas; scale-out belongs in load tests only")
    if kind == "Deployment":
        for c in ps.get("containers") or []:
            if not c.get("readinessProbe") and not build:
                rep.add("COR003", "low", file, line, obj, f"container {c.get('name')} has no readinessProbe", "add a probe so rollouts and Services only route to ready pods")
    # reliability: probes, named probe ports, topology spread, rollout strategy (non-security)
    for c in (ps.get("containers") or []) + (ps.get("initContainers") or []):
        cname = c.get("name", "?")
        declared_ports = {p.get("name") for p in (c.get("ports") or []) if isinstance(p, dict) and p.get("name")}
        for pname in ("livenessProbe", "readinessProbe", "startupProbe"):
            probe = c.get(pname)
            if not isinstance(probe, dict):
                continue
            for handler in ("httpGet", "tcpSocket"):
                h = probe.get(handler)
                if isinstance(h, dict):
                    port = h.get("port")
                    if isinstance(port, str) and port and not port.isdigit() and port not in declared_ports:
                        rep.add("COR009", "medium", file, line, obj,
                                f"container {cname} {pname}.{handler}.port '{port}' is not declared in ports[]",
                                f"declare port name '{port}' in container.ports[] or use a numeric port")
    for c in ps.get("containers") or []:
        cname = c.get("name", "?")
        lp, rp, sp = c.get("livenessProbe"), c.get("readinessProbe"), c.get("startupProbe")
        lpt, rpt = _probe_target(lp), _probe_target(rp)
        if lpt and rpt and lpt == rpt:
            rep.add("COR007", "medium", file, line, obj,
                    f"container {cname} livenessProbe and readinessProbe are identical",
                    "separate readiness (dependencies/traffic) from liveness (process deadlock) or transient failures will restart healthy pods")
        elif kind == "Deployment" and not build and lp and not rp:
            rep.add("COR007", "medium", file, line, obj,
                    f"container {cname} has livenessProbe without readinessProbe",
                    "add a readinessProbe so traffic stops before liveness restarts the container")
        if kind in ("Deployment", "StatefulSet") and not build and not lp and not sp:
            rep.add("COR008", "low", file, line, obj,
                    f"container {cname} has no livenessProbe or startupProbe",
                    "add a livenessProbe (and startupProbe if startup is slow) so hung processes are restarted")
    if kind in ("Deployment", "StatefulSet") and not build:
        tgp = ps.get("terminationGracePeriodSeconds")
        has_prestop = any((c.get("lifecycle") or {}).get("preStop") for c in (ps.get("containers") or []))
        if tgp is not None and isinstance(tgp, (int, float)) and tgp < 10:
            rep.add("COR008", "low", file, line, obj,
                    f"terminationGracePeriodSeconds {tgp}s is too short for graceful drain",
                    "set terminationGracePeriodSeconds >= 30 (and/or a lifecycle.preStop hook)")
        elif not has_prestop and "terminationGracePeriodSeconds" not in ps:
            rep.add("COR008", "low", file, line, obj,
                    "no lifecycle.preStop hook or explicit terminationGracePeriodSeconds",
                    "set terminationGracePeriodSeconds (e.g. 30) and/or lifecycle.preStop to drain connections cleanly")
        replicas = spec.get("replicas") or 1
        if isinstance(replicas, int) and replicas > 1:
            aff = ps.get("affinity") or {}
            anti = aff.get("podAntiAffinity") or {}
            has_anti = bool(anti.get("requiredDuringSchedulingIgnoredDuringExecution")
                            or anti.get("preferredDuringSchedulingIgnoredDuringExecution"))
            if not ps.get("topologySpreadConstraints") and not has_anti:
                rep.add("COR012", "low", file, line, obj,
                        f"{kind} has {replicas} replicas without topologySpreadConstraints or podAntiAffinity",
                        "add topologySpreadConstraints (or podAntiAffinity) so replicas do not land on one node/zone")
            strat = (spec.get("strategy") if kind == "Deployment" else spec.get("updateStrategy")) or {}
            max_unavail = (strat.get("rollingUpdate") or {}).get("maxUnavailable")
            if strat.get("type") == "Recreate":
                rep.add("EFF016", "low", file, line, obj,
                        f"{kind} with {replicas} replicas uses strategy.type Recreate (downtime on rollout)",
                        "use RollingUpdate so old pods keep serving while new pods become Ready")
            elif max_unavail == "100%" or (isinstance(max_unavail, int) and max_unavail >= replicas):
                rep.add("EFF016", "low", file, line, obj,
                        f"{kind} with {replicas} replicas sets maxUnavailable={max_unavail} (all replicas down at once)",
                        "set maxUnavailable to e.g. 25% or 1")


def review_text(text, file, rep, is_build):
    try:
        docs, lines = load_all(text)
    except Exception as e:  # noqa: BLE001
        rep.add("COR000", "high", file, 1, "-", f"YAML parse error: {e}", "fix the YAML; if this is a Helm template, render it first (helm template)")
        return 0
    count = 0
    for doc, line in zip(docs, lines, strict=False):
        if isinstance(doc, dict) and doc.get("kind") == "List":
            for it in doc.get("items") or []:
                review_doc(it, file, line, rep, is_build)
                if isinstance(it, dict) and "kind" in it:
                    rep.objects.append((it, file, line))
                count += 1
        elif isinstance(doc, dict) and "kind" in doc:   # values files, rules files, CI config: not objects
            review_doc(doc, file, line, rep, is_build)
            rep.objects.append((doc, file, line))
            count += 1
        elif isinstance(doc, dict) and isinstance(doc.get("rules"), list):   # a kube-janitor rules file
            for r in doc["rules"]:
                m = isinstance(r, dict) and r.get("ttl") and re.search(r"metadata\.namespace\s*==\s*'([^']+)'", str(r.get("jmespath", "")))
                if m:
                    rep.janitor_rules.append((r, m.group(1), file, line))
    return count


def _qty(r, v):
    return cpu(v) if r == "cpu" else mem(v)


def _show(r, v):
    if r == "cpu":
        return f"{v:g}"
    return f"{v / GIB:g}Gi" if v >= GIB else f"{v / 1024 ** 2:g}Mi"


def _check_limit_range(lr, ps, rep, file, line, obj):
    """What admission does to one pod spec under one LimitRange (defaults applied the way the API server and
    the LimitRanger plugin apply them): ADM001 above max, ADM002 above maxLimitRequestRatio, ADM003 a defaulted
    limit below the request."""
    items = (lr.get("spec") or {}).get("limits") or []
    ctr = next((i for i in items if i.get("type") == "Container"), {})
    pod = next((i for i in items if i.get("type") == "Pod"), {})
    mx, dreq, dlim, ratio = ctr.get("max") or {}, ctr.get("defaultRequest") or {}, ctr.get("default") or {}, ctr.get("maxLimitRequestRatio") or {}
    rejected, totals = False, defaultdict(float)
    for c in (ps.get("initContainers") or []) + (ps.get("containers") or []):
        cname = c.get("name", "?")
        res = c.get("resources") or {}
        req, lim = res.get("requests") or {}, res.get("limits") or {}
        for r in ("cpu", "memory"):
            R, L, lim_defaulted = _qty(r, req.get(r)), _qty(r, lim.get(r)), False
            if R is None and L is not None:
                R = L                       # API defaulting: an unset request equals the limit
            if R is None and dreq.get(r) is not None:
                R = _qty(r, dreq[r])
            if L is None and dlim.get(r) is not None:
                L, lim_defaulted = _qty(r, dlim[r]), True
            if L is not None and c in (ps.get("containers") or []):
                totals[r] += L
            if R is not None and L is not None and R > L:
                if lim_defaulted:
                    rep.add("ADM003", "high", file, line, obj, f"container {cname}: {r} request {_show(r, R)} > default limit {_show(r, L)} of LimitRange {(lr.get('metadata') or {}).get('name')} (no {r} limit set): rejected at admission", f"set a {r} limit" + (" equal to the request" if r == "memory" else ""))
                    rejected = True
                continue
            top, what = (L, "limit") if L is not None else (R, "request")
            if top is not None and mx.get(r) is not None and top > _qty(r, mx[r]) + 1e-9:
                rep.add("ADM001", "high", file, line, obj, f"container {cname}: {r} {what} {_show(r, top)} > max {_show(r, _qty(r, mx[r]))} of LimitRange {(lr.get('metadata') or {}).get('name')}: rejected at admission", "fit it in the largest tier, or raise that tier in build-tiers.json if the workload needs it (evidence first)")
                rejected = True
            if R and L is not None and ratio.get(r) is not None and L / R > float(ratio[r]) + 1e-9:
                rep.add("ADM002", "high", file, line, obj, f"container {cname}: {r} limit/request {L / R:.1f} > maxLimitRequestRatio {ratio[r]} of LimitRange {(lr.get('metadata') or {}).get('name')}: rejected at admission", "raise the request or lower the limit")
                rejected = True
    for r in ("cpu", "memory"):
        pmax = (pod.get("max") or {}).get(r)
        if not rejected and pmax is not None and totals[r] > _qty(r, pmax) + 1e-9:
            rep.add("ADM001", "high", file, line, obj, f"pod: {r} limits {_show(r, totals[r])} > Pod max {_show(r, _qty(r, pmax))} of LimitRange {(lr.get('metadata') or {}).get('name')}: rejected at admission", "fit the pod in the largest tier")


def admission_check(rep):
    """Workloads reviewed together with a LimitRange, ResourceQuota or kube-janitor rule for their namespace (for
    example k8s-guardrails output next to the namespace's manifests): what those reject, block or expire."""
    guards = defaultdict(lambda: {"lr": [], "quota": [], "janitor": []})
    for doc, _file, _line in rep.objects:
        ns = (doc.get("metadata") or {}).get("namespace")
        if ns and doc["kind"] in ("LimitRange", "ResourceQuota"):
            guards[ns]["lr" if doc["kind"] == "LimitRange" else "quota"].append(doc)
    for r, ns, _file, _line in rep.janitor_rules:
        guards[ns]["janitor"].append(r)
    claims = defaultdict(list)
    for doc, file, line in rep.objects:
        meta, kind = doc.get("metadata") or {}, doc["kind"]
        g = guards.get(meta.get("namespace"))
        if not g:
            continue
        obj = f"{kind}/{meta.get('name', '?')}"
        ps = pod_spec_of(doc)
        if ps is not None:
            for lr in g["lr"]:
                _check_limit_range(lr, ps, rep, file, line, obj)
        if kind == "PersistentVolumeClaim":
            claims[meta.get("namespace")].append((file, line, obj, 1))
        elif kind == "StatefulSet" and (doc.get("spec") or {}).get("volumeClaimTemplates"):
            claims[meta.get("namespace")].append((file, line, obj, len(doc["spec"]["volumeClaimTemplates"]) * ((doc.get("spec") or {}).get("replicas") or 1)))
        ann = meta.get("annotations") or {}
        if kind in ("Deployment", "StatefulSet") and "janitor/ttl" not in ann and "janitor/expires" not in ann:
            for r in g["janitor"]:
                if kind.lower() + "s" in (r.get("resources") or []):
                    rep.add("ADM005", "high", file, line, obj, f"deleted {r['ttl']} after creation by kube-janitor rule {r.get('id', '?')}: it has no janitor/ttl or janitor/expires", "annotate janitor/ttl (\"forever\" if it must stay) before the rule is merged")
    for ns, g in guards.items():
        n = sum(c[3] for c in claims[ns])
        for q in g["quota"]:
            hard = ((q.get("spec") or {}).get("hard") or {}).get("persistentvolumeclaims")
            if hard is not None and n > int(hard):
                for file, line, obj, _k in claims[ns]:
                    rep.add("ADM004", "high", file, line, obj, f"ResourceQuota {(q.get('metadata') or {}).get('name')} allows persistentvolumeclaims {hard} and {ns} declares {n}: its claim cannot be created or re-created under the quota", "raise the quota's persistentvolumeclaims for claims that must stay, or move the workload out of the build namespace")


def hygiene_check(rep):
    """Cross-object Secret/ConfigMap/ServiceAccount checks (automountServiceAccountToken inheritance)."""
    sas = {}
    for doc, file, line in rep.objects:
        if doc.get("kind") == "ServiceAccount":
            meta = doc.get("metadata") or {}
            ns = meta.get("namespace") or "default"
            name = meta.get("name", "?")
            sas[(ns, name)] = doc
            if (meta.get("namespace") not in SYSTEM_NS) and doc.get("automountServiceAccountToken") is not False:
                rep.add("SEC005", "low", file, line, f"ServiceAccount/{name}", "ServiceAccount does not set automountServiceAccountToken: false", "set automountServiceAccountToken: false unless workloads using this ServiceAccount call the Kubernetes API")
    for doc, file, line in rep.objects:
        kind = doc.get("kind")
        if kind not in WORKLOAD_KINDS:
            continue
        meta = doc.get("metadata") or {}
        if meta.get("namespace") in SYSTEM_NS:
            continue
        ps = pod_spec_of(doc)
        if ps is None:
            continue
        ns = meta.get("namespace") or "default"
        obj = f"{kind}/{meta.get('name', '?')}"
        pod_auto = ps.get("automountServiceAccountToken")
        sa_name = ps.get("serviceAccountName") or ps.get("serviceAccount") or "default"
        sa_doc = sas.get((ns, sa_name))
        sa_auto = sa_doc.get("automountServiceAccountToken") if sa_doc else None
        if pod_auto is False or (pod_auto is None and sa_auto is False):
            continue
        rep.add("SEC005", "low", file, line, obj, "workload automounts a ServiceAccount token (neither Pod spec nor referenced ServiceAccount sets automountServiceAccountToken: false)", "set automountServiceAccountToken: false on the Pod template or its ServiceAccount if API access is not needed")


def external_tools(files, rep):
    """Schema validation: kubeconform (offline, preferred) else kubectl client dry-run (needs a reachable cluster)."""
    kf, kc = shutil.which("kubeconform"), shutil.which("kubectl")
    real = [f for f in files if f != "-"]
    if not real:
        return
    if kf:
        try:
            p = subprocess.run([kf, "-strict", "-ignore-missing-schemas", "-summary"] + real, capture_output=True, text=True, timeout=120)
            rep.tools.append({"tool": "kubeconform", "ok": p.returncode == 0, "output": (p.stdout + p.stderr).strip()[:2000]})
        except (OSError, subprocess.TimeoutExpired) as e:
            rep.tools.append({"tool": "kubeconform", "ok": False, "output": str(e)})
        return
    if not kc:
        rep.tools.append({"tool": "schema validation", "ok": None, "output": "neither kubeconform nor kubectl installed; skipped"})
        return
    for f in real:
        try:
            p = subprocess.run([kc, "--request-timeout=10s", "apply", "--dry-run=client", "--validate=false", "-f", f, "-o", "name"], capture_output=True, text=True, timeout=25)
            if p.returncode != 0 and re.search(r"connection refused|timeout|no such host|Unable to connect|i/o timeout|context deadline", p.stderr, re.I):
                rep.tools.append({"tool": "kubectl apply --dry-run=client", "file": f, "ok": None, "output": "no reachable cluster; install kubeconform for offline schema validation"})
                return
            rep.tools.append({"tool": "kubectl apply --dry-run=client", "file": f, "ok": p.returncode == 0, "output": (p.stderr or p.stdout).strip()[:1500]})
        except subprocess.TimeoutExpired:
            rep.tools.append({"tool": "kubectl apply --dry-run=client", "file": f, "ok": None, "output": "timed out reaching the cluster; install kubeconform for offline schema validation"})
            return
        except OSError as e:
            rep.tools.append({"tool": "kubectl apply --dry-run=client", "file": f, "ok": False, "output": str(e)})


def load_policy(path, tiers_path, start_dirs):
    P = json.loads(json.dumps(DEFAULT_POLICY))
    cands = [path] if path else []
    for d in start_dirs:
        cands += [os.path.join(d, "k8s-review.json"), os.path.join(d, ".k8s-review.json")]
    for c in cands:
        if c and os.path.exists(c):
            P.update(json.load(open(c)))
            P["_policy_file"] = c
            break
    tcands = [tiers_path] if tiers_path else []
    for d in start_dirs:
        tcands.append(os.path.join(d, "build-tiers.json"))
    if P.get("tiers_file"):
        tcands.insert(0, P["tiers_file"])
    for c in tcands:
        if c and os.path.exists(c):
            data = json.load(open(c))
            P["tiers"] = data.get("tiers", data)
            P["_tiers_file"] = c
            break
    return P


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="+", help="YAML files, directories, or - for stdin")
    ap.add_argument("--policy")
    ap.add_argument("--tiers", help="build-tiers.json from gke-cost-discovery")
    ap.add_argument("--fail-on", default="high", choices=SEVERITIES)
    ap.add_argument("--build", action="store_true", help="treat every workload as a build/test workload")
    ap.add_argument("--no-tools", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--rules", action="store_true")
    a = ap.parse_args(argv)
    if a.rules:
        for rid, sev in sorted(set(re.findall(r'rep\.add\("([A-Z]+\d+)", "(\w+)"', open(__file__).read()))):
            print(f"{rid}\t{sev}")
        return 0
    files = []
    for p in a.paths:
        if p == "-":
            files.append("-")
        elif os.path.isdir(p):
            files += sorted(f for f in glob.glob(os.path.join(p, "**", "*.y*ml"), recursive=True) if "/templates/" not in f and "/charts/" not in f)
        else:
            files.append(p)
    start_dirs = list(dict.fromkeys(os.path.dirname(os.path.abspath(f)) if f != "-" else os.getcwd() for f in files)) + [os.getcwd()]
    P = load_policy(a.policy, a.tiers, start_dirs)
    rep = Report(P)
    objects, validate = 0, []
    for f in files:
        text = sys.stdin.read() if f == "-" else open(f, encoding="utf-8").read()
        if "{{" in text and f != "-":
            rep.add("COR000", "medium", f, 1, "-", "file contains Go template syntax (Helm); reviewing the rendered output is required", "helm template <chart> | k8sreview.py -")
            continue
        n = review_text(text, f, rep, a.build)
        objects += n
        if n or f == "-":
            validate.append(f)
        elif not a.no_tools:   # schema validation of a file with no kind can only fail
            rep.tools.append({"tool": "schema validation", "file": f, "ok": None, "output": "no Kubernetes object (no kind); not validated"})
    admission_check(rep)
    hygiene_check(rep)
    if not a.no_tools:
        external_tools(validate, rep)
    seen, uniq = set(), []
    for x in rep.findings:
        k = (x["rule"], x["file"], x["line"], x["message"])
        if k not in seen:
            seen.add(k); uniq.append(x)
    rep.findings = sorted(uniq, key=lambda x: (-SEVERITIES.index(x["severity"]), x["file"], x["line"]))
    gate = SEVERITIES.index(a.fail_on)
    failing = [x for x in rep.findings if SEVERITIES.index(x["severity"]) >= gate] or [t for t in rep.tools if t["ok"] is False]
    if a.json:
        print(json.dumps({"objects": objects, "findings": rep.findings, "tools": rep.tools, "policy_file": P.get("_policy_file"), "tiers_file": P.get("_tiers_file"), "fail": bool(failing)}, indent=1))
        return 1 if failing else 0
    counts = defaultdict(int)
    for x in rep.findings:
        counts[x["severity"]] += 1
    print(f"## Kubernetes manifest review: {objects} object(s) in {len(files)} file(s)")
    print("Policy: " + (P.get("_policy_file") or "defaults") + "; tiers: " + (P.get("_tiers_file") or "policy defaults") + f"; tier label {P['tier_label']}")
    print("Findings: " + (", ".join(f"{s} {counts[s]}" for s in reversed(SEVERITIES) if counts[s]) or "none"))
    if rep.findings:
        print("\n| severity | rule | location | object | finding | fix |\n|---|---|---|---|---|---|")
        for x in rep.findings:
            print(f"| {x['severity']} | {x['rule']} | {x['file']}:{x['line']} | {x['object']} | {x['message']} | {x['fix'] or ''} |")
    if rep.tools:
        print("\n### Tools")
        for t in rep.tools:
            st = "ok" if t["ok"] else ("skipped" if t["ok"] is None else "FAILED")
            why = f" ({t['output']})" if t["ok"] is None and t["output"] else ""   # say why, so nobody re-checks it
            print(f"- {t['tool']}{(' [' + t['file'] + ']') if t.get('file') else ''}: {st}{why}" + (f"\n```\n{t['output']}\n```" if t["ok"] is False and t["output"] else ""))
    print(f"\nGate (--fail-on {a.fail_on}): " + ("FAIL" if failing else "PASS"))
    return 1 if failing else 0


if __name__ == "__main__":
    sys.exit(main())
