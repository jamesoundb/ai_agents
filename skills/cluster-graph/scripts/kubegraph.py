#!/usr/bin/env python3
"""kubegraph.py -- a graph of a live Kubernetes cluster, built from read-only API reads.

`snapshot` lists every listable resource type the cluster serves (built-in kinds and custom resources
alike) with `kubectl get -o json`, derives each object's health from its status, links the objects
(ownership, selectors, ConfigMap/Secret/PVC/ServiceAccount references, routing, scaling, webhooks,
APIServices, CRD instances) and stores the result in SQLite. Every other command answers one question
from that snapshot, refreshing it first when it is older than --max-age.

  kubegraph.py snapshot [--context C] [-n NS ...] [--save DIR]   collect and build
  kubegraph.py snapshot --from DIR                                 build from saved `kubectl get -o json` lists
  kubegraph.py why OBJ --from DIR       any query on a saved snapshot in one call, built in memory
  kubegraph.py health [-n NS]           unhealthy objects grouped by their top owner, cluster-scoped first
  kubegraph.py why OBJ...               cause chain: owners, children, dependencies, events, logs, next step
  kubegraph.py show OBJ...              card: status, resources, owner, children, uses, used by
  kubegraph.py used-by OBJ              everything that depends on OBJ (impact of changing or deleting it)
  kubegraph.py tree OBJ | -n NS         ownership tree with health
  kubegraph.py find PATTERN             objects by name (glob or substring), --kind, -n, --unhealthy
  kubegraph.py events [OBJ] [-n NS]     recent events, warnings first
  kubegraph.py crds                     custom resource types, instance counts and health
  kubegraph.py overview                 namespaces: pods, requests vs usage, unhealthy counts

Read-only by construction: kubectl() refuses any verb other than get, api-resources, logs, version and
`config current-context`. Secret values are never stored (data/stringData are reduced to key names; a
Helm release record keeps its chart name and version and the template of each rendered object, decoded in
memory, never its values or manifest), ConfigMaps keep key names only, the last-applied annotation and managedFields are dropped, and string
values under credential-like keys are redacted. Stdlib only, Python 3.10+.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import concurrent.futures as cf
import datetime as dt
import difflib
import fnmatch
import gzip
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

VERSION = "1"
KUBECTL = os.environ.get("KUBEGRAPH_KUBECTL", "kubectl")


def _writable_dir(d):
    """True when a file can be created in d (made if missing). Creating one is the only test a
    sandbox answers truthfully: os.access() can call a directory writable that the sandbox refuses."""
    try:
        os.makedirs(d, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=d):
            pass
        return True
    except OSError:
        return False


def db_dirs():
    """Where snapshots can live: KUBEGRAPH_DIR, else ~/.cache/kubegraph, $TMPDIR/kubegraph and
    ./.kubegraph (the working directory). `snapshot` writes to the first writable one (DB_DIR);
    queries read the newest snapshot of the context in any of them (find_db).

    A Claude Code sandbox makes ~/.cache read-only: snapshot failed there, and an agent spent five
    calls finding a writable --db. $TMPDIR is the sandbox's own writable temp dir in a normal
    session, but read-only under `claude plugin eval`, whose /tmp is private to each Bash call: a
    snapshot written to /tmp/kubegraph was gone by the next query, so bare /tmp (where
    tempfile.gettempdir() falls through to) is never used. Every command resolves the same way, so
    a query finds the snapshot without --db. A sandbox can still READ ~/.cache/kubegraph: a snapshot
    taken outside it (where the cluster is reachable) is read from there."""
    if os.environ.get("KUBEGRAPH_DIR"):
        return [os.environ["KUBEGRAPH_DIR"]]
    dirs = [os.path.join(os.path.expanduser("~"), ".cache", "kubegraph")]
    if os.environ.get("TMPDIR"):
        dirs.append(os.path.join(os.environ["TMPDIR"], "kubegraph"))
    dirs.append(os.path.join(os.getcwd(), ".kubegraph"))
    return dirs


DB_DIRS = db_dirs()
DB_DIR = next((d for d in DB_DIRS if _writable_dir(d)), DB_DIRS[0])   # where snapshot writes
MAX_AGE = int(os.environ.get("KUBEGRAPH_MAX_AGE", "300"))   # seconds before a query re-snapshots

# Resource types not worth a list call: duplicates of another type (events.k8s.io, endpoints and
# endpoint slices are derived from Services + Pods here), high-churn bookkeeping (leases, controller
# revisions) or deprecated. `--include` brings one back.
SKIP = {"events.events.k8s.io", "leases.coordination.k8s.io", "controllerrevisions.apps", "endpoints",
        "endpointslices.discovery.k8s.io", "componentstatuses", "podtemplates",
        "csistoragecapacities.storage.k8s.io"}
METRICS = {"pods.metrics.k8s.io", "nodes.metrics.k8s.io"}   # usage, attached to Pods and Nodes
LAST_APPLIED = "kubectl.kubernetes.io/last-applied-configuration"
CRED_KEY = re.compile(r"^(password|passwd|pwd|token|apikey|api[-_]key|secret|clientsecret|client[-_]secret|"
                      r"privatekey|private[-_]key|accesskey|access[-_]key|secretkey|secret[-_]key)$", re.I)
CRED_ENV = re.compile(r"pass|secret|token|key|cred|auth", re.I)
SYSTEM_NS = ("kube-system", "kube-public", "kube-node-lease", "gke-managed-system", "gmp-system")

# Output caps; each has a flag that lifts it.
CAP_GROUPS = 40      # health: owner groups (--max-rows)
CAP_LIST = 12        # card sections (--all)
CAP_EVENTS = 8       # events per why/show (--all)
CAP_FIND = 40        # find rows (--max-rows)
LOG_TAIL = 20        # why: log lines per failing container (--tail)

# What to do about each failure reason. The class decides the advice; the snapshot gives the evidence.
ADVICE = {
    "CrashLoopBackOff": "the container exits right after start: read the previous instance's logs; check "
                        "command/args, config and the services it needs at startup",
    "Error": "the container exited non-zero: read its logs",
    "Killed": "SIGKILL (exit 137) without an OOMKilled record: usually the memory limit (compare it with "
              "peak usage), otherwise a failed liveness probe (check Unhealthy events)",
    "OOMKilled": "memory limit too low for the workload (or a leak): compare the limit with peak usage, "
                 "raise the limit or fix the leak",
    "ImagePullBackOff": "image name/tag wrong, registry unreachable, or missing imagePullSecrets",
    "ErrImagePull": "image name/tag wrong, registry unreachable, or missing imagePullSecrets",
    "InvalidImageName": "the image reference does not parse",
    "CreateContainerConfigError": "a referenced ConfigMap/Secret (or one of its keys) does not exist",
    "CreateContainerError": "the runtime could not create the container: see the message (mounts, "
                            "security context, command)",
    "Unschedulable": "no node fits: the message lists each node's reason (requests vs free capacity, "
                     "nodeSelector/affinity, taints, PVC zone)",
    "ContainerCreating": "stuck before start: usually a volume (FailedMount events) or the CNI",
    "ProbeFailing": "the readiness/liveness probe fails: check the probe path/port and app startup time",
    "NotReady": "running but not Ready: check readiness probe events and app logs",
    "Evicted": "the kubelet evicted the pod under node pressure (memory/disk): see the message",
    "NoPods": "the Service selector matches no pod: compare its labels with the workload's pod labels",
    "NoReadyEndpoints": "the Service's pods exist but none is Ready: fix the pods",
    "missing": "a referenced object does not exist: create it or fix the reference",
    "Pending": "the claim is not bound: check the StorageClass and the provisioner's events",
    "ReplicaFailure": "the controller cannot create pods: quota, LimitRange, admission webhook or "
                      "PodSecurity (message says which)",
    "ProgressDeadlineExceeded": "the rollout stalled: the new pods never became available",
    "BackoffLimitExceeded": "the Job's pods kept failing: read the last pod's logs",
    "DeadlineExceeded": "the Job ran past activeDeadlineSeconds",
    "FailedGetResourceMetric": "the HPA has no metric: target pods lack resource requests or "
                               "metrics-server is down",
    "NodeNotReady": "the kubelet stopped reporting: node down, network, or kubelet failure",
    "NodeLost": "the pod's node stopped reporting: after the eviction timeout (5 min by default) its pods are replaced "
                "elsewhere, unless a nodeSelector/affinity, a local volume or a missing toleration ties them to that node",
    "WebhookUnavailable": "an admission webhook has no backend: with failurePolicy Fail it blocks "
                          "creating or updating matched objects",
    "ServiceNotFound": "the aggregated API's backend Service is gone: its API group is unavailable",
    "FailedDiscoveryCheck": "the aggregated API's backend does not answer: check its pods",
    "QuotaExhausted": "the namespace ResourceQuota is used up: new pods are rejected",
    "UpgradeFailed": "the upgrade's objects did not become ready in time (or a hook failed): the failing objects "
                     "deployed by the release are why. Fix the chart/values and upgrade again through GitOps, or have "
                     "an operator roll back to the last good revision",
    "InstallFailed": "the install's objects did not become ready (or a hook failed): fix them; the release must be "
                     "uninstalled or upgraded by an operator before a clean retry",
    "PendingOperation": "a helm operation was interrupted (CI job killed, client timeout) and left its lock: an operator "
                        "rolls back to the last good revision (`helm rollback NAME REV`) before any new upgrade can run; "
                        "then find out why the interrupted one hung",
    "DeployedButFailing": "helm reports the release deployed (it did not wait for readiness), but objects it deployed "
                          "fail: the release is only as healthy as the objects listed below",
    "RolloutStuck": "the new revision's pods fail while the old revision keeps serving: fix the change that "
                    "went into the new pod template (image, config, probes), or roll the manifest back",
    "RolloutPartitioned": "updateStrategy.rollingUpdate.partition holds older ordinals at the previous revision: "
                          "lower partition to 0 when ready to complete the rollout",
    "LastRunFailed": "the CronJob's last scheduled run did not succeed (and no job is active): inspect recent "
                     "failed Jobs or pod logs, or adjust backoffLimit/ttlSecondsAfterFinished",
}


class QueryError(Exception):
    pass


# --------------------------------------------------------------------------- kubectl (read-only)

# A Claude Code sandbox has no network route of its own: traffic leaves through its proxy
# (HTTPS_PROXY), and it sets NO_PROXY to every private range, so kubectl dials a private API server
# (minikube, a private GKE endpoint) directly and gets "network is unreachable". When that happens
# and a proxy is set, kubectl is re-run through the proxy with NO_PROXY cleared, and every later
# call in this process goes that way too. Wherever the direct route works, nothing changes.
_VIA_PROXY = False


def _kubectl_env():
    if not _VIA_PROXY:
        return None
    env = dict(os.environ)
    env.pop("NO_PROXY", None)
    env.pop("no_proxy", None)
    return env


def kubectl(ctx, args, timeout=60):
    """Run one read-only kubectl call; returns (rc, stdout, stderr)."""
    global _VIA_PROXY
    verb = args[0]
    if verb not in ("get", "api-resources", "logs", "version") and args[:2] != ["config", "current-context"]:
        raise SystemExit(f"kubegraph: refusing a kubectl call that is not read-only: {' '.join(args)}")
    cmd = [KUBECTL] + (["--context", ctx] if ctx else []) + list(args)
    for _attempt in (1, 2):
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=_kubectl_env())
        except FileNotFoundError:
            raise SystemExit(f"kubegraph: {KUBECTL} not found (set KUBEGRAPH_KUBECTL)") from None
        except subprocess.TimeoutExpired:
            return 124, "", f"timed out after {timeout}s"
        if (p.returncode != 0 and not _VIA_PROXY and "network is unreachable" in p.stderr
                and (os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy"))):
            _VIA_PROXY = True
            continue
        break
    return p.returncode, p.stdout, p.stderr


def reach_hint(err):
    """What to do when the API server cannot be reached from a sandbox (empty when not that case):
    the direct dial is unreachable, or the call went through the proxy and the proxy refused it
    ("user denied", 2026-11-26). An RBAC "Forbidden" on a direct call gets no sandbox advice."""
    direct = "network is unreachable" in err
    refused = _VIA_PROXY and re.search(r"user denied|proxyconnect|Forbidden", err)
    if not (direct or refused):
        return ""
    host = re.search(r"dial tcp ([^\s:]+:\d+)", err) or re.search(r"https://([^/\s\"]+)", err)
    entry = f'"{host.group(1)}"' if host else '"<api-server-host>:<port>"'
    return (f"\n  a sandboxed session reaches the API server only through its proxy: allow it in "
            f"settings.json, sandbox.network.allowedDomains: [{entry}] (kubegraph already routes "
            f"its kubectl calls through the proxy; a kubectl you run yourself needs NO_PROXY= no_proxy=)")


def clean_err(err):
    """kubectl stderr without client-side discovery noise (memcache lines about unavailable API groups)."""
    return [l for l in err.strip().splitlines()
            if l and "memcache.go" not in l and "couldn't get resource list" not in l]


def current_context():
    # no kubectl on PATH (CI, an offline review of saved snapshots) counts as no context: same hint
    if shutil.which(KUBECTL) is None:
        rc, out, err = 127, "", f"{KUBECTL} not found"
    else:
        rc, out, err = kubectl(None, ["config", "current-context"], timeout=15)
    if rc != 0 or not out.strip():
        # name the saved snapshots: an offline one (`snapshot --from`) is queried by its own context
        saved = sorted({f[:-3] for d in DB_DIRS if os.path.isdir(d) for f in os.listdir(d) if f.endswith(".db")})
        hint = f" (snapshots here: {', '.join(saved)})" if saved else ""
        raise SystemExit(f"kubegraph: no current kubectl context ({err.strip()}); pass --context{hint}")
    return out.strip()


def parse_api_resources(text):
    """`kubectl api-resources -o wide` table -> [{name, short, group, namespaced, kind, verbs}].
    Columns are located from the header, so an empty SHORTNAMES cell does not shift the row."""
    lines = [l for l in text.splitlines() if l.strip()]
    if not lines:
        return []
    hdr = lines[0]
    cols = [c for c in ("NAME", "SHORTNAMES", "APIVERSION", "APIGROUP", "NAMESPACED", "KIND", "VERBS", "CATEGORIES")
            if re.search(rf"(^|\s){c}(\s|$)", hdr)]
    starts = sorted((re.search(rf"(^|\s)({c})(\s|$)", hdr).start(2), c) for c in cols)
    out = []
    for line in lines[1:]:
        row = {}
        for i, (pos, c) in enumerate(starts):
            end = starts[i + 1][0] if i + 1 < len(starts) else None
            row[c] = line[pos:end].strip()
        if "APIVERSION" in row:
            av = row["APIVERSION"]
            group = av.split("/")[0] if "/" in av else ""
        else:
            group = row.get("APIGROUP", "")
        verbs = row.get("VERBS", "").strip("[]").split()
        out.append({"name": row.get("NAME", ""), "short": [s for s in row.get("SHORTNAMES", "").split(",") if s],
                    "group": group, "namespaced": row.get("NAMESPACED", "").lower() == "true",
                    "kind": row.get("KIND", ""), "verbs": verbs})
    return [r for r in out if r["name"] and r["kind"]]


def qname(res):
    return res["name"] if not res["group"] else f"{res['name']}.{res['group']}"


# --------------------------------------------------------------------------- sanitizing

def _redact(node, parent_key=""):
    if isinstance(node, dict):
        # env entries: keep the name and the valueFrom reference; drop credential-looking values
        if "name" in node and "value" in node and parent_key == "env" and CRED_ENV.search(str(node["name"])):
            node["value"] = "<redacted>"
        for k, v in list(node.items()):
            if isinstance(v, str) and CRED_KEY.match(k):
                node[k] = "<redacted>"
            elif k == "caBundle":
                node[k] = "<dropped>"
            else:
                _redact(v, k)
    elif isinstance(node, list):
        for v in node:
            _redact(v, parent_key)


HELM_SOURCES_CAP = 2000     # rendered objects kept per release revision


def _doc_kind_name(doc):
    """(kind, name) of one YAML document, from its top-level `kind:` and `metadata` (block or flow); line-based."""
    kind = name = None
    in_md, md_indent = False, None
    for l in doc.splitlines():
        m = _YAML_TOP.match(l)
        if m and kind is None:
            kind = m.group(1)
            continue
        if l.startswith("metadata:"):
            rest = l[len("metadata:"):].strip()
            if rest.startswith("{"):
                mn = re.search(_FLOW_KEY.format("name"), rest)
                name = name or (mn.group(1) if mn else None)
            else:
                in_md = True
            continue
        if in_md:
            if l and not l[0].isspace():
                in_md = False
                continue
            if not l.strip() or l.strip().startswith("#"):
                continue
            indent = len(l) - len(l.lstrip())
            md_indent = md_indent or indent
            m = re.match(r"\s+name:\s*['\"]?([^'\"\s#]+)", l)
            if indent == md_indent and m:
                name = name or m.group(1)
    return kind, name


def helm_release_payload(obj):
    """Which chart template rendered each object of a Helm 3 release revision (storage Secret type
    helm.sh/release.v1, or a ConfigMap labelled owner=helm: base64 of gzip of the release JSON, base64 once
    more as Secret data). Decoded in memory while the object is sanitized; only the chart's name and version
    and [kind, name, template path, apiVersion] per rendered object (the manifest's `# Source:` lines, hooks
    included) are returned. The values (`config`), the manifest and everything else are dropped with the data."""
    blob = (obj.get("data") or {}).get("release")
    if not isinstance(blob, str):
        return None
    try:
        raw = base64.b64decode(blob)
        if obj.get("kind") == "Secret":
            raw = base64.b64decode(raw)
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        rel = json.loads(raw)
    except (ValueError, OSError, EOFError, binascii.Error):
        return None
    if not isinstance(rel, dict):
        return None
    cmd = (rel.get("chart") or {}).get("metadata") or {}
    sources = []
    for doc in re.split(r"^---[ \t]*$", rel.get("manifest") or "", flags=re.M):
        src = re.search(r"^# Source: (\S+)", doc, re.M)
        kind, name = _doc_kind_name(doc)
        api = re.search(r"^apiVersion:\s*['\"]?([\w./-]+)", doc, re.M)
        if src and kind and name:
            sources.append([kind, name, src.group(1), api.group(1) if api else ""])
    for h in rel.get("hooks") or []:
        if isinstance(h, dict) and h.get("path") and h.get("kind") and h.get("name"):
            api = re.search(r"^apiVersion:\s*['\"]?([\w./-]+)", str(h.get("manifest") or ""), re.M)
            sources.append([h["kind"], h["name"], h["path"], api.group(1) if api else ""])
    return {"chart": str(cmd.get("name") or ""), "version": str(cmd.get("version") or ""),
            "sources": sources[:HELM_SOURCES_CAP]}


def _der_read_tlv(buf, pos):
    """Read one ASN.1 DER tag-length-value item at pos -> (tag, value_bytes, next_pos)."""
    if pos >= len(buf):
        raise ValueError("truncated DER")
    tag = buf[pos]
    pos += 1
    if (tag & 0x1F) == 0x1F:
        while pos < len(buf) and (buf[pos] & 0x80):
            pos += 1
        if pos >= len(buf):
            raise ValueError("truncated DER tag")
        pos += 1
    if pos >= len(buf):
        raise ValueError("truncated DER length")
    lb = buf[pos]
    pos += 1
    if lb < 0x80:
        length = lb
    else:
        n = lb & 0x7F
        if n == 0 or pos + n > len(buf):
            raise ValueError("invalid DER length")
        length = int.from_bytes(buf[pos:pos + n], "big")
        pos += n
    if pos + length > len(buf):
        raise ValueError("truncated DER value")
    return tag, buf[pos:pos + length], pos + length


def _parse_asn1_time(tag, raw_bytes):
    s = raw_bytes.decode("ascii")
    if tag == 0x17:  # UTCTime: YYMMDDHHMM[SS]Z
        m = re.match(r"^(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})?Z$", s)
        if not m:
            raise ValueError(f"invalid UTCTime {s!r}")
        yy = int(m.group(1))
        year = 1900 + yy if yy >= 50 else 2000 + yy
        mo, dy, hr, mn, sc = int(m.group(2)), int(m.group(3)), int(m.group(4)), int(m.group(5)), int(m.group(6) or 0)
    elif tag == 0x18:  # GeneralizedTime: YYYYMMDDHHMMSS[.fff]Z
        m = re.match(r"^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})(?:\.\d+)?Z$", s)
        if not m:
            raise ValueError(f"invalid GeneralizedTime {s!r}")
        year, mo, dy, hr, mn, sc = (int(m.group(k)) for k in range(1, 7))
    else:
        raise ValueError(f"unexpected ASN.1 time tag 0x{tag:02x}")
    return dt.datetime(year, mo, dy, hr, mn, sc, tzinfo=dt.timezone.utc)


def _tls_cert_meta(crt_value):
    """Pure-Python stdlib ASN.1 DER Validity parser for kubernetes.io/tls tls.crt only.
    Handles multi-cert PEM chains (reads first leaf cert) and malformed certs safely without
    touching tls.key or spawning subprocesses."""
    if not isinstance(crt_value, str) or not crt_value.strip():
        return {"parseError": "missing or empty tls.crt"}
    try:
        if "-----BEGIN CERTIFICATE-----" in crt_value:
            raw_bytes = crt_value.encode("ascii", errors="strict")
        else:
            raw_bytes = base64.b64decode(re.sub(r"\s+", "", crt_value), validate=True)
        begin_marker = b"-----BEGIN CERTIFICATE-----"
        end_marker = b"-----END CERTIFICATE-----"
        if begin_marker in raw_bytes:
            start = raw_bytes.index(begin_marker) + len(begin_marker)
            end = raw_bytes.find(end_marker, start)
            if end < 0:
                raise ValueError("unterminated PEM certificate")
            der = base64.b64decode(re.sub(rb"\s+", b"", raw_bytes[start:end]), validate=True)
        elif raw_bytes.startswith(b"\x30"):
            der = raw_bytes
        else:
            raise ValueError("no PEM/DER certificate found")
        tag, cert_body, _ = _der_read_tlv(der, 0)
        if tag != 0x30:
            raise ValueError("Certificate is not a SEQUENCE")
        tag, tbs_body, _ = _der_read_tlv(cert_body, 0)
        if tag != 0x30:
            raise ValueError("TBSCertificate is not a SEQUENCE")
        pos = 0
        tag, _, nxt = _der_read_tlv(tbs_body, pos)
        if tag == 0xA0:  # optional explicit [0] version
            pos = nxt
            tag, _, nxt = _der_read_tlv(tbs_body, pos)
        if tag != 0x02:  # serialNumber INTEGER
            raise ValueError("expected serialNumber")
        pos = nxt
        tag, _, pos = _der_read_tlv(tbs_body, pos)  # signature AlgorithmIdentifier
        if tag != 0x30:
            raise ValueError("expected signature AlgorithmIdentifier")
        tag, _, pos = _der_read_tlv(tbs_body, pos)  # issuer Name
        if tag != 0x30:
            raise ValueError("expected issuer Name")
        tag, val_body, _ = _der_read_tlv(tbs_body, pos)  # Validity SEQUENCE
        if tag != 0x30:
            raise ValueError("expected Validity SEQUENCE")
        nb_tag, _, vpos = _der_read_tlv(val_body, 0)
        if nb_tag not in (0x17, 0x18):
            raise ValueError("expected notBefore")
        na_tag, na_bytes, _ = _der_read_tlv(val_body, vpos)
        not_after = _parse_asn1_time(na_tag, na_bytes)
        return {
            "notAfter": not_after.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "expired": not_after.timestamp() <= time.time(),
        }
    except (ValueError, binascii.Error, UnicodeEncodeError, UnicodeDecodeError) as e:
        return {"parseError": str(e)[:120]}


CM_SKIP_NAMES = {"kube-root-ca.crt", "istio-ca-root-cert"}
CM_VAL_CAP = 8192           # max chars kept per ConfigMap key
CM_TOTAL_CAP = 32768        # max chars kept across all keys of one ConfigMap
_CM_PEM_PRIV_RE = re.compile(r"-----BEGIN [^-]*PRIVATE KEY-----[\s\S]*?-----END [^-]*PRIVATE KEY-----")
_CM_PEM_CERT_RE = re.compile(r"-----BEGIN CERTIFICATE-----[\s\S]*?-----END CERTIFICATE-----")
_CM_INLINE_CRED_RE = re.compile(
    r"""(?mi)^([ \t\-]*(?:export[ \t]+)?["']?([A-Za-z0-9_.\-]*?(?:password|passwd|pwd|secret|api[_-]?key|private[_-]?key|access[_-]?key|secret[_-]?key|client[_-]?secret|token|credential|creds|auth[_-]?key|signing[_-]?key|encryption[_-]?key|jwt[_-]?secret|db[_-]?pass)[A-Za-z0-9_.\-]*)["']?[ \t]*[:=][ \t]*)(.+?)$"""
)
_CM_TOKEN_RE = re.compile(
    r"\b(?:ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}|"
    r"AIza[0-9A-Za-z_\-]{30,}|xox[bpas]-[0-9A-Za-z\-]{10,}|sk-[A-Za-z0-9]{20,})\b"
)


def _sanitize_cm_data(name, owner, raw_data):
    """Retain ConfigMap text values with credential redaction and size caps; skip Helm/CA CMs."""
    if owner == "helm" or name in CM_SKIP_NAMES or not isinstance(raw_data, dict):
        return {}
    out, total = {}, 0

    def _redact_line(m):
        if _hygiene_benign_name(m.group(2)):
            return m.group(0)
        return m.group(1) + "<redacted>"

    for k in sorted(raw_data):
        v = raw_data[k]
        if not isinstance(v, str):
            continue
        if _HYGIENE_CM_KEY.search(k) and not _hygiene_benign_name(k):
            sv = "<redacted>"
        else:
            sv = _CM_PEM_PRIV_RE.sub("<redacted>", v)
            if k.lower().endswith((".crt", ".pem", ".der", ".p12", ".jks")) and "<redacted>" not in sv:
                sv = "<cert dropped>"
            else:
                sv = _CM_PEM_CERT_RE.sub("<cert dropped>", sv)
                sv = _CM_INLINE_CRED_RE.sub(_redact_line, sv)
                sv = _CM_TOKEN_RE.sub("<redacted>", sv)
        if len(sv) > CM_VAL_CAP:
            sv = sv[:CM_VAL_CAP] + f"\n... <truncated {len(sv) - CM_VAL_CAP} chars>"
        if total + len(sv) > CM_TOTAL_CAP and out:
            out[k] = f"<truncated: ConfigMap data cap ({CM_TOTAL_CAP} chars) reached>"
            continue
        out[k] = sv
        total += len(sv)
    return out


def sanitize(obj):
    """Strip what must not be stored (secret values) and what only costs space."""
    md = obj.get("metadata") or {}
    md.pop("managedFields", None)
    ann = md.get("annotations") or {}
    if LAST_APPLIED in ann:
        ann[LAST_APPLIED] = "<dropped>"
    kind = obj.get("kind")
    if (kind == "Secret" or kind == "ConfigMap") and "dataKeys" not in obj:   # idempotent: --save re-sanitizes
        owner = ((md.get("labels") or {}).get("owner") or "").lower()
        if obj.get("type") == "helm.sh/release.v1" or (kind == "ConfigMap" and owner == "helm"):
            h = helm_release_payload(obj)
            if h:
                obj["helmRelease"] = h
        if kind == "Secret" and obj.get("type") == "kubernetes.io/tls":
            raw_data = obj.get("data")
            if isinstance(raw_data, dict) and "tls.crt" in raw_data:
                obj["tlsMeta"] = _tls_cert_meta(raw_data["tls.crt"])
        if kind == "ConfigMap":
            cm_data = _sanitize_cm_data(md.get("name") or "", owner, obj.get("data"))
            if cm_data:
                obj["cmData"] = cm_data
        keys = sorted(set((obj.get("data") or {}).keys()) | set((obj.get("stringData") or {}).keys())
                      | set((obj.get("binaryData") or {}).keys()))
        for k in ("data", "stringData", "binaryData"):
            obj.pop(k, None)
        obj["dataKeys"] = keys
    if kind == "CustomResourceDefinition":
        for v in (obj.get("spec") or {}).get("versions") or []:
            v.pop("schema", None)
        (obj.get("spec") or {}).pop("validation", None)
    _redact(obj)
    return obj


# --------------------------------------------------------------------------- quantities and time

def cpu(q):
    if q in (None, ""):
        return 0.0
    s = str(q)
    for suf, mul in (("n", 1e-9), ("u", 1e-6), ("m", 1e-3)):
        if s.endswith(suf):
            return float(s[:-1]) * mul
    return float(s)


_MEM = {"Ki": 1024, "Mi": 1024 ** 2, "Gi": 1024 ** 3, "Ti": 1024 ** 4, "Pi": 1024 ** 5, "Ei": 1024 ** 6,
        "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9, "T": 1e12, "P": 1e15, "E": 1e18, "m": 1e-3}


def mem(q):
    if q in (None, ""):
        return 0.0
    s = str(q)
    for suf in sorted(_MEM, key=len, reverse=True):
        if s.endswith(suf):
            return float(s[: -len(suf)]) * _MEM[suf]
    return float(s)


def fcpu(c):
    return f"{c:.2f}" if c < 10 else f"{c:.0f}"


def fmem(b):
    if b >= 1024 ** 3:
        return f"{b / 1024 ** 3:.1f}Gi"
    return f"{b / 1024 ** 2:.0f}Mi"


def ts(s):
    if not s:
        return None
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def ago(seconds):
    if seconds is None:
        return "?"
    s = int(max(seconds, 0))
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if s >= n:
            return f"{s // n}{unit}"
    return f"{s}s"


def pod_requests(spec):
    """Effective pod requests: max(sum of containers, largest init container); requests default to limits."""
    def one(c):
        r = (c.get("resources") or {})
        req, lim = r.get("requests") or {}, r.get("limits") or {}
        return cpu(req.get("cpu", lim.get("cpu"))), mem(req.get("memory", lim.get("memory")))
    main = [one(c) for c in spec.get("containers") or []]
    init = [one(c) for c in spec.get("initContainers") or []]
    c = sum(x[0] for x in main); m = sum(x[1] for x in main)
    if init:
        c = max(c, max(x[0] for x in init)); m = max(m, max(x[1] for x in init))
    return c, m


# --------------------------------------------------------------------------- health per kind

def cond_map(st):
    return {c.get("type"): c for c in (st or {}).get("conditions") or [] if isinstance(c, dict)}


def pod_health(o, now):
    st, spec, md = o.get("status") or {}, o.get("spec") or {}, o.get("metadata") or {}
    phase = st.get("phase", "Unknown")
    statuses = st.get("containerStatuses") or []
    ready = sum(1 for c in statuses if c.get("ready"))
    total = len(spec.get("containers") or [])
    restarts = sum(c.get("restartCount", 0) for c in statuses)
    node = spec.get("nodeName") or "-"
    summary = f"{phase} {ready}/{total} ready, {restarts} restarts, node {node}"
    age = now - (ts(md.get("creationTimestamp")) or now)
    if md.get("deletionTimestamp"):
        late = now - (ts(md["deletionTimestamp"]) or now)
        if late > 120:
            return "warn", "StuckTerminating", f"terminating for {ago(late)} (finalizers {md.get('finalizers') or []})"
    if st.get("reason") == "Evicted":
        return "fail", "Evicted", (st.get("message") or "")[:200]
    if phase == "Succeeded":
        return "ok", "Completed", summary
    # container-level causes, init containers first (they block the rest)
    for init, group in ((True, st.get("initContainerStatuses") or []), (False, statuses)):
        for cs in group:
            state, last = cs.get("state") or {}, (cs.get("lastState") or {}).get("terminated") or {}
            w, t = state.get("waiting"), state.get("terminated")
            who = f"{'init container' if init else 'container'} {cs.get('name')}"
            if w and w.get("reason") not in (None, "ContainerCreating", "PodInitializing"):
                r = w["reason"]
                if last.get("reason") == "OOMKilled":
                    return "fail", "OOMKilled", f"{who} OOMKilled (exit {last.get('exitCode')}), now {r}, {cs.get('restartCount', 0)} restarts{limit_note(spec, cs.get('name'))}"
                if r == "CrashLoopBackOff" and last.get("exitCode") == 137:
                    r = "Killed"   # SIGKILL without an OOMKilled record: memory limit or liveness kill
                if r in ("CrashLoopBackOff", "Killed") and last:
                    return "fail", r, f"{who} exit {last.get('exitCode')} ({last.get('reason')}), {cs.get('restartCount', 0)} restarts{exit_note(last.get('exitCode'), spec, cs.get('name'))}"
                return "fail", r, f"{who}: {(w.get('message') or r)[:200]}"
            # a crash cycle: the previous instance died within minutes of starting. One that ran for hours and
            # stopped with its node (a reboot) is not why the pod is unready now.
            lived = (ts(last.get("finishedAt")) or 0) - (ts(last.get("startedAt")) or 0)
            if not cs.get("ready") and cs.get("restartCount", 0) > 0 and last and lived < 600 and "terminated" not in state:
                # between restarts the container shows Running: the last termination is the cause
                r = last.get("reason") or "Error"
                return "fail", r, f"{who} exit {last.get('exitCode')} ({r}), {cs.get('restartCount', 0)} restarts{limit_note(spec, cs.get('name')) if r == 'OOMKilled' else exit_note(last.get('exitCode'), spec, cs.get('name'))}"
            if t and t.get("exitCode", 0) != 0:   # just exited (the kubelet restarts it, or the pod failed)
                r = t.get("reason") or "Error"
                return "fail", r, f"{who} exit {t.get('exitCode')} ({r}){limit_note(spec, cs.get('name')) if r == 'OOMKilled' else exit_note(t.get('exitCode'), spec, cs.get('name'))}"
    if phase == "Failed":
        return "fail", st.get("reason") or "Failed", (st.get("message") or summary)[:200]
    if phase == "Unknown":
        return "fail", "Unknown", "pod status unknown: its node stopped reporting"
    conds = cond_map(st)
    sched = conds.get("PodScheduled")
    if phase == "Pending" and sched and sched.get("status") == "False":
        return "fail", sched.get("reason") or "Unschedulable", (sched.get("message") or "")[:300]
    if phase == "Pending":
        waiting_init = next(
            (f"init container {ic.get('name')} {(ic.get('state') or {}).get('waiting', {}).get('reason')}"
             for ic in (st.get("initContainerStatuses") or [])
             if ((ic.get("state") or {}).get("waiting") or {}).get("reason") in ("ContainerCreating", "PodInitializing")),
            None,
        )
        suffix = f" ({waiting_init})" if waiting_init else ""
        if age > 120:
            return "fail", "ContainerCreating", f"pending for {ago(age)}{suffix}"
        return "warn", "Starting", f"pending for {ago(age)}{suffix}"
    # native sidecar initContainers (restartPolicy: Always) must also be ready once past startup grace
    sidecar_names = {c.get("name") for c in (spec.get("initContainers") or []) if c.get("restartPolicy") == "Always"}
    for ic in st.get("initContainerStatuses") or []:
        if ic.get("name") in sidecar_names and not ic.get("ready") and age > 120:
            return "fail", "NotReady", f"init sidecar {ic.get('name')} not ready; {summary}"
    if total and ready < total:
        not_started = [cs.get("name") for cs in statuses if cs.get("started") is False]
        extra = f"; startupProbe not passed ({', '.join(not_started)})" if not_started else ""
        if age > 120:
            return "fail", "NotReady", summary + extra
        return "warn", "Starting", summary + extra
    for cs in statuses:
        last = (cs.get("lastState") or {}).get("terminated") or {}
        lived = (ts(last.get("finishedAt")) or 0) - (ts(last.get("startedAt")) or 0)
        # restarts count only when the last instance died young (or of OOM): node reboots restart everything
        if (cs.get("restartCount", 0) >= 3 and last and lived < 600) or last.get("reason") == "OOMKilled":
            return "warn", "Restarting", f"container {cs.get('name')} {cs.get('restartCount', 0)} restarts, last exit {last.get('exitCode')} ({last.get('reason')})"
    return "ok", "Running", summary


def exit_note(code, spec, cname):
    if code == 137:
        return f" (137 = SIGKILL: out of memory{limit_note(spec, cname)}, or a failed liveness probe)"
    if code == 143:
        return " (143 = SIGTERM)"
    return ""


def limit_note(spec, cname):
    for c in (spec.get("containers") or []) + (spec.get("initContainers") or []):
        if c.get("name") == cname:
            lim = ((c.get("resources") or {}).get("limits") or {}).get("memory")
            return f", memory limit {lim}" if lim else ", no memory limit"
    return ""


def replicas_health(kind, o):
    spec, st = o.get("spec") or {}, o.get("status") or {}
    conds = cond_map(st)
    want = spec.get("replicas", 1)
    ready = st.get("readyReplicas", 0) or 0
    avail = st.get("availableReplicas", ready) or 0
    summary = f"{ready}/{want} ready"
    rf = conds.get("ReplicaFailure")
    if rf and rf.get("status") == "True":
        return "fail", "ReplicaFailure", f"{summary}; {(rf.get('message') or '')[:250]}"
    pr = conds.get("Progressing")
    if pr and pr.get("status") == "False":
        return "fail", pr.get("reason") or "ProgressDeadlineExceeded", f"{summary}; {(pr.get('message') or '')[:200]}"
    if want == 0:
        return "ok", "ScaledToZero", "0 replicas"
    if kind == "Deployment" and avail == 0 or kind != "Deployment" and ready == 0:
        return "fail", "Unavailable", f"0/{want} available"
    if ready < want:
        return "warn", "Degraded", summary
    if kind == "Deployment" and (st.get("updatedReplicas", want) or 0) < want:
        return "warn", "RollingOut", f"{summary}, {st.get('updatedReplicas', 0)}/{want} updated"
    if kind == "StatefulSet" and st.get("updateRevision") and st.get("currentRevision") and st["updateRevision"] != st["currentRevision"]:
        upd = st.get("updatedReplicas")
        strat = spec.get("updateStrategy") or {}
        part = ((strat.get("rollingUpdate")) or {}).get("partition") or 0
        if part > 0 and upd is not None and upd <= want - part:
            return "warn", "RolloutPartitioned", f"{summary}, {upd}/{want} updated (partition={part})"
        if strat.get("type", "RollingUpdate") != "OnDelete" and upd is not None and upd < want:
            return "warn", "RollingOut", f"{summary}, {upd}/{want} updated"
    return "ok", "Ready", summary


def daemonset_health(o):
    st = o.get("status") or {}
    want, ready = st.get("desiredNumberScheduled", 0), st.get("numberReady", 0)
    unavail = st.get("numberUnavailable") or 0
    updated = st.get("updatedNumberScheduled")
    summary = f"{ready}/{want} ready"
    if st.get("numberMisscheduled"):
        return "warn", "Misscheduled", f"{summary}, {st['numberMisscheduled']} misscheduled"
    if want and ready == 0:
        return "fail", "Unavailable", summary
    if want and (ready < want or unavail > 0):
        return "warn", "Degraded", f"{summary}, {unavail} unavailable" if unavail else summary
    if want and updated is not None and updated < want:
        return "warn", "RollingOut", f"{summary}, {updated}/{want} updated"
    return "ok", "Ready", summary


def job_health(o):
    st, spec = o.get("status") or {}, o.get("spec") or {}
    conds = cond_map(st)
    f = conds.get("Failed")
    if f and f.get("status") == "True":
        return "fail", f.get("reason") or "Failed", f"{st.get('failed', 0)} failed pods; {(f.get('message') or '')[:200]}"
    c = conds.get("Complete")
    if c and c.get("status") == "True":
        return "ok", "Complete", f"{st.get('succeeded', 0)} succeeded"
    if spec.get("suspend"):
        return "ok", "Suspended", "suspended"
    return "ok", "Running", f"{st.get('active', 0)} active, {st.get('failed', 0)} failed"


def node_health(o):
    st, spec = o.get("status") or {}, o.get("spec") or {}
    conds = cond_map(st)
    alloc = st.get("allocatable") or {}
    summary = f"allocatable cpu {fcpu(cpu(alloc.get('cpu')))} mem {fmem(mem(alloc.get('memory')))}"
    r = conds.get("Ready")
    if not r or r.get("status") != "True":
        return "fail", "NodeNotReady", f"Ready={r.get('status') if r else '?'} {(r or {}).get('message', '')[:200]}"
    for p in ("MemoryPressure", "DiskPressure", "PIDPressure", "NetworkUnavailable"):
        if (conds.get(p) or {}).get("status") == "True":
            return "fail", p, (conds[p].get("message") or p)[:200]
    if spec.get("unschedulable"):
        return "warn", "Cordoned", "unschedulable (cordoned): no new pods land here"
    return "ok", "Ready", summary


def pvc_health(o):
    st = o.get("status") or {}
    phase = st.get("phase", "Pending")
    spec = o.get("spec") or {}
    size = ((spec.get("resources") or {}).get("requests") or {}).get("storage", "?")
    summary = f"{phase} {size} class {spec.get('storageClassName', '-')}"
    if phase == "Bound":
        return "ok", "Bound", summary
    if phase == "Lost":
        return "fail", "Lost", "its PersistentVolume is gone"
    return "fail", "Pending", summary


def pv_health(o):
    st, spec = o.get("status") or {}, o.get("spec") or {}
    phase = st.get("phase", "?")
    summary = f"{phase} {(spec.get('capacity') or {}).get('storage', '?')} {spec.get('persistentVolumeReclaimPolicy', '')}"
    if phase == "Failed":
        return "fail", "Failed", (st.get("message") or summary)[:200]
    if phase == "Released":
        return "warn", "Released", f"{summary}: claim deleted, the disk is kept (and billed) until the PV is removed"
    return "ok", phase, summary


def hpa_health(o):
    st, spec = o.get("status") or {}, o.get("spec") or {}
    summary = f"{st.get('currentReplicas', '?')}->{st.get('desiredReplicas', '?')} replicas (min {spec.get('minReplicas', 1)} max {spec.get('maxReplicas', '?')})"
    conds = cond_map(st)
    if not conds:
        raw = ((o.get("metadata") or {}).get("annotations") or {}).get("autoscaling.alpha.kubernetes.io/conditions")
        if raw:
            try:
                conds = {c.get("type"): c for c in json.loads(raw)}
            except ValueError:
                pass
    for t in ("AbleToScale", "ScalingActive"):
        c = conds.get(t)
        if c and c.get("status") == "False":
            return "fail", c.get("reason") or t, f"{summary}; {(c.get('message') or '')[:200]}"
    lim = conds.get("ScalingLimited")
    if lim and lim.get("status") == "True" and lim.get("reason") == "TooManyReplicas":
        return "warn", "AtMaxReplicas", f"{summary}; {(lim.get('message') or '')[:150]}"
    return "ok", "Active", summary


def apiservice_health(o):
    c = cond_map(o.get("status")).get("Available")
    if (o.get("spec") or {}).get("service") is None:
        return "ok", "Local", "served by kube-apiserver"
    if c and c.get("status") != "True":
        return "fail", c.get("reason") or "Unavailable", (c.get("message") or "")[:250]
    return "ok", "Available", "available"


def crd_health(o):
    conds = cond_map(o.get("status"))
    for t in ("Established", "NamesAccepted"):
        c = conds.get(t)
        if c and c.get("status") == "False":
            return "fail", c.get("reason") or t, (c.get("message") or "")[:200]
    return "ok", "Established", f"{(o.get('spec') or {}).get('group')} {((o.get('spec') or {}).get('names') or {}).get('kind')}"


def quota_health(o):
    st = o.get("status") or {}
    hard, used = st.get("hard") or {}, st.get("used") or {}
    full = []
    for k, h in hard.items():
        u = used.get(k)
        if u is None:
            continue
        conv = mem if any(x in k for x in ("memory", "storage")) else cpu
        try:
            if conv(h) > 0 and conv(u) >= conv(h):
                full.append(f"{k} {u}/{h}")
        except ValueError:
            continue
    if full:
        return "warn", "QuotaExhausted", "used up: " + ", ".join(full)
    return "ok", "Within", ", ".join(f"{k} {used.get(k, '0')}/{v}" for k, v in list(hard.items())[:4])


def namespace_health(o, now):
    md, st = o.get("metadata") or {}, o.get("status") or {}
    if st.get("phase") == "Terminating" and md.get("deletionTimestamp"):
        late = now - (ts(md["deletionTimestamp"]) or now)
        if late > 300:
            msgs = [c.get("message", "") for c in st.get("conditions") or [] if c.get("status") == "True"]
            return "warn", "StuckTerminating", f"terminating for {ago(late)}: {'; '.join(msgs)[:250]}"
    return "-", st.get("phase", "Active"), st.get("phase", "Active")


GOOD_TRUE = ("Ready", "Available", "Healthy", "Synced", "Reconciled", "Established", "Succeeded")
BAD_TRUE = ("Degraded", "Failed", "Stalled", "Error")


def generic_health(o):
    """Custom resources and anything else: status.conditions, phase/state, Argo CD health/sync,
    and observedGeneration lag. Objects with none of these have no health ("-")."""
    st = o.get("status")
    if not isinstance(st, dict) or not st:
        return "-", "", ""
    conds = cond_map(st)
    for t in GOOD_TRUE:
        c = conds.get(t)
        if c and c.get("status") == "False":
            return "fail", f"{t}=False" + (f" {c['reason']}" if c.get("reason") else ""), (c.get("message") or "")[:250]
    for t in BAD_TRUE:
        c = conds.get(t)
        if c and c.get("status") == "True":
            return "fail", f"{t}" + (f" {c['reason']}" if c.get("reason") else ""), (c.get("message") or "")[:250]
    phase = st.get("phase") or st.get("state")
    if isinstance(phase, str) and phase.lower() in ("failed", "error", "degraded", "crashloopbackoff"):
        return "fail", phase, (st.get("message") or st.get("reason") or "")[:250] if isinstance(st.get("message", ""), str) else ""
    health = (st.get("health") or {}).get("status") if isinstance(st.get("health"), dict) else None
    if health in ("Degraded", "Missing"):
        return "fail", f"health {health}", ((st.get("health") or {}).get("message") or "")[:250]
    sync = (st.get("sync") or {}).get("status") if isinstance(st.get("sync"), dict) else None
    if sync == "OutOfSync" or health == "Progressing":
        return "warn", f"{'OutOfSync' if sync == 'OutOfSync' else 'Progressing'}", f"sync {sync}, health {health}"
    gen, obs = (o.get("metadata") or {}).get("generation"), st.get("observedGeneration")
    if isinstance(gen, int) and isinstance(obs, int) and obs < gen:
        return "warn", "NotReconciled", f"generation {gen}, controller has seen {obs}"
    for t in ("Reconciling", "Progressing"):
        c = conds.get(t)
        if c and c.get("status") == "True" and t == "Reconciling":
            return "warn", "Reconciling", (c.get("message") or "")[:200]
    if conds or phase or health:
        s = ", ".join(f"{t}={c.get('status')}" for t, c in list(conds.items())[:3]) or f"{phase or health}"
        return "ok", "Ready", s
    return "-", "", ""


def release_health(o, now):
    """A Helm release from its storage objects' labels: the latest revision's status decides."""
    revs = o.get("revisions") or []
    if not revs:
        return "-", "", ""
    v, status, modified = revs[-1]
    ok = [r[0] for r in revs if r[1] in ("deployed", "superseded")]
    last_ok = max((r[0] for r in revs if r[1] == "deployed"), default=None) or (max(ok) if ok else None)
    age = now - (modified or now)
    prev = f"; last good revision {last_ok}" if last_ok and last_ok != v else ("; nothing was ever deployed" if not last_ok else "")
    if status == "deployed":
        return "ok", "deployed", f"revision {v} deployed {ago(age)} ago"
    if status == "failed":
        return "fail", "UpgradeFailed" if v > 1 else "InstallFailed", f"revision {v} failed {ago(age)} ago{prev}"
    if status.startswith("pending-"):
        if age > 300:   # helm's default --timeout is 5m: past it, the client that held the lock is gone
            return "fail", "PendingOperation", (f"revision {v} {status} for {ago(age)}: helm refuses every new operation "
                                                f"('another operation is in progress') until it is resolved{prev}")
        return "warn", status, f"revision {v} {status} for {ago(age)}"
    return "warn", status or "unknown", f"revision {v} {status}{prev}"


def own_health(kind, o, now):
    if kind == "Pod":
        return pod_health(o, now)
    if kind == "Release" and o.get("apiVersion") == "helm.sh/v3":
        return release_health(o, now)
    if kind in ("Deployment", "ReplicaSet", "StatefulSet", "ReplicationController"):
        h = replicas_health(kind, o)
        if kind == "ReplicaSet" and (o.get("spec") or {}).get("replicas", 1) == 0:
            return "-", "OldRevision", "0 replicas"
        return h
    if kind == "DaemonSet":
        return daemonset_health(o)
    if kind == "Job":
        return job_health(o)
    if kind == "CronJob":
        spec, st = o.get("spec") or {}, o.get("status") or {}
        last = st.get("lastScheduleTime")
        if spec.get("suspend"):
            return "ok", "Suspended", f"schedule '{spec.get('schedule')}', last run {last or 'never'}"
        last_ok = st.get("lastSuccessfulTime")
        last_t = ts(last)
        if last_t and not (st.get("active") or []) and (now - last_t) > 120 and (not last_ok or (ts(last_ok) or 0) < last_t):
            return "warn", "LastRunFailed", (f"schedule '{spec.get('schedule')}', last run {last} did not succeed "
                                             f"(last success {last_ok or 'none'})")
        return "ok", "Scheduled", f"schedule '{spec.get('schedule')}', last run {last or 'never'}"
    if kind == "Node":
        return node_health(o)
    if kind == "PersistentVolumeClaim":
        return pvc_health(o)
    if kind == "PersistentVolume":
        return pv_health(o)
    if kind == "HorizontalPodAutoscaler":
        return hpa_health(o)
    if kind == "APIService":
        return apiservice_health(o)
    if kind == "CustomResourceDefinition":
        return crd_health(o)
    if kind == "ResourceQuota":
        return quota_health(o)
    if kind == "Namespace":
        return namespace_health(o, now)
    if kind in ("Service", "Ingress", "ValidatingWebhookConfiguration", "MutatingWebhookConfiguration"):
        return "-", "", ""   # relational: set in link()
    if kind in ("ConfigMap", "Secret", "ServiceAccount"):
        keys = o.get("dataKeys")
        return "-", "", f"keys: {', '.join(keys[:8])}{' ...' if len(keys) > 8 else ''}" if keys is not None else ""
    return generic_health(o)


# --------------------------------------------------------------------------- building the graph

class Builder:
    def __init__(self, resources, now):
        self.now = now
        self.resources = resources                 # api-resources rows (may be [] offline)
        self.objs = {}                             # id -> sanitized object
        self.meta = {}                             # id -> [kind, group, ns, name]
        self.health = {}                           # id -> (health, reason, summary)
        self.edges = set()                         # (src, dst, type, detail)
        self.events = []                           # (obj, type, reason, message, count, last)
        self.by_uid = {}
        self.usage = {}                            # id -> (cpu cores, mem bytes)
        kinds = {}
        for r in resources:
            kinds.setdefault(r["kind"], set()).add(r["group"])
        self.kind_groups = kinds

    def tok(self, kind, group):
        groups = self.kind_groups.get(kind)
        if groups and len(groups) > 1 and group:
            return f"{kind}.{group}"
        return kind

    def oid(self, kind, group, ns, name):
        t = self.tok(kind, group)
        return f"{t}/{ns}/{name}" if ns else f"{t}/{name}"

    def ref(self, kind, ns, name, group=None):
        """Id of an object referred to by kind/ns/name, existing or not."""
        if group is None:
            groups = self.kind_groups.get(kind) or {""}
            group = sorted(groups)[0]
        return self.oid(kind, group, ns, name)

    def add_items(self, items):
        for o in items:
            kind = o.get("kind")
            if not kind or kind in ("Event",):
                continue
            group = (o.get("apiVersion") or "").split("/")[0] if "/" in (o.get("apiVersion") or "") else ""
            self.kind_groups.setdefault(kind, set()).add(group)
        for o in items:
            kind = o.get("kind")
            if not kind:
                continue
            if kind == "Event":
                self.add_event(o)
                continue
            if kind in ("PodMetrics", "NodeMetrics"):
                self.add_usage(o)
                continue
            md = o.get("metadata") or {}
            group = (o.get("apiVersion") or "").split("/")[0] if "/" in (o.get("apiVersion") or "") else ""
            i = self.oid(kind, group, md.get("namespace", ""), md.get("name", ""))
            self.objs[i] = sanitize(o)
            self.meta[i] = [kind, group, md.get("namespace", ""), md.get("name", "")]
            if md.get("uid"):
                self.by_uid[md["uid"]] = i

    def add_event(self, e):
        inv = e.get("involvedObject") or e.get("regarding") or {}
        last = (e.get("series") or {}).get("lastObservedTime") or e.get("lastTimestamp") or e.get("eventTime") \
            or (e.get("metadata") or {}).get("creationTimestamp")
        self.events.append([inv, e.get("type", "Normal"), e.get("reason", ""), (e.get("message") or e.get("note") or "").strip(),
                            e.get("count") or (e.get("series") or {}).get("count") or 1, ts(last) or 0])

    def add_usage(self, m):
        md = m.get("metadata") or {}
        if m.get("kind") == "NodeMetrics":
            u = m.get("usage") or {}
            self.usage[("Node", "", md.get("name"))] = (cpu(u.get("cpu")), mem(u.get("memory")))
        else:
            c = sum(cpu((x.get("usage") or {}).get("cpu")) for x in m.get("containers") or [])
            b = sum(mem((x.get("usage") or {}).get("memory")) for x in m.get("containers") or [])
            self.usage[("Pod", md.get("namespace"), md.get("name"))] = (c, b)

    def edge(self, src, dst, etype, detail=""):
        if src != dst:
            self.edges.add((src, dst, etype, detail))

    def need(self, src, kind, ns, name, etype, detail="", optional=False):
        """Edge to a referenced object; a missing, non-optional target becomes a 'missing' node."""
        if not name:
            return
        dst = self.ref(kind, ns, name)
        if dst not in self.objs:
            if optional:
                return
            self.meta.setdefault(dst, [kind, "", ns, name])
            self.health[dst] = ("fail", "missing", f"referenced by {src} but not found")
        self.edge(src, dst, etype, detail)

    def add_helm_releases(self):
        """Helm 3 keeps one storage object per release revision (Secret type helm.sh/release.v1, or a ConfigMap)
        labelled owner=helm, name, status, version. The labels are enough; the payload is never read."""
        revs = {}
        for i, (kind, _g, ns, _n) in list(self.meta.items()):
            o = self.objs.get(i)
            if kind not in ("Secret", "ConfigMap") or not o:
                continue
            md = o.get("metadata") or {}
            lb = md.get("labels") or {}
            if (lb.get("owner") or lb.get("OWNER") or "").lower() != "helm" or not (lb.get("name") or lb.get("NAME")):
                continue
            name = lb.get("name") or lb.get("NAME")
            ver = str(lb.get("version") or lb.get("VERSION") or "0")
            modified = lb.get("modifiedAt")
            when = float(modified) if modified and modified.isdigit() else ts(md.get("creationTimestamp"))
            revs.setdefault((ns, name), []).append((int(ver) if ver.isdigit() else 0,
                                                    (lb.get("status") or lb.get("STATUS") or "").lower(), when, md.get("creationTimestamp"),
                                                    o.get("helmRelease")))
        if revs:
            self.kind_groups.setdefault("Release", set()).add("helm.sh")
        for (ns, name), rows in revs.items():
            i = self.oid("Release", "helm.sh", ns, name)
            rows.sort(key=lambda r: r[:3])
            self.objs[i] = {"apiVersion": "helm.sh/v3", "kind": "Release",
                            "metadata": {"name": name, "namespace": ns, "creationTimestamp": rows[0][3]},
                            "revisions": [[v, st, w] for v, st, w, _c, _h in rows]}
            payload = next((h for *_r, h in reversed(rows) if h), None)   # the latest revision that has one
            if payload:
                self.objs[i]["chart"] = {"name": payload["chart"], "version": payload["version"]}
                self.objs[i]["sources"] = payload["sources"]
            self.meta[i] = ["Release", "helm.sh", ns, name]

    def link_delivery(self):
        """What delivered each object: the Helm release (annotations), the Argo CD Application (status.resources),
        the Flux HelmRelease (its Helm release) and Flux Kustomization (status.inventory)."""
        for i in list(self.objs):
            kind, group, ns, name = self.meta[i]
            o = self.objs[i]
            ann = (o.get("metadata") or {}).get("annotations") or {}
            rel = ann.get("meta.helm.sh/release-name")
            if rel and kind != "Release" and not (o.get("metadata") or {}).get("ownerReferences"):
                r = self.oid("Release", "helm.sh", ann.get("meta.helm.sh/release-namespace") or ns, rel)
                if r in self.objs:
                    self.edge(r, i, "deploys")
            st, spec = o.get("status") or {}, o.get("spec") or {}
            if kind == "Application" and group == "argoproj.io":
                dest_ns = (spec.get("destination") or {}).get("namespace") or ""
                for res in st.get("resources") or []:
                    rns = res.get("namespace") if res.get("namespace") is not None else dest_ns
                    rhealth = (res.get("health") or {}).get("status")
                    self.need(i, res.get("kind"), rns or "", res.get("name"), "manages",
                              f"argo health {rhealth or '-'}, sync {res.get('status', '-')}", optional=rhealth != "Missing")
            elif kind == "HelmRelease" and group == "helm.toolkit.fluxcd.io":
                rname = spec.get("releaseName") or (f"{spec['targetNamespace']}-{name}" if spec.get("targetNamespace") else name)
                r = self.oid("Release", "helm.sh", spec.get("storageNamespace") or spec.get("targetNamespace") or ns, rname)
                if r in self.objs:
                    self.edge(i, r, "manages", "helm release")
            elif kind == "Kustomization" and group == "kustomize.toolkit.fluxcd.io":
                for e in ((st.get("inventory") or {}).get("entries")) or []:
                    parts = (e.get("id") or "").split("_")
                    if len(parts) == 4:
                        self.need(i, parts[3], parts[0], parts[1], "manages", "inventory", optional=True)

    def release_rollup(self):
        """A release helm calls deployed is only as healthy as what it deployed; a pending release whose
        manager (Flux) already reports Helm's lock is the lock, whatever its age."""
        for s_, d, t, _ in list(self.edges):
            if t == "manages" and self.meta.get(d, [""])[0] == "Release" and self.health.get(d, ("-", ""))[1].startswith("pending-"):
                msgs = " ".join(str(c.get("message", "")) for c in ((self.objs.get(s_) or {}).get("status") or {}).get("conditions") or [])
                if "another operation" in msgs:
                    self.health[d] = ("fail", "PendingOperation", self.health[d][2] + f"; {s_} reports Helm's lock: "
                                      "helm refuses every new operation until it is resolved")
        for i, (kind, *_r) in self.meta.items():
            if kind != "Release" or self.health.get(i, ("-",))[0] != "ok":
                continue
            bad = [d for s_, d, t, _ in self.edges if s_ == i and t == "deploys" and self.health.get(d, ("-",))[0] == "fail"]
            if bad:
                self.health[i] = ("warn", "DeployedButFailing",
                                  f"{self.health[i][2]}, but {len(bad)} of its objects fail: {', '.join(sorted(bad)[:3])}")

    def link(self):
        now = self.now
        self.add_helm_releases()
        for i, o in self.objs.items():
            self.health[i] = own_health(self.meta[i][0], o, now)
        # usage onto pods and nodes
        for i, (kind, _g, ns, name) in list(self.meta.items()):
            if kind in ("Pod", "Node") and (kind, ns, name) in self.usage:
                self.objs[i]["_usage"] = self.usage[(kind, ns, name)]
        pods_by_ns = {}
        for i, (kind, _g, ns, _n) in self.meta.items():
            if kind == "Pod" and i in self.objs:
                pods_by_ns.setdefault(ns, []).append(i)
        crd_by_kind = {}
        for i, (kind, _g, _ns, _n) in self.meta.items():
            if kind == "CustomResourceDefinition" and i in self.objs:
                spec = self.objs[i].get("spec") or {}
                crd_by_kind[(spec.get("group"), (spec.get("names") or {}).get("kind"))] = i
        for i in list(self.objs):
            o = self.objs[i]
            kind, group, ns, name = self.meta[i]
            md, spec = o.get("metadata") or {}, o.get("spec") or {}
            for ow in md.get("ownerReferences") or []:
                owner = self.by_uid.get(ow.get("uid")) or self.ref(ow.get("kind"), ns, ow.get("name"))
                if owner in self.objs:
                    self.edge(owner, i, "owns")
            if (group, kind) in crd_by_kind:
                self.edge(i, crd_by_kind[(group, kind)], "instance-of")
            if kind == "Pod":
                self.link_podspec(i, ns, spec)
                if spec.get("nodeName"):
                    self.need(i, "Node", "", spec["nodeName"], "runs-on")
            elif kind in ("Deployment", "StatefulSet", "DaemonSet", "Job", "ReplicaSet", "ReplicationController"):
                self.link_podspec(i, ns, ((spec.get("template") or {}).get("spec") or {}))
            elif kind == "CronJob":
                self.link_podspec(i, ns, (((spec.get("jobTemplate") or {}).get("spec") or {}).get("template") or {}).get("spec") or {})
            elif kind == "Service":
                self.link_service(i, ns, spec, pods_by_ns.get(ns, []))
            elif kind == "Ingress":
                self.link_ingress(i, ns, spec)
            elif kind == "HorizontalPodAutoscaler":
                t = spec.get("scaleTargetRef") or {}
                self.need(i, t.get("kind"), ns, t.get("name"), "scales")
            elif kind == "PersistentVolumeClaim":
                if spec.get("volumeName"):
                    self.need(i, "PersistentVolume", "", spec["volumeName"], "bound-to")
                if spec.get("storageClassName"):
                    self.need(i, "StorageClass", "", spec["storageClassName"], "uses", "storageClassName")
            elif kind == "PersistentVolume":
                if spec.get("storageClassName"):
                    self.need(i, "StorageClass", "", spec["storageClassName"], "uses", "storageClassName", optional=True)
            elif kind == "APIService":
                svc = spec.get("service")
                if svc:
                    self.need(i, "Service", svc.get("namespace"), svc.get("name"), "calls")
            elif kind in ("RoleBinding", "ClusterRoleBinding"):
                rr = o.get("roleRef") or {}
                self.need(i, rr.get("kind"), ns if rr.get("kind") == "Role" else "", rr.get("name"), "grants", optional=True)
                for s in o.get("subjects") or []:
                    if s.get("kind") == "ServiceAccount":
                        self.need(i, "ServiceAccount", s.get("namespace") or ns, s.get("name"), "binds", optional=True)
            elif kind in ("PodDisruptionBudget", "NetworkPolicy"):
                sel = spec.get("selector") if kind == "PodDisruptionBudget" else spec.get("podSelector")
                for p in pods_by_ns.get(ns, []):
                    if selects(sel, self.objs[p]):
                        self.edge(i, p, "selects")
            elif kind == "StatefulSet" and spec.get("serviceName"):
                self.need(i, "Service", ns, spec["serviceName"], "uses", "serviceName", optional=True)
            elif kind not in BUILTIN_KINDS and kind != "Release" and kind not in GATEWAY_CERT_KINDS:
                self.link_generic(i, ns, spec)
        for i in list(self.objs):
            kind, _g, ns, _n = self.meta[i]
            if kind in ("ValidatingWebhookConfiguration", "MutatingWebhookConfiguration"):
                self.link_webhooks(i, self.objs[i])
        self.link_gateway_certmanager()
        self.link_delivery()
        self.link_vpa()
        self.link_ingress_health()
        self.attach_events()
        self.event_health()
        self.rollout_health()
        self.release_rollup()
        self.node_lost()
        self.node_requests()

    def link_vpa(self):
        """Link VerticalPodAutoscaler (autoscaling.k8s.io) spec.targetRef to its target workload when present."""
        for i in list(self.objs):
            kind, group, ns, _name = self.meta[i]
            if kind == "VerticalPodAutoscaler" and (not group or group == "autoscaling.k8s.io"):
                t = (self.objs[i].get("spec") or {}).get("targetRef") or {}
                if t.get("kind") and t.get("name"):
                    self.need(i, t.get("kind"), ns, t.get("name"), "recommends")

    def link_podspec(self, i, ns, spec):
        for v in spec.get("volumes") or []:
            vn = v.get("name")
            if v.get("configMap"):
                self.need(i, "ConfigMap", ns, v["configMap"].get("name"), "uses", f"volume {vn}", v["configMap"].get("optional", False))
            if v.get("secret"):
                self.need(i, "Secret", ns, v["secret"].get("secretName"), "uses", f"volume {vn}", v["secret"].get("optional", False))
            if v.get("persistentVolumeClaim"):
                self.need(i, "PersistentVolumeClaim", ns, v["persistentVolumeClaim"].get("claimName"), "uses", f"volume {vn}")
            for src in (v.get("projected") or {}).get("sources") or []:
                if src.get("configMap"):
                    self.need(i, "ConfigMap", ns, src["configMap"].get("name"), "uses", f"volume {vn}", src["configMap"].get("optional", False))
                if src.get("secret"):
                    self.need(i, "Secret", ns, src["secret"].get("name"), "uses", f"volume {vn}", src["secret"].get("optional", False))
            csi_sec = (v.get("csi") or {}).get("nodePublishSecretRef")
            if isinstance(csi_sec, dict) and csi_sec.get("name"):
                self.need(i, "Secret", ns, csi_sec["name"], "uses", f"volume {vn} nodePublishSecretRef", optional=True)
        for c in (spec.get("containers") or []) + (spec.get("initContainers") or []) + (spec.get("ephemeralContainers") or []):
            for ef in c.get("envFrom") or []:
                if ef.get("configMapRef"):
                    self.need(i, "ConfigMap", ns, ef["configMapRef"].get("name"), "uses", f"envFrom ({c.get('name')})", ef["configMapRef"].get("optional", False))
                if ef.get("secretRef"):
                    self.need(i, "Secret", ns, ef["secretRef"].get("name"), "uses", f"envFrom ({c.get('name')})", ef["secretRef"].get("optional", False))
            for e in c.get("env") or []:
                vf = e.get("valueFrom") or {}
                for key, kind in (("configMapKeyRef", "ConfigMap"), ("secretKeyRef", "Secret")):
                    r = vf.get(key)
                    if r:
                        self.need(i, kind, ns, r.get("name"), "uses", f"env {e.get('name')} key {r.get('key')} ({c.get('name')})", r.get("optional", False))
                        dst = self.ref(kind, ns, r.get("name"))
                        keys = (self.objs.get(dst) or {}).get("dataKeys")
                        if keys is not None and r.get("key") not in keys and not r.get("optional"):
                            self.health[dst] = ("fail", "missing key", f"key {r.get('key')} not in {kind} (needed by {i}, env {e.get('name')})")
        sa = spec.get("serviceAccountName") or spec.get("serviceAccount")
        if sa:
            self.need(i, "ServiceAccount", ns, sa, "uses", "serviceAccountName")
        for s in spec.get("imagePullSecrets") or []:
            self.need(i, "Secret", ns, s.get("name"), "uses", "imagePullSecrets", optional=True)
        if spec.get("priorityClassName"):
            self.need(i, "PriorityClass", "", spec["priorityClassName"], "uses", "priorityClassName")

    def link_service(self, i, ns, spec, pods):
        sel = spec.get("selector")
        if not sel or spec.get("type") == "ExternalName":
            self.health[i] = ("-", "", f"{spec.get('type', 'ClusterIP')} without selector")
            return
        live = [p for p in pods if (self.objs[p].get("status") or {}).get("phase") not in ("Succeeded", "Failed")
                and selects({"matchLabels": sel}, self.objs[p])]
        for p in live:
            self.edge(i, p, "selects")
        ready = [p for p in live if cond_map(self.objs[p].get("status")).get("Ready", {}).get("status") == "True"]
        sel_s = ",".join(f"{k}={v}" for k, v in sel.items())
        ports = ",".join(str(p.get("port")) for p in spec.get("ports") or [])
        if not live:
            self.health[i] = ("fail", "NoPods", f"selector {sel_s} matches no pod")
        elif not ready:
            self.health[i] = ("fail", "NoReadyEndpoints", f"{len(live)} pods match {sel_s}, none Ready")
        elif spec.get("type") == "LoadBalancer" and not ((self.objs[i].get("status") or {}).get("loadBalancer") or {}).get("ingress"):
            self.health[i] = ("warn", "LoadBalancerPending", f"{len(ready)}/{len(live)} ready endpoints, no external address yet")
        else:
            self.health[i] = ("ok", "Endpoints", f"{len(ready)}/{len(live)} ready endpoints, ports {ports}")

    def link_ingress(self, i, ns, spec):
        backs = []
        if spec.get("defaultBackend"):
            backs.append(spec["defaultBackend"])
        if spec.get("backend"):
            backs.append(spec["backend"])
        for r in spec.get("rules") or []:
            for p in ((r.get("http") or {}).get("paths")) or []:
                backs.append(p.get("backend") or {})
        for b in backs:
            svc = (b.get("service") or {}).get("name") or b.get("serviceName")
            if svc:
                self.need(i, "Service", ns, svc, "routes-to")
        for t in spec.get("tls") or []:
            if t.get("secretName"):
                self.need(i, "Secret", ns, t["secretName"], "uses", "tls")
        cls = spec.get("ingressClassName") or ((self.objs[i].get("metadata") or {}).get("annotations") or {}).get(
            "kubernetes.io/ingress.class")
        if cls:
            self.need(i, "IngressClass", "", cls, "uses", "ingressClassName", optional=True)

    def link_gateway_certmanager(self):
        """Link Gateway API (GatewayClass, Gateway, HTTPRoute, GRPCRoute) and cert-manager
        (Certificate, Issuer, ClusterIssuer) objects when those CRDs are present."""
        for i in list(self.objs):
            o = self.objs[i]
            kind, _group, ns, _name = self.meta[i]
            spec = o.get("spec") or {}
            if kind == "Gateway":
                gc = spec.get("gatewayClassName")
                if gc:
                    self.need(i, "GatewayClass", "", gc, "uses", "gatewayClassName", optional=True)
                for lst in spec.get("listeners") or []:
                    tls = lst.get("tls") or {}
                    for cr in tls.get("certificateRefs") or []:
                        cname = cr.get("name")
                        if not cname:
                            continue
                        ckind = cr.get("kind") or "Secret"
                        cgrp = cr.get("group") or ""
                        cns = cr.get("namespace") or ns
                        if ckind == "Secret" and cgrp == "":
                            self.need(i, "Secret", cns, cname, "uses", "tls")
                        else:
                            self.need(i, ckind, cns, cname, "uses", "tls", optional=True)
            elif kind in ("HTTPRoute", "GRPCRoute"):
                for pr in spec.get("parentRefs") or []:
                    pname = pr.get("name")
                    if not pname:
                        continue
                    pkind = pr.get("kind") or "Gateway"
                    pns = pr.get("namespace") or ns
                    self.need(i, pkind, pns, pname, "uses", "parentRef", optional=True)
                for rule in spec.get("rules") or []:
                    for br in rule.get("backendRefs") or []:
                        bname = br.get("name")
                        if not bname:
                            continue
                        bkind = br.get("kind") or "Service"
                        bgrp = br.get("group") or ""
                        bns = br.get("namespace") or ns
                        if bkind == "Service" and bgrp == "":
                            self.need(i, "Service", bns, bname, "routes-to")
                        else:
                            self.need(i, bkind, bns, bname, "routes-to", optional=True)
            elif kind == "Certificate":
                ir = spec.get("issuerRef") or {}
                iname = ir.get("name")
                if iname:
                    ikind = ir.get("kind") or "Issuer"
                    ins = ns if ikind == "Issuer" else ""
                    self.need(i, ikind, ins, iname, "uses", "issuerRef")
                if spec.get("secretName"):
                    self.need(i, "Secret", ns, spec["secretName"], "uses", "secretName", optional=True)

    def link_ingress_health(self):
        out = {}
        for s, d, t, _ in self.edges:
            out.setdefault(s, []).append((d, t))
        for i, (kind, *_r) in self.meta.items():
            if kind != "Ingress" or i not in self.objs:
                continue
            bad = [d for d, t in out.get(i, []) if t in ("routes-to", "uses") and self.health.get(d, ("-",))[0] == "fail"]
            if bad:
                self.health[i] = ("fail", "BackendUnavailable", "; ".join(f"{d}: {self.health[d][1]}" for d in bad)[:250])
            else:
                n = sum(1 for _d, t in out.get(i, []) if t == "routes-to")
                self.health[i] = ("ok", "Routed", f"{n} backend services")

    def link_webhooks(self, i, o):
        problems, fail = [], False
        for w in o.get("webhooks") or []:
            svc = (w.get("clientConfig") or {}).get("service")
            if not svc:
                continue
            dst = self.ref("Service", svc.get("namespace"), svc.get("name"))
            self.need(i, "Service", svc.get("namespace"), svc.get("name"), "calls", f"webhook {w.get('name')}")
            h = self.health.get(dst, ("-", ""))
            if h[0] == "fail":
                blocking = w.get("failurePolicy", "Fail") == "Fail"
                fail = fail or blocking
                problems.append(f"webhook {w.get('name')} -> {dst} {h[1]} (failurePolicy {w.get('failurePolicy', 'Fail')}"
                                f"{': blocks admission of matched objects' if blocking else ''})")
        if problems:
            self.health[i] = ("fail" if fail else "warn", "WebhookUnavailable", "; ".join(problems)[:300])
        else:
            self.health[i] = ("ok", "Served", f"{len(o.get('webhooks') or [])} webhooks")

    def link_generic(self, i, ns, spec):
        """Custom resources: follow common reference shapes, only to objects that exist."""
        cr_kind, cr_group, _ns, cr_name = self.meta[i]
        if cr_kind == "ExternalSecret" and ns:
            target_secret = ((spec.get("target") or {}).get("name")) or cr_name
            if target_secret:
                dst = self.ref("Secret", ns, target_secret)
                if dst in self.objs:
                    self.edge(i, dst, "manages", "target Secret")

        def link_ref(target_kind, target_ns, target_name, etype, detail, group=None):
            if not target_kind or not target_name:
                return
            dst = self.ref(target_kind, target_ns, target_name, group=group)
            if dst not in self.objs and target_ns:
                dst_cluster = self.ref(target_kind, "", target_name, group=group)
                if dst_cluster in self.objs:
                    dst = dst_cluster
            if dst in self.objs:
                self.edge(i, dst, etype, detail)

        def walk(node, path):
            if isinstance(node, dict):
                for k, v in node.items():
                    p = f"{path}.{k}" if path else k
                    if isinstance(v, str):
                        if k == "gatewayClassName":
                            link_ref("GatewayClass", "", v, "uses", f"spec.{p}")
                        elif ns:
                            kind = {"secretName": "Secret", "configMapName": "ConfigMap", "serviceName": "Service",
                                    "claimName": "PersistentVolumeClaim", "serviceAccountName": "ServiceAccount"}.get(k)
                            if kind:
                                link_ref(kind, ns, v, "uses", f"spec.{p}")
                    elif isinstance(v, dict) and isinstance(v.get("name"), str):
                        tns = v.get("namespace") or ns
                        grp = v.get("group") or None
                        if k in ("secretRef", "tokenSecretRef", "secret"):
                            link_ref("Secret", tns, v["name"], "uses", f"spec.{p}")
                        elif k in ("configMapRef", "configMap"):
                            link_ref("ConfigMap", tns, v["name"], "uses", f"spec.{p}")
                        elif k == "serviceRef":
                            link_ref("Service", tns, v["name"], "uses", f"spec.{p}")
                        elif k == "issuerRef":
                            ik = v.get("kind") or "Issuer"
                            link_ref(ik, "" if ik == "ClusterIssuer" else tns, v["name"], "uses", f"spec.{p}", grp)
                        elif k == "clusterIssuerRef":
                            link_ref("ClusterIssuer", "", v["name"], "uses", f"spec.{p}", grp)
                        elif k == "secretStoreRef":
                            sk = v.get("kind") or "SecretStore"
                            link_ref(sk, "" if sk == "ClusterSecretStore" else tns, v["name"], "uses", f"spec.{p}", grp)
                        elif k in ("sourceRef", "chartRef", "parametersRef", "extensionRef") and v.get("kind"):
                            link_ref(v["kind"], tns, v["name"], "uses", f"spec.{p}", grp)
                        elif k == "targetRef" and v.get("kind"):
                            link_ref(v["kind"], tns, v["name"], "uses", f"spec.{p}", grp)
                        elif k == "scaleTargetRef":
                            link_ref(v.get("kind") or "Deployment", tns, v["name"], "scales", f"spec.{p}", grp)
                        elif k == "backendRef":
                            link_ref(v.get("kind") or "Service", tns, v["name"], "routes-to", f"spec.{p}", grp)
                        else:
                            walk(v, p)
                    elif isinstance(v, list) and k in ("certificateRefs", "parentRefs", "backendRefs", "valuesFrom", "dependsOn"):
                        for n, item in enumerate(v[:50]):
                            if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                                walk(item, f"{p}[{n}]")
                                continue
                            tns = item.get("namespace") or ns
                            grp = item.get("group") or None
                            if k == "certificateRefs":
                                link_ref(item.get("kind") or "Secret", tns, item["name"], "uses", f"spec.{p}[{n}]", grp)
                            elif k == "parentRefs":
                                link_ref(item.get("kind") or "Gateway", tns, item["name"], "uses", f"spec.{p}[{n}]", grp)
                            elif k == "backendRefs":
                                link_ref(item.get("kind") or "Service", tns, item["name"], "routes-to", f"spec.{p}[{n}]", grp)
                            elif k == "valuesFrom" and item.get("kind"):
                                link_ref(item["kind"], tns, item["name"], "uses", f"spec.{p}[{n}]", grp)
                            elif k == "dependsOn":
                                link_ref(cr_kind, tns, item["name"], "uses", f"spec.{p}[{n}]", cr_group or None)
                    else:
                        walk(v, p)
            elif isinstance(node, list):
                for n, v in enumerate(node[:50]):
                    walk(v, f"{path}[{n}]")
        walk(spec, "")

    def attach_events(self):
        agg = {}
        for inv, etype, reason, msg, count, last in self.events:
            i = self.by_uid.get(inv.get("uid")) or self.ref(inv.get("kind") or "?", inv.get("namespace") or "", inv.get("name") or "?")
            norm = re.sub(r"\b[0-9a-f]{8,}\b|\d+", "#", msg)[:160]
            k = (i, etype, reason, norm)
            a = agg.setdefault(k, [i, etype, reason, msg, 0, 0])
            a[4] += count or 1
            if last >= a[5]:
                a[5], a[3] = last, msg
        self.events = list(agg.values())

    def event_health(self):
        """Refine reasons from events: probe failures, scale-up hopes, PVC provisioning errors."""
        ev = {}
        for e in self.events:
            ev.setdefault(e[0], []).append(e)
        for i, (kind, *_r) in self.meta.items():
            h = self.health.get(i)
            if not h or i not in self.objs:
                continue
            reasons = {e[2]: e for e in ev.get(i, [])}
            if kind == "Pod" and h[1] in ("NotReady", "Starting") and "Unhealthy" in reasons \
                    and (h[1] == "NotReady" or reasons["Unhealthy"][4] >= 3):
                self.health[i] = ("fail", "ProbeFailing", reasons["Unhealthy"][3][:250])
            elif kind == "Pod" and h[1] == "Unschedulable" and "TriggeredScaleUp" in reasons:
                self.health[i] = ("warn", "WaitingForScaleUp", reasons["TriggeredScaleUp"][3][:250])
            elif kind == "Pod" and h[1] == "ContainerCreating":
                for r in ("FailedMount", "FailedAttachVolume", "FailedCreatePodSandBox"):
                    if r in reasons:
                        self.health[i] = ("fail", r, reasons[r][3][:250])
                        break
            elif kind == "PersistentVolumeClaim" and h[0] == "fail":
                for r in ("ProvisioningFailed", "FailedBinding", "ExternalProvisioning", "WaitForFirstConsumer"):
                    if r in reasons:
                        sev = "ok" if r == "WaitForFirstConsumer" else "fail"
                        self.health[i] = (sev, r, reasons[r][3][:250])
                        break

    def rollout_health(self):
        """A Deployment whose newest ReplicaSet fails while an older one still serves: the rollout is stuck
        (the Service keeps working on the old revision, so this hides behind a green dashboard)."""
        kids = {}
        for s, d, t, _ in self.edges:
            if t == "owns":
                kids.setdefault(s, []).append(d)
        for i, (kind, *_r) in self.meta.items():
            if kind == "StatefulSet" and i in self.objs:
                o = self.objs[i]
                st, spec = o.get("status") or {}, o.get("spec") or {}
                want = spec.get("replicas", 1)
                upd = st.get("updatedReplicas")
                if want and st.get("updateRevision") and st.get("currentRevision") and st["updateRevision"] != st["currentRevision"] \
                        and upd is not None and upd < want:
                    bad = [p for p in kids.get(i, []) if self.meta.get(p, [""])[0] == "Pod" and self.health.get(p, ("-",))[0] == "fail"]
                    if bad:
                        ready = st.get("readyReplicas") or 0
                        self.health[i] = ("fail" if ready == 0 else "warn", "RolloutStuck",
                                          f"revision {st['updateRevision']} {upd}/{want} updated, pod {self.meta[bad[0]][3]} "
                                          f"{self.health[bad[0]][1]} (current {st['currentRevision']})")
                continue
            if kind != "Deployment" or i not in self.objs:
                continue
            live = []
            for rs in kids.get(i, []):
                o = self.objs.get(rs) or {}
                if self.meta[rs][0] == "ReplicaSet" and (o.get("spec") or {}).get("replicas", 0) > 0:
                    rev = ((o.get("metadata") or {}).get("annotations") or {}).get("deployment.kubernetes.io/revision", "0")
                    live.append((int(rev) if rev.isdigit() else 0, rs, o))
            if len(live) < 2:
                continue
            live.sort()
            (new_rev, new_rs, new_o), old = live[-1], live[:-1]
            serving = sum(((o.get("status") or {}).get("readyReplicas") or 0) for _r, _x, o in old)
            bad = [p for p in kids.get(new_rs, []) if self.health.get(p, ("-",))[0] == "fail"]
            if not serving or not bad:
                continue
            h, r, s = self.health[i]
            want = (new_o.get("spec") or {}).get("replicas", 0)
            ready = (new_o.get("status") or {}).get("readyReplicas") or 0
            pod_r = self.health[bad[0]][1]
            deadline = " (progress deadline exceeded)" if r == "ProgressDeadlineExceeded" else ""
            self.health[i] = ("fail" if h == "fail" else "warn", "RolloutStuck",
                              f"revision {new_rev} {ready}/{want} ready, its pods {pod_r}; revision "
                              f"{','.join(str(x[0]) for x in old)} still serving {serving} pods{deadline}")

    def node_lost(self):
        """Pods on a node that stopped reporting keep the kubelet's last status: say it is stale."""
        for s_, d, t, _ in self.edges:
            if t == "runs-on" and self.health.get(d, ("-", ""))[1] == "NodeNotReady" and self.health.get(s_, ("-",))[0] in ("ok", "warn"):
                o = self.objs.get(s_) or {}
                if (o.get("status") or {}).get("phase") in ("Succeeded", "Failed"):
                    continue
                gone = " (being evicted)" if (o.get("metadata") or {}).get("deletionTimestamp") else ""
                self.health[s_] = ("fail", "NodeLost", f"on {d}, which stopped reporting: the last status shown is stale{gone}")

    def node_requests(self):
        req = {}
        for i, (kind, _g, _ns, _n) in self.meta.items():
            o = self.objs.get(i)
            if kind != "Pod" or not o or (o.get("status") or {}).get("phase") in ("Succeeded", "Failed"):
                continue
            node = (o.get("spec") or {}).get("nodeName")
            if node:
                c, m = pod_requests(o.get("spec") or {})
                r = req.setdefault(node, [0.0, 0.0])
                r[0] += c; r[1] += m
        for i, (kind, _g, _ns, name) in self.meta.items():
            if kind == "Node" and i in self.objs:
                self.objs[i]["_requests"] = req.get(name, [0.0, 0.0])

    def write(self, path, meta):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = f"{path}.tmp{os.getpid()}"
        if os.path.exists(tmp):
            os.remove(tmp)
        db = sqlite3.connect(tmp)
        self.fill(db, meta)
        db.close()
        os.replace(tmp, path)

    def memory(self, meta):
        """The same database in memory, for one call where nothing can be written or kept."""
        db = sqlite3.connect(":memory:")
        self.fill(db, meta)
        return db

    def fill(self, db, meta):
        db.executescript("""
            CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE nodes(id TEXT PRIMARY KEY, kind TEXT, grp TEXT, ns TEXT, name TEXT, health TEXT,
                               reason TEXT, summary TEXT, created REAL, raw TEXT);
            CREATE TABLE edges(src TEXT, dst TEXT, type TEXT, detail TEXT);
            CREATE TABLE events(obj TEXT, type TEXT, reason TEXT, message TEXT, count INTEGER, last REAL);
            CREATE TABLE kinds(kind TEXT, grp TEXT, resource TEXT, namespaced INTEGER, short TEXT);
        """)
        rows = []
        for i, (kind, group, ns, name) in self.meta.items():
            o = self.objs.get(i)
            h = self.health.get(i, ("-", "", ""))
            created = ts(((o or {}).get("metadata") or {}).get("creationTimestamp"))
            rows.append((i, kind, group, ns, name, h[0], h[1], h[2], created, json.dumps(o, separators=(",", ":")) if o else None))
        db.executemany("INSERT INTO nodes VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
        db.executemany("INSERT INTO edges VALUES (?,?,?,?)", sorted(self.edges))
        db.executemany("INSERT INTO events VALUES (?,?,?,?,?,?)", self.events)
        db.executemany("INSERT INTO kinds VALUES (?,?,?,?,?)",
                       [(r["kind"], r["group"], r["name"], int(r["namespaced"]), ",".join(r["short"])) for r in self.resources])
        db.executemany("INSERT INTO meta VALUES (?,?)", [(k, json.dumps(v)) for k, v in meta.items()])
        db.executescript("""
            CREATE INDEX e_src ON edges(src); CREATE INDEX e_dst ON edges(dst);
            CREATE INDEX n_name ON nodes(name); CREATE INDEX n_ns ON nodes(ns); CREATE INDEX ev_obj ON events(obj);
        """)
        db.commit()


GATEWAY_CERT_KINDS = {"GatewayClass", "Gateway", "HTTPRoute", "GRPCRoute", "Certificate", "Issuer", "ClusterIssuer"}


BUILTIN_KINDS = {"Pod", "Deployment", "ReplicaSet", "StatefulSet", "DaemonSet", "Job", "CronJob", "Service", "Ingress",
                 "ConfigMap", "Secret", "ServiceAccount", "Node", "Namespace", "PersistentVolume",
                 "PersistentVolumeClaim", "StorageClass", "HorizontalPodAutoscaler", "APIService",
                 "CustomResourceDefinition", "ResourceQuota", "LimitRange", "Role", "ClusterRole", "RoleBinding",
                 "ClusterRoleBinding", "PodDisruptionBudget", "NetworkPolicy", "PriorityClass", "IngressClass",
                 "ValidatingWebhookConfiguration", "MutatingWebhookConfiguration", "ReplicationController",
                 "CSIDriver", "CSINode", "VolumeAttachment", "RuntimeClass", "CertificateSigningRequest",
                 "FlowSchema", "PriorityLevelConfiguration", "ValidatingAdmissionPolicy",
                 "ValidatingAdmissionPolicyBinding"}


def selects(sel, pod):
    """LabelSelector (matchLabels + matchExpressions) against a pod; an empty selector selects all."""
    if sel is None:
        return False
    labels = ((pod.get("metadata") or {}).get("labels")) or {}
    for k, v in (sel.get("matchLabels") or {}).items():
        if labels.get(k) != v:
            return False
    for e in sel.get("matchExpressions") or []:
        k, op, vals = e.get("key"), e.get("operator"), e.get("values") or []
        if op == "In" and labels.get(k) not in vals or op == "NotIn" and labels.get(k) in vals \
                or op == "Exists" and k not in labels or op == "DoesNotExist" and k in labels:
            return False
    return True


# --------------------------------------------------------------------------- snapshot

def db_name(ctx):
    return re.sub(r"[^A-Za-z0-9_.@-]+", "_", ctx) + ".db"


def db_path(args, ctx):
    """Where `snapshot` writes: --db, else DB_DIR."""
    if getattr(args, "db", None):
        return args.db
    return os.path.join(DB_DIR, db_name(ctx))


def _taken_at(path):
    try:
        db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            row = db.execute("SELECT value FROM meta WHERE key='taken_at'").fetchone()
        finally:
            db.close()
        return float(json.loads(row[0])) if row else 0.0
    except (sqlite3.Error, ValueError, TypeError):
        return 0.0


def find_db(args, ctx):
    """What a query reads: --db, else the most recently taken snapshot of ctx in any of DB_DIRS,
    else the path `snapshot` would write. Reading only DB_DIR made a sandboxed session (which
    writes to $TMPDIR) ignore the snapshot taken outside it in ~/.cache, and serve an older one."""
    if getattr(args, "db", None):
        return args.db
    found = [p for p in (os.path.join(d, db_name(ctx)) for d in DB_DIRS) if os.path.isfile(p)]
    return max(found, key=_taken_at) if found else db_path(args, ctx)


def collect(ctx, namespaces, include, exclude, timeout, jobs):
    rc, out, err = kubectl(ctx, ["api-resources", "--verbs=list", "-o", "wide"], timeout=timeout)
    if rc != 0 and not out:
        raise SystemExit(f"kubegraph: cannot reach the cluster of context {ctx}: {err.strip()[:300]}"
                         + reach_hint(err))
    resources = parse_api_resources(out)
    # an unavailable aggregated API (APIService) makes discovery partial: name the groups, once
    groups = sorted(set(re.findall(r"couldn't get resource list for ([^:\s]+)", err)))
    errors = [f"API group {g}: unavailable, its resources were not listed" for g in groups]
    want = []
    for r in resources:
        q = qname(r)
        if (q in SKIP and q not in include) or q in exclude or r["name"] in exclude:
            continue
        want.append(r)

    def fetch(r):
        q = qname(r)
        if r["namespaced"] and namespaces:
            items, errs = [], []
            for ns in namespaces:
                rc, out, err = kubectl(ctx, ["get", q, "-n", ns, "-o", "json", f"--request-timeout={timeout}s"], timeout + 10)
                if rc == 0:
                    items += json.loads(out).get("items") or []
                else:
                    errs.append((clean_err(err) or [f"exit {rc}"])[-1])
            return r, items, errs
        args = ["get", q, "-o", "json", f"--request-timeout={timeout}s"] + (["-A"] if r["namespaced"] else [])
        rc, out, err = kubectl(ctx, args, timeout + 10)
        if rc != 0:
            return r, [], [(clean_err(err) or [f"exit {rc}"])[-1]]
        try:
            return r, json.loads(out).get("items") or [], []
        except ValueError as e:
            return r, [], [f"bad JSON: {e}"]

    lists = {}
    with cf.ThreadPoolExecutor(max_workers=jobs) as ex:
        for r, items, errs in ex.map(fetch, want):
            for it in items:
                it.setdefault("kind", r["kind"])
                if "apiVersion" not in it and r["group"]:
                    it["apiVersion"] = f"{r['group']}/v1"
            lists[qname(r)] = items
            errors += [f"{qname(r)}: {e}" for e in errs]
    rc, out, _ = kubectl(ctx, ["version", "-o", "json"], timeout=timeout)
    server = ""
    if out:
        try:
            server = (json.loads(out).get("serverVersion") or {}).get("gitVersion", "")
        except ValueError:
            pass
    return resources, lists, errors, server


def cmd_snapshot(args, quiet=False, memory=False):
    """Build the graph and write it to its database; returns the path. memory=True (a query's --from) builds
    it in memory and returns the connection. A query's snapshot (quiet) that cannot be written anywhere is
    kept in memory for that call: inside `claude plugin eval` the workspace, $TMPDIR and ~ are read-only to
    Bash and /tmp is emptied between calls (2026-11-24/26), and snapshot then died in os.makedirs."""
    t0 = time.time()
    if args.from_dir:
        resources, lists, meta_in = load_dir(args.from_dir)
        ctx = args.context or meta_in.get("context") or "offline"
        now = meta_in.get("taken_at") or t0
        errors, server = meta_in.get("errors", []), meta_in.get("server", "")
        source = f"from {args.from_dir}"
    else:
        ctx = args.context or current_context()
        include, exclude = set(args.include or []), set(args.exclude or [])
        resources, lists, errors, server = collect(ctx, args.namespace or [], include, exclude, args.timeout, args.jobs)
        now = time.time()
        source = "live"
    b = Builder(resources, now)
    for q in sorted(lists):
        b.add_items(lists[q])
    b.link()
    meta = {"context": ctx, "taken_at": now, "server": server, "errors": errors, "source": source,
            "namespaces": args.namespace or [], "include": args.include or [], "exclude": args.exclude or [],
            "version": VERSION}
    if memory:
        return b.memory(meta)
    path = db_path(args, ctx)
    try:
        b.write(path, meta)
    except OSError as e:
        tried = path if args.db else ", ".join(DB_DIRS)
        if quiet:
            print(f"kubegraph: cannot write a snapshot ({tried}: {e.strerror}); kept in memory for this call",
                  file=sys.stderr)
            return b.memory(meta)
        src = f"--from {args.from_dir}" if args.from_dir else f"--context {ctx}"
        raise SystemExit(
            f"kubegraph: cannot write the snapshot: {e.filename or path}: {e.strerror} (tried {tried}). "
            f"Nothing written here persists to the next call, so ask in one call instead: the query itself "
            f"with {src} (for example `why OBJ {src}`) builds the graph in memory; or pass --db PATH in a "
            f"directory that is kept") from None   # the message is the answer; the OSError chain is noise
    if args.save:
        save_dir(args.save, resources, lists, meta)
    if quiet:
        return path
    counts = {}
    for h in b.health.values():
        counts[h[0]] = counts.get(h[0], 0) + 1
    kinds = len({m[0] for m in b.meta.values()})
    print(f"snapshot {ctx} ({server or 'server ?'}): {len(b.objs)} objects, {kinds} kinds, "
          f"{counts.get('fail', 0)} fail, {counts.get('warn', 0)} warn, {len(b.events)} event groups "
          f"in {time.time() - t0:.1f}s -> {path}")
    if args.from_dir and not args.db:
        print(f"  query it with --context {ctx} (offline: never refreshed), or in one call with --from {args.from_dir}")
    for e in errors[:10]:
        print(f"  not collected: {e}")
    if len(errors) > 10:
        print(f"  ... {len(errors) - 10} more not collected")
    return path


def save_dir(d, resources, lists, meta):
    """Sanitized lists (one file per resource type) + api-resources + meta: input for --from."""
    os.makedirs(d, exist_ok=True)
    for q, items in lists.items():
        if not items:
            continue
        for it in items:
            sanitize(it)
        with open(os.path.join(d, f"{q}.json"), "w") as f:   # one object per line: compact, still diffable
            f.write('{"apiVersion": "v1", "kind": "List", "items": [\n')
            f.write(",\n".join(json.dumps(it, sort_keys=True, separators=(",", ":")) for it in items))
            f.write("\n]}\n")
    with open(os.path.join(d, "api-resources.json"), "w") as f:
        json.dump(resources, f, indent=1)
    with open(os.path.join(d, "meta.json"), "w") as f:
        json.dump({k: meta[k] for k in ("context", "taken_at", "server", "errors")}, f, indent=1)


def load_dir(d):
    lists, resources, meta = {}, [], {}
    for fn in sorted(os.listdir(d)):
        p = os.path.join(d, fn)
        if fn == "api-resources.json":
            resources = json.load(open(p))
        elif fn == "meta.json":
            meta = json.load(open(p))
        elif fn == "api-resources.txt":
            resources = parse_api_resources(open(p).read())
        elif fn.endswith(".json"):
            data = json.load(open(p))
            lists[fn[:-5]] = data.get("items", [data] if data.get("kind") != "List" else [])
    return resources, lists, meta


# --------------------------------------------------------------------------- reading the graph

class Graph:
    def __init__(self, path):
        self.db = path if isinstance(path, sqlite3.Connection) else sqlite3.connect(path)
        self.meta = {k: json.loads(v) for k, v in self.db.execute("SELECT key, value FROM meta")}
        self.nodes = {}
        for row in self.db.execute("SELECT id, kind, grp, ns, name, health, reason, summary, created FROM nodes"):
            self.nodes[row[0]] = row
        self.out, self.inn = {}, {}
        for s, d, t, det in self.db.execute("SELECT src, dst, type, detail FROM edges"):
            self.out.setdefault(s, []).append((d, t, det))
            self.inn.setdefault(d, []).append((s, t, det))
        self.kinds = list(self.db.execute("SELECT kind, grp, resource, namespaced, short FROM kinds"))
        self.now = self.meta.get("taken_at") or time.time()
        self._raw = {}
        self.manifests = None      # set by open_graph from --repo / the git checkout
        self.repo_root = None

    def raw(self, i):
        if not i:
            return {}
        if i not in self._raw:
            r = self.db.execute("SELECT raw FROM nodes WHERE id=?", (i,)).fetchone()
            self._raw[i] = json.loads(r[0]) if r and r[0] else {}
        return self._raw[i]

    def ref_id(self, kind, ns, name):
        """Id of kind/ns/name if the snapshot has it (any group), else ''."""
        for i, n in self.nodes.items():
            if n[1].split(".")[0] == kind and n[3] == (ns or "") and n[4] == name:
                return i
        return ""

    def h(self, i):
        n = self.nodes.get(i)
        return (n[5], n[6], n[7]) if n else ("?", "", "")

    def events(self, ids, warnings_only=True):
        if not ids:
            return []
        ids_json = json.dumps(list(ids))
        if warnings_only:
            return list(self.db.execute(
                "SELECT obj, type, reason, message, count, last FROM events "
                "WHERE obj IN (SELECT value FROM json_each(?)) AND type='Warning' ORDER BY last DESC",
                (ids_json,),
            ))
        return list(self.db.execute(
            "SELECT obj, type, reason, message, count, last FROM events "
            "WHERE obj IN (SELECT value FROM json_each(?)) ORDER BY last DESC",
            (ids_json,),
        ))

    def owners(self, i):
        return [s for s, t, _ in self.inn.get(i, []) if t == "owns"]

    def children(self, i):
        """Owned objects, and what a Helm release / GitOps object delivered."""
        return [d for d, t, _ in self.out.get(i, []) if t in ("owns", "deploys", "manages")]

    def root(self, i):
        seen = set()
        while True:
            o = self.owners(i)
            if not o or o[0] in seen:
                return i
            seen.add(i)
            i = o[0]

    def descendants(self, i, depth=6):
        out, frontier, seen = [], [i], {i}
        for _ in range(depth):
            nxt = []
            for f in frontier:
                for c in self.children(f):
                    if c not in seen:
                        seen.add(c); out.append(c); nxt.append(c)
            frontier = nxt
        return out

    def kind_aliases(self):
        al = {}
        for kind, grp, res, _nsd, short in self.kinds:
            for a in [kind.lower(), res.lower(), res.lower().rstrip("s")] + [s.lower() for s in short.split(",") if s] \
                    + ([f"{res}.{grp}".lower(), f"{kind}.{grp}".lower()] if grp else []):
                al.setdefault(a, set()).add(kind)
        for n in self.nodes.values():
            al.setdefault(n[1].lower(), set()).add(n[1])
        return al

    def resolve(self, spec, ns=None):
        """Object spec -> id. Accepts the printed id, kind/name, kind/ns/name, kind.group/name, a short name
        (deploy/web, svc/web) or a bare name; -n narrows. Raises QueryError listing candidates."""
        if spec in self.nodes:
            return spec
        parts = spec.split("/")
        al = self.kind_aliases()
        kinds, name, nsx = None, spec, ns
        if len(parts) == 3:
            kinds, nsx, name = al.get(parts[0].lower()), parts[1], parts[2]
        elif len(parts) == 2:
            kinds, name = al.get(parts[0].lower()), parts[1]
        if len(parts) > 1 and not kinds:
            raise QueryError(f"unknown kind '{parts[0]}' in {spec}")
        cands = [i for i, n in self.nodes.items() if n[4] == name and (not kinds or n[1] in kinds)
                 and (nsx is None or n[3] == nsx)]
        if not cands:
            cands = [i for i, n in self.nodes.items() if n[4].lower() == name.lower() and (not kinds or n[1] in kinds)
                     and (nsx is None or n[3] == nsx)]
        if len(cands) == 1:
            return cands[0]
        if not cands:
            near = [i for i, n in self.nodes.items() if name.lower() in n[4].lower() and (not kinds or n[1] in kinds)][:8]
            raise QueryError(f"no object {spec}" + (f"; similar: {', '.join(near)}" if near else "")
                             + " (find PATTERN lists names)")
        top = [c for c in cands if self.nodes[c][1] in WORKLOAD_ORDER]
        if len(top) == 1 and not kinds:
            return top[0]
        raise QueryError(f"{spec} is ambiguous: {', '.join(sorted(cands)[:10])}")

    def resolve_many(self, spec, namespaces=None):
        """Resolve one spec or a glob pattern (*?[) to a sorted list of object ids."""
        if not any(ch in spec for ch in "*?["):
            return [self.resolve(spec, namespaces[0] if namespaces else None)]
        parts = spec.split("/")
        al = self.kind_aliases()
        kinds, pat, ns_list = None, spec, namespaces
        if len(parts) == 3:
            kinds, ns_list, pat = al.get(parts[0].lower()), [parts[1]], parts[2]
        elif len(parts) == 2:
            kinds, pat = al.get(parts[0].lower()), parts[1]
        if len(parts) > 1 and not kinds:
            raise QueryError(f"unknown kind '{parts[0]}' in {spec}")
        hits = sorted(i for i, n in self.nodes.items()
                      if (not kinds or n[1] in kinds)
                      and (not ns_list or n[3] in ns_list)
                      and fnmatch.fnmatch(n[4], pat))
        if not hits:
            raise QueryError(f"no object matching {spec}")
        return hits


WORKLOAD_ORDER = ["Deployment", "StatefulSet", "DaemonSet", "CronJob", "Job", "ReplicaSet", "Pod"]


def tag(h):
    return {"fail": "FAIL", "warn": "WARN", "ok": "ok", "-": "-", "?": "?"}.get(h, h)


def line(g, i, extra=""):
    h, r, s = g.h(i)
    body = f"{r}: {s}" if r and s and not s.startswith(r) else (s or r)
    return f"{tag(h):4} {i}  {body}{extra}"


def header(g):
    m = g.meta
    age = time.time() - (m.get("taken_at") or time.time())
    src = "" if m.get("source") == "live" else f", {m.get('source')}"
    scope = f", namespaces {','.join(m['namespaces'])}" if m.get("namespaces") else ""
    print(f"# cluster {m.get('context')} ({m.get('server') or '?'}), snapshot {ago(age)} old{src}{scope}")


def collapse(g, ids):
    """Group sibling ids that share kind+health+reason: 'Pod x3 CrashLoopBackOff (e.g. ...)'."""
    groups = {}
    for i in ids:
        h, r, _ = g.h(i)
        groups.setdefault((g.nodes[i][1], h, r), []).append(i)
    out = []
    for (kind, _h, _r), members in groups.items():
        if len(members) <= 2:
            out += [(m, None) for m in members]
        else:
            out.append((members[0], f"  (+{len(members) - 1} more {kind} with the same status)"))
    return out



# --------------------------------------------------------------------------- repository manifests

MANIFEST_CAP = 3000          # YAML files scanned per repository
_YAML_TOP = re.compile(r"^kind:\s*['\"]?([A-Za-z][\w]*)")
_YAML_API = re.compile(r"^apiVersion:\s*['\"]?([\w.-]+(?:/[\w.-]+)?)")
_FLOW_KEY = r"\b{}:\s*['\"]?([^,'\"{{}}\s]+)"


def repo_root(explicit):
    """--repo, else the git checkout the query runs in, else the working directory itself (a workspace that is
    not a checkout); None for $HOME and / (never scan a home directory)."""
    if explicit:
        return os.path.abspath(explicit)
    try:
        p = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, timeout=10)
        if p.returncode == 0 and p.stdout.strip():
            return p.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    cwd, home = os.path.realpath(os.getcwd()), os.path.realpath(os.path.expanduser("~"))
    return None if cwd in ("/", home) else cwd


def scan_manifests(root):
    """(kind, name) -> [(path, line, namespace or None)] for plain YAML manifests in the repository.
    Line-based (block and flow `metadata`), so it needs no YAML library; templated names are skipped."""
    try:
        p = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "--", "*.yaml", "*.yml"],
                           cwd=root, capture_output=True, text=True, timeout=30)
        files = p.stdout.splitlines() if p.returncode == 0 else []
    except (OSError, subprocess.TimeoutExpired):
        files = []
    if not files:   # not a git checkout (an explicit --repo): walk it, skipping hidden and vendored trees
        for d, dirs, names in os.walk(root):
            dirs[:] = sorted(x for x in dirs if not x.startswith(".") and x not in ("node_modules", "vendor"))
            files += [os.path.relpath(os.path.join(d, n), root) for n in sorted(names) if n.endswith((".yaml", ".yml"))]
            if len(files) >= MANIFEST_CAP:
                break
    idx = {"#files": set(files[:MANIFEST_CAP])}
    for rel in files[:MANIFEST_CAP]:
        path = os.path.join(root, rel)
        try:
            if os.path.getsize(path) > 1_000_000:
                continue
            with open(path, errors="replace") as f:
                lines = f.read().splitlines()
        except OSError:
            continue
        if os.path.basename(rel) == "Chart.yaml":   # a Helm chart: its name finds the templates a release used
            for n, l in enumerate(lines, 1):
                m = re.match(r"name:\s*['\"]?([^'\"\s#]+)", l)
                if m:
                    d = os.path.dirname(rel) or "."
                    values = [f for f in files if os.path.dirname(f) == os.path.dirname(rel)
                              and re.match(r"values[\w.-]*\.ya?ml$", os.path.basename(f))]
                    idx.setdefault(("#chart", m.group(1)), []).append((d, n, None, ", ".join(sorted(values)[:3])))
                    break
            continue
        kind = name = ns = api = None
        kline, in_md, md_indent = 0, False, None
        for n, l in enumerate(lines, 1):
            if l.startswith("---"):
                _index_doc(idx, rel, kind, name, ns, kline, api)
                kind = name = ns = api = None
                in_md = False
                continue
            ma = _YAML_API.match(l)
            if ma and api is None:
                api = ma.group(1)
                continue
            m = _YAML_TOP.match(l)
            if m and kind is None:
                kind, kline = m.group(1), n
                continue
            if l.startswith("metadata:"):
                rest = l[len("metadata:"):].strip()
                if rest.startswith("{"):
                    mn = re.search(_FLOW_KEY.format("name"), rest)
                    mns = re.search(_FLOW_KEY.format("namespace"), rest)
                    name = name or (mn.group(1) if mn else None)
                    ns = ns or (mns.group(1) if mns else None)
                else:
                    in_md, md_indent = True, None
                continue
            if in_md:
                if l and not l[0].isspace():
                    in_md = False
                    continue
                if not l.strip() or l.strip().startswith("#"):
                    continue
                indent = len(l) - len(l.lstrip())
                md_indent = md_indent or indent
                if indent == md_indent:
                    m = re.match(r"\s+(name|namespace):\s*['\"]?([^'\"\s#]+)", l)
                    if m and m.group(1) == "name":
                        name = name or m.group(2)
                    elif m:
                        ns = ns or m.group(2)
        _index_doc(idx, rel, kind, name, ns, kline, api)
    _kustomize_index(root, files[:MANIFEST_CAP], idx)
    return idx


def _index_doc(idx, rel, kind, name, ns, kline, api=None):
    if kind:   # every document of the file, templated names included: chart templates and Kustomize resources
        idx.setdefault(("#doc", rel), []).append((kind, name, ns, kline))
        if api:   # the API version it is written in: `upgrade` checks it against the target's removals
            idx.setdefault(("#api", rel), []).append((api, kind, name, kline))
    if kind and name and "{{" not in name:
        idx.setdefault((kind, name), []).append((rel, kline, ns))


# ---- Kustomize: objects a kustomization renames, moves or patches, indexed under the name they get

_KUST_FILES = ("kustomization.yaml", "kustomization.yml", "Kustomization")
_KUST_LISTS = ("resources", "bases", "components", "patches", "patchesStrategicMerge", "patchesJson6902",
               "images", "configMapGenerator", "secretGenerator")
_CLUSTER_SCOPED_KINDS = {"Namespace", "ClusterRole", "ClusterRoleBinding", "StorageClass", "PersistentVolume",
                         "IngressClass", "GatewayClass", "CustomResourceDefinition", "PriorityClass",
                         "ValidatingWebhookConfiguration", "MutatingWebhookConfiguration",
                         "ClusterSecretStore", "ClusterIssuer"}


def _read_kustomization(path):
    """resources (bases, components), patches, generators, images and the name/namespace transforms of one
    kustomization file. Line-based, tracking indentation and multiline patch scalars."""
    k = {"resources": [], "patches": [], "images": [], "generators": [], "commonLabels": False,
         "disableHash": False, "namePrefix": "", "nameSuffix": "", "namespace": ""}
    try:
        with open(path, errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return k

    def add(key, v):
        if key in ("resources", "bases", "components"):
            k["resources"].append(v)
        elif key == "patchesStrategicMerge":
            k["patches"].append({"path": v})

    key, item, list_indent, block_indent = None, None, None, None
    for lineno, l in enumerate(lines, 1):
        if not l.strip() or l.lstrip().startswith("#"):
            continue
        indent = len(l) - len(l.lstrip())
        if block_indent is not None:
            if indent > block_indent:
                continue
            block_indent = None
        top = re.match(r"([A-Za-z0-9]+):\s*(.*)$", l)
        if top:
            key, val, item, list_indent = top.group(1), top.group(2).strip(), None, None
            if key in ("namePrefix", "nameSuffix", "namespace"):
                k[key] = val.split("#")[0].strip().strip("'\"")
            elif key in ("commonLabels", "labels"):
                k["commonLabels"] = True
            elif key in _KUST_LISTS and val.startswith("["):
                for v in val.strip("[]").split(","):
                    if v.strip().strip("'\""):
                        add(key, v.strip().strip("'\""))
            continue
        if key == "generatorOptions":
            if re.match(r"\s+disableNameSuffixHash:\s*true\b", l, re.I):
                k["disableHash"] = True
            continue
        if key not in _KUST_LISTS:
            continue
        if key == "images":
            kv = r"(name|newName|newTag|digest):\s*['\"]?([^'\"#\s]+)"
        elif key in ("configMapGenerator", "secretGenerator"):
            kv = r"(name|namespace|disableNameSuffixHash):\s*['\"]?([^'\"#\s]+)"
        else:
            kv = r"(path|kind|name):\s*['\"]?([^'\"#\s]+)"
        m = re.match(r"\s*-\s+(.*)$", l)
        if m and (list_indent is None or indent <= list_indent):
            list_indent = indent if list_indent is None else list_indent
            rest = m.group(1).strip()
            mm = re.match(kv, rest)
            if key in ("resources", "bases", "components", "patchesStrategicMerge") and not mm:
                add(key, rest.strip("'\""))
                item = None
            elif key in ("patches", "patchesJson6902", "patchesStrategicMerge"):
                item = {}
                k["patches"].append(item)
                if mm:
                    item[mm.group(1)] = mm.group(2)
            elif key == "images":
                item = {}
                k["images"].append(item)
                if mm:
                    item[mm.group(1)] = mm.group(2)
            elif key in ("configMapGenerator", "secretGenerator"):
                gkind = "ConfigMap" if key == "configMapGenerator" else "Secret"
                item = {"kind": gkind, "gen": key, "line": lineno}
                k["generators"].append(item)
                if mm:
                    item[mm.group(1)] = mm.group(2)
            continue
        if re.match(r"\s+patch:\s*[|>][+-]?\s*(#.*)?$", l):
            block_indent = indent
            continue
        m = re.match(r"\s+" + kv, l)
        if m and item is not None:
            item.setdefault(m.group(1), m.group(2))
    return k


def _kustomize_index(root, files, idx):
    """For every kustomization in the repository, the objects it outputs under their final name and namespace
    (namePrefix/nameSuffix/namespace of every level applied, inner first), each pointing at the base file:line
    that declares it, with a note naming the kustomizations that renamed, moved or patched it. Also records
    configMapGenerator/secretGenerator entries under `#kust-gen`."""
    kust_files = {os.path.dirname(rel) or ".": rel for rel in files if os.path.basename(rel) in _KUST_FILES}
    kust = {d: _read_kustomization(os.path.join(root, rel)) for d, rel in kust_files.items()}
    if not kust:
        return
    docs = {key[1]: v for key, v in idx.items() if key[0] == "#doc"}
    memo = {}
    gens = []

    def produce(d, stack):
        if d not in memo:
            if d in stack or len(stack) > 10:
                return []
            k, out = kust[d], []
            for r in k["resources"]:
                if "://" in r or r.startswith("git@"):
                    continue
                p = os.path.normpath(os.path.join(d, r))
                if p in kust:
                    out += produce(p, stack + [d])
                else:
                    out += [{"kind": kd, "name": nm, "ns": ns, "rel": p, "line": ln, "notes": []}
                            for kd, nm, ns, ln in docs.get(p, []) if nm and "{{" not in nm]
            change = {}
            for pt in k["patches"]:
                pf = os.path.normpath(os.path.join(d, pt["path"])) if pt.get("path") else None
                if pt.get("kind") or pt.get("name"):
                    targets = [(pt.get("kind"), pt.get("name"))]
                else:
                    targets = [(kd, nm) for kd, nm, _ns, _ln in docs.get(pf, [])] if pf else []
                for n_, e in enumerate(out):
                    prefixed = k["namePrefix"] + e["name"] + k["nameSuffix"]
                    if any((not tk or tk == e["kind"]) and (not tn or tn in (e["name"], prefixed)) for tk, tn in targets):
                        change.setdefault(n_, []).append(f"patch {pf or 'inline'}")
            img_note = ""
            if k["images"]:
                names = [f"{im.get('newName') or im.get('name')}:{im['newTag']}" if im.get("newTag")
                         else (im.get("newName") or im.get("name") or "") for im in k["images"]]
                names = [x for x in names if x]
                if names:
                    img_note = f"images {', '.join(names[:2])}"
            for n_, e in enumerate(out):
                c = list(change.get(n_, []))
                if img_note and e["kind"] in ("Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob", "Pod"):
                    c.append(img_note)
                if k["commonLabels"] and stack:
                    c.append("commonLabels")
                if (k["namePrefix"] or k["nameSuffix"]) and e["kind"] not in ("Namespace", "CustomResourceDefinition"):
                    e["name"] = k["namePrefix"] + e["name"] + k["nameSuffix"]
                    c.insert(0, ", ".join(f"{x} {k[x]}" for x in ("namePrefix", "nameSuffix") if k[x]))
                if k["namespace"] and e["kind"] not in _CLUSTER_SCOPED_KINDS and k["namespace"] != e["ns"]:
                    e["ns"] = k["namespace"]
                    c.append(f"namespace {k['namespace']}")
                if c:
                    e["notes"].append(f"{d}: {', '.join(c)}")
            for gitem in k["generators"]:
                gname = gitem.get("name")
                if gname:
                    final_name = k["namePrefix"] + gname + k["nameSuffix"]
                    final_ns = k["namespace"] or gitem.get("namespace") or ""
                    no_hash = k["disableHash"] or str(gitem.get("disableNameSuffixHash", "")).lower() == "true"
                    gens.append((gitem["kind"], final_name, final_ns, kust_files[d], gitem["line"], d, gitem["gen"], no_hash))
            memo[d] = out
        return [dict(e, notes=list(e["notes"])) for e in memo[d]]

    seen = set()
    for d in sorted(kust):
        for e in produce(d, []):
            if not e["notes"]:
                continue   # unchanged: the plain index already has it
            row = (e["rel"], e["line"], e["ns"], "kustomize " + "; ".join(e["notes"]))
            if (e["kind"], e["name"], row) not in seen:
                seen.add((e["kind"], e["name"], row))
                idx.setdefault((e["kind"], e["name"]), []).append(row)
    for gkind, gname, gns, krel, gln, d, gkey, no_hash in gens:
        note = f"kustomize {d}: {gkey} {gname}"
        if no_hash:
            idx.setdefault((gkind, gname), []).append((krel, gln, gns, note))
        idx.setdefault("#kust-gen", []).append((gkind, gname, gns, krel, gln, note))


def manifest_of(g, i):
    """Where the repository defines object i (pods and ReplicaSets map to their top owner): 'path:line', or
    None when nothing in the repository declares it. '' when there is no repository to look in."""
    if g.manifests is None:
        return ""
    r = g.root(i) if g.nodes[i][1] in ("Pod", "ReplicaSet", "Job") else i
    kind, ns, name = g.nodes[r][1], g.nodes[r][3], g.nodes[r][4]
    kbase = kind.split(".")[0]
    rows = [e for e in g.manifests.get((kbase, name), []) if not e[2] or not ns or e[2] == ns]
    noted = {(e[0], e[1]) for e in rows if len(e) > 3}
    rows = [e for e in rows if len(e) > 3 or (e[0], e[1]) not in noted]   # a kustomize note beats the bare base
    rows.sort(key=lambda e: len(e) <= 3)
    locs = list(dict.fromkeys(f"{e[0]}:{e[1]}" + (f" ({e[3]})" if len(e) > 3 else "") for e in rows))
    if not locs and kbase in ("ConfigMap", "Secret"):
        for gk, gn, gns, krel, gln, gnote in g.manifests.get("#kust-gen", []):
            if gk == kbase and (not gns or not ns or gns == ns) and re.fullmatch(re.escape(gn) + r"-[0-9a-z]{8,10}", name):
                locs.append(f"{krel}:{gln} ({gnote})")
    if not locs:
        h = helm_template(g, r)
        if h and h[0]:
            locs = [h[0]]
    return ", ".join(locs[:2]) if locs else None


def helm_template(g, r):
    """For an object a Helm release deployed: (its chart template in the repository as 'path:line (template of
    chart C V, Release/NS/NAME; values: ...)' or None when the chart is not in the repository, and
    'TEMPLATE (chart C V, Release/NS/NAME)'). The release's `# Source:` paths start with the chart's name
    (`kg-shop/templates/deployment.yaml`, a subchart `parent/charts/sub/templates/x.yaml`)."""
    kind, name = g.nodes[r][1], g.nodes[r][4]
    files = (g.manifests or {}).get("#files", set())
    for s_, t, _d in g.inn.get(r, []):
        if t != "deploys" or g.nodes.get(s_, [0, ""])[1] != "Release":
            continue
        rel = g.raw(s_) or {}
        src = next((x[2] for x in rel.get("sources") or [] if x[0] == kind and x[1] == name), None)
        if not src:
            continue
        ch = rel.get("chart") or {}
        desc = f"chart {ch.get('name', '?')} {ch.get('version', '')}".rstrip() + f", {s_}"
        parts = src.split("/")
        tries = [(parts[0], parts[1:])]
        for k_ in range(len(parts) - 2, 0, -1):   # a subchart can also be its own chart in the repository
            if parts[k_ - 1] == "charts":
                tries.append((parts[k_], parts[k_ + 1:]))
        for chart, rest in tries:
            for d, _ln, _ns, values in (g.manifests or {}).get(("#chart", chart), []):
                base_path = os.path.normpath(os.path.join(d, *rest))
                cands = [base_path]
                if base_path.endswith(".yaml"):
                    cands.append(base_path[:-5] + ".yml")
                elif base_path.endswith(".yml"):
                    cands.append(base_path[:-4] + ".yaml")
                for path in cands:
                    docs = (g.manifests or {}).get(("#doc", path))
                    if docs is None and path not in files:
                        continue
                    line = next((ln for kd, _nm, _ns2, ln in (docs or []) if kd == kind), 1)
                    return (f"{path}:{line} (template of {desc}" + (f"; values: {values}" if values else "") + ")",
                            f"{src} ({desc})")
        return None, f"{src} ({desc})"
    return None


def where(g, i):
    m = manifest_of(g, i)
    if m == "":
        return ""
    if m:
        return f"defined at {m}"
    r = g.root(i) if g.nodes[i][1] in ("Pod", "ReplicaSet", "Job") else i
    h = helm_template(g, r)
    if h:
        return f"not defined in this repository: rendered by {h[1]}"
    return "not defined in this repository"


def candidates(g, i, n=3):
    """Existing objects a missing reference probably meant: same kind, closest names, same namespace first."""
    kind, ns, name = g.nodes[i][1], g.nodes[i][3], g.nodes[i][4]
    pool = [(j, x) for j, x in g.nodes.items() if x[1] == kind and x[6] not in ("missing",) and j != i
            and x[4] != "kube-root-ca.crt" and (x[3] not in SYSTEM_NS or ns in SYSTEM_NS)]
    same = [j for j, x in pool if x[4] == name]
    ranked = sorted(pool, key=lambda jx: (jx[1][3] != ns, -difflib.SequenceMatcher(None, jx[1][4], name).ratio()))
    out = []
    for j in same:
        out.append(f"{j} (same name, other namespace)")
    for j, _x in ranked:
        if len(out) >= n + len(same):
            break
        if j in same:
            continue
        note = ""
        if kind == "StorageClass" and ((g.raw(j).get("metadata") or {}).get("annotations") or {}).get(
                "storageclass.kubernetes.io/is-default-class") == "true":
            note = " (default)"
        out.append(j + note)
    return out


def node_lines(g, i):
    """Node card: last heartbeat, taints, conditions that are not as they should be, requests and usage."""
    o = g.raw(i)
    st, spec = o.get("status") or {}, o.get("spec") or {}
    rows = []
    ready = cond_map(st).get("Ready") or {}
    hb = ts(ready.get("lastHeartbeatTime"))
    if hb:
        rows.append(f"last heartbeat {ago(g.now - hb)} ago; Ready={ready.get('status')} since {ago(g.now - (ts(ready.get('lastTransitionTime')) or g.now))}")
    taints = [f"{t.get('key')}{'=' + t['value'] if t.get('value') else ''}:{t.get('effect')}" for t in spec.get("taints") or []]
    rows.append("taints: " + (", ".join(taints) if taints else "none") + ("; cordoned" if spec.get("unschedulable") else ""))
    bad = [f"{t}={c.get('status')}" for t, c in cond_map(st).items()
           if (t == "Ready" and c.get("status") != "True") or (t != "Ready" and c.get("status") != "False")]
    if bad:
        rows.append("conditions: " + ", ".join(bad))
    al = st.get("allocatable") or {}
    r = o.get("_requests") or [0, 0]
    use = f", used cpu {fcpu(o['_usage'][0])} mem {fmem(o['_usage'][1])}" if o.get("_usage") else ""
    rows.append(f"requested cpu {fcpu(r[0])}/{fcpu(cpu(al.get('cpu')))} mem {fmem(r[1])}/{fmem(mem(al.get('memory')))}{use}")
    lb = (o.get("metadata") or {}).get("labels") or {}
    pool = lb.get("cloud.google.com/gke-nodepool") or lb.get("eks.amazonaws.com/nodegroup") or lb.get("agentpool")
    zone = lb.get("topology.kubernetes.io/zone")
    if pool or zone or lb.get("node.kubernetes.io/instance-type"):
        rows.append(f"pool {pool or '-'}, zone {zone or '-'}, machine {lb.get('node.kubernetes.io/instance-type', '-')}"
                    + (", spot" if lb.get("cloud.google.com/gke-spot") == "true" or lb.get("cloud.google.com/gke-preemptible") == "true" else ""))
    return rows


def webhook_lines(g, i):
    """Per webhook: what it intercepts, how it fails, and which namespaces it matches in this snapshot."""
    o = g.raw(i)
    namespaces = [(j, g.raw(j)) for j, x in g.nodes.items() if x[1] == "Namespace"]
    rows = []
    for w in o.get("webhooks") or []:
        rules = "; ".join(f"{'/'.join(r.get('operations') or ['*'])} {','.join(r.get('resources') or ['*'])}"
                          for r in w.get("rules") or [])
        nsel = w.get("namespaceSelector")
        if nsel and (nsel.get("matchLabels") or nsel.get("matchExpressions")):
            hit = [x["metadata"]["name"] for _j, x in namespaces if selects(nsel, x)]
            scope = f"{len(hit)} namespaces now ({', '.join(hit[:6])}{' ...' if len(hit) > 6 else ''})" if hit else \
                "no namespace now (selector " + json.dumps(nsel, sort_keys=True) + ")"
        else:
            scope = "every namespace"
        osel = " objectSelector " + json.dumps(w["objectSelector"], sort_keys=True) if (w.get("objectSelector") or {}).get("matchLabels") \
            or (w.get("objectSelector") or {}).get("matchExpressions") else ""
        svc = (w.get("clientConfig") or {}).get("service") or {}
        target = f"Service {svc.get('namespace')}/{svc.get('name')}" if svc else (w.get("clientConfig") or {}).get("url", "?")
        rows.append(f"webhook {w.get('name')}: {rules or 'no rules'}; failurePolicy {w.get('failurePolicy', 'Fail')}; "
                    f"matches {scope}{osel}; -> {target}")
    return rows

# --------------------------------------------------------------------------- queries

def q_health(g, a):
    header(g)
    nodes = [i for i, n in g.nodes.items() if n[1] == "Node"]
    alloc_c = alloc_m = req_c = req_m = use_c = use_m = 0.0
    has_use = False
    for i in nodes:
        o = g.raw(i)
        al = (o.get("status") or {}).get("allocatable") or {}
        alloc_c += cpu(al.get("cpu")); alloc_m += mem(al.get("memory"))
        r = o.get("_requests") or [0, 0]
        req_c += r[0]; req_m += r[1]
        if o.get("_usage"):
            has_use = True; use_c += o["_usage"][0]; use_m += o["_usage"][1]
    if nodes:
        def pct(x, y):
            return f"{100 * x / y:.0f}%" if y else "?"
        use = f", used {fcpu(use_c)} / {fmem(use_m)}" if has_use else ", usage n/a (no metrics API)"
        print(f"nodes {len(nodes)}: allocatable cpu {fcpu(alloc_c)} mem {fmem(alloc_m)}; requested cpu {fcpu(req_c)} "
              f"({pct(req_c, alloc_c)}) mem {fmem(req_m)} ({pct(req_m, alloc_m)}){use}")
    bad = [i for i, n in g.nodes.items() if n[5] in ("fail", "warn") and (not a.namespace or n[3] in a.namespace)]
    if not bad:
        print("no unhealthy objects" + (f" in {', '.join(a.namespace)}" if a.namespace else ""))
        errs = g.meta.get("errors") or []
        if errs:
            print(f"not collected ({len(errs)}): {'; '.join(errs[:3])}")
        return
    groups = {}
    for i in bad:
        groups.setdefault(g.root(i), set()).add(i)
    nf = sum(1 for i in bad if g.nodes[i][5] == "fail")
    print(f"{nf} fail, {len(bad) - nf} warn, in {len(groups)} groups (ok objects hidden)")

    def order(r):
        n = g.nodes[r]
        sev = 0 if any(g.nodes[x][5] == "fail" for x in groups[r]) else 1
        scope = 0 if not n[3] else (1 if n[3] in SYSTEM_NS else 2)
        return (scope, n[3], sev, WORKLOAD_ORDER.index(n[1]) if n[1] in WORKLOAD_ORDER else 99, r)

    shown, cur_ns = 0, None
    for r in sorted(groups, key=order):
        if shown >= a.max_rows:
            print(f"... {len(groups) - shown} more groups (--max-rows N, or health -n NS)")
            break
        ns = g.nodes[r][3] or "(cluster-scoped)"
        if ns != cur_ns:
            print(f"\n{ns}")
            cur_ns = ns
        members = groups[r] - {r}
        print("  " + line(g, r))
        leaves = [m for m in members if not any(c in members for c in g.children(m))]
        for m, more in collapse(g, sorted(leaves)):
            print("     └ " + line(g, m) + (more or ""))
        if g.nodes[r][6] == "missing":
            users = sorted({g.root(s) for s, _t, _d in g.inn.get(r, [])})
            print(f"     used by {', '.join(users[:6])}{' ...' if len(users) > 6 else ''}")
        shown += 1
    errs = g.meta.get("errors") or []
    if errs:
        print(f"\nnot collected ({len(errs)}): {'; '.join(errs[:3])}{' ...' if len(errs) > 3 else ''}")
    print("\nnext: why OBJ (cause chain, events, logs) for the top group")


def dep_lines(g, i, cap):
    rows = []
    for d, t, det in sorted(g.out.get(i, [])):
        if t == "owns":
            continue
        rows.append(f"{t} " + line(g, d, f"  [{det}]" if det else ""))
    return rows[:cap], len(rows) - min(len(rows), cap)


def user_lines(g, i, cap):
    rows = []
    for s, t, det in sorted(g.inn.get(i, [])):
        if t == "owns":
            continue
        rows.append(f"{t} by " + line(g, s, f"  [{det}]" if det else ""))
    return rows[:cap], len(rows) - min(len(rows), cap)


def event_lines(g, ids, cap, warnings_only=True):
    evs = g.events(ids, warnings_only)
    rows = []
    for obj, typ, reason, msg, count, last in evs[:cap]:
        rows.append(f"{typ[:4]} {reason} x{count} {ago(g.now - last) if last else '?'} ago  {obj}: {msg[:220]}")
    return rows, len(evs) - len(rows)


DEP_EDGES = ("uses", "selects", "routes-to", "calls", "scales", "bound-to", "runs-on")
# reasons that stop everything under them: chosen as the cause before any failing pod
BLOCKING = ("PendingOperation", "NodeNotReady", "WebhookUnavailable", "QuotaExhausted", "ReplicaFailure")


def other_causes(g, i, first, n=3):
    """Distinct failures under i besides the chosen cause: missing objects and leaf failures by reason."""
    seen, out = {g.h(first)[1]}, []
    for x in [i] + g.descendants(i):
        for y in [x] + [d for d, t, _ in g.out.get(x, []) if t in DEP_EDGES or t == "manages"]:
            h, r, _s = g.h(y)
            if h != "fail" or r in seen or y == first or g.children(y) and r not in ("missing", "missing key") + BLOCKING:
                continue
            seen.add(r)
            out.append(y)
            if len(out) >= n:
                return out
    return out


def cause(g, i, seen=None):
    """The most specific failure under or behind i. Failing dependencies of i or its descendants are
    followed to the end of their chain (pod -> PVC -> missing StorageClass); a missing object wins, then
    the deepest failing dependency, then the deepest failing pod, then i's own reason."""
    seen = seen or {i}
    scope = [i] + g.descendants(i)
    found = []
    for x in scope:
        for d, t, det in g.out.get(x, []):
            if t in DEP_EDGES and g.h(d)[0] == "fail" and d not in seen:
                seen.add(d)
                deeper = cause(g, d, seen) if g.nodes[d][6] not in ("missing", "missing key") else (d, None, None)
                c = deeper[0] or d
                found.append((g.h(c)[1].startswith("missing"), c, deeper[1] or x, deeper[2] or det))
    in_scope = set(scope)
    missing = [f for f in found if f[0]]
    if missing:
        return missing[0][1], missing[0][2], missing[0][3]
    for x in scope + [f[1] for f in found]:
        if g.h(x)[0] == "fail" and g.h(x)[1] in BLOCKING:
            return x, None, None
    if found:
        c, via, det = found[0][1], found[0][2], found[0][3]
        return (c, None, None) if c in in_scope else (c, via, det)
    for x in reversed(scope):
        if g.h(x)[0] == "fail" and g.nodes[x][1] == "Pod":
            return x, None, None
    for x in scope:
        if g.h(x)[0] == "fail":
            return x, None, None
    return None, None, None


def pod_logs(g, pod, tail):
    """Last lines of the failing container (previous instance when it restarted). Live snapshots only."""
    if g.meta.get("source") != "live":
        return []
    o = g.raw(pod)
    st = o.get("status") or {}
    for cs in (st.get("initContainerStatuses") or []) + (st.get("containerStatuses") or []):
        state = cs.get("state") or {}
        broken = (state.get("waiting") or {}).get("reason") in ("CrashLoopBackOff", "RunContainerError") \
            or (state.get("terminated") or {}).get("exitCode", 0) != 0 or not cs.get("ready")
        if not broken or (state.get("waiting") or {}).get("reason") in ("ImagePullBackOff", "ErrImagePull",
                                                                          "CreateContainerConfigError", "InvalidImageName"):
            continue
        prev = cs.get("restartCount", 0) > 0 and "running" not in state
        args = ["logs", g.nodes[pod][4], "-n", g.nodes[pod][3], "-c", cs.get("name"), f"--tail={tail}"] + (["--previous"] if prev else [])
        rc, out, err = kubectl(g.meta.get("context"), args, timeout=30)
        text = out.rstrip().splitlines() if rc == 0 else clean_err(err)
        if not text:
            text = ["(the container wrote nothing to stdout/stderr)"]
        return [f"logs {pod} -c {cs.get('name')}{' --previous' if prev else ''} (last {len(text)} lines):"] + [f"  | {t[:240]}" for t in text]
    return []


def q_why(g, a):
    header(g)
    for spec in a.objects:
        try:
            i = g.resolve(spec, a.namespace[0] if a.namespace else None)
        except QueryError as e:
            print(f"! {e}")
            continue
        print("\n" + line(g, i))
        loc = where(g, i)
        if loc and g.nodes[i][6] not in ("missing",):
            print(loc)
        if g.nodes[i][1] in ("ValidatingWebhookConfiguration", "MutatingWebhookConfiguration"):
            for r in webhook_lines(g, i):
                print(r)
        if g.nodes[i][1] == "Node":
            for r in node_lines(g, i):
                print(r)
        chain = []
        x = i
        while g.owners(x):
            x = g.owners(x)[0]
            chain.append(x)
        if chain:
            print("owned by " + " <- ".join(f"{c} ({tag(g.h(c)[0])})" for c in chain))
        kids = g.descendants(i, 3)
        shown_kids = collapse(g, [k for k in kids if g.h(k)[0] != "-" or g.nodes[k][1] == "Pod"])[:a.cap]
        if shown_kids:
            print("children:")
            for k, more in shown_kids:
                print("  " + line(g, k) + (more or ""))
        deps, more = dep_lines(g, i, a.cap)
        for k in kids:
            if g.nodes[k][1] == "Pod":
                extra, _ = dep_lines(g, k, a.cap)
                deps += [d for d in extra if d.split("  ")[0] not in " ".join(deps) and ("FAIL" in d or "WARN" in d)]
                break
        if deps:
            print("depends on:")
            for d in deps[:a.cap]:
                print("  " + d)
            if more:
                print(f"  ... {more} more (--all)")
        users, more = user_lines(g, i, a.cap)
        for k in kids:
            if g.nodes[k][1] == "Pod":
                for s, t, _ in g.inn.get(k, []):
                    row = "selects its pods: " + line(g, s)
                    if t == "selects" and row not in users:
                        users.append(row)
        if users:
            print("used by:")
            for u in users:
                print("  " + u)
            if more:
                print(f"  ... {more} more (--all)")
        if g.nodes[i][1] == "Service" and g.nodes[i][6] == "NoPods":
            sel = (g.raw(i).get("spec") or {}).get("selector") or {}
            want = json.dumps(sel, sort_keys=True)
            seen = {}
            for p, n in g.nodes.items():
                if n[1] == "Pod" and n[3] == g.nodes[i][3]:
                    labels = (g.raw(p).get("metadata") or {}).get("labels") or {}
                    shared = {k: labels[k] for k in sel if k in labels}
                    if shared:
                        key = json.dumps(shared, sort_keys=True)
                        seen.setdefault(key, g.root(p))
            ranked = sorted(seen, key=lambda k: -difflib.SequenceMatcher(None, k, want).ratio())
            print(f"closest pod labels for selector {want}:" if ranked else "no pod in the namespace shares a selector key")
            for k in ranked[:3]:
                print(f"  {seen[k]} pods have {k}")
        ev_ids = [i] + kids + [d for d, t, _ in g.out.get(i, []) if t in ("uses", "bound-to")]
        evs, more = event_lines(g, ev_ids, a.events)
        if evs:
            print("warning events:")
            for e in evs:
                print("  " + e)
            if more:
                print(f"  ... {more} more (events {i})")
        c, via, det = cause(g, i)
        if c:
            reason = g.h(c)[1]
            key = "missing" if reason.startswith("missing") else reason
            print(f"cause: {c} {reason}: {g.h(c)[2]}" + (f" (via {via}{', ' + det if det else ''})" if via else ""))
            if reason == "missing":
                near = candidates(g, c)
                scope = "the cluster" if not g.meta.get("namespaces") else "the snapshot's namespaces"
                print(f"searched {scope}: no {g.nodes[c][1]} named {g.nodes[c][4]} in any namespace; existing: "
                      + (", ".join(near) if near else "none"))
            elif reason == "missing key":
                print(f"keys present: {', '.join(g.raw(c).get('dataKeys') or []) or 'none'}")
            locs = [(x, where(g, x)) for x in dict.fromkeys(
                (g.root(x) if g.nodes[x][1] in ("Pod", "ReplicaSet", "Job") else x) for x in [c] + ([via] if via else []))]
            locs = [f"{x} {w}" for x, w in locs if w]
            if locs:
                print("manifests: " + "; ".join(locs))
            adv = ADVICE.get(key) or ADVICE.get(key.split("=")[0])
            if not adv and g.nodes[c][1] not in BUILTIN_KINDS:
                adv = ("reported by the controller that reconciles this custom resource: its message is the "
                       "controller's diagnosis; the controller's own logs have the detail")
            if adv:
                print(f"advice: {adv}")
            imm = immutable_note(g, c, via)
            if imm:
                print(f"immutable: {imm}")
            if g.nodes[c][1] == "Pod" and not a.no_logs:
                for l in pod_logs(g, c, a.tail):
                    print(l)
            for o_ in other_causes(g, i, c):
                print(f"also: {o_} {g.h(o_)[1]}: {g.h(o_)[2]}")
            nxt = next_steps(g, c)
            if nxt:
                print("next: " + " ; ".join(nxt))
        elif g.h(i)[0] in ("ok", "-"):
            print("cause: none found; the object and everything it depends on look healthy in this snapshot")


DRY_RUN_SERVER = "validate with `kubectl apply --dry-run=server -f FILE`: a client dry-run accepts the change"


def immutable_note(g, c, via):
    """When the fix for cause `c` changes a field Kubernetes fixes at creation, say how it gets applied.
    A corrected manifest does not apply over the existing object, and a client dry-run passes it: on
    minikube 2026-11-26 the server rejected a changed storageClassName on a Pending PVC ("spec is immutable
    after creation except resources.requests for bound claims") and a changed Job command ("spec.template:
    ... field is immutable"), and `--dry-run=client` reported both "configured". None for other causes."""
    kind = g.nodes[c][1]
    # The claim whose spec the fix changes: the failing claim itself, or the claim naming a missing StorageClass
    pvc = c if kind == "PersistentVolumeClaim" else \
        via if kind == "StorageClass" and via and g.nodes.get(via, [0, ""])[1] == "PersistentVolumeClaim" else None
    if pvc and (g.raw(pvc).get("status") or {}).get("phase") == "Pending":
        ns, name = g.nodes[pvc][3], g.nodes[pvc][4]
        note = (f"a claim's spec is fixed at creation (only resources.requests grows, on a bound claim): a changed "
                f"storageClassName, accessModes or volumeMode does not apply over {pvc}. An operator deletes "
                f"the claim (Pending, never bound: no data lost), then GitOps recreates it from the fixed manifest")
        # A claim stamped from a StatefulSet's volumeClaimTemplates is named <template>-<statefulset>-<ordinal>
        for j, n in g.nodes.items():
            if n[1] != "StatefulSet" or n[3] != ns:
                continue
            tpls = [(t.get("metadata") or {}).get("name") or "" for t in
                    (g.raw(j).get("spec") or {}).get("volumeClaimTemplates") or []]
            if any(re.fullmatch(f"{re.escape(t)}-{re.escape(n[4])}-[0-9]+", name) for t in tpls if t):
                note = (f"{pvc} comes from {j} volumeClaimTemplates, and neither can change after creation: fix "
                        f"the template; an operator deletes the StatefulSet with --cascade=orphan (running pods "
                        f"stay), then the Pending claim (never bound: no data lost) and its pod; GitOps recreates "
                        f"the StatefulSet, which creates both again from the fixed template")
                break
        if kind == "StorageClass":
            note += f"; creating {c} instead needs no recreate"
        return f"{note}; {DRY_RUN_SERVER}"
    # A standalone Job (a CronJob's Jobs come from its template, which can change)
    job = g.root(c) if kind in ("Pod", "Job") else None
    if job and g.nodes[job][1] == "Job":
        return (f"a Job's pod template is fixed at creation: a changed command, image, env or resources does not "
                f"apply over {job}. It is deleted (an operator, ttlSecondsAfterFinished, a Helm hook delete policy "
                f"or Argo CD Replace=true) and recreated from the fixed manifest; {DRY_RUN_SERVER}")
    return None


def next_steps(g, i):
    kind, ns, name = g.nodes[i][1], g.nodes[i][3], g.nodes[i][4]
    ctx = g.meta.get("context")
    k = f"kubectl --context {ctx}" + (f" -n {ns}" if ns else "")
    r = g.h(i)[1]
    if kind == "Pod":
        if r in ("CrashLoopBackOff", "Error", "OOMKilled", "ProbeFailing", "NotReady", "Restarting"):
            restarted = any(c.get("restartCount", 0) for c in (g.raw(i).get("status") or {}).get("containerStatuses") or [])
            return [f"{k} logs {name}{' --previous' if restarted else ''} --tail=100", f"{k} describe pod {name}"]
        return [f"{k} describe pod {name}"]
    if r.startswith("missing"):
        return [f"query used-by {i} (what needs it)"]
    if kind == "Node" and r in ("NodeNotReady", "MemoryPressure", "DiskPressure", "PIDPressure", "NetworkUnavailable"):
        lb = (g.raw(i).get("metadata") or {}).get("labels") or {}
        if lb.get("cloud.google.com/gke-nodepool"):
            zone = lb.get("topology.kubernetes.io/zone", "ZONE")
            return [f"gcloud compute instances describe {name} --zone {zone}",
                    f"gcloud logging read 'resource.type=\"k8s_node\" AND resource.labels.node_name=\"{name}\"' --limit 50"]
        return [f"the machine and its kubelet: is {name} up, and what does `journalctl -u kubelet` on it say"]
    if kind == "Release":
        return [f"helm --kube-context {ctx} -n {ns} history {name} --max 5", f"helm --kube-context {ctx} -n {ns} status {name}"]
    return [f"{k} describe {kind.lower()} {name}"]


def _node_pool_info(o):
    lb = (o.get("metadata") or {}).get("labels") or {}
    pool = lb.get("cloud.google.com/gke-nodepool") or lb.get("eks.amazonaws.com/nodegroup") or lb.get("agentpool")
    zone = lb.get("topology.kubernetes.io/zone")
    machine = lb.get("node.kubernetes.io/instance-type")
    spot = lb.get("cloud.google.com/gke-spot") == "true" or lb.get("cloud.google.com/gke-preemptible") == "true"
    return pool, zone, machine, spot


def _fmt_annotations(md, cap=12, full=False):
    ann = {k: v for k, v in (md.get("annotations") or {}).items() if v != "<dropped>"}
    if not ann:
        return ""
    def _rank(k):
        if k.startswith(("janitor/", "cluster-autoscaler.")):
            return (0, k)
        return (1, k)
    keys = sorted(ann, key=_rank)
    shown = keys if full else keys[:cap]
    parts = []
    for k in shown:
        v = str(ann[k]).replace("\n", " ")
        if not full and len(v) > 120:
            v = v[:120] + "..."
        parts.append(f"{k}={v}")
    more = f" (+{len(keys) - len(shown)} more)" if len(keys) > len(shown) else ""
    return ", ".join(parts) + more


def q_show(g, a):
    header(g)
    targets = []
    for spec in a.objects:
        try:
            hits = g.resolve_many(spec, a.namespace)
        except QueryError as e:
            print(f"! {e}")
            continue
        if len(hits) > a.max_rows:
            targets.extend(hits[:a.max_rows])
            print(f"... {len(hits) - a.max_rows} more matching {spec} (--max-rows N)")
        else:
            targets.extend(hits)
    for i in targets:
        o = g.raw(i)
        md = o.get("metadata") or {}
        print("\n" + line(g, i))
        loc = where(g, i)
        if loc:
            print(loc)
        if g.nodes[i][1] in ("ValidatingWebhookConfiguration", "MutatingWebhookConfiguration"):
            for r in webhook_lines(g, i):
                print(r)
        if g.nodes[i][1] == "Node":
            for r in node_lines(g, i):
                print(r)
        if md.get("creationTimestamp"):
            print(f"created {md['creationTimestamp']} (age {ago(g.now - ts(md['creationTimestamp']))})")
        if md.get("labels"):
            ltxt = json.dumps(md.get("labels"), sort_keys=True)
            if not a.all and len(ltxt) > 400:
                ltxt = ltxt[:400] + "..."
            print(f"labels: {ltxt}")
        atxt = _fmt_annotations(md, cap=a.cap, full=a.all)
        if atxt:
            print(f"annotations: {atxt}")
        if g.nodes[i][1] in ("ConfigMap", "Secret") and o.get("dataKeys"):
            ks = o["dataKeys"]
            shown_k = ks if a.all else ks[:a.cap]
            more_k = f" ... {len(ks) - len(shown_k)} more (--all)" if len(ks) > len(shown_k) else ""
            print(f"keys: {', '.join(shown_k)}{more_k}")
        if g.nodes[i][1] == "ConfigMap" and o.get("cmData"):
            print("data:")
            cm_items = sorted(o["cmData"].items())
            for k, v in (cm_items if a.all else cm_items[:a.cap]):
                lines = v.splitlines()
                if len(lines) <= 1:
                    print(f"  {k}: {v}")
                else:
                    print(f"  {k}:")
                    lcap = len(lines) if a.all else 100
                    for ln in lines[:lcap]:
                        print(f"    {ln}")
                    if len(lines) > lcap:
                        print(f"    ... {len(lines) - lcap} more lines (--all)")
            if not a.all and len(cm_items) > a.cap:
                print(f"  ... {len(cm_items) - a.cap} more keys (--all)")
        pod_spec = podspec_of(g.nodes[i][1], o)
        if pod_spec:
            for c in (pod_spec.get("initContainers") or []) + (pod_spec.get("containers") or []):
                res = c.get("resources") or {}
                print(f"container {c.get('name')}: {c.get('image')}  requests {json.dumps(res.get('requests') or {})} limits {json.dumps(res.get('limits') or {})}")
            want = (o.get("spec") or {}).get("replicas")
            if want is not None:
                pc, pm = pod_requests(pod_spec)
                print(f"requests per pod cpu {fcpu(pc)} mem {fmem(pm)}; x{want} replicas = cpu {fcpu(pc * want)} mem {fmem(pm * want)}")
        if o.get("_usage") and g.nodes[i][1] != "Node":
            print(f"usage now: cpu {fcpu(o['_usage'][0])} mem {fmem(o['_usage'][1])}")

        own = g.owners(i)
        if own:
            print("owner: " + ", ".join(own))
        kids = g.children(i)
        if kids:
            print("children:")
            for k, more in collapse(g, kids)[:a.cap]:
                print("  " + line(g, k) + (more or ""))
        for title, (rows, more) in (("uses:", dep_lines(g, i, a.cap)), ("used by:", user_lines(g, i, a.cap))):
            if rows:
                print(title)
                for r in rows:
                    print("  " + r)
                if more:
                    print(f"  ... {more} more (--all)")
        evs, more = event_lines(g, [i], a.events)
        if evs:
            print("warning events:")
            for e in evs:
                print("  " + e)


def podspec_of(kind, o):
    spec = o.get("spec") or {}
    if kind == "Pod":
        return spec
    if kind == "CronJob":
        return (((spec.get("jobTemplate") or {}).get("spec") or {}).get("template") or {}).get("spec")
    if "template" in spec:
        return (spec.get("template") or {}).get("spec")
    return None


def q_used_by(g, a):
    header(g)
    for spec in a.objects:
        try:
            i = g.resolve(spec, a.namespace[0] if a.namespace else None)
        except QueryError as e:
            print(f"! {e}")
            continue
        print("\n" + line(g, i))
        seen, frontier = {i}, [i]
        for depth in range(1, a.depth + 1):
            nxt, rows = [], []
            for f in frontier:
                srcs = [(s, f"{t} " + (f"[{det}]" if det else "")) for s, t, det in g.inn.get(f, []) if t != "owns"]
                srcs += [(s, "owns") for s in g.owners(f)]
                # a Service/PDB that selects f's pods depends on f too
                for c in g.descendants(f, 2):
                    for s, t, _ in g.inn.get(c, []):
                        if t == "selects":
                            srcs.append((s, f"selects pods of {f}"))
                for s, why in srcs:
                    s = s if g.nodes[s][1] not in ("ReplicaSet", "Pod", "Job") else g.root(s)
                    if s in seen:
                        continue
                    seen.add(s)
                    nxt.append(s)
                    rows.append(f"  {why.strip():28} " + line(g, s))
            if not rows:
                break
            print(f"depth {depth}:")
            for r in rows[:a.max_rows]:
                print(r)
            if len(rows) > a.max_rows:
                print(f"  ... {len(rows) - a.max_rows} more (--max-rows N)")
            frontier = nxt
        if len(seen) == 1:
            print("nothing in the snapshot depends on it")


def q_tree(g, a):
    header(g)
    if a.objects:
        roots = []
        for spec in a.objects:
            try:
                roots.append(g.resolve(spec, a.namespace[0] if a.namespace else None))
            except QueryError as e:
                print(f"! {e}")
    else:
        if not a.namespace:
            raise QueryError("tree needs an object or -n NAMESPACE")
        roots = sorted(i for i, n in g.nodes.items() if n[3] in a.namespace and not g.owners(i)
                       and n[1] not in ("ConfigMap", "Secret", "ServiceAccount", "Event", "RoleBinding", "Role")
                       and n[6] != "missing")

    def walk(i, depth):
        for k, more in collapse(g, g.children(i)):
            if g.nodes[k][6] == "OldRevision" and not a.all:
                continue
            print("  " * depth + "└ " + line(g, k) + (more or ""))
            walk(k, depth + 1)
    for r in roots[:a.max_rows]:
        print(line(g, r))
        walk(r, 1)
    if len(roots) > a.max_rows:
        print(f"... {len(roots) - a.max_rows} more roots (--max-rows N)")


def q_find(g, a):
    header(g)
    pat = a.pattern
    kinds = g.kind_aliases().get(a.kind.lower()) if a.kind else None
    if a.kind and not kinds:
        raise QueryError(f"unknown kind {a.kind}")
    rows = []
    for i, n in sorted(g.nodes.items()):
        if kinds and n[1] not in kinds or a.namespace and n[3] not in a.namespace:
            continue
        if a.unhealthy and n[5] not in ("fail", "warn"):
            continue
        if pat and not (fnmatch.fnmatch(n[4], pat) if any(ch in pat for ch in "*?[") else pat.lower() in n[4].lower()):
            continue
        rows.append(i)
    for i in rows[:a.max_rows]:
        if not a.wide:
            print(line(g, i))
            continue
        o = g.raw(i)
        md = o.get("metadata") or {}
        extra = []
        if g.nodes[i][1] == "Node":
            pool, zone, machine, spot = _node_pool_info(o)
            if pool:
                extra.append(f"pool={pool}")
            if machine:
                extra.append(f"machine={machine}")
            if zone:
                extra.append(f"zone={zone}")
            if spot:
                extra.append("spot")
        cts = md.get("creationTimestamp")
        if cts:
            extra.append(f"created={cts} (age {ago(g.now - ts(cts))})")
        if g.nodes[i][1] == "Pod":
            nn = (o.get("spec") or {}).get("nodeName")
            if nn:
                extra.append(f"node={nn}")
        atxt = _fmt_annotations(md, cap=6, full=a.all)
        if atxt:
            extra.append(f"ann: {atxt}")
        print(line(g, i) + ("  |  " + "  ".join(extra) if extra else ""))
    if len(rows) > a.max_rows:
        print(f"... {len(rows) - a.max_rows} more (--max-rows N, --kind, -n)")
    if not rows:
        print("no match")


def q_events(g, a):
    header(g)
    if a.objects:
        ids = []
        for spec in a.objects:
            i = g.resolve(spec, a.namespace[0] if a.namespace else None)
            ids += [i] + g.descendants(i)
    else:
        ids = [i for i, n in g.nodes.items() if not a.namespace or n[3] in a.namespace]
        ids += [e[0] for e in g.db.execute("SELECT DISTINCT obj FROM events") if e[0] not in g.nodes]
    rows, more = event_lines(g, ids, a.max_rows, warnings_only=not a.all)
    for r in rows:
        print(r)
    if more:
        print(f"... {more} more (--max-rows N)")
    if not rows:
        print("no warning events" + (" (--all includes Normal events)" if not a.all else ""))


def q_crds(g, a):
    header(g)
    crds = sorted(i for i, n in g.nodes.items() if n[1] == "CustomResourceDefinition")
    inst = {}
    for c in crds:
        for s, t, _ in g.inn.get(c, []):
            if t == "instance-of":
                inst.setdefault(c, []).append(s)
    for c in crds:
        o = g.raw(c)
        spec = o.get("spec") or {}
        members = inst.get(c, [])
        bad = [m for m in members if g.h(m)[0] in ("fail", "warn")]
        print(f"{tag(g.h(c)[0]):4} {(spec.get('names') or {}).get('kind')} ({spec.get('group')}, {spec.get('scope')}): "
              f"{len(members)} instances" + (f", {len(bad)} unhealthy: {', '.join(bad[:4])}" if bad else ""))
    if not crds:
        print("no CustomResourceDefinitions")


def q_overview(g, a):
    header(g)
    per = {}
    for i, n in g.nodes.items():
        if not n[3] or n[6] == "missing":
            continue
        p = per.setdefault(n[3], {"pods": 0, "running": 0, "work": 0, "bad": 0, "rc": 0.0, "rm": 0.0, "uc": 0.0, "um": 0.0, "use": False})
        if n[5] in ("fail", "warn"):
            p["bad"] += 1
        if n[1] in ("Deployment", "StatefulSet", "DaemonSet", "CronJob"):
            p["work"] += 1
        if n[1] == "Pod":
            o = g.raw(i)
            phase = (o.get("status") or {}).get("phase")
            p["pods"] += 1
            if phase in ("Succeeded", "Failed"):
                continue
            p["running"] += phase == "Running"
            c, m = pod_requests(o.get("spec") or {})
            p["rc"] += c; p["rm"] += m
            if o.get("_usage"):
                p["use"] = True; p["uc"] += o["_usage"][0]; p["um"] += o["_usage"][1]
    print(f"{'namespace':28} {'pods':>9} {'workloads':>9} {'req cpu':>8} {'used':>6} {'req mem':>8} {'used':>7} unhealthy")
    for ns, p in sorted(per.items(), key=lambda kv: -kv[1]["rc"])[:a.max_rows]:
        uc = fcpu(p["uc"]) if p["use"] else "-"
        um = fmem(p["um"]) if p["use"] else "-"
        print(f"{ns[:28]:28} {p['running']:>4}/{p['pods']:<4} {p['work']:>9} {fcpu(p['rc']):>8} {uc:>6} {fmem(p['rm']):>8} {um:>7} {p['bad'] or ''}")
    if len(per) > a.max_rows:
        print(f"... {len(per) - a.max_rows} more namespaces (--max-rows N)")
    kinds = {}
    for n in g.nodes.values():
        kinds[n[1]] = kinds.get(n[1], 0) + 1
    print("kinds: " + ", ".join(f"{k} {v}" for k, v in sorted(kinds.items(), key=lambda kv: -kv[1])[:20]))



# --------------------------------------------------------------------------- cost waste

PRICING = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "gke-cost-discovery", "reference", "pricing.json")
DEFAULT_PRICE = {"default": {"vcpu_hour": 0.0218, "gb_hour": 0.0029}, "hours_per_month": 730,
                 "pd_gb_month": {"standard": 0.04, "balanced": 0.10, "ssd": 0.17}, "lb_month": 18.25}
ENV_NS = "*preview*,*review*,*test*,pr-*,*-pr-*,*ephemeral*,*sandbox*"
JANITOR = ("janitor/ttl", "janitor/expires")


def load_price():
    try:
        with open(PRICING) as f:
            return {**DEFAULT_PRICE, **json.load(f)}
    except (OSError, ValueError):
        return DEFAULT_PRICE


def month(price, c, m):
    p = price["default"]
    return (c * p["vcpu_hour"] + m / 1024 ** 3 * p["gb_hour"]) * price["hours_per_month"]


def disk_month(price, size, sc_obj):
    """$ per month of a disk: GB x the PD type its StorageClass provisions (standard when unknown)."""
    params = (sc_obj or {}).get("parameters") or {}
    t = str(params.get("type", "pd-standard")).replace("pd-", "")
    return mem(size) / 1e9 * price["pd_gb_month"].get(t, price["pd_gb_month"]["standard"])


def q_waste(g, a):
    """Live cost waste the snapshot can see; p95-based right-sizing stays with gke-cost-discovery."""
    header(g)
    price = load_price()
    in_ns = lambda n: not a.namespace or n[3] in a.namespace   # noqa: E731
    total = 0.0
    sections = []

    # 1. requests reserved by scheduled pods that do no work (crashing, not starting, never Ready)
    held = {}
    for i, n in g.nodes.items():
        if n[1] != "Pod" or n[5] != "fail" or not in_ns(n):
            continue
        o = g.raw(i)
        if not (o.get("spec") or {}).get("nodeName") or (o.get("status") or {}).get("phase") in ("Succeeded", "Failed"):
            continue
        c, m = pod_requests(o.get("spec") or {})
        e = held.setdefault(g.root(i), [0.0, 0.0, 0, n[6]])
        e[0] += c; e[1] += m; e[2] += 1
    rows = sorted(held.items(), key=lambda kv: -month(price, kv[1][0], kv[1][1]))
    cost = sum(month(price, v[0], v[1]) for _k, v in rows)
    sections.append((f"requests held by pods that do no work: ~${cost:.0f}/month", [
        f"{k}  {v[2]} pod(s) {v[3]}, cpu {fcpu(v[0])} mem {fmem(v[1])}" for k, v in rows]))
    total += cost

    # 2. requested far above usage right now (one sample, so a lead, not a verdict)
    over = {}
    for i, n in g.nodes.items():
        if n[1] != "Pod" or n[5] != "ok" or not in_ns(n) or n[3] in SYSTEM_NS:
            continue
        o = g.raw(i)
        if not o.get("_usage"):
            continue
        c, m = pod_requests(o.get("spec") or {})
        uc, um = o["_usage"]
        spare_c, spare_m = max(0.0, c - 2 * uc), max(0.0, m - 2 * um)   # keep 2x current as headroom
        if (spare_c >= 0.25 and uc < 0.25 * c) or (spare_m >= 256 * 1024 ** 2 and um < 0.25 * m):
            e = over.setdefault(g.root(i), [0.0, 0.0, 0.0, 0.0, 0])
            e[0] += c; e[1] += m; e[2] += uc; e[3] += um; e[4] += 1
    rows = sorted(over.items(), key=lambda kv: -month(price, kv[1][0] - 2 * kv[1][2], kv[1][1] - 2 * kv[1][3]))
    cost = sum(month(price, max(0, v[0] - 2 * v[2]), max(0, v[1] - 2 * v[3])) for _k, v in rows)
    sections.append((f"requested far above current usage (one sample; size from gke-cost-discovery p95): ~${cost:.0f}/month", [
        f"{k}  {v[4]} pod(s) request cpu {fcpu(v[0])} mem {fmem(v[1])}, use cpu {fcpu(v[2])} mem {fmem(v[3])}" for k, v in rows]))
    total += cost

    # 3. disks that nothing mounts
    rows, cost = [], 0.0
    for i, n in g.nodes.items():
        if not in_ns(n) and n[1] != "PersistentVolume":
            continue
        o = g.raw(i)
        if n[1] == "PersistentVolumeClaim" and (o.get("status") or {}).get("phase") == "Bound":
            if any(g.nodes.get(s, [0, ""])[1] == "Pod" for s, t, _ in g.inn.get(i, []) if t == "uses"):
                continue
            size = ((o.get("status") or {}).get("capacity") or {}).get("storage") or \
                (((o.get("spec") or {}).get("resources") or {}).get("requests") or {}).get("storage", "0")
            sc = g.raw(g.ref_id("StorageClass", "", (o.get("spec") or {}).get("storageClassName") or ""))
            c = disk_month(price, size, sc)
            rows.append(f"{i}  Bound {size}, no pod mounts it  ~${c:.2f}/month")
            cost += c
        elif n[1] == "PersistentVolume" and (o.get("status") or {}).get("phase") in ("Released", "Available"):
            if a.namespace and ((o.get("spec") or {}).get("claimRef") or {}).get("namespace") not in a.namespace:
                continue
            size = ((o.get("spec") or {}).get("capacity") or {}).get("storage", "0")
            sc = g.raw(g.ref_id("StorageClass", "", (o.get("spec") or {}).get("storageClassName") or ""))
            c = disk_month(price, size, sc)
            rows.append(f"{i}  {(o.get('status') or {}).get('phase')} {size}, reclaim {(o.get('spec') or {}).get('persistentVolumeReclaimPolicy')}  ~${c:.2f}/month")
            cost += c
    sections.append((f"disks nothing mounts: ~${cost:.2f}/month", rows))
    total += cost

    # 4. load balancers (one forwarding rule each), worst first
    rows, cost = [], 0.0
    for i, n in sorted(g.nodes.items(), key=lambda kv: kv[1][5] != "fail"):
        if n[1] == "Service" and in_ns(n) and (g.raw(i).get("spec") or {}).get("type") == "LoadBalancer":
            cost += price["lb_month"]
            rows.append(f"{i}  {tag(n[5])} {n[7]}  ~${price['lb_month']:.0f}/month")
    sections.append((f"load balancers: ~${cost:.0f}/month", rows))
    total += cost

    # 5. lifecycle: finished Jobs kept forever, test environments without a janitor TTL
    rows = []
    min_age = a.min_age * 3600
    for i, n in g.nodes.items():
        if n[1] != "Job" or not in_ns(n) or g.owners(i):
            continue
        o = g.raw(i)
        if n[6] in ("Complete", "BackoffLimitExceeded", "DeadlineExceeded", "Failed") and \
                (o.get("spec") or {}).get("ttlSecondsAfterFinished") is None:
            rows.append(f"{i}  {n[6]}, no ttlSecondsAfterFinished: kept (with its pods) until deleted")
    patterns = [p.strip() for p in a.env_ns.split(",") if p.strip()]
    ns_ann = {x[4]: ((g.raw(j).get("metadata") or {}).get("annotations") or {}) for j, x in g.nodes.items() if x[1] == "Namespace"}
    for i, n in g.nodes.items():
        if n[1] not in ("Deployment", "StatefulSet") or not in_ns(n) or g.owners(i):
            continue
        if not any(fnmatch.fnmatch(n[3], p) for p in patterns):
            continue
        o = g.raw(i)
        ann = (o.get("metadata") or {}).get("annotations") or {}
        if any(k in ann for k in JANITOR) or any(k in ns_ann.get(n[3], {}) for k in JANITOR):
            continue
        age = g.now - (n[8] or g.now)
        want = (o.get("spec") or {}).get("replicas", 1)
        if want and age >= min_age:
            c, m = pod_requests(podspec_of(n[1], o) or {})
            rows.append(f"{i}  up {ago(age)}, {want} replicas, cpu {fcpu(c * want)} mem {fmem(m * want)} "
                        f"(~${month(price, c * want, m * want):.0f}/month), no janitor/ttl or janitor/expires")
    sections.append((f"lifecycle (test namespaces matching {a.env_ns}; older than {a.min_age:g}h)", rows))

    # 6. what keeps nodes from scaling down (the unallocated bucket)
    rows = []
    for i, n in g.nodes.items():
        if n[1] != "Pod" or not in_ns(n) or n[3] in SYSTEM_NS:
            continue
        o = g.raw(i)
        if (o.get("status") or {}).get("phase") in ("Succeeded", "Failed"):
            continue
        md = o.get("metadata") or {}
        why = []
        if ((md.get("annotations") or {}).get("cluster-autoscaler.kubernetes.io/safe-to-evict")) == "false":
            why.append("safe-to-evict=false")
        if not md.get("ownerReferences"):
            why.append("no controller (bare pod)")
        if any("emptyDir" in v or "hostPath" in v for v in (o.get("spec") or {}).get("volumes") or []) and \
                ((md.get("annotations") or {}).get("cluster-autoscaler.kubernetes.io/safe-to-evict")) != "true":
            why.append("local storage (emptyDir/hostPath)")
        if why:
            rows.append(f"{i}  {', '.join(why)}")
    for i, n in g.nodes.items():
        if n[1] == "PodDisruptionBudget" and in_ns(n):
            st = g.raw(i).get("status") or {}
            if st.get("disruptionsAllowed", 1) == 0 and st.get("expectedPods", 0) > 0:
                rows.append(f"{i}  allows 0 disruptions ({st.get('currentHealthy', 0)}/{st.get('expectedPods', 0)} healthy): blocks draining its nodes")
    sections.append(("scale-down blockers", rows))
    rows = []
    for i, n in g.nodes.items():
        if n[1] != "Node":
            continue
        o = g.raw(i)
        al = (o.get("status") or {}).get("allocatable") or {}
        r = o.get("_requests") or [0, 0]
        fc, fm = r[0] / max(cpu(al.get("cpu")), 1e-9), r[1] / max(mem(al.get("memory")), 1)
        if fc < 0.4 and fm < 0.4:
            free_c, free_m = cpu(al.get("cpu")) - r[0], mem(al.get("memory")) - r[1]
            pool, _zone, machine, spot = _node_pool_info(o)
            info = ", ".join(x for x in (f"pool={pool}" if pool else "", f"machine={machine}" if machine else "",
                                         "spot" if spot else "") if x)
            info_str = f"  [{info}]" if info else ""
            rows.append(f"{i}{info_str}  requested cpu {fc:.0%} mem {fm:.0%}: ~${month(price, free_c, free_m):.0f}/month unallocated; consolidation candidate")
    sections.append(("underfilled nodes", rows))

    for title, rows in sections:
        print(f"\n{title}" if rows else f"\n{title.split(': ~$')[0]}: none")
        for r in rows[:a.max_rows]:
            print("  " + r)
        if len(rows) > a.max_rows:
            print(f"  ... {len(rows) - a.max_rows} more (--max-rows N)")
    print(f"\nidentified: ~${total:.0f}/month, not counting unallocated node capacity (list prices from "
          "gke-cost-discovery/reference/pricing.json; the billing export is the authority)")
    print("next: gke-cost-discovery for p95-based right-sizing and the node-pool view; k8s-guardrails for TTLs and quotas")


# --------------------------------------------------------------------------- NetworkPolicy reachability

POLICY_CNI = ("calico", "cilium", "anetd", "antrea", "weave", "kube-router", "canal")


def endpoint(g, spec, ns, want_service):
    """An object spec -> (label: id, pod labels, namespace, pod IP, container ports {name: (port, proto)},
    service ports [(port, targetPort, proto)])."""
    i = g.resolve(spec, ns)
    kind = g.nodes[i][1]
    svc_ports = []
    if kind == "Service":
        spec_ = g.raw(i).get("spec") or {}
        svc_ports = [(p.get("port"), p.get("targetPort", p.get("port")), p.get("protocol", "TCP")) for p in spec_.get("ports") or []]
        pods = [d for d, t, _ in g.out.get(i, []) if t == "selects"]
        if not pods:
            labels = spec_.get("selector") or {}
            return i, labels, g.nodes[i][3], None, {}, svc_ports, "the Service selects no pod"
        i_pod = pods[0]
    elif kind == "Pod":
        i_pod = i
    else:
        pods = [k for k in g.descendants(i) if g.nodes[k][1] == "Pod"]
        if not pods:
            o = g.raw(i)
            tmpl = (o.get("spec") or {}).get("template") or {}
            labels = (tmpl.get("metadata") or {}).get("labels") or {}
            ports = {c_p.get("name") or str(c_p.get("containerPort")): (c_p.get("containerPort"), c_p.get("protocol", "TCP"))
                     for c in (tmpl.get("spec") or {}).get("containers") or [] for c_p in c.get("ports") or []}
            return i, labels, g.nodes[i][3], None, ports, svc_ports, "no running pod: evaluated with the template's labels"
        i_pod = pods[0]
    o = g.raw(i_pod)
    labels = (o.get("metadata") or {}).get("labels") or {}
    ports = {c_p.get("name") or str(c_p.get("containerPort")): (c_p.get("containerPort"), c_p.get("protocol", "TCP"))
             for c in (o.get("spec") or {}).get("containers") or [] for c_p in c.get("ports") or []}
    return i, labels, g.nodes[i_pod][3], (o.get("status") or {}).get("podIP"), ports, svc_ports, ""


def policy_types(spec):
    return spec.get("policyTypes") or (["Ingress"] + (["Egress"] if "egress" in spec else []))


def peer_matches(g, peer, pol_ns, labels, ns, ip):
    import ipaddress
    if peer.get("ipBlock"):
        if not ip:
            return False
        try:
            addr = ipaddress.ip_address(ip)
            if addr not in ipaddress.ip_network(peer["ipBlock"]["cidr"], strict=False):
                return False
            return not any(addr in ipaddress.ip_network(x, strict=False) for x in peer["ipBlock"].get("except") or [])
        except ValueError:
            return False
    if "namespaceSelector" in peer:
        ns_obj = g.raw(g.ref_id("Namespace", "", ns)) or {"metadata": {"labels": {"kubernetes.io/metadata.name": ns}}}
        if not selects(peer["namespaceSelector"] or {}, ns_obj):
            return False
    elif ns != pol_ns:
        return False
    return "podSelector" not in peer or selects(peer["podSelector"] or {}, {"metadata": {"labels": labels}})


def port_matches(rule_ports, port, proto, named):
    if not rule_ports:
        return True
    if port is None:
        return None          # unknown destination port: depends on the port used
    for p in rule_ports:
        if p.get("protocol", "TCP") != proto:
            continue
        rp = p.get("port")
        if rp is None:
            return True
        if isinstance(rp, str) and not rp.isdigit():
            rp = (named.get(rp) or (None,))[0]
        if rp is not None and (int(rp) == port or (p.get("endPort") and int(rp) <= port <= p["endPort"])):
            return True
    return False


def rule_text(rule, key):
    peers = []
    for peer in rule.get(key) or []:
        bits = []
        if "namespaceSelector" in peer:
            bits.append("ns " + json.dumps(peer["namespaceSelector"] or {}, sort_keys=True))
        if "podSelector" in peer:
            bits.append("pods " + json.dumps(peer["podSelector"] or {}, sort_keys=True))
        if peer.get("ipBlock"):
            bits.append("ipBlock " + peer["ipBlock"].get("cidr", "?"))
        peers.append(" ".join(bits))
    ports = ",".join(f"{p.get('port', '*')}/{p.get('protocol', 'TCP')}" for p in rule.get("ports") or []) or "any port"
    return f"{'from' if key == 'from' else 'to'} {' | '.join(peers) or 'anywhere'} on {ports}"


def direction(g, side, labels, ns, other, port, proto, named):
    """Is traffic allowed at one end? side 'Egress' (policies selecting the source) or 'Ingress'."""
    key, rules_key = ("to", "egress") if side == "Egress" else ("from", "ingress")
    o_labels, o_ns, o_ip = other
    sel = []
    for j, n in g.nodes.items():
        if n[1] != "NetworkPolicy" or n[3] != ns:
            continue
        spec = g.raw(j).get("spec") or {}
        if side in policy_types(spec) and selects(spec.get("podSelector") or {}, {"metadata": {"labels": labels}}):
            sel.append((j, spec))
    if not sel:
        return True, [f"allowed: no NetworkPolicy selects it for {side}"]
    unknown = False
    for j, spec in sel:
        for k, rule in enumerate(spec.get(rules_key) or [], 1):
            peers_ok = not rule.get(key) or any(peer_matches(g, p, ns, o_labels, o_ns, o_ip) for p in rule[key])
            if not peers_ok:
                continue
            pm = port_matches(rule.get("ports"), port, proto, named)
            if pm:
                return True, [f"allowed by {j} {rules_key} rule {k} ({rule_text(rule, key)})"]
            if pm is None:
                unknown = True
    lines = [f"{'unknown' if unknown else 'DENIED'}: selected by {', '.join(j for j, _ in sel)} for {side}, "
             f"and no rule admits the {'destination' if side == 'Egress' else 'source'}"
             + (" on this port" if port else "")]
    for j, spec in sel:
        rules = spec.get(rules_key) or []
        lines.append(f"  {j}: " + ("; ".join(rule_text(r, key) for r in rules) if rules else f"no {rules_key} rules (deny all)"))
    return (None if unknown else False), lines


HASH_LABELS = ("pod-template-hash", "controller-revision-hash", "pod-template-generation")


def show_labels(labels):
    return json.dumps({k: v for k, v in labels.items() if k not in HASH_LABELS}, sort_keys=True)


# --------------------------------------------------------------------------- upgrade readiness

# API versions Kubernetes removed (the deprecated API migration guide): (group/version, kind) -> (minor it
# was removed in, what to use instead). A manifest, a Helm release or a stored object on one of them breaks at
# that version: the manifest no longer applies, and `helm upgrade` of a release whose stored manifest uses it
# fails until the release record is rewritten.
API_REMOVALS = {}
for _minor, _gv, _kinds, _use in (
        (16, "extensions/v1beta1", ("Deployment", "DaemonSet", "ReplicaSet"), "apps/v1"),
        (16, "extensions/v1beta1", ("NetworkPolicy",), "networking.k8s.io/v1"),
        (16, "extensions/v1beta1", ("PodSecurityPolicy",), "policy/v1beta1"),
        (16, "apps/v1beta1", ("Deployment", "StatefulSet", "ReplicaSet"), "apps/v1"),
        (16, "apps/v1beta2", ("Deployment", "StatefulSet", "DaemonSet", "ReplicaSet"), "apps/v1"),
        (22, "admissionregistration.k8s.io/v1beta1", ("MutatingWebhookConfiguration", "ValidatingWebhookConfiguration"),
         "admissionregistration.k8s.io/v1"),
        (22, "apiextensions.k8s.io/v1beta1", ("CustomResourceDefinition",), "apiextensions.k8s.io/v1"),
        (22, "apiregistration.k8s.io/v1beta1", ("APIService",), "apiregistration.k8s.io/v1"),
        (22, "authentication.k8s.io/v1beta1", ("TokenReview",), "authentication.k8s.io/v1"),
        (22, "authorization.k8s.io/v1beta1", ("SubjectAccessReview", "LocalSubjectAccessReview",
                                              "SelfSubjectAccessReview"), "authorization.k8s.io/v1"),
        (22, "certificates.k8s.io/v1beta1", ("CertificateSigningRequest",), "certificates.k8s.io/v1"),
        (22, "coordination.k8s.io/v1beta1", ("Lease",), "coordination.k8s.io/v1"),
        (22, "extensions/v1beta1", ("Ingress",), "networking.k8s.io/v1"),
        (22, "networking.k8s.io/v1beta1", ("Ingress", "IngressClass"), "networking.k8s.io/v1"),
        (22, "rbac.authorization.k8s.io/v1beta1", ("ClusterRole", "ClusterRoleBinding", "Role", "RoleBinding"),
         "rbac.authorization.k8s.io/v1"),
        (22, "scheduling.k8s.io/v1beta1", ("PriorityClass",), "scheduling.k8s.io/v1"),
        (22, "storage.k8s.io/v1beta1", ("CSIDriver", "CSINode", "StorageClass", "VolumeAttachment"), "storage.k8s.io/v1"),
        (25, "batch/v1beta1", ("CronJob",), "batch/v1"),
        (25, "discovery.k8s.io/v1beta1", ("EndpointSlice",), "discovery.k8s.io/v1"),
        (25, "events.k8s.io/v1beta1", ("Event",), "events.k8s.io/v1"),
        (25, "autoscaling/v2beta1", ("HorizontalPodAutoscaler",), "autoscaling/v2"),
        (25, "policy/v1beta1", ("PodDisruptionBudget",), "policy/v1"),
        (25, "policy/v1beta1", ("PodSecurityPolicy",), "nothing: Pod Security Admission (namespace labels) replaces it"),
        (25, "node.k8s.io/v1beta1", ("RuntimeClass",), "node.k8s.io/v1"),
        (26, "flowcontrol.apiserver.k8s.io/v1beta1", ("FlowSchema", "PriorityLevelConfiguration"),
         "flowcontrol.apiserver.k8s.io/v1"),
        (26, "autoscaling/v2beta2", ("HorizontalPodAutoscaler",), "autoscaling/v2"),
        (27, "storage.k8s.io/v1beta1", ("CSIStorageCapacity",), "storage.k8s.io/v1"),
        (29, "flowcontrol.apiserver.k8s.io/v1beta2", ("FlowSchema", "PriorityLevelConfiguration"),
         "flowcontrol.apiserver.k8s.io/v1"),
        (32, "flowcontrol.apiserver.k8s.io/v1beta3", ("FlowSchema", "PriorityLevelConfiguration"),
         "flowcontrol.apiserver.k8s.io/v1")):
    for _k in _kinds:
        API_REMOVALS[(_gv, _k)] = (_minor, _use)


def minor_of(version):
    """(major, minor) of 'v1.24.1', '1.29' or 'v1.30.2-gke.1587003'; None when it does not parse."""
    m = re.match(r"v?(\d+)\.(\d+)", str(version or "").strip())
    return (int(m.group(1)), int(m.group(2))) if m else None


def q_upgrade(g, a):
    """What blocks or breaks an upgrade to --to (default: the next minor of the snapshot's server): API versions
    removed by then and still in use, what stops a node drain, what goes down while one runs, kubelet skew."""
    header(g)
    cur = minor_of(g.meta.get("server"))
    tgt = minor_of(a.to) if a.to else ((cur[0], cur[1] + 1) if cur else None)
    if not tgt:
        raise QueryError(f"--to takes a version like 1.29; the snapshot's server version is {g.meta.get('server') or 'unknown'}")
    in_ns = lambda n: not a.namespace or n[3] in a.namespace   # noqa: E731
    steps = f"; the control plane moves one minor at a time: {' -> '.join(f'1.{m}' for m in range(cur[1], tgt[1] + 1))}" \
        if cur and tgt[1] - cur[1] > 1 else ""
    print(f"upgrade to {tgt[0]}.{tgt[1]} (server {g.meta.get('server') or '?'}){steps}")
    removed = {k: v for k, v in API_REMOVALS.items() if v[0] <= tgt[1]}

    def gone(m):
        return f"removed in 1.{m}" + (" (already gone on this server)" if cur and m <= cur[1] else "")

    sections, blockers = [], 0
    # 1. removed API versions in use: the repository, Helm release records, stored objects
    rows = []
    if g.manifests is None:
        rows.append("(no repository scanned: pass --repo DIR to check the manifests)")
    else:
        for key, docs in sorted((k, v) for k, v in g.manifests.items() if k[0] == "#api"):
            for api, kind, name, line in docs:
                if (api, kind) in removed:
                    m, use = removed[(api, kind)]
                    rows.append(f"{key[1]}:{line}  {kind}/{name or '?'} in {api}: {gone(m)}; use {use}")
    for i, n in sorted(g.nodes.items()):
        if n[1] != "Release" or not in_ns(n):
            continue
        for src in (g.raw(i) or {}).get("sources") or []:
            if len(src) > 3 and (src[3], src[0]) in removed:
                m, use = removed[(src[3], src[0])]
                rows.append(f"{i}  its last revision rendered {src[0]}/{src[1]} in {src[3]} ({src[2]}): {gone(m)}; the "
                            f"chart needs {use}, and `helm upgrade` over the stored release fails until its record is "
                            f"rewritten (the helm-mapkubeapis plugin)")
    for i, n in sorted(g.nodes.items()):
        o = g.raw(i) or {}
        api = o.get("apiVersion") or ""
        if (api, n[1]) in removed and in_ns(n) and \
                "apf.kubernetes.io/autoupdate-spec" not in ((o.get("metadata") or {}).get("annotations") or {}):
            m, use = removed[(api, n[1])]
            rows.append(f"{i}  stored as {api}: {gone(m)}; use {use}")
    blockers += len(rows) - (1 if g.manifests is None else 0)
    sections.append((f"API versions removed by 1.{tgt[1]}, still in use (blockers)", rows))

    # 2. what stops or loses work when a node drains (kubectl drain / a GKE node upgrade evict every pod)
    rows = []
    for i, n in sorted(g.nodes.items()):
        if n[1] == "PodDisruptionBudget" and in_ns(n):
            st = g.raw(i).get("status") or {}
            if st.get("disruptionsAllowed", 1) == 0 and st.get("expectedPods", 0) > 0:
                rows.append(f"{i}  allows 0 disruptions ({st.get('currentHealthy', 0)}/{st.get('expectedPods', 0)} healthy): "
                            "the drain of a node with its pods waits (GKE honours it for up to an hour per node, then "
                            "evicts anyway); add a replica or relax minAvailable/maxUnavailable before the upgrade")
                blockers += 1
    for i, n in sorted(g.nodes.items()):
        if n[1] != "Pod" or not in_ns(n) or n[3] in SYSTEM_NS:
            continue
        o = g.raw(i)
        if (o.get("status") or {}).get("phase") in ("Succeeded", "Failed"):
            continue
        md = o.get("metadata") or {}
        if not md.get("ownerReferences"):
            rows.append(f"{i}  bare pod (no controller): evicted and never recreated; give it a controller (a "
                        "Deployment or Job) in its manifest, or its owner re-creates it after the upgrade")
        local = [v.get("name") for v in (o.get("spec") or {}).get("volumes") or [] if "emptyDir" in v or "hostPath" in v]
        if local and md.get("ownerReferences"):
            rows.append(f"{i}  local data in {', '.join(local)} (emptyDir/hostPath): deleted with the pod "
                        "(`kubectl drain --delete-emptydir-data`); data that must survive belongs on a PVC")
    sections.append(("drain", rows))

    # 3. what is down while its node drains: one replica, or every replica on the same node with no PDB to
    # evict them one at a time (a Deployment's strategy governs rollouts only: a drain evicts regardless of it)
    rows, pods_of = [], {}
    for i, n in g.nodes.items():
        if n[1] == "Pod" and (g.raw(i).get("status") or {}).get("phase") == "Running":
            pods_of.setdefault(g.root(i), []).append(i)
    for i, n in sorted(g.nodes.items()):
        if n[1] in ("Deployment", "StatefulSet") and in_ns(n) and n[3] not in SYSTEM_NS and n[5] in ("ok", "warn"):
            want = (g.raw(i).get("spec") or {}).get("replicas", 1)
            pods = pods_of.get(i, [])
            nodes = {(g.raw(p).get("spec") or {}).get("nodeName") for p in pods}
            guarded = any(t == "selects" and g.nodes.get(s_, [0, ""])[1] == "PodDisruptionBudget"
                          for p in pods for s_, t, _d in g.inn.get(p, []))
            if want == 1:
                rows.append(f"{i}  1 replica: unavailable while its node drains; if it must stay up, raise replicas "
                            "(with a PDB, maxUnavailable: 1) in its manifest")
            elif len(pods) > 1 and len(nodes) == 1 and None not in nodes and not guarded:
                rows.append(f"{i}  all {len(pods)} replicas on {nodes.pop()} and no PDB: down together while that node "
                            "drains; spread them (topologySpreadConstraints or podAntiAffinity) or add a PDB with "
                            "maxUnavailable: 1")
    sections.append(("downtime during the node upgrades", rows))

    # 4. kubelet skew: a kubelet may be up to 3 minors behind the API server (2 before 1.28), never ahead
    rows, versions = [], {}
    skew = 3 if tgt[1] >= 28 else 2
    for i, n in sorted(g.nodes.items()):
        if n[1] != "Node":
            continue
        kv = (((g.raw(i).get("status") or {}).get("nodeInfo")) or {}).get("kubeletVersion", "")
        versions.setdefault(kv or "?", []).append(i)
        km = minor_of(kv)
        if km and tgt[1] - km[1] > skew:
            rows.append(f"{i}  kubelet {kv}: more than {skew} minors behind 1.{tgt[1]}; upgrade its node pool first")
            blockers += 1
    rows.insert(0, "nodes: " + "; ".join(f"{len(v)} on kubelet {k}" for k, v in sorted(versions.items())))
    sections.append(("version skew", rows))

    for title, rows in sections:
        print(f"\n{title}" if rows else f"\n{title}: none")
        for r in rows[:a.max_rows]:
            print("  " + r)
        if len(rows) > a.max_rows:
            print(f"  ... {len(rows) - a.max_rows} more (--max-rows N)")
    print("\nnot in the cluster's objects: node pool surge / max-unavailable and the maintenance window (GKE node "
          "pool `upgrade_settings` in Terraform, or `gcloud container node-pools describe`), the release channel, "
          "managed add-ons: hand them to the terraform agent")
    print(f"blockers: {blockers}")
    print("next: fix the manifests and charts named above through GitOps; operator steps (helm mapkubeapis, the "
          "upgrade itself) are named, never run from here")


def q_reach(g, a):
    header(g)
    ns = a.namespace[0] if a.namespace else None
    src = endpoint(g, a.source, ns, False)
    dst = endpoint(g, a.dest, ns, True)
    s_id, s_labels, s_ns, s_ip, _s_ports, _sp, s_note = src
    d_id, d_labels, d_ns, d_ip, d_ports, d_svc, d_note = dst
    proto = a.protocol
    port = a.port
    if port is None and d_svc:
        sp = d_svc[0]
        tp = sp[1]
        port = int(tp) if isinstance(tp, int) or str(tp).isdigit() else (d_ports.get(tp) or (None,))[0]
        proto = sp[2]
        print(f"port: Service port {sp[0]} -> targetPort {tp}" + (f" = {port}" if port else " (unresolved)"))
    elif port is None and len(d_ports) == 1:
        port, proto = next(iter(d_ports.values()))
    print(f"{s_id} ({s_ns}, {show_labels(s_labels)}) -> {d_id} ({d_ns}, {show_labels(d_labels)}) "
          f"port {port or 'any'}/{proto}")
    for note in (s_note, d_note):
        if note:
            print(f"note: {note}")
    ok_e, lines_e = direction(g, "Egress", s_labels, s_ns, (d_labels, d_ns, d_ip), port, proto, d_ports)
    print("egress from source: " + lines_e[0])
    for l in lines_e[1:]:
        print(l)
    ok_i, lines_i = direction(g, "Ingress", d_labels, d_ns, (s_labels, s_ns, None), port, proto, d_ports)
    print("ingress to destination: " + lines_i[0])
    for l in lines_i[1:]:
        print(l)
    # DNS: an egress policy on the source usually needs an explicit rule for kube-dns
    has_egress = not lines_e[0].startswith("allowed: no NetworkPolicy")
    if has_egress:
        dns = [p for p, n in g.nodes.items() if n[1] == "Pod" and n[3] == "kube-system"
               and ((g.raw(p).get("metadata") or {}).get("labels") or {}).get("k8s-app") == "kube-dns"]
        dlabels = ((g.raw(dns[0]).get("metadata") or {}).get("labels") or {}) if dns else {"k8s-app": "kube-dns"}
        ok_dns, _ = direction(g, "Egress", s_labels, s_ns, (dlabels, "kube-system", None), 53, "UDP", {})
        print("dns from source (kube-dns 53/UDP): " + ("allowed" if ok_dns else
              "DENIED: the source's egress policies have no rule for kube-dns, so name lookups fail before any connection"))
        if not ok_dns:
            sel = {k: v for k, v in dlabels.items() if k == "k8s-app"} or {"k8s-app": "kube-dns"}
            print("  add to one of those egress policies: - to: [{namespaceSelector: {matchLabels: "
                  "{kubernetes.io/metadata.name: kube-system}}, podSelector: {matchLabels: "
                  f"{json.dumps(sel).replace(chr(34), '')}}}}}]\n      ports: [{{port: 53, protocol: UDP}}, {{port: 53, protocol: TCP}}]")
    pols = sorted({w for l in lines_e + lines_i for w in re.findall(r"NetworkPolicy/[\w.-]+/[\w.-]+", l)})
    locs = [f"{p} {where(g, p)}" for p in pols if where(g, p)]
    if locs:
        print("manifests: " + "; ".join(locs))
    verdict = "allowed" if ok_e and ok_i else ("denied" if ok_e is False or ok_i is False else "depends on the port")
    print(f"verdict: {verdict} by NetworkPolicy")
    cni = sorted({n[4].split("-")[0] for n in g.nodes.values() if n[1] in ("Pod", "DaemonSet") and n[3] == "kube-system"
                  and any(c in n[4] for c in POLICY_CNI)})
    print("enforcement: " + (f"policy-capable CNI found ({', '.join(cni)})" if cni else
          "no policy-enforcing CNI found in kube-system: these policies may not be enforced at all"))
    if g.h(d_id)[0] == "fail":
        print(f"also: the destination is unhealthy: {line(g, d_id)}")


# --------------------------------------------------------------------------- netpol: NetworkPolicy audit & authoring


def netpol_cni(g):
    ks = [n for n in g.nodes.values() if n[1] in ("Pod", "DaemonSet") and n[3] == "kube-system"]
    if not ks:
        return "unknown (kube-system not in snapshot; cannot verify policy-enforcing CNI)"
    cni = sorted({next((c for c in POLICY_CNI if c in n[4]), n[4].split("-")[0])
                  for n in ks if any(c in n[4] for c in POLICY_CNI)})
    if cni:
        return f"policy-capable CNI found ({', '.join(cni)})"
    return ("WARNING: no policy-enforcing CNI found in kube-system "
            "(calico, cilium, anetd, antrea, weave, kube-router, canal): NetworkPolicies may not be enforced at all")


def netpol_dns_labels(g):
    dns = [p for p, n in g.nodes.items() if n[1] == "Pod" and n[3] == "kube-system"
           and ((g.raw(p).get("metadata") or {}).get("labels") or {}).get("k8s-app") == "kube-dns"]
    return ((g.raw(dns[0]).get("metadata") or {}).get("labels") or {}) if dns else {"k8s-app": "kube-dns"}


def netpol_is_empty_sel(sel):
    sel = sel or {}
    return not sel.get("matchLabels") and not sel.get("matchExpressions")


def netpol_broad_issues(rule, key):
    reasons = []
    peers = rule.get(key)
    if not peers:
        reasons.append(f"empty/omitted '{key}' allows {'all sources' if key == 'from' else 'all destinations'}")
    else:
        for peer in peers:
            if not isinstance(peer, dict) or not peer:
                reasons.append("empty peer '{}' allows all pods in all namespaces")
                continue
            if "ipBlock" in peer:
                ib = peer.get("ipBlock") or {}
                cidr = ib.get("cidr") or ""
                exc = ib.get("except") or []
                if cidr in ("0.0.0.0/0", "::/0") or cidr.endswith("/0"):
                    exc_s = f" (except {', '.join(exc)})" if exc else " (no except)"
                    reasons.append(f"broad ipBlock {cidr}{exc_s} allows all IP addresses")
            if "namespaceSelector" in peer and netpol_is_empty_sel(peer.get("namespaceSelector")):
                if "podSelector" not in peer:
                    reasons.append("empty namespaceSelector '{}' without podSelector allows all pods in all namespaces")
                elif netpol_is_empty_sel(peer.get("podSelector")):
                    reasons.append("empty namespaceSelector '{}' with empty podSelector '{}' allows all pods in all namespaces")
            elif "podSelector" in peer and "namespaceSelector" not in peer and netpol_is_empty_sel(peer.get("podSelector")):
                reasons.append("empty podSelector '{}' allows all pods in the namespace")
    if not (rule.get("ports") or []):
        reasons.append("missing ports restriction (allows all ports/protocols)")
    return list(dict.fromkeys(reasons))


def netpol_workload_details(g, wid):
    """Return (ns, name, pod_labels, selector_labels, ports[(port, proto, name)], env_refs)."""
    n = g.nodes[wid]
    kind, ns, name = n[1], n[3], n[4]
    o = g.raw(wid) or {}
    pods = [wid] if kind == "Pod" else [
        k for k in g.descendants(wid)
        if g.nodes[k][1] == "Pod" and (g.raw(k).get("status") or {}).get("phase") not in ("Succeeded", "Failed")
    ]
    pod_obj = g.raw(pods[0]) if pods else None
    ps = (pod_obj.get("spec") if pod_obj else None) or podspec_of(kind, o) or {}
    if pod_obj:
        pod_labels = dict((pod_obj.get("metadata") or {}).get("labels") or {})
    else:
        tmpl = ((o.get("spec") or {}).get("template") or {}) if kind != "Pod" else o
        pod_labels = dict((tmpl.get("metadata") or {}).get("labels") or {})
    spec_sel = (((o.get("spec") or {}).get("selector") or {}).get("matchLabels")) or {}
    clean_labels = {k: v for k, v in pod_labels.items() if k not in HASH_LABELS}
    sel_labels = dict(spec_sel) if spec_sel else clean_labels
    ports, seen_p = [], set()
    for c in ps.get("containers") or []:
        for cp in c.get("ports") or []:
            pnum = cp.get("containerPort")
            proto = cp.get("protocol", "TCP")
            if pnum is not None and (pnum, proto) not in seen_p:
                seen_p.add((pnum, proto))
                ports.append((pnum, proto, cp.get("name") or ""))
    env_vals = []
    for c in ps.get("containers") or []:
        for ev in c.get("env") or []:
            val = ev.get("value")
            if val and val != "<redacted>":
                env_vals.append((ev.get("name") or "", str(val)))
    return ns, name, pod_labels, sel_labels, ports, env_vals


def netpol_is_broad_peer(peer):
    if not isinstance(peer, dict) or not peer:
        return True
    if "ipBlock" in peer:
        cidr = (peer.get("ipBlock") or {}).get("cidr") or ""
        if cidr in ("0.0.0.0/0", "::/0") or cidr.endswith("/0"):
            return True
    if "namespaceSelector" in peer and netpol_is_empty_sel(peer.get("namespaceSelector")):
        if "podSelector" not in peer or netpol_is_empty_sel(peer.get("podSelector")):
            return True
    if "podSelector" in peer and "namespaceSelector" not in peer and netpol_is_empty_sel(peer.get("podSelector")):
        return True
    return False


def netpol_yaml_selector(sel):
    if not sel:
        return "{}"
    return "{" + ", ".join(f"{k}: {v}" for k, v in sorted(sel.items())) + "}"


def netpol_author_yaml(g, wid, dlabels):
    """Emit a least-privilege NetworkPolicy YAML draft for workload wid from graph services/ports/policies."""
    ns, name, pod_labels, sel_labels, ports, env_vals = netpol_workload_details(g, wid)
    loc = where(g, wid)
    # Find Services selecting this workload's pods (or matching sel_labels)
    pods = {wid} if g.nodes[wid][1] == "Pod" else {
        k for k in g.descendants(wid) if g.nodes[k][1] == "Pod"
    }
    svcs = []
    for sid, sn in sorted(g.nodes.items()):
        if sn[1] != "Service" or sn[3] != ns:
            continue
        if any(d in pods for d, t, _ in g.out.get(sid, []) if t == "selects"):
            svcs.append(sid)
        elif not pods and selects({"matchLabels": (g.raw(sid).get("spec") or {}).get("selector") or {}},
                                 {"metadata": {"labels": pod_labels}}):
            svcs.append(sid)
    ing_routes = []
    for sid in svcs:
        for src, t, _ in g.inn.get(sid, []):
            if t in ("routes-to", "calls"):
                ing_routes.append((src, sid))

    # Preserve narrow existing rules from NetworkPolicies selecting this workload
    narrow_in, narrow_eg = [], []
    for pid, pn in sorted(g.nodes.items()):
        if pn[1] != "NetworkPolicy" or pn[3] != ns:
            continue
        sp = g.raw(pid).get("spec") or {}
        if not selects(sp.get("podSelector") or {}, {"metadata": {"labels": pod_labels}}):
            continue
        pt = policy_types(sp)
        if "Ingress" in pt:
            for r in sp.get("ingress") or []:
                peers = [p for p in (r.get("from") or []) if not netpol_is_broad_peer(p)]
                rports = r.get("ports") or []
                if peers and rports:
                    narrow_in.append((peers, rports))
        if "Egress" in pt:
            for r in sp.get("egress") or []:
                peers = [p for p in (r.get("to") or []) if not netpol_is_broad_peer(p)]
                rports = r.get("ports") or []
                # skip existing DNS rule since we always emit explicit 53/UDP+TCP
                if peers and rports and not all(p.get("port") == 53 for p in rports):
                    narrow_eg.append((peers, rports))

    # Infer same-namespace Service dependencies from non-secret container env values
    inferred_eg = []
    seen_svc = set()
    for sid, sn in sorted(g.nodes.items()):
        if sn[1] != "Service" or sn[3] != ns or sid in svcs:
            continue
        sname = sn[4]
        if any(re.search(rf"(?:^|[/:@=]){re.escape(sname)}(?:$|[.:/?@])", v) or v == sname for _, v in env_vals):
            if sname in seen_svc:
                continue
            seen_svc.add(sname)
            sspec = g.raw(sid).get("spec") or {}
            ssel = sspec.get("selector") or {}
            if not ssel:
                continue
            svc_pods = [d for d, t, _ in g.out.get(sid, []) if t == "selects"]
            svc_named = {}
            for sp_pod in svc_pods[:1]:
                for c in ((g.raw(sp_pod) or {}).get("spec") or {}).get("containers") or []:
                    for cp in c.get("ports") or []:
                        if cp.get("name") and cp.get("containerPort") is not None:
                            svc_named[cp["name"]] = (cp["containerPort"], cp.get("protocol", "TCP"))
            sports = []
            for sp_item in sspec.get("ports") or []:
                tp = sp_item.get("targetPort", sp_item.get("port"))
                proto = sp_item.get("protocol", "TCP")
                pnum = int(tp) if isinstance(tp, int) or str(tp).isdigit() else (svc_named.get(str(tp)) or (sp_item.get("port"),))[0]
                if pnum:
                    sports.append((pnum, proto))
            if sports:
                inferred_eg.append((sname, ssel, sports))

    lines = [f"# {wid}" + (f" ({loc})" if loc else "")]
    if svcs:
        lines.append(f"# exposed by: {', '.join(svcs)}" + (f"; routed from: {', '.join(s for s, _ in ing_routes)}" if ing_routes else ""))
    lines += [
        "apiVersion: networking.k8s.io/v1",
        "kind: NetworkPolicy",
        "metadata:",
        f"  name: {name}-netpol",
        f"  namespace: {ns}",
        "spec:",
        "  podSelector:",
        f"    matchLabels: {netpol_yaml_selector(sel_labels)}",
        "  policyTypes: [Ingress, Egress]",
    ]

    # Ingress section
    if narrow_in:
        lines.append("  ingress:")
        for peers, rports in narrow_in:
            lines.append("    - from:")
            for p in peers:
                lines.append(f"        - {json.dumps(p, sort_keys=True).replace(chr(34), '')}")
            lines.append("      ports:")
            for rp in rports:
                lines.append(f"        - port: {rp.get('port')}\n          protocol: {rp.get('protocol', 'TCP')}")
    elif svcs or ports:
        # Exposed via Service or declares container ports -> restrict ports, require explicit caller selector
        target_ports = ports or [(sp.get("targetPort", sp.get("port")), sp.get("protocol", "TCP"), "")
                                 for sid in svcs for sp in ((g.raw(sid).get("spec") or {}).get("ports") or [])]
        target_ports = [(p, pr) for p, pr, *_ in target_ports if isinstance(p, int) or str(p).isdigit()]
        if svcs and target_ports:
            lines.append("  ingress:")
            if ing_routes:
                lines.append(f"    # routed by {', '.join(s for s, _ in ing_routes)}: restrict to your ingress controller namespace/pods")
            else:
                lines.append(f"    # exposed by {', '.join(svcs)}: set from.podSelector to the authorized caller pods")
            lines.append("    - from:")
            lines.append("        - podSelector:")
            lines.append("            matchLabels: {app: <caller-app>}")
            lines.append("      ports:")
            for p, pr in target_ports:
                lines.append(f"        - port: {p}")
                lines.append(f"          protocol: {pr}")
        else:
            lines.append("  # no Service exposes this workload: ingress is default-denied")
    else:
        lines.append("  # no Service or listening containerPort: ingress is default-denied")

    # Egress section (always includes explicit kube-dns 53/UDP + 53/TCP)
    dns_sel = {k: v for k, v in dlabels.items() if k == "k8s-app"} or {"k8s-app": "kube-dns"}
    lines += [
        "  egress:",
        "    - to:",
        "        - namespaceSelector:",
        "            matchLabels: {kubernetes.io/metadata.name: kube-system}",
        "          podSelector:",
        f"            matchLabels: {netpol_yaml_selector(dns_sel)}",
        "      ports:",
        "        - port: 53",
        "          protocol: UDP",
        "        - port: 53",
        "          protocol: TCP",
    ]
    for peers, rports in narrow_eg:
        lines.append("    - to:")
        for p in peers:
            lines.append(f"        - {json.dumps(p, sort_keys=True).replace(chr(34), '')}")
        lines.append("      ports:")
        for rp in rports:
            lines.append(f"        - port: {rp.get('port')}")
            lines.append(f"          protocol: {rp.get('protocol', 'TCP')}")
    for sname, ssel, sports in inferred_eg:
        # avoid duplicate if narrow_eg already covered same selector
        lines.append(f"    # inferred from container env reference to Service/{ns}/{sname}")
        lines.append("    - to:")
        lines.append("        - podSelector:")
        lines.append(f"            matchLabels: {netpol_yaml_selector(ssel)}")
        lines.append("      ports:")
        for pnum, proto in sports:
            lines.append(f"        - port: {pnum}")
            lines.append(f"          protocol: {proto}")
    return "\n".join(lines)


def q_netpol(g, a):
    """Audit NetworkPolicies (CNI enforcement, default-deny gaps, uncovered workloads, broad rules, DNS egress)
    and author least-privilege NetworkPolicy YAML."""
    header(g)
    print("enforcement: " + netpol_cni(g))
    errs = g.meta.get("errors") or []
    excl = set(g.meta.get("exclude") or [])
    np_errs = [e for e in errs if "networkpolic" in e.lower() or "networking.k8s.io" in e.lower()]
    if np_errs or "networkpolicies" in excl or "networkpolicies.networking.k8s.io" in excl:
        why = "; ".join(np_errs) if np_errs else "excluded from snapshot"
        print(f"not collected: NetworkPolicy ({why}) — policy coverage and rules cannot be audited completely")
    elif errs:
        print(f"not collected ({len(errs)}): {'; '.join(errs[:3])}" + (" ..." if len(errs) > 3 else ""))

    nss = list(a.namespace or [])
    author_targets = []
    if getattr(a, "target", None):
        spec = a.target
        ns_hint = nss[0] if nss else None
        known_nss = {n[3] for n in g.nodes.values() if n[3]} | {n[4] for n in g.nodes.values() if n[1] == "Namespace"}
        if spec.startswith(("ns/", "namespace/")):
            tns = spec.split("/", 1)[1]
            if tns not in known_nss:
                raise QueryError(f"no namespace {tns}")
            if tns not in nss:
                nss.append(tns)
        else:
            try:
                tid = g.resolve(spec, ns_hint)
            except QueryError:
                if spec in known_nss:
                    tid = g.ref_id("Namespace", "", spec)
                else:
                    raise
            if tid not in g.nodes and spec in known_nss:
                if spec not in nss:
                    nss.append(spec)
            elif g.nodes[tid][1] == "Namespace":
                tns = g.nodes[tid][4]
                if tns not in nss:
                    nss.append(tns)
            elif g.nodes[tid][1] == "Service":
                tns = g.nodes[tid][3]
                if tns and tns not in nss:
                    nss.append(tns)
                roots = sorted({g.root(d) for d, t, _ in g.out.get(tid, []) if t == "selects"})
                author_targets.extend(roots or [tid])
            else:
                tns = g.nodes[tid][3]
                if tns and tns not in nss:
                    nss.append(tns)
                author_targets.append(tid)

    if nss:
        audit_nss = sorted(set(nss))
    else:
        audit_nss = sorted({
            n[3] for n in g.nodes.values()
            if n[3] and n[3] not in SYSTEM_NS and n[1] in (
                "Pod", "Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob", "NetworkPolicy"
            )
        })

    pols_by_ns = {}
    for pid, n in sorted(g.nodes.items()):
        if n[1] == "NetworkPolicy" and n[3] in audit_nss:
            pols_by_ns.setdefault(n[3], []).append((pid, g.raw(pid).get("spec") or {}))

    # Map workloads in audit_nss (active pods grouped by top owner + zero-pod controllers)
    workloads = {}  # (ns, owner_id) -> pod_labels
    for p, n in sorted(g.nodes.items()):
        if n[1] == "Pod" and n[3] in audit_nss:
            if (g.raw(p).get("status") or {}).get("phase") in ("Succeeded", "Failed"):
                continue
            r = g.root(p)
            workloads.setdefault((n[3], r), (g.raw(p).get("metadata") or {}).get("labels") or {})
    for i, n in sorted(g.nodes.items()):
        if n[1] in ("Deployment", "StatefulSet", "DaemonSet") and n[3] in audit_nss:
            if (n[3], i) not in workloads:
                tmpl = ((g.raw(i).get("spec") or {}).get("template") or {})
                workloads[(n[3], i)] = (tmpl.get("metadata") or {}).get("labels") or {}

    total_pols = sum(len(v) for v in pols_by_ns.values())
    print(f"netpol: {total_pols} policies, {len(workloads)} workloads across {len(audit_nss)} namespaces"
          + (f" ({', '.join(audit_nss)})" if audit_nss else ""))
    if not audit_nss:
        return

    # 1. Default-deny gaps per namespace
    dd_gaps = []
    for ns in audit_nss:
        pols = pols_by_ns.get(ns, [])
        dd_in = [pid for pid, sp in pols
                 if netpol_is_empty_sel(sp.get("podSelector")) and "Ingress" in policy_types(sp) and not (sp.get("ingress") or [])]
        dd_eg = [pid for pid, sp in pols
                 if netpol_is_empty_sel(sp.get("podSelector")) and "Egress" in policy_types(sp) and not (sp.get("egress") or [])]
        if not dd_in and not dd_eg:
            dd_gaps.append(f"{ns}: missing default-deny Ingress and Egress")
        elif not dd_in:
            dd_gaps.append(f"{ns}: missing default-deny Ingress (has Egress: {', '.join(dd_eg)})")
        elif not dd_eg:
            dd_gaps.append(f"{ns}: missing default-deny Egress (has Ingress: {', '.join(dd_in)})")

    print(f"\ndefault-deny gaps: {len(dd_gaps)}" if dd_gaps else "\ndefault-deny gaps: none")
    for row in dd_gaps[:a.max_rows]:
        print("  " + row)
    if len(dd_gaps) > a.max_rows:
        print(f"  ... {len(dd_gaps) - a.max_rows} more (--max-rows N)")

    # 2. Uncovered workloads + 4. Missing DNS egress (computed together)
    dlabels = netpol_dns_labels(g)
    uncovered, uncovered_ids = [], []
    dns_gaps, seen_eg_pols = [], set()
    for (ns, r), plabels in sorted(workloads.items()):
        pols = pols_by_ns.get(ns, [])
        pod_obj = {"metadata": {"labels": plabels}}
        in_pols = [pid for pid, sp in pols if "Ingress" in policy_types(sp) and selects(sp.get("podSelector") or {}, pod_obj)]
        eg_pols = [pid for pid, sp in pols if "Egress" in policy_types(sp) and selects(sp.get("podSelector") or {}, pod_obj)]
        loc = where(g, r)
        loc_s = f"  [{loc}]" if loc else ""
        if not in_pols and not eg_pols:
            uncovered.append(f"{r}: uncovered (no Ingress or Egress NetworkPolicy){loc_s}")
            uncovered_ids.append(r)
        elif not in_pols:
            uncovered.append(f"{r}: no Ingress NetworkPolicy (all ingress allowed){loc_s}")
            uncovered_ids.append(r)
        elif not eg_pols:
            uncovered.append(f"{r}: no Egress NetworkPolicy (all egress allowed){loc_s}")
            uncovered_ids.append(r)
        if eg_pols:
            seen_eg_pols.update(eg_pols)
            ok_udp, _ = direction(g, "Egress", plabels, ns, (dlabels, "kube-system", None), 53, "UDP", {})
            ok_tcp, _ = direction(g, "Egress", plabels, ns, (dlabels, "kube-system", None), 53, "TCP", {})
            if not ok_udp or not ok_tcp:
                miss = "53/UDP and 53/TCP" if (not ok_udp and not ok_tcp) else ("53/UDP" if not ok_udp else "53/TCP")
                locs = [f"{p} {where(g, p)}" for p in eg_pols if where(g, p)]
                dns_gaps.append(
                    f"{r} via {', '.join(eg_pols)}: egress restricted, DNS to kube-dns (kube-system) DENIED ({miss}) — name lookups fail"
                    + (f"\n    {'; '.join(locs)}" if locs else "")
                )

    # Also check Egress policies with egress rules selecting 0 pods in snapshot
    for ns in audit_nss:
        for pid, sp in pols_by_ns.get(ns, []):
            if pid in seen_eg_pols or "Egress" not in policy_types(sp) or not (sp.get("egress") or []):
                continue
            ok_udp = any(
                (not rule.get("to") or any(peer_matches(g, p, ns, dlabels, "kube-system", None) for p in rule["to"]))
                and port_matches(rule.get("ports"), 53, "UDP", {})
                for rule in sp.get("egress") or []
            )
            ok_tcp = any(
                (not rule.get("to") or any(peer_matches(g, p, ns, dlabels, "kube-system", None) for p in rule["to"]))
                and port_matches(rule.get("ports"), 53, "TCP", {})
                for rule in sp.get("egress") or []
            )
            if not ok_udp or not ok_tcp:
                miss = "53/UDP and 53/TCP" if (not ok_udp and not ok_tcp) else ("53/UDP" if not ok_udp else "53/TCP")
                loc = where(g, pid)
                dns_gaps.append(
                    f"{pid} (selects 0 pods): egress restricted, DNS to kube-dns (kube-system) DENIED ({miss})"
                    + (f"\n    {pid} {loc}" if loc else "")
                )

    print(f"\nuncovered workloads: {len(uncovered)}" if uncovered else "\nuncovered workloads: none")
    for row in uncovered[:a.max_rows]:
        print("  " + row)
    if len(uncovered) > a.max_rows:
        print(f"  ... {len(uncovered) - a.max_rows} more (--max-rows N)")

    # 3. Overly broad rules
    broad = []
    for ns in audit_nss:
        for pid, sp in pols_by_ns.get(ns, []):
            loc = where(g, pid)
            loc_s = f"  [{loc}]" if loc else ""
            pt = policy_types(sp)
            for side, rkey, pkey in (("Ingress", "ingress", "from"), ("Egress", "egress", "to")):
                if side not in pt:
                    continue
                for k, rule in enumerate(sp.get(rkey) or [], 1):
                    issues = netpol_broad_issues(rule, pkey)
                    if issues:
                        broad.append(f"{pid} {rkey} rule {k}: {'; '.join(issues)} ({rule_text(rule, pkey)}){loc_s}")

    print(f"\noverly broad rules: {len(broad)}" if broad else "\noverly broad rules: none")
    for row in broad[:a.max_rows]:
        print("  " + row)
    if len(broad) > a.max_rows:
        print(f"  ... {len(broad) - a.max_rows} more (--max-rows N)")

    print(f"\nmissing DNS egress: {len(dns_gaps)}" if dns_gaps else "\nmissing DNS egress: none")
    for row in dns_gaps[:a.max_rows]:
        print("  " + row)
    if len(dns_gaps) > a.max_rows:
        print(f"  ... {len(dns_gaps) - a.max_rows} more (--max-rows N)")

    # 5. Author least-privilege NetworkPolicies if requested
    if author_targets or getattr(a, "author", False):
        targets = author_targets or uncovered_ids or [r for (_, r) in sorted(workloads)]
        print("\nauthored least-privilege NetworkPolicies:")
        for wid in targets[:a.max_rows]:
            if g.nodes[wid][1] == "Service":
                print(f"# {wid}: Service selects no pods; author against its backing workload")
                continue
            print(netpol_author_yaml(g, wid, dlabels))
            print("---")

    print("\nnext: run 'reach SRC DST' to verify specific paths, or 'netpol WORKLOAD --author' to draft "
          "least-privilege YAML; edit the manifests above (never mutate the cluster directly)")

# --------------------------------------------------------------------------- rbac: who can do what
#
# Bindings and roles come from the snapshot (Role, ClusterRole, RoleBinding, ClusterRoleBinding). An aggregated
# ClusterRole is stored with the rules the controller filled in, so its rules are read like any other role's.

BROAD_GROUPS = {"system:authenticated": "every authenticated user and service account",
                "system:unauthenticated": "every anonymous request",
                "system:anonymous": "every anonymous request",
                "system:serviceaccounts": "every service account in the cluster"}
RBAC_DEFAULT_PREFIX = ("system:", "gce:", "gke:", "gke-", "kubeadm:")
RBAC_GROUP = "rbac.authorization.k8s.io"
POD_STARTERS = (("pods", ""), ("deployments", "apps"), ("statefulsets", "apps"), ("daemonsets", "apps"),
                ("replicasets", "apps"), ("jobs", "batch"), ("cronjobs", "batch"), ("replicationcontrollers", ""))


def rbac_rule_text(r):
    """One PolicyRule as 'verbs resources (groups) named x': the evidence quoted in every row."""
    s = ",".join(r.get("verbs") or []) + " "
    if r.get("nonResourceURLs") and not r.get("resources"):
        return s + "URLs " + ",".join(r["nonResourceURLs"])
    s += ",".join(r.get("resources") or [])
    groups = r.get("apiGroups") or [""]
    if groups != [""]:                       # the core group alone stays implicit
        s += f" ({','.join(x or 'core' for x in groups)})"
    if r.get("resourceNames"):
        s += f" named {','.join(r['resourceNames'])}"
    return s


def rbac_allows(rule, verb, resource, group):
    """Does one PolicyRule allow verb on resource ('pods', 'pods/exec') in API group group (None: any group)?"""
    verbs = rule.get("verbs") or []
    if "*" not in verbs and verb not in verbs:
        return False
    groups = rule.get("apiGroups") or []
    if group is not None and "*" not in groups and group not in groups:
        return False
    res = rule.get("resources") or []
    if "*" in res or resource in res:
        return True
    return "/" in resource and "*/" + resource.split("/", 1)[1] in res


def rbac_broad(subj):
    """What a group or user subject stands for when it covers many callers ('' when it does not)."""
    k, _ns, name = subj
    if k == "ServiceAccount":
        return ""
    if name in BROAD_GROUPS:
        return BROAD_GROUPS[name]
    if name.startswith("system:serviceaccounts:"):
        return f"every service account in namespace {name.split(':', 2)[2]}"
    return ""


def rbac_system_subject(subj):
    """A subject the cluster or provider runs (a service account in a system namespace, a system: user or group)."""
    k, ns, name = subj
    if k == "ServiceAccount":
        return ns in SYSTEM_NS
    return name.startswith(RBAC_DEFAULT_PREFIX) and not rbac_broad(subj)


def rbac_default(g, i):
    """A binding the cluster or provider installed: bootstrap defaults, managed add-ons, system names."""
    n = g.nodes[i]
    labels = (g.raw(i).get("metadata") or {}).get("labels") or {}
    return ((n[3] or "") in SYSTEM_NS or n[4].startswith(RBAC_DEFAULT_PREFIX)
            or labels.get("kubernetes.io/bootstrapping") == "rbac-defaults"
            or "addonmanager.kubernetes.io/mode" in labels)


def subject_text(subj):
    k, ns, name = subj
    return f"ServiceAccount {ns}/{name}" if k == "ServiceAccount" else f"{k} {name}"


def rbac_grants(g):
    """Every grant the bindings make: dicts with subject (kind, ns, name), scope (a namespace, '' = the whole
    cluster), binding id, role id (None when the roleRef names no stored role), role text and its rules."""
    roles = {(n[1], n[3] or "", n[4]): i for i, n in g.nodes.items() if n[1] in ("Role", "ClusterRole")}
    out = []
    for i, n in sorted(g.nodes.items()):
        if n[1] not in ("RoleBinding", "ClusterRoleBinding"):
            continue
        o = g.raw(i)
        if not o:
            continue
        rr = o.get("roleRef") or {}
        rid = roles.get((rr.get("kind"), (n[3] or "") if rr.get("kind") == "Role" else "", rr.get("name")))
        scope = (n[3] or "") if n[1] == "RoleBinding" else ""
        for s in o.get("subjects") or []:
            k = s.get("kind")
            subj = (k, (s.get("namespace") or n[3] or "") if k == "ServiceAccount" else "", s.get("name") or "")
            out.append({"subject": subj, "scope": scope, "binding": i, "role": rid,
                        "role_text": f"{rr.get('kind')}/{rr.get('name')}",
                        "rules": (g.raw(rid).get("rules") or []) if rid else None})
    return out


def rbac_where(scope):
    return "the whole cluster" if not scope else f"namespace {scope}"


def rbac_findings(g, grants):
    """(rank, label, grant, rule text, what it means, fix) per risky grant, most dangerous first."""
    sas = {(n[3], n[4]) for n in g.nodes.values() if n[1] == "ServiceAccount" and n[5] != "fail"}
    collected = set(g.meta.get("namespaces") or []) or None
    out = []
    for gr in grants:
        subj, scope, rules = gr["subject"], gr["scope"], gr["rules"]
        where_ = rbac_where(scope)
        if subj[0] == "ServiceAccount" and sas and (subj[1], subj[2]) not in sas \
                and (collected is None or subj[1] in collected):
            out.append((7, "missing subject", gr, "", f"{subject_text(subj)} does not exist: whoever creates it gets "
                        f"{gr['role_text']} in {where_}", "delete the binding, or create the service account in the "
                        "manifest that owns the binding"))
        if rules is None:
            out.append((7, "missing role", gr, "", f"{gr['role_text']} does not exist: the binding grants nothing now, "
                        "and will grant whatever a role of that name holds once someone creates it",
                        "delete the binding, or create the role it means in the same manifest"))
            continue
        broad = rbac_broad(subj)
        if broad:
            out.append((1, "broad group", gr, "; ".join(rbac_rule_text(r) for r in rules[:4]),
                        f"{broad} gets {gr['role_text']} in {where_}",
                        "bind the specific users, groups or service accounts that need it instead"))
            continue
        admin = gr["role_text"] == "ClusterRole/cluster-admin" or any(
            "*" in (r.get("verbs") or []) and "*" in (r.get("resources") or []) and "*" in (r.get("apiGroups") or [])
            for r in rules)
        if admin:
            what = ("full control of the cluster: every namespace, secret, node and RBAC object" if not scope else
                    f"full control of namespace {scope}, its secrets and RoleBindings included (it can grant itself "
                    "anything there)")
            out.append((0, "cluster-admin" if not scope else "namespace admin", gr, "* * (*)", what,
                        "bind a Role listing only the verbs and resources it uses, in the namespaces it works in"))
            continue
        seen = set()

        def hit(rank, label, rule, what, fix, gr=gr, seen=seen):   # bound now: called in this iteration only
            if label not in seen:
                seen.add(label)
                out.append((rank, label, gr, rbac_rule_text(rule), what, fix))

        for r in rules:
            if any(rbac_allows(r, v, x, RBAC_GROUP) for v in ("escalate", "bind") for x in ("roles", "clusterroles")):
                hit(2, "escalation", r, f"can grant permissions it does not hold itself, in {where_}",
                    "remove escalate/bind unless this subject manages RBAC (an operator's own controller)")
            if any(rbac_allows(r, "impersonate", x, None) for x in ("users", "groups", "serviceaccounts")):
                hit(2, "impersonation", r, f"can act as other users, groups or service accounts, in {where_}",
                    "remove impersonate, or limit it with resourceNames to the identities it must act as")
            # nodes are cluster-scoped: only a ClusterRoleBinding grants nodes/proxy
            if not scope and (rbac_allows(r, "get", "nodes/proxy", "") or rbac_allows(r, "create", "nodes/proxy", "")):
                hit(2, "kubelet access", r, "nodes/proxy reaches the kubelet API: exec into any pod on those nodes, "
                    "around the RBAC on pods/exec", "remove nodes/proxy; metrics come from metrics.k8s.io or /metrics")
            if "*" in (r.get("verbs") or []) or "*" in (r.get("resources") or []):
                hit(3, "wildcard", r, f"`*` grants every current and future verb or resource it matches, in {where_}",
                    "list the verbs and resources it uses instead of *")
            # a read limited to named secrets is the recommended form: shown in the access table, not a finding
            if any(rbac_allows(r, v, "secrets", "") for v in ("get", "list", "watch")) and not r.get("resourceNames"):
                what = f"reads every secret in {where_}" + (" (list/watch return their values)"
                                                            if not set(r.get("verbs") or []) <= {"get"} else "")
                hit(4, "secrets read", r, what, "limit it with resourceNames to the secrets it needs, or mount them "
                    "into the pod instead of reading them through the API")
            if rbac_allows(r, "create", "serviceaccounts/token", ""):
                hit(4, "token minting", r, f"mints tokens for any service account in {where_}, and so acts as them",
                    "remove serviceaccounts/token create, or name the accounts with resourceNames")
            if any(rbac_allows(r, v, x, "") for v in ("create", "get") for x in ("pods/exec", "pods/attach")):
                hit(5, "pod exec", r, f"runs commands in running pods in {where_}, with the tokens and secrets "
                    "mounted there", "keep pods/exec in a role for people who debug, not in a workload's role")
            if any(rbac_allows(r, "create", x, gp) for x, gp in POD_STARTERS):
                hit(6, "starts pods", r, f"can start pods in {where_} that run as any service account there and "
                    "mount any secret there", "expected for a deployer: keep the other service accounts in those "
                    "namespaces weaker than it")
    out.sort(key=lambda f: (f[0], f[2]["scope"] != "", subject_text(f[2]["subject"]), f[1]))
    return out


def rbac_users(g, subj):
    """Top owners of the pods that run as a service account subject."""
    k, ns, name = subj
    if k != "ServiceAccount":
        return []
    sa = next((i for i, n in g.nodes.items() if n[1] == "ServiceAccount" and n[3] == ns and n[4] == name), None)
    tops = [g.root(s) for s, t, _d in g.inn.get(sa, []) if t == "uses" and g.nodes[s][1] == "Pod"] if sa else []
    return list(dict.fromkeys(tops))


def rbac_finding_rows(g, findings, cap):
    rows = []
    for n, (_rank, label, gr, rule, what, fix) in enumerate(findings[:cap], 1):
        subj = gr["subject"]
        default_sa = (f" (the default service account: every pod in {subj[1]} without serviceAccountName gets this)"
                      if subj[0] == "ServiceAccount" and subj[2] == "default" else "")
        rows.append(f"{n}. {label}  {subject_text(subj)}{default_sa} via {gr['binding']} -> {gr['role_text']}: {what}")
        if rule:
            rows.append(f"   rule: {rule}")
        users = rbac_users(g, subj)
        if users:
            rows.append(f"   used by: {', '.join(users[:4])}" + (f" (+{len(users) - 4})" if len(users) > 4 else ""))
        locs = [f"binding {where(g, gr['binding'])}"]
        if gr["role"] and not rbac_default(g, gr["role"]):
            locs.append(f"role {where(g, gr['role'])}")
        locs = [x for x in locs if not x.endswith(" ")]
        if locs:
            rows.append(f"   {'; '.join(locs)}")
        rows.append(f"   fix: {fix}")
    if len(findings) > cap:
        rows.append(f"... {len(findings) - cap} more findings (--max-rows N)")
    return rows


def rbac_resource_group(g, resource):
    """'deployments.apps' -> ('deployments', 'apps'); a bare plural takes the group the cluster serves it in."""
    base, _, sub = resource.partition("/")
    if "." in base:
        base, grp = base.split(".", 1)
    else:
        grps = sorted({k[1] for k in g.kinds if k[2] == base})
        grp = grps[0] if len(grps) == 1 else (None if grps else "")
    return base + (f"/{sub}" if sub else ""), grp


def rbac_parse_subject(spec):
    parts = spec.split("/")
    kind = {"sa": "ServiceAccount", "serviceaccount": "ServiceAccount", "user": "User", "group": "Group"}.get(
        parts[0].lower())
    if kind == "ServiceAccount" and len(parts) == 3:
        return (kind, parts[1], parts[2])
    if kind in ("User", "Group") and len(parts) >= 2:
        return (kind, "", "/".join(parts[1:]))
    raise QueryError(f"--subject takes sa/NAMESPACE/NAME, user/NAME or group/NAME, not {spec}")


def q_rbac(g, a):
    """Who can do what: risky grants outside the provider's defaults, the access table of a namespace (-n),
    who can do one thing (--who-can VERB RESOURCE), or everything one subject can do (--subject)."""
    header(g)
    grants = rbac_grants(g)
    if not any(g.nodes[gr["binding"]][1] == "ClusterRoleBinding" for gr in grants):
        print("note: no ClusterRoleBinding in the snapshot: cluster-wide grants are not checked (were "
              "clusterrolebindings excluded or forbidden?)")
    nss = a.namespace or []
    in_scope = (lambda gr: True) if not nss else (lambda gr: gr["scope"] in ("", *nss))   # noqa: E731

    if a.subject:
        subj = rbac_parse_subject(a.subject)
        # the groups every service account / authenticated user belongs to without a binding naming them
        # (users and service accounts only: a group is not a member of another group)
        implicit = {("Group", "", "system:authenticated")} if subj[0] != "Group" else set()
        if subj[0] == "ServiceAccount":
            implicit |= {("Group", "", "system:serviceaccounts"), ("Group", "", f"system:serviceaccounts:{subj[1]}")}
        mine = [gr for gr in grants if (gr["subject"] == subj or gr["subject"] in implicit) and in_scope(gr)]
        print(f"{subject_text(subj)}: {len(mine)} grants" + (", namespaces " + ",".join(nss) if nss else "")
              + (" (a system subject: the cluster's or provider's own)" if rbac_system_subject(subj) else ""))
        users = rbac_users(g, subj)
        if users:
            print(f"used by: {', '.join(users)}")
        for gr in sorted(mine, key=lambda x: (x["scope"], x["binding"])):
            via = "" if gr["subject"] == subj else f" (as member of {gr['subject'][2]})"
            rules = "; ".join(rbac_rule_text(r) for r in gr["rules"]) if gr["rules"] is not None else "(role missing)"
            print(f"  {rbac_where(gr['scope'])}: {gr['binding']} -> {gr['role_text']}{via}: {rules}")
        found = rbac_findings(g, [gr for gr in mine if gr["subject"] == subj])
        print("\nfindings" if found else "\nfindings: none")
        for r in rbac_finding_rows(g, found, a.max_rows):
            print("  " + r)
        return

    if a.who_can:
        verb, resource = a.who_can
        res, grp = rbac_resource_group(g, resource)
        rows, hidden = [], 0
        for gr in grants:
            if gr["rules"] is None or not in_scope(gr):
                continue
            for r in gr["rules"]:
                names = r.get("resourceNames")
                if rbac_allows(r, verb, res, grp):
                    if (rbac_default(g, gr["binding"]) or rbac_system_subject(gr["subject"])) and not a.all:
                        hidden += 1
                        break
                    rows.append(f"{subject_text(gr['subject'])}  in {rbac_where(gr['scope'])}: {gr['binding']} -> "
                                f"{gr['role_text']}: {rbac_rule_text(r)}" + (" (only those names)" if names else ""))
                    break
        print(f"who can {verb} {res}" + (f" ({grp})" if grp else "") + (f" in {', '.join(nss)}" if nss else "")
              + f": {len(rows)}" + (f" (+{hidden} system or provider subjects; --all lists them)" if hidden else ""))
        for r in sorted(rows)[:a.max_rows]:
            print("  " + r)
        if len(rows) > a.max_rows:
            print(f"  ... {len(rows) - a.max_rows} more (--max-rows N)")
        return

    mine = [gr for gr in grants if in_scope(gr) and (a.all or not (rbac_default(g, gr["binding"])
                                                                   or rbac_system_subject(gr["subject"])))]
    hidden = len([gr for gr in grants if in_scope(gr)]) - len(mine)
    bindings = {gr["binding"] for gr in mine}
    print(f"rbac: {len(bindings)} bindings grant {len({gr['subject'] for gr in mine})} subjects"
          + (f" in {', '.join(nss)} (RoleBindings there and every ClusterRoleBinding)" if nss else "")
          + (f"; {hidden} grants by the provider's defaults or to system subjects not shown (--all)" if hidden else ""))
    if nss:
        print("\naccess (subject: where, binding -> role: rules)")
        for gr in sorted(mine, key=lambda x: (subject_text(x["subject"]), x["scope"], x["binding"])):
            rules = "; ".join(rbac_rule_text(r) for r in gr["rules"]) if gr["rules"] is not None else "(role missing)"
            print(f"  {subject_text(gr['subject'])}: {rbac_where(gr['scope'])}, {gr['binding']} -> {gr['role_text']}: {rules}")
        bound = {gr["subject"] for gr in grants}
        idle = sorted(n[4] for n in g.nodes.values() if n[1] == "ServiceAccount" and n[3] in nss
                      and ("ServiceAccount", n[3], n[4]) not in bound)
        if idle:
            print(f"  service accounts with no binding (only what every service account gets): {', '.join(idle)}")
    found = rbac_findings(g, mine)
    print(f"\nfindings, most dangerous first: {len(found)}" if found else "\nfindings: none")
    for r in rbac_finding_rows(g, found, a.max_rows):
        print("  " + r)
    print("next: change the bindings and roles in the manifests named above (GitOps); RBAC is never edited on the "
          "cluster from here")


# --------------------------------------------------------------------------- Pod Security Standards (PSS)

PSS_BASELINE_CAPS = {
    "AUDIT_WRITE", "CHOWN", "DAC_OVERRIDE", "FOWNER", "FSETID", "KILL", "MKNOD",
    "NET_BIND_SERVICE", "SETFCAP", "SETGID", "SETPCAP", "SETUID", "SYS_CHROOT",
}
PSS_SAFE_SYSCTLS = {
    "kernel.shm_rmid_forced", "net.ipv4.ip_local_port_range", "net.ipv4.ip_unprivileged_port_start",
    "net.ipv4.tcp_syncookies", "net.ipv4.ping_group_range", "net.ipv4.ip_local_reserved_ports",
    "net.ipv4.tcp_keepalive_time", "net.ipv4.tcp_fin_timeout", "net.ipv4.tcp_keepalive_intvl",
    "net.ipv4.tcp_keepalive_probes",
}
PSS_PROFILES = ("privileged", "baseline", "restricted")


def _pss_eval_containers(ps, profile, pod_note=""):
    """Return (baseline_hits, restricted_hits, hardening_hits) for a PodSpec."""
    base, rest, hard = [], [], []
    if not ps:
        return base, rest, hard
    pod_sc = ps.get("securityContext") or {}

    if not pod_note:
        for flag in ("hostNetwork", "hostPID", "hostIPC"):
            if ps.get(flag):
                base.append(f"{flag}: true")
        for v in ps.get("volumes") or []:
            if "hostPath" in v:
                hp = (v.get("hostPath") or {}).get("path") or "?"
                base.append(f"hostPath volume '{v.get('name')}' ({hp})")
        pod_seccomp = (pod_sc.get("seccompProfile") or {}).get("type")
        if pod_seccomp == "Unconfined":
            base.append("pod seccompProfile.type: Unconfined")
        for sc_kv in pod_sc.get("sysctls") or []:
            sname = sc_kv.get("name", "")
            if sname and sname not in PSS_SAFE_SYSCTLS:
                base.append(f"unsafe sysctl '{sname}'")
        if profile in (None, "restricted") and pod_sc.get("runAsUser") == 0:
            rest.append("pod securityContext runAsUser: 0 (root)")

    pod_ranr = pod_sc.get("runAsNonRoot")
    pod_seccomp = (pod_sc.get("seccompProfile") or {}).get("type")
    groups = (("ephemeralContainer", ps.get("ephemeralContainers") or []),) if pod_note else (
        ("container", ps.get("containers") or []),
        ("initContainer", ps.get("initContainers") or []),
        ("ephemeralContainer", ps.get("ephemeralContainers") or []),
    )
    for ctype, containers in groups:
        for c in containers:
            cname = c.get("name", "?")
            label = f"{ctype} {cname}" + (f" ({pod_note})" if pod_note else "")
            sc = c.get("securityContext") or {}
            if sc.get("privileged"):
                base.append(f"{label}: privileged: true")
            if sc.get("procMount") == "Unmasked":
                base.append(f"{label}: procMount: Unmasked")
            c_seccomp = (sc.get("seccompProfile") or {}).get("type")
            if c_seccomp == "Unconfined":
                base.append(f"{label}: seccompProfile.type: Unconfined")
            for p in c.get("ports") or []:
                hp = p.get("hostPort") or 0
                if hp > 0:
                    base.append(f"{label}: hostPort {hp}")
            caps = sc.get("capabilities") or {}
            for cap in caps.get("add") or []:
                norm = str(cap).upper().removeprefix("CAP_")
                if norm not in PSS_BASELINE_CAPS:
                    base.append(f"{label}: dangerous capability {cap}")
                elif profile in (None, "restricted") and norm != "NET_BIND_SERVICE":
                    rest.append(f"{label}: capabilities.add {cap} not allowed in restricted")

            if profile in (None, "restricted"):
                if sc.get("runAsUser") == 0:
                    rest.append(f"{label}: runAsUser: 0 (root)")
                c_ranr = sc.get("runAsNonRoot")
                if c_ranr is False or (c_ranr is None and pod_ranr is not True):
                    rest.append(f"{label}: runAsNonRoot not true")
                ape = sc.get("allowPrivilegeEscalation")
                if ape is True:
                    rest.append(f"{label}: allowPrivilegeEscalation: true")
                elif ape is not False:
                    rest.append(f"{label}: allowPrivilegeEscalation not false")
                drops = {str(x).upper() for x in (caps.get("drop") or [])}
                if "ALL" not in drops:
                    rest.append(f"{label}: capabilities.drop missing ALL")
                eff_seccomp = c_seccomp if c_seccomp is not None else pod_seccomp
                if eff_seccomp not in ("RuntimeDefault", "Localhost") and eff_seccomp != "Unconfined":
                    rest.append(f"{label}: missing seccompProfile (RuntimeDefault/Localhost)")
                if sc.get("readOnlyRootFilesystem") is not True:
                    hard.append(f"{label}: writable root filesystem (readOnlyRootFilesystem not true)")
    return base, rest, hard


def q_pss(g, a):
    """Pod Security Standards (baseline/restricted), namespace labels, and admission webhooks audit."""
    header(g)
    nss = set(a.namespace or [])
    profile = getattr(a, "profile", None)
    in_ns = (lambda ns: ns in nss) if nss else (lambda ns: ns not in SYSTEM_NS)

    # 1. Evaluate workloads first so namespace label audit can cross-check workload reality.
    workload_kinds = ("Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob")
    findings = []
    ns_base, ns_rest = set(), set()
    for i, n in sorted(g.nodes.items()):
        kind, ns = n[1], n[3]
        if not ns or not in_ns(ns):
            continue
        o = g.raw(i)
        if kind in workload_kinds:
            pass
        elif kind in ("ReplicaSet", "ReplicationController") and not g.owners(i):
            pass
        elif kind == "Pod" and not g.owners(i):
            if (o.get("status") or {}).get("phase") == "Succeeded":
                continue
        else:
            continue

        ps = podspec_of(kind, o)
        base, rest, hard = _pss_eval_containers(ps, profile)
        if kind != "Pod":
            for d in sorted(g.descendants(i)):
                if g.nodes[d][1] == "Pod":
                    po = g.raw(d)
                    if (po.get("status") or {}).get("phase") == "Succeeded":
                        continue
                    eb, er, eh = _pss_eval_containers(po.get("spec") or {}, profile, pod_note=d)
                    base.extend(eb); rest.extend(er); hard.extend(eh)

        if base:
            ns_base.add(ns)
        if rest:
            ns_rest.add(ns)
        if base or rest or hard:
            findings.append((0 if base else (1 if rest else 2), ns, i, base, rest, hard))

    # 2. Namespace PSS labels
    ns_rows = []
    ns_missing_enforce = 0
    for i, n in sorted(g.nodes.items()):
        if n[1] != "Namespace" or not in_ns(n[4]):
            continue
        ns_name = n[4]
        labels = (g.raw(i).get("metadata") or {}).get("labels") or {}
        parts = []
        for mode in ("enforce", "audit", "warn"):
            val = labels.get(f"pod-security.kubernetes.io/{mode}")
            ver = labels.get(f"pod-security.kubernetes.io/{mode}-version")
            if val is not None:
                parts.append(f"{mode}={val}" + (f"@{ver}" if ver else ""))
        enf = labels.get("pod-security.kubernetes.io/enforce")
        flags = []
        if not enf:
            ns_missing_enforce += 1
            flags.append("no enforce label (cluster AdmissionConfiguration default applies)")
        elif enf not in PSS_PROFILES:
            flags.append(f"invalid enforce '{enf}'")
        elif enf == "privileged":
            flags.append("enforce=privileged allows unrestricted pods")
        elif enf == "restricted" and (ns_name in ns_base or ns_name in ns_rest):
            flags.append("MISMATCH: workloads violate enforced restricted profile")
        elif enf == "baseline" and ns_name in ns_base:
            flags.append("MISMATCH: workloads violate enforced baseline profile")
        elif enf == "baseline" and ns_name in ns_rest:
            flags.append("workloads violate restricted (ok for baseline)")
        w = where(g, i)
        loc = f"  [{w}]" if w else ""
        summary = ", ".join(parts) if parts else "no pod-security.kubernetes.io/* labels"
        flag_s = ("; ".join(flags)) if flags else "ok"
        ns_rows.append(f"{i}  {summary}  -- {flag_s}{loc}")

    print(f"pss audit (profile: {profile or 'baseline + restricted'}"
          + (f", namespaces: {', '.join(sorted(nss))}" if nss else ", non-system namespaces") + ")")
    print("note: cluster-wide AdmissionConfiguration defaults/exemptions are not visible from API resources "
          "(Namespace pod-security.kubernetes.io/* labels only)")

    print(f"\nnamespace pod-security labels ({len(ns_rows)})" if ns_rows else "\nnamespace pod-security labels: none")
    for r in ns_rows[:a.max_rows]:
        print("  " + r)
    if len(ns_rows) > a.max_rows:
        print(f"  ... {len(ns_rows) - a.max_rows} more (--max-rows N)")

    # 3. Admission webhooks & policies
    adm_rows = []
    for i, n in sorted(g.nodes.items()):
        kind = n[1]
        if kind in ("ValidatingWebhookConfiguration", "MutatingWebhookConfiguration"):
            w = where(g, i)
            adm_rows.append(line(g, i) + (f"  [{w}]" if w else ""))
            for wl in webhook_lines(g, i):
                adm_rows.append("  " + wl)
        elif kind == "ValidatingAdmissionPolicy":
            o = g.raw(i)
            spec = o.get("spec") or {}
            fp = spec.get("failurePolicy", "Fail")
            vals = len(spec.get("validations") or [])
            w = where(g, i)
            adm_rows.append(f"{line(g, i)}  failurePolicy={fp}, {vals} validation(s)" + (f"  [{w}]" if w else ""))
        elif kind == "ValidatingAdmissionPolicyBinding":
            o = g.raw(i)
            spec = o.get("spec") or {}
            actions = ",".join(spec.get("validationActions") or ["Deny"])
            nsel = (spec.get("matchResources") or {}).get("namespaceSelector")
            scope = f"namespaceSelector {json.dumps(nsel, sort_keys=True)}" if nsel else "all namespaces"
            w = where(g, i)
            adm_rows.append(f"{line(g, i)}  policy={spec.get('policyName', '?')}; actions={actions}; {scope}"
                            + (f"  [{w}]" if w else ""))

    print("\nadmission webhooks & policies" if adm_rows else "\nadmission webhooks & policies: none in snapshot")
    for r in adm_rows[:a.max_rows]:
        print("  " + r)
    if len(adm_rows) > a.max_rows:
        print(f"  ... {len(adm_rows) - a.max_rows} more (--max-rows N)")

    # 4. Workload PSS findings
    findings.sort(key=lambda x: (x[0], x[1], x[2]))
    n_base = sum(1 for x in findings if x[3])
    n_rest = sum(1 for x in findings if x[4])
    print(f"\nworkload pod security violations: {len(findings)} workload(s) "
          f"({n_base} baseline, {n_rest} restricted)" if findings else "\nworkload pod security violations: none")
    for _rank, _ns, oid, base, rest, hard in findings[:a.max_rows]:
        tags = []
        if base:
            tags.append(f"baseline({len(base)})")
        if rest:
            tags.append(f"restricted({len(rest)})")
        if hard:
            tags.append(f"hardening({len(hard)})")
        w = where(g, oid)
        print(f"  {oid}  [{', '.join(tags)}]" + (f"  ({w})" if w else ""))
        for msg in base:
            print(f"    baseline: {msg}")
        for msg in rest:
            print(f"    restricted: {msg}")
        for msg in hard:
            print(f"    hardening (best practice): {msg}")
    if len(findings) > a.max_rows:
        print(f"  ... {len(findings) - a.max_rows} more (--max-rows N)")

    errs = g.meta.get("errors") or []
    if errs:
        print(f"\nnot collected ({len(errs)}): {'; '.join(errs[:3])}{' ...' if len(errs) > 3 else ''}")
    print(f"\nsummary: {n_base} baseline-violating, {n_rest} restricted-violating workloads; "
          f"{ns_missing_enforce} namespace(s) without enforce label")
    print("next: fix pod security contexts in the manifests above (`defined at file:line`) and set "
          "pod-security.kubernetes.io/enforce|warn|audit labels on namespaces")
# --------------------------------------------------------------------------- autoscaling & PDBs

def _hpa_conditions(o):
    st = o.get("status") or {}
    conds = cond_map(st)
    if not conds:
        raw = ((o.get("metadata") or {}).get("annotations") or {}).get("autoscaling.alpha.kubernetes.io/conditions")
        if raw:
            try:
                conds = {c.get("type"): c for c in json.loads(raw) if isinstance(c, dict)}
            except ValueError:
                pass
    return conds


def _hpa_metrics(o):
    """Return dict[resource -> list[container|'*']] for Utilization metrics that require pod requests."""
    spec = o.get("spec") or {}
    needed = {}
    if spec.get("targetCPUUtilizationPercentage") is not None:
        needed.setdefault("cpu", []).append("*")
    for m in spec.get("metrics") or []:
        if not isinstance(m, dict):
            continue
        mt = m.get("type")
        if mt == "Resource":
            res = m.get("resource") or {}
            rname = (res.get("name") or "").lower()
            tgt = res.get("target") or {}
            if rname and (tgt.get("type") == "Utilization" or "averageUtilization" in tgt or "targetAverageUtilization" in res):
                needed.setdefault(rname, []).append("*")
        elif mt == "ContainerResource":
            cres = m.get("containerResource") or {}
            rname = (cres.get("name") or "").lower()
            cname = cres.get("container") or "*"
            tgt = cres.get("target") or {}
            if rname and (tgt.get("type") == "Utilization" or "averageUtilization" in tgt or "targetAverageUtilization" in cres):
                needed.setdefault(rname, []).append(cname)
    return needed


def _hpa_all_resources(o):
    spec = o.get("spec") or {}
    res = set()
    if spec.get("targetCPUUtilizationPercentage") is not None:
        res.add("cpu")
    for m in spec.get("metrics") or []:
        if not isinstance(m, dict):
            continue
        if m.get("type") == "Resource":
            name = ((m.get("resource") or {}).get("name") or "").lower()
            if name:
                res.add(name)
        elif m.get("type") == "ContainerResource":
            name = ((m.get("containerResource") or {}).get("name") or "").lower()
            if name:
                res.add(name)
    return res


def _hpa_over_target(o):
    spec = o.get("spec") or {}
    spec_m = {}
    if spec.get("targetCPUUtilizationPercentage") is not None:
        spec_m["cpu"] = spec["targetCPUUtilizationPercentage"]
    for m in spec.get("metrics") or []:
        if isinstance(m, dict) and m.get("type") == "Resource":
            res = m.get("resource") or {}
            name = (res.get("name") or "").lower()
            tgt = (res.get("target") or {}).get("averageUtilization", res.get("targetAverageUtilization"))
            if name and tgt is not None:
                spec_m[name] = tgt
    st = o.get("status") or {}
    for cm in st.get("currentMetrics") or []:
        if not isinstance(cm, dict) or cm.get("type") != "Resource":
            continue
        res = cm.get("resource") or {}
        name = (res.get("name") or "").lower()
        cur_u = (res.get("current") or {}).get("averageUtilization", res.get("currentAverageUtilization"))
        tgt_u = spec_m.get(name)
        if cur_u is not None and tgt_u is not None and cur_u > tgt_u:
            return f"{name} {cur_u}% > target {tgt_u}%"
    if st.get("currentCPUUtilizationPercentage") is not None and spec_m.get("cpu") is not None:
        cur_u = st["currentCPUUtilizationPercentage"]
        if cur_u > spec_m["cpu"]:
            return f"cpu {cur_u}% > target {spec_m['cpu']}%"
    return None


def _vpa_info(o):
    spec = o.get("spec") or {}
    mode = ((spec.get("updatePolicy") or {}).get("updateMode")) or "Auto"
    policies = ((spec.get("resourcePolicy") or {}).get("containerPolicies") or [])
    if not policies:
        controlled = {"cpu", "memory"}
    else:
        controlled = set()
        for p in policies:
            if not isinstance(p, dict) or p.get("mode") == "Off":
                continue
            cr = p.get("controlledResources")
            if cr is None:
                controlled.update(("cpu", "memory"))
            else:
                controlled.update(str(x).lower() for x in cr)
    return mode, controlled


def q_scaling(g, a):
    """Audit HPAs, VPAs, PodDisruptionBudgets, and multi-replica workload resilience."""
    header(g)
    in_ns = lambda n: not a.namespace or n[3] in a.namespace   # noqa: E731
    if not any(n[1].split(".")[0] == "VerticalPodAutoscaler" for n in g.nodes.values()):
        print("note: no VerticalPodAutoscaler resources in snapshot (VPA CRD absent or none defined)")
    if not any(n[1] == "HorizontalPodAutoscaler" for n in g.nodes.values()):
        print("note: no HorizontalPodAutoscaler resources in snapshot")
    if not any(n[1] == "PodDisruptionBudget" for n in g.nodes.values()):
        print("note: no PodDisruptionBudget resources in snapshot")

    sections = []
    hpa_by_target = {}   # (ns, kind, name) or node_id -> list[(hpa_id, res_set)]

    # 1. HPA audit
    rows = []
    for i, n in sorted(g.nodes.items()):
        if n[1] != "HorizontalPodAutoscaler" or not in_ns(n):
            continue
        o = g.raw(i)
        spec, st = o.get("spec") or {}, o.get("status") or {}
        t = spec.get("scaleTargetRef") or {}
        tkind, tname = t.get("kind") or "?", t.get("name") or "?"
        min_raw = spec.get("minReplicas")
        min_eff = 1 if min_raw is None else min_raw
        max_r = spec.get("maxReplicas")
        cur_r, des_r = st.get("currentReplicas"), st.get("desiredReplicas")
        conds = _hpa_conditions(o)
        targets = [d for d, et, _ in g.out.get(i, []) if et == "scales"]
        dst = targets[0] if targets else g.ref_id(tkind, n[3], tname)
        target_missing = (not dst) or (dst not in g.nodes) or (g.h(dst)[1] == "missing")

        hres = _hpa_all_resources(o)
        hpa_by_target.setdefault((n[3], tkind, tname), []).append((i, hres))
        if dst:
            hpa_by_target.setdefault(dst, []).append((i, hres))

        issues = []
        if target_missing:
            issues.append(f"targets missing {tkind}/{n[3]}/{tname}")
        else:
            needed = _hpa_metrics(o)
            if needed:
                ps = podspec_of(g.nodes[dst][1], g.raw(dst))
                if not ps:
                    for p in g.descendants(dst):
                        if g.nodes.get(p, (0, ""))[1] == "Pod":
                            ps = podspec_of("Pod", g.raw(p))
                            if ps:
                                break
                if ps:
                    missing_reqs = []
                    for res, cnames in sorted(needed.items()):
                        for c in ps.get("containers") or []:
                            if "*" in cnames or c.get("name") in cnames:
                                r = c.get("resources") or {}
                                req, lim = r.get("requests") or {}, r.get("limits") or {}
                                if not req.get(res) and not lim.get(res):
                                    missing_reqs.append(f"{c.get('name') or '?'}:{res}")
                    if missing_reqs:
                        tw = where(g, dst)
                        issues.append(f"target {dst} lacks requests for HPA metric ({', '.join(missing_reqs)})"
                                      + (f" [{tw}]" if tw else ""))

        ats, sa, lim_c = conds.get("AbleToScale"), conds.get("ScalingActive"), conds.get("ScalingLimited")
        if ats and ats.get("status") == "False":
            reason = ats.get("reason") or "AbleToScale"
            msg = (ats.get("message") or "")[:140]
            issues.append(f"AbleToScale=False ({reason}: {msg})" if msg and not target_missing else f"AbleToScale=False ({reason})")
        if sa and sa.get("status") == "False":
            reason = sa.get("reason") or "ScalingActive"
            msg = (sa.get("message") or "")[:140]
            issues.append(f"ScalingActive=False ({reason}: {msg})" if msg else f"ScalingActive=False ({reason})")

        pinned_range = max_r is not None and min_eff == max_r
        at_max = (max_r is not None and cur_r is not None and cur_r >= max_r and max_r > min_eff) or \
            (lim_c and lim_c.get("status") == "True" and lim_c.get("reason") == "TooManyReplicas")
        over = _hpa_over_target(o)
        at_min = cur_r is not None and cur_r == min_eff and not pinned_range and (
            (lim_c and lim_c.get("status") == "True" and lim_c.get("reason") == "TooFewReplicas")
            or (des_r is not None and des_r > cur_r)
            or over is not None
        )
        if pinned_range:
            note = ", minReplicas omitted -> defaults to 1" if min_raw is None else ""
            issues.append(f"pegged: minReplicas == maxReplicas ({min_eff}{note}); HPA cannot scale")
        if at_max:
            issues.append(f"pegged at maxReplicas ({cur_r}/{max_r}, min {min_eff}): raise maxReplicas or optimize workload")
        if at_min:
            note = ", minReplicas omitted -> defaults to 1" if min_raw is None else ""
            why_min = "ScalingLimited=TooFewReplicas" if (lim_c and lim_c.get("reason") == "TooFewReplicas") else (
                over or f"desiredReplicas={des_r}")
            issues.append(f"pegged at minReplicas ({cur_r}/{min_eff}{note}; {why_min})")

        if issues:
            loc = where(g, i)
            c_txt = cur_r if cur_r is not None else "?"
            d_txt = des_r if des_r is not None else "?"
            m_txt = max_r if max_r is not None else "?"
            rows.append(f"{i} -> {tkind}/{tname} ({c_txt}->{d_txt} replicas, min {min_eff} max {m_txt}): "
                        f"{'; '.join(issues)}" + (f"  {loc}" if loc else ""))
    sections.append(("HorizontalPodAutoscalers", rows))

    # 2. VPA / HPA+VPA conflicts
    rows = []
    for vi, vn in sorted(g.nodes.items()):
        if vn[1].split(".")[0] != "VerticalPodAutoscaler" or not in_ns(vn):
            continue
        vo = g.raw(vi)
        vt = (vo.get("spec") or {}).get("targetRef") or {}
        vtkind, vtname = vt.get("kind") or "?", vt.get("name") or "?"
        vtargets = [d for d, et, _ in g.out.get(vi, []) if et == "recommends"]
        vdst = vtargets[0] if vtargets else g.ref_id(vtkind, vn[3], vtname)
        v_missing = (not vdst) or (vdst not in g.nodes) or (g.h(vdst)[1] == "missing")
        vmode, vres = _vpa_info(vo)
        vloc = where(g, vi)
        if v_missing:
            rows.append(f"{vi} (updateMode: {vmode}) -> targets missing {vtkind}/{vn[3]}/{vtname}"
                        + (f"  {vloc}" if vloc else ""))
        seen_hpa = set()
        matches = hpa_by_target.get((vn[3], vtkind, vtname), []) + (hpa_by_target.get(vdst, []) if vdst else [])
        for hi, hres in matches:
            if hi in seen_hpa:
                continue
            seen_hpa.add(hi)
            overlap = sorted(hres & vres)
            if vmode in ("Auto", "Recreate") and overlap:
                hloc = where(g, hi)
                locs = " | ".join(x for x in (vloc, hloc) if x)
                rows.append(f"{vi} (updateMode: {vmode}) conflicts with {hi} on {vtkind}/{vn[3]}/{vtname} "
                            f"({', '.join(overlap)}): set VPA updateMode: \"Off\" or exclude {', '.join(overlap)} "
                            f"from VPA controlledResources" + (f"  {locs}" if locs else ""))
    sections.append(("HPA + VPA conflicts", rows))

    # 3. PodDisruptionBudgets
    rows = []
    pdbs_by_ns = {}
    for pi, pn in sorted(g.nodes.items()):
        if pn[1] != "PodDisruptionBudget":
            continue
        po = g.raw(pi)
        pspec, pst = po.get("spec") or {}, po.get("status") or {}
        pdbs_by_ns.setdefault(pn[3], []).append((pi, pspec.get("selector")))
        if not in_ns(pn):
            continue
        selected = [d for d, et, _ in g.out.get(pi, []) if et == "selects"]
        expected = pst.get("expectedPods")
        healthy = pst.get("currentHealthy", 0)
        disruptions = pst.get("disruptionsAllowed")
        min_avail, max_unavail = pspec.get("minAvailable"), pspec.get("maxUnavailable")
        issues = []
        if not selected:
            sel_str = json.dumps(pspec.get("selector") or {}, separators=(",", ":"))
            issues.append(f"matches 0 pods (selector {sel_str})")
        owner_replicas = None
        for p in selected:
            r = g.root(p)
            if r in g.nodes and g.nodes[r][1] in ("Deployment", "StatefulSet", "ReplicaSet", "DaemonSet"):
                rep = (g.raw(r).get("spec") or {}).get("replicas")
                if rep is not None:
                    owner_replicas = max(owner_replicas or 0, rep)
        reasons = []
        if disruptions == 0 and (selected or (expected is not None and expected > 0)):
            reasons.append(f"disruptionsAllowed=0 ({healthy}/{expected if expected is not None else len(selected)} healthy)")
        if max_unavail in (0, "0", "0%"):
            reasons.append(f"maxUnavailable={max_unavail}")
        if min_avail == "100%" or (isinstance(min_avail, int) and owner_replicas is not None and min_avail >= owner_replicas):
            reasons.append(f"minAvailable={min_avail} >= {owner_replicas} replicas")
        if reasons:
            issues.append("blocks node drains: " + ", ".join(reasons) + "; relax minAvailable/maxUnavailable or add replicas")
        if issues:
            loc = where(g, pi)
            rows.append(f"{pi}  {'; '.join(issues)}" + (f"  {loc}" if loc else ""))
    sections.append(("PodDisruptionBudgets", rows))

    # 4. Multi-replica non-system, non-test workloads lacking PDB or spread/anti-affinity
    rows = []
    env_patterns = [p.strip() for p in (getattr(a, "env_ns", None) or ENV_NS).split(",") if p.strip()]
    for wi, wn in sorted(g.nodes.items()):
        if wn[1] not in ("Deployment", "StatefulSet") or not in_ns(wn) or wn[3] in SYSTEM_NS:
            continue
        if any(fnmatch.fnmatch(wn[3], pat) for pat in env_patterns):
            continue
        wo = g.raw(wi)
        replicas = (wo.get("spec") or {}).get("replicas")
        if replicas is None or replicas <= 1:
            continue
        desc_pods = [p for p in g.descendants(wi) if g.nodes.get(p, (0, ""))[1] == "Pod"]
        has_pdb = any(t == "selects" and g.nodes.get(s_, (0, ""))[1] == "PodDisruptionBudget"
                      for p in desc_pods for s_, t, _ in g.inn.get(p, []))
        if not has_pdb:
            tmd = {"metadata": ((wo.get("spec") or {}).get("template") or {}).get("metadata") or {}}
            has_pdb = any(selects(sel, tmd) for _pi, sel in pdbs_by_ns.get(wn[3], []))
        ps = podspec_of(wn[1], wo) or {}
        has_spread = bool(ps.get("topologySpreadConstraints"))
        aff = (ps.get("affinity") or {}).get("podAntiAffinity") or {}
        has_anti = bool(aff.get("requiredDuringSchedulingIgnoredDuringExecution")
                        or aff.get("preferredDuringSchedulingIgnoredDuringExecution"))
        if not has_pdb or not (has_spread or has_anti):
            gaps = []
            if not has_pdb:
                gaps.append("no PDB")
            if not (has_spread or has_anti):
                gaps.append("no topologySpreadConstraints/podAntiAffinity")
            loc = where(g, wi)
            rows.append(f"{wi} ({replicas} replicas): {', '.join(gaps)}" + (f"  {loc}" if loc else ""))
    sections.append(("multi-replica workloads lacking PDB or spread", rows))

    for title, rows in sections:
        print(f"\n{title}" if rows else f"\n{title}: none")
        for r in rows[:a.max_rows]:
            print("  " + r)
        if len(rows) > a.max_rows:
            print(f"  ... {len(rows) - a.max_rows} more (--max-rows N)")
    print("\nnext: fix the HPA, VPA, PDB, or workload manifests named above (`defined at`); "
          "never mutate the live cluster from here")
def _tls_host_covered(host, tls_hosts):
    if host in tls_hosts:
        return True
    for th in tls_hosts:
        if th.startswith("*.") and host.endswith(th[1:]) and "." not in host[:-len(th[1:])]:
            return True
    return False


_HYGIENE_BENIGN_EXACT = {
    "ca.crt", "tls.crt", "corefile", "index.html", "mode", "config.conf",
    "kubeconfig.conf", "clusterconfiguration", "kubelet",
    "public_key", "public-key", "oauth_issuer", "oauth-issuer",
}
_HYGIENE_BENIGN_SUFFIX = re.compile(
    r"(?:^|[_-])(url|uri|host|port|mode|ttl|prefix|suffix|path|dir|file|header|headers|"
    r"enabled|enable|flag|format|timeout|endpoint|issuer|audience|scope|scopes|"
    r"algo|algorithm|type|name|provider|domain|region|public[_-]key)$",
    re.I,
)
_HYGIENE_CM_KEY = re.compile(
    r"(password|passwd|pwd|secret|api[-_]?key|private[-_]?key|access[-_]?key|"
    r"secret[-_]?key|client[-_]?secret|token|credential|creds|auth[-_]?key|"
    r"signing[-_]?key|encryption[-_]?key|jwt[-_]?secret|db[-_]?pass)",
    re.I,
)


def _hygiene_benign_name(name):
    low = (name or "").strip().lower()
    return low in _HYGIENE_BENIGN_EXACT or bool(_HYGIENE_BENIGN_SUFFIX.search(name or ""))


def _hygiene_expected_secret_or_cm(kind, name, obj):
    md = obj.get("metadata") or {}
    labels = md.get("labels") or {}
    ann = md.get("annotations") or {}
    if (labels.get("owner") or "").lower() == "helm":
        return True
    if kind == "Secret":
        stype = obj.get("type") or ""
        if stype in ("helm.sh/release.v1", "bootstrap.kubernetes.io/token", "kubernetes.io/service-account-token"):
            return True
        if name.startswith(("sh.helm.release.v1.", "bootstrap-token-")):
            return True
        if ann.get("kubernetes.io/service-account.name"):
            return True
    elif kind == "ConfigMap":
        if name in ("kube-root-ca.crt", "istio-ca-root-cert"):
            return True
    return False


def q_ingress(g, a):
    """Audit Ingresses, Gateway API (Gateway, HTTPRoute, GRPCRoute, GatewayClass), backend Services and
    ports, TLS Secrets (metadata only, never tls.key), and cert-manager Certificates/Issuers."""
    header(g)
    nss = set(a.namespace or [])
    in_ns = (lambda ns: True) if not nss else (lambda ns: ns in nss)
    expiry_days = getattr(a, "expiry_days", 30.0)

    known_kinds = {k[0].split(".")[0] for k in g.kinds} | {n[1].split(".")[0] for n in g.nodes.values()}
    has_gw_crds = bool(known_kinds & {"Gateway", "HTTPRoute", "GRPCRoute", "GatewayClass"})
    has_cm_crds = bool(known_kinds & {"Certificate", "Issuer", "ClusterIssuer"})
    has_secrets = any(n[1].split(".")[0] == "Secret" and g.raw(i) for i, n in g.nodes.items())
    errs = g.meta.get("errors") or []
    secret_err = any("secret" in str(e).lower() for e in errs)

    if not has_gw_crds:
        print("note: Gateway API CRDs (Gateway, HTTPRoute, GatewayClass) not in snapshot; skipping Gateway API checks")
    if not has_cm_crds:
        print("note: cert-manager CRDs (Certificate, Issuer, ClusterIssuer) not in snapshot; skipping Certificate CR checks")
    if secret_err or (not has_secrets and any("secrets" in str(e).lower() for e in errs)):
        print("note: Secrets were not collected in this snapshot; TLS Secret contents could not be verified")
    for e in errs:
        if any(k in str(e).lower() for k in ("ingress", "gateway", "httproute", "certificate", "issuer")):
            print(f"note: not collected: {e}")

    all_ing = sorted(i for i, n in g.nodes.items() if n[1].split(".")[0] == "Ingress" and g.raw(i))
    all_gw = sorted(i for i, n in g.nodes.items() if n[1].split(".")[0] == "Gateway" and g.raw(i))
    all_rt = sorted(i for i, n in g.nodes.items() if n[1].split(".")[0] in ("HTTPRoute", "GRPCRoute") and g.raw(i))
    all_cert = sorted(i for i, n in g.nodes.items() if n[1].split(".")[0] == "Certificate" and g.raw(i))

    ingresses = [i for i in all_ing if in_ns(g.nodes[i][3])]
    gateways = [i for i in all_gw if in_ns(g.nodes[i][3])]
    routes = [i for i in all_rt if in_ns(g.nodes[i][3])]
    certs = [i for i in all_cert if in_ns(g.nodes[i][3])]

    ing_classes = {n[4]: (i, g.raw(i)) for i, n in g.nodes.items() if n[1].split(".")[0] == "IngressClass" and g.raw(i)}
    default_ing_cls = [nm for nm, (_i, o) in ing_classes.items()
                       if ((o.get("metadata") or {}).get("annotations") or {}).get(
                           "ingressclass.kubernetes.io/is-default-class") == "true"]
    gw_classes = {n[4]: (i, g.raw(i)) for i, n in g.nodes.items() if n[1].split(".")[0] == "GatewayClass" and g.raw(i)}

    cert_by_secret = {}
    for ci in all_cert:
        co = g.raw(ci)
        sn = (co.get("spec") or {}).get("secretName")
        if sn:
            cert_by_secret[(g.nodes[ci][3], sn)] = ci

    scope_s = f" in {', '.join(sorted(nss))}" if nss else ""
    print(f"ingress{scope_s}: {len(ingresses)} Ingress, {len(gateways)} Gateway, {len(routes)} Route, {len(certs)} Certificate")

    findings, seen = [], set()

    def add(rank, label, obj_id, msg, fix, extra_ids=()):
        key = (label, obj_id, msg)
        if key in seen:
            return
        seen.add(key)
        findings.append((rank, label, obj_id, msg, fix, tuple(extra_ids)))

    def check_service_backend(owner_id, ctx, svc_ns, svc_name, p_num=None, p_name=None):
        svc_id = g.ref_id("Service", svc_ns, svc_name)
        if not svc_id or not g.raw(svc_id):
            add(1, "missing backend", owner_id,
                f"{ctx} references Service/{svc_ns}/{svc_name}, which does not exist",
                f"create Service/{svc_ns}/{svc_name} or update the backend service reference in {owner_id}")
            return
        sh, sr, ss = g.h(svc_id)
        if sh == "fail":
            add(1, "dangling backend", owner_id,
                f"{ctx} -> {svc_id} is {sr} ({ss})",
                f"fix {svc_id} selector/pods or point {ctx} at a Service with ready endpoints",
                extra_ids=[svc_id])
        svc_spec = (g.raw(svc_id).get("spec") or {})
        svc_ports = svc_spec.get("ports") or []
        if svc_spec.get("type") == "ExternalName" and not svc_ports:
            return
        if p_num is not None:
            avail = [sp.get("port") for sp in svc_ports if sp.get("port") is not None]
            if p_num not in avail:
                add(1, "port mismatch", owner_id,
                    f"{ctx} targets {svc_id} port {p_num}, not in Service ports [{', '.join(str(x) for x in avail) or 'none'}]",
                    f"set backend port to one of [{', '.join(str(x) for x in avail)}] or expose port {p_num} on {svc_id}",
                    extra_ids=[svc_id])
        elif p_name:
            avail_names = [sp.get("name") for sp in svc_ports if sp.get("name")]
            if p_name not in avail_names:
                add(1, "port mismatch", owner_id,
                    f"{ctx} targets {svc_id} port name {p_name!r}, not in Service port names [{', '.join(avail_names) or 'none'}]",
                    f"set backend port name to match {svc_id} ({', '.join(avail_names) or 'none'}) or name port {p_name!r} on {svc_id}",
                    extra_ids=[svc_id])

    def check_tls_secret(owner_id, sec_ns, sec_name, ctx="tls"):
        if not has_secrets and secret_err:
            return
        sec_id = g.ref_id("Secret", sec_ns, sec_name)
        if not sec_id or not g.raw(sec_id):
            cm_cert = cert_by_secret.get((sec_ns, sec_name))
            extra = f" (managed by {cm_cert})" if cm_cert else ""
            add(1, "missing TLS Secret", owner_id,
                f"{ctx} references Secret/{sec_ns}/{sec_name}, which does not exist{extra}",
                f"provision TLS Secret/{sec_ns}/{sec_name} (e.g. via cert-manager Certificate) or fix secretName",
                extra_ids=[cm_cert] if cm_cert else ())
            return
        sec_raw = g.raw(sec_id)
        dkeys = set(sec_raw.get("dataKeys") or [])
        missing_keys = [k for k in ("tls.crt", "tls.key") if k not in dkeys]
        if missing_keys:
            add(1, "invalid TLS Secret", owner_id,
                f"{ctx} -> {sec_id} (type {sec_raw.get('type') or '?'}) is missing key(s) {', '.join(missing_keys)} "
                f"(has: {', '.join(sorted(dkeys)) or 'none'})",
                f"re-issue or recreate {sec_id} as kubernetes.io/tls with both tls.crt and tls.key",
                extra_ids=[sec_id])
        tm = sec_raw.get("tlsMeta")
        if isinstance(tm, dict):
            if tm.get("parseError"):
                add(1, "invalid TLS cert", owner_id,
                    f"{ctx} -> {sec_id} has unparseable tls.crt ({tm['parseError']})",
                    f"replace {sec_id} tls.crt with a valid PEM X.509 certificate chain",
                    extra_ids=[sec_id])
            elif tm.get("notAfter"):
                exp_ts = ts(tm["notAfter"])
                if exp_ts is not None:
                    days_left = (exp_ts - g.now) / 86400.0
                    if exp_ts <= g.now:
                        add(1, "expired TLS cert", owner_id,
                            f"{ctx} -> {sec_id} certificate expired at {tm['notAfter']} ({abs(days_left):.0f}d ago)",
                            f"renew or rotate {sec_id} (or check cert-manager Certificate renewal)",
                            extra_ids=[sec_id])
                    elif days_left <= expiry_days:
                        add(2, "expiring TLS cert", owner_id,
                            f"{ctx} -> {sec_id} certificate expires at {tm['notAfter']} ({days_left:.0f}d left, threshold {expiry_days:g}d)",
                            f"renew {sec_id} before {tm['notAfter']} or verify automated cert-manager renewal",
                            extra_ids=[sec_id])

    # 1. Ingress checks
    for i in ingresses:
        o = g.raw(i)
        ns = g.nodes[i][3]
        md, spec = o.get("metadata") or {}, o.get("spec") or {}
        ann = md.get("annotations") or {}

        # Backends (defaultBackend, legacy backend, rules[].http.paths[])
        backs = []
        if spec.get("defaultBackend"):
            backs.append(("defaultBackend", spec["defaultBackend"]))
        if spec.get("backend"):
            backs.append(("backend", spec["backend"]))
        for r in spec.get("rules") or []:
            host = r.get("host") or "*"
            for p in ((r.get("http") or {}).get("paths")) or []:
                backs.append((f"rule {host}{p.get('path') or '/'}", p.get("backend") or {}))
        for ctx, b in backs:
            svc_spec = b.get("service") or {}
            svc_name = svc_spec.get("name") or b.get("serviceName")
            if not svc_name:
                if b and not b.get("resource"):
                    add(1, "missing backend", i, f"{ctx} has no service name",
                        f"set backend.service.name and port on {ctx}")
                continue
            port_obj = svc_spec.get("port") or {}
            p_num = port_obj.get("number") if isinstance(port_obj, dict) else None
            p_name = port_obj.get("name") if isinstance(port_obj, dict) else None
            if p_num is None and not p_name and "servicePort" in b:
                if isinstance(b["servicePort"], int):
                    p_num = b["servicePort"]
                elif isinstance(b["servicePort"], str):
                    p_name = b["servicePort"]
            check_service_backend(i, ctx, ns, svc_name, p_num, p_name)

        # Unencrypted HTTP-only & TLS Secrets
        tls_list = spec.get("tls") or []
        tls_hosts = {h.lower() for t in tls_list for h in (t.get("hosts") or []) if isinstance(h, str) and h}
        rule_hosts = [r.get("host") for r in (spec.get("rules") or []) if r.get("host")]
        if not tls_list:
            add(2, "unencrypted HTTP-only", i,
                f"no spec.tls configured (hosts: {', '.join(rule_hosts) or '*'} served over plain HTTP)",
                "add spec.tls with hosts and secretName, and configure HTTPS redirect on the ingress controller")
        elif rule_hosts:
            uncovered = [h for h in rule_hosts if not _tls_host_covered(h.lower(), tls_hosts)]
            if uncovered:
                add(2, "unencrypted HTTP-only", i,
                    f"rule host(s) {', '.join(uncovered)} have no matching entry in spec.tls[].hosts",
                    f"add {', '.join(uncovered)} to spec.tls[].hosts with a valid TLS Secret")
        for t in tls_list:
            if t.get("secretName"):
                check_tls_secret(i, ns, t["secretName"], ctx=f"tls ({', '.join(t.get('hosts') or ['*'])})")
            else:
                add(2, "missing TLS Secret", i,
                    f"spec.tls entry for {', '.join(t.get('hosts') or ['*'])} omits secretName",
                    "set spec.tls[].secretName to a valid kubernetes.io/tls Secret")

        # IngressClass
        cls = spec.get("ingressClassName") or ann.get("kubernetes.io/ingress.class")
        if cls:
            if cls not in ing_classes:
                add(2, "missing IngressClass", i,
                    f"references IngressClass {cls!r}, which does not exist in the snapshot",
                    f"create IngressClass/{cls} or set spec.ingressClassName to an existing IngressClass")
        elif not default_ing_cls:
            add(2, "missing IngressClass", i,
                "omits spec.ingressClassName and no default IngressClass (is-default-class=true) exists",
                "set spec.ingressClassName explicitly on the Ingress manifest")

    # 2. Gateway API checks
    # Index HTTPRoute/GRPCRoute redirect listeners for Gateway HTTP-only check
    redirect_targets = set()  # (gw_ns, gw_name, sectionName_or_None)
    for ri in all_rt:
        ro = g.raw(ri)
        rns = g.nodes[ri][3]
        rspec = ro.get("spec") or {}
        has_https_redirect = any(
            (flt.get("type") == "RequestRedirect"
             and ((flt.get("requestRedirect") or {}).get("scheme") or "").lower() == "https")
            for rule in (rspec.get("rules") or [])
            for flt in (rule.get("filters") or [])
        )
        if has_https_redirect:
            for pr in rspec.get("parentRefs") or []:
                if (pr.get("kind") or "Gateway") == "Gateway" and pr.get("name"):
                    redirect_targets.add((pr.get("namespace") or rns, pr["name"], pr.get("sectionName")))

    for i in gateways:
        o = g.raw(i)
        ns, name = g.nodes[i][3], g.nodes[i][4]
        spec = o.get("spec") or {}
        gc = spec.get("gatewayClassName")
        if not gc:
            add(1, "missing GatewayClass", i, "omits spec.gatewayClassName",
                "set spec.gatewayClassName to an accepted GatewayClass")
        elif gc not in gw_classes:
            add(2, "missing GatewayClass", i, f"references GatewayClass/{gc}, which does not exist",
                f"create GatewayClass/{gc} or update spec.gatewayClassName")
        else:
            gch, gcr, gcs = g.h(gw_classes[gc][0])
            if gch == "fail":
                add(1, "GatewayClass not accepted", i, f"GatewayClass/{gc} is {gcr} ({gcs})",
                    f"fix GatewayClass/{gc} controller/parameters")

        listeners = spec.get("listeners") or []
        http_l = [l for l in listeners if (l.get("protocol") or "").upper() == "HTTP" or l.get("port") == 80]
        https_l = [l for l in listeners if (l.get("protocol") or "").upper() in ("HTTPS", "TLS")]
        if http_l and not https_l:
            add(2, "unencrypted HTTP-only", i,
                f"Gateway has only HTTP listener(s) ({', '.join(l.get('name', '?') for l in http_l)}) and no HTTPS/TLS listener",
                "add an HTTPS listener with tls.certificateRefs and redirect HTTP to HTTPS")
        elif http_l and https_l:
            unredirected = [
                l.get("name", "?") for l in http_l
                if (ns, name, l.get("name")) not in redirect_targets and (ns, name, None) not in redirect_targets
            ]
            if unredirected:
                add(3, "unencrypted HTTP-only", i,
                    f"HTTP listener(s) ({', '.join(unredirected)}) have no HTTPRoute RequestRedirect to https",
                    "attach an HTTPRoute with RequestRedirect (scheme: https) on the HTTP listener or drop the HTTP listener")

        for l in listeners:
            proto = (l.get("protocol") or "").upper()
            tls = l.get("tls") or {}
            if proto in ("HTTPS", "TLS"):
                refs = tls.get("certificateRefs") or []
                if tls.get("mode", "Terminate") == "Terminate" and not refs:
                    add(1, "missing TLS Secret", i,
                        f"listener {l.get('name', '?')} ({proto}) has no tls.certificateRefs",
                        "add tls.certificateRefs referencing a kubernetes.io/tls Secret")
                for cr in refs:
                    if (cr.get("kind") or "Secret") == "Secret" and (cr.get("group") or "") == "" and cr.get("name"):
                        cns = cr.get("namespace") or ns
                        note = " (cross-namespace; verify ReferenceGrant)" if cns != ns else ""
                        check_tls_secret(i, cns, cr["name"], ctx=f"listener {l.get('name', '?')}{note}")

    for i in routes:
        o = g.raw(i)
        ns = g.nodes[i][3]
        spec = o.get("spec") or {}
        for pr in spec.get("parentRefs") or []:
            pname = pr.get("name")
            if not pname:
                continue
            pkind = pr.get("kind") or "Gateway"
            pns = pr.get("namespace") or ns
            pid = g.ref_id(pkind, pns, pname)
            if not pid or not g.raw(pid):
                add(2, "missing parentRef", i, f"parentRef {pkind}/{pns}/{pname} does not exist",
                    f"create {pkind}/{pns}/{pname} or update spec.parentRefs")
        for r_idx, rule in enumerate(spec.get("rules") or []):
            for br in rule.get("backendRefs") or []:
                bkind = br.get("kind") or "Service"
                bgrp = br.get("group") or ""
                bname = br.get("name")
                if bkind != "Service" or bgrp != "" or not bname:
                    continue
                bns = br.get("namespace") or ns
                check_service_backend(i, f"rules[{r_idx}]", bns, bname, p_num=br.get("port"))

    # 3. cert-manager Certificate checks
    for i in certs:
        o = g.raw(i)
        ns = g.nodes[i][3]
        spec, st = o.get("spec") or {}, o.get("status") or {}
        conds = cond_map(st)
        ready = conds.get("Ready")
        if ready and ready.get("status") == "False":
            add(1, "Certificate not ready", i,
                f"Ready=False ({ready.get('reason') or ''}): {(ready.get('message') or '')[:180]}",
                f"fix issuer/challenge/DNS for {i} so Ready becomes True")
        issuing = conds.get("Issuing")
        if issuing and issuing.get("status") == "True":
            add(2, "Certificate issuing", i,
                f"Issuing=True ({issuing.get('reason') or ''}): {(issuing.get('message') or '')[:180]}",
                f"inspect cert-manager events/CertificateRequest for {i}")
        if st.get("notAfter"):
            exp_ts = ts(st["notAfter"])
            if exp_ts is not None:
                days_left = (exp_ts - g.now) / 86400.0
                if exp_ts <= g.now:
                    add(1, "expired Certificate", i,
                        f"notAfter {st['notAfter']} expired ({abs(days_left):.0f}d ago)",
                        f"renew {i} and check its Issuer/ClusterIssuer")
                elif days_left <= expiry_days:
                    add(2, "expiring Certificate", i,
                        f"notAfter {st['notAfter']} ({days_left:.0f}d left, renewalTime {st.get('renewalTime') or 'unset'})",
                        f"verify cert-manager renewal for {i} before {st['notAfter']}")
        ir = spec.get("issuerRef") or {}
        iname = ir.get("name")
        if iname:
            ikind = ir.get("kind") or "Issuer"
            ins = ns if ikind == "Issuer" else ""
            iid = g.ref_id(ikind, ins, iname)
            if not iid or not g.raw(iid):
                add(1, "missing Issuer", i,
                    f"issuerRef points to {ikind}/{ins + '/' if ins else ''}{iname}, which does not exist",
                    f"create {ikind} {iname} or update spec.issuerRef on {i}")
            else:
                ih, irsn, isum = g.h(iid)
                if ih == "fail":
                    add(1, "Issuer unready", i, f"{iid} is {irsn} ({isum})",
                        f"fix {iid} credentials/configuration so Ready=True", extra_ids=[iid])
        if spec.get("secretName") and (has_secrets or not secret_err):
            sec_id = g.ref_id("Secret", ns, spec["secretName"])
            if not sec_id or not g.raw(sec_id):
                add(2, "missing Certificate Secret", i,
                    f"spec.secretName Secret/{ns}/{spec['secretName']} does not exist",
                    f"wait for {i} issuance or fix issuer errors preventing Secret creation")

    # 4. Conflicting host/path rules (Ingress and HTTPRoute)
    ing_rules = {}
    for i in all_ing:
        spec = g.raw(i).get("spec") or {}
        for r in spec.get("rules") or []:
            host = (r.get("host") or "*").lower()
            for p in ((r.get("http") or {}).get("paths")) or []:
                path = p.get("path") or "/"
                ptype = p.get("pathType") or "ImplementationSpecific"
                ing_rules.setdefault((host, path, ptype), []).append(i)
    for (host, path, ptype), owners in sorted(ing_rules.items()):
        if len(owners) > 1 and any(in_ns(g.nodes[x][3]) for x in owners):
            uniq = sorted(set(owners))
            if len(uniq) > 1:
                add(2, "conflicting host/path", uniq[0],
                    f"host={host} path={path} pathType={ptype} is claimed by multiple Ingresses: {', '.join(uniq)}",
                    f"deduplicate host/path rule ({host}{path}) across {', '.join(uniq)}",
                    extra_ids=uniq[1:])
            else:
                add(2, "conflicting host/path", uniq[0],
                    f"host={host} path={path} pathType={ptype} is declared multiple times within {uniq[0]}",
                    f"remove duplicate path entry for {host}{path} in {uniq[0]}")

    rt_rules = {}
    for i in all_rt:
        ns = g.nodes[i][3]
        spec = g.raw(i).get("spec") or {}
        parents = [(pr.get("namespace") or ns, pr.get("name")) for pr in (spec.get("parentRefs") or []) if pr.get("name")]
        hosts = [h.lower() for h in (spec.get("hostnames") or ["*"])]
        for rule in spec.get("rules") or []:
            matches = rule.get("matches") or [{"path": {"type": "PathPrefix", "value": "/"}}]
            for m in matches:
                if m.get("method") or m.get("headers") or m.get("queryParams"):
                    continue
                pm = m.get("path") or {}
                pt = pm.get("type") or "PathPrefix"
                pv = pm.get("value") or "/"
                for pkey in (parents or [("", "*")]):
                    for h in hosts:
                        rt_rules.setdefault((pkey, h, pt, pv), []).append(i)
    for (pkey, host, pt, pv), owners in sorted(rt_rules.items()):
        uniq = sorted(set(owners))
        if len(uniq) > 1 and any(in_ns(g.nodes[x][3]) for x in uniq):
            gw_s = f"Gateway/{pkey[0]}/{pkey[1]}" if pkey[1] != "*" else "shared Gateway"
            add(2, "conflicting host/path", uniq[0],
                f"{gw_s} host={host} path={pt}:{pv} is claimed by multiple routes: {', '.join(uniq)}",
                f"split or deduplicate hostname/path ({host} {pv}) across {', '.join(uniq)}",
                extra_ids=uniq[1:])

    findings.sort(key=lambda x: (x[0], x[2], x[1], x[3]))
    if not findings:
        print("\nfindings: none")
    else:
        print(f"\nfindings, most severe first: {len(findings)}")
        for idx, (_rank, label, obj_id, msg, fix, extra_ids) in enumerate(findings[:a.max_rows], 1):
            print(f"  {idx}. {label}  {obj_id}: {msg}")
            if g.manifests is not None:
                print(f"     {where(g, obj_id)}")
                for eid in extra_ids:
                    if eid and eid in g.nodes:
                        ew = where(g, eid)
                        if ew.startswith("defined at"):
                            print(f"     {eid} {ew}")
            print(f"     fix: {fix}")
        if len(findings) > a.max_rows:
            print(f"  ... {len(findings) - a.max_rows} more (--max-rows N or --all)")
    print("next: inspect a specific object with `why Ingress/NS/NAME` or edit the manifests named above; "
          "never mutate the live cluster or dump tls.key")
def _repo_secret_doc_info(repo_dir, rel, kline):
    """Inspect a Secret YAML document in --repo to detect Helm templates or SOPS encryption without printing values."""
    if not repo_dir or not kline:
        return {"templated": False, "sops": False, "helm_release": False}
    p = os.path.join(repo_dir, rel)
    try:
        with open(p, errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return {"templated": False, "sops": False, "helm_release": False}
    start = max(0, kline - 1)
    while start > 0 and not lines[start - 1].startswith("---"):
        start -= 1
    end = max(0, kline - 1)
    while end < len(lines) and not lines[end].startswith("---"):
        end += 1
    doc_lines = lines[start:end]
    text = "\n".join(doc_lines)
    return {
        "templated": "{{" in text,
        "sops": any(l.startswith("sops:") for l in doc_lines),
        "helm_release": "helm.sh/release.v1" in text,
    }


def q_hygiene(g, a):
    """Secret and ConfigMap hygiene without reading or storing Secret values."""
    header(g)
    errs = g.meta.get("errors") or []
    excl = set(g.meta.get("exclude") or [])
    sec_errs = [e for e in errs if e.startswith("secrets:") or "secrets" in e.lower()]
    has_secrets = any(n[1] == "Secret" and n[6] != "missing" for n in g.nodes.values())
    if "secrets" in excl or sec_errs or not has_secrets:
        why_skip = "; ".join(sec_errs[:2]) if sec_errs else (
            "excluded (--exclude secrets)" if "secrets" in excl else "no Secret objects in snapshot"
        )
        print(f"not collected: secrets ({why_skip}); Secret checks are incomplete")

    nss = set(a.namespace or [])
    in_ns = (lambda ns: ns in nss) if nss else (lambda ns: bool(ns) and ns not in SYSTEM_NS)

    # ServiceAccounts and their RBAC bindings (for SA automount checks & SA secret references)
    sa_map = {}
    sa_bindings = {}
    sa_referenced_secrets = set()
    for i, n in sorted(g.nodes.items()):
        if n[1] != "ServiceAccount":
            continue
        o = g.raw(i)
        sa_map[(n[3], n[4])] = (i, o)
        binds = [s for s, t, _d in g.inn.get(i, []) if t == "binds"]
        if binds:
            sa_bindings[i] = binds
        for ref_list in (o.get("secrets") or [], o.get("imagePullSecrets") or []):
            for ref in ref_list:
                if isinstance(ref, dict) and ref.get("name"):
                    sa_referenced_secrets.add((n[3], ref["name"]))

    # Representative workload pod specs: Pods first (grouped by top owner) to catch ephemeralContainers,
    # then top workloads without Pods (e.g. scaled to 0).
    workloads = {}
    for i, n in sorted(g.nodes.items()):
        if n[1] == "Pod" and in_ns(n[3]):
            r = g.root(i)
            if r not in workloads:
                workloads[r] = (n[3], g.raw(i).get("spec") or {})
    for i, n in sorted(g.nodes.items()):
        if n[1] in ("Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob") and in_ns(n[3]):
            if i not in workloads:
                sp = podspec_of(n[1], g.raw(i))
                if sp:
                    workloads[i] = (n[3], sp)

    unused_rows = []
    secret_key_rows = []
    envfrom_rows = []
    mutable_rows = []
    repo_secret_rows = []
    safe_secret_crs = []
    automount_rows = []

    # 1, 2 (ConfigMap dataKeys), 4 (missing immutable: true)
    for i, n in sorted(g.nodes.items()):
        kind, _grp, ns, name = n[1], n[2], n[3], n[4]
        if kind not in ("Secret", "ConfigMap") or not in_ns(ns) or n[6] == "missing":
            continue
        o = g.raw(i)
        if _hygiene_expected_secret_or_cm(kind, name, o):
            continue
        loc = where(g, i)
        loc_s = f"  ({loc})" if loc else ""
        users = [s for s, t, _d in g.inn.get(i, []) if t == "uses"]
        if kind == "Secret" and (ns, name) in sa_referenced_secrets:
            users.append("ServiceAccount")
        if not users:
            unused_rows.append(f"{i}  no incoming workload/Ingress references{loc_s}")
        if kind == "ConfigMap":
            suspicious = [k for k in (o.get("dataKeys") or []) if _HYGIENE_CM_KEY.search(k) and not _hygiene_benign_name(k)]
            if suspicious:
                secret_key_rows.append(
                    f"{i}  ConfigMap dataKeys look secret-like: {', '.join(suspicious)}{loc_s}"
                )
        if o.get("immutable") is not True:
            mutable_rows.append(f"{i}  missing immutable: true{loc_s}")

    # 2 (Pod literal env == "<redacted>"), 3 (envFrom), 6 (automountServiceAccountToken)
    for r, (ns, sp) in sorted(workloads.items()):
        loc = where(g, r)
        loc_s = f"  ({loc})" if loc else ""
        containers = (sp.get("containers") or []) + (sp.get("initContainers") or []) + (sp.get("ephemeralContainers") or [])
        for c in containers:
            cname = c.get("name") or "?"
            for e in c.get("env") or []:
                ename = str(e.get("name") or "")
                if "value" in e and not e.get("valueFrom") and e.get("value") == "<redacted>" and not _hygiene_benign_name(ename):
                    secret_key_rows.append(
                        f"{r}  container {cname} literal env {ename}=<redacted> (use secretKeyRef instead){loc_s}"
                    )
            for ef in c.get("envFrom") or []:
                if ef.get("secretRef"):
                    sname = ef["secretRef"].get("name") or "?"
                    envfrom_rows.append(
                        f"{r}  container {cname} envFrom secretRef {ns}/{sname} injects all keys into env (prefer explicit secretKeyRef){loc_s}"
                    )
                if ef.get("configMapRef"):
                    cmname = ef["configMapRef"].get("name") or "?"
                    envfrom_rows.append(
                        f"{r}  container {cname} envFrom configMapRef {ns}/{cmname} injects all keys into env{loc_s}"
                    )

        sa_name = sp.get("serviceAccountName") or sp.get("serviceAccount") or "default"
        pod_auto = sp.get("automountServiceAccountToken")
        sa_id, sa_obj = sa_map.get((ns, sa_name), ("", {}))
        sa_auto = sa_obj.get("automountServiceAccountToken")
        if not (pod_auto is False or (pod_auto is None and sa_auto is False)):
            binds = sa_bindings.get(sa_id, []) if sa_id else []
            if binds:
                note = f"SA {sa_name} has RBAC bindings ({', '.join(sorted(binds)[:3])}); verify API access needed"
            else:
                note = f"SA {sa_name} has no RBAC bindings — set automountServiceAccountToken: false"
            automount_rows.append(f"{r}  automounts ServiceAccount token ({note}){loc_s}")

    # Standalone ServiceAccounts lacking automountServiceAccountToken: false
    for (ns, _name), (sa_id, sa_obj) in sorted(sa_map.items()):
        if not in_ns(ns):
            continue
        if sa_obj.get("automountServiceAccountToken") is not False:
            binds = sa_bindings.get(sa_id, [])
            bnote = f" (RBAC bindings: {', '.join(sorted(binds)[:3])})" if binds else " (no RBAC bindings)"
            loc = where(g, sa_id)
            loc_s = f"  ({loc})" if loc else ""
            automount_rows.append(f"{sa_id}  automountServiceAccountToken not false{bnote}{loc_s}")

    # 5. Unencrypted Secret manifests in --repo vs ExternalSecret / SealedSecret
    if g.manifests is None:
        repo_note = "(no repository scanned: pass --repo DIR to check YAML for unencrypted Secret manifests)"
    else:
        repo_note = None
        for key, docs in sorted((k, v) for k, v in g.manifests.items() if k[0] == "#doc"):
            rel = key[1]
            for kind, name, ns, kline in docs:
                if nss and ns and ns not in nss:
                    continue
                if kind == "Secret":
                    info = _repo_secret_doc_info(g.repo_root, rel, kline)
                    if info["sops"] or info["helm_release"] or info["templated"]:
                        continue
                    repo_secret_rows.append(
                        f"{rel}:{kline}  unencrypted Secret/{ns or '?'}/{name or '?'} in repo YAML "
                        f"(use ExternalSecret, SealedSecret, or Secret Manager)"
                    )
                elif kind in ("ExternalSecret", "SealedSecret"):
                    safe_secret_crs.append(f"{rel}:{kline} {kind}/{ns or '?'}/{name or '?'}")

    sections = [
        ("unused Secrets and ConfigMaps", unused_rows),
        ("secret-like keys in ConfigMaps or literal Pod env", secret_key_rows),
        ("envFrom over-exposure", envfrom_rows),
        ("missing immutable: true on ConfigMaps/Secrets", mutable_rows),
        ("unencrypted Secret manifests in repo", repo_secret_rows),
        ("automounted ServiceAccount tokens", automount_rows),
    ]
    total = sum(len(r) for _, r in sections)
    scope_desc = f" in {', '.join(sorted(nss))}" if nss else " (non-system namespaces)"
    print(f"hygiene: {total} finding(s){scope_desc}")
    for title, rows in sections:
        if title == "unencrypted Secret manifests in repo" and repo_note:
            print(f"\n{title}: {repo_note}")
            continue
        print(f"\n{title}: {len(rows)}" if rows else f"\n{title}: none")
        for r in rows[:a.max_rows]:
            print("  " + r)
        if len(rows) > a.max_rows:
            print(f"  ... {len(rows) - a.max_rows} more (--max-rows N)")
        if title == "unencrypted Secret manifests in repo" and safe_secret_crs:
            print(f"  safe secret CRs in repo ({len(safe_secret_crs)}): {', '.join(safe_secret_crs[:a.max_rows])}")
    print("\nLimits: snapshot retains Secret and ConfigMap key names (dataKeys) only, never values; "
          "value-level scanning of ConfigMap data and literal manifests requires k8s-manifest-review on --repo YAML.")
    print("next: replace unencrypted Secret manifests with ExternalSecret/SealedSecret, move secret-like env/ConfigMap "
          "keys to secretKeyRef, replace envFrom with explicit keys, and set immutable: true / automountServiceAccountToken: false "
          "in the manifests named above")


# --------------------------------------------------------------------------- CLI

def open_graph(a):
    if getattr(a, "from_dir", None):   # a saved snapshot queried directly: built in memory, nothing written
        sa = argparse.Namespace(context=a.context, from_dir=a.from_dir, save=None, db=None, namespace=None,
                                include=None, exclude=None, timeout=a.timeout, jobs=a.jobs)
        return Graph(cmd_snapshot(sa, quiet=True, memory=True))
    ctx = a.context
    if a.db:
        path = a.db
    else:
        ctx = ctx or current_context()
        path = find_db(a, ctx)
    fresh = None
    if os.path.exists(path):
        g = Graph(path)
        age = time.time() - (g.meta.get("taken_at") or 0)
        live = g.meta.get("source") == "live"
        if a.refresh or (live and not a.no_refresh and age > a.max_age):
            fresh = g.meta
            g.db.close()
        else:
            return g
    elif a.no_refresh:
        raise SystemExit(f"kubegraph: no snapshot at {path}; run `snapshot` first")
    # (re-)snapshot with the scope the last snapshot used
    sa = argparse.Namespace(context=ctx or (fresh or {}).get("context"), from_dir=None, save=None, db=a.db,
                            namespace=(fresh or {}).get("namespaces") or getattr(a, "scope", None),
                            include=(fresh or {}).get("include"), exclude=(fresh or {}).get("exclude"),
                            timeout=a.timeout, jobs=a.jobs)
    print(f"kubegraph: {'refreshing' if fresh else 'taking'} snapshot of {sa.context or 'the current context'}", file=sys.stderr)
    return Graph(cmd_snapshot(sa, quiet=True))


GLOBAL_OPTS = ("--context", "--db", "--timeout", "--jobs", "--max-age", "--from")
GLOBAL_FLAGS = ("--refresh", "--no-refresh")


def hoist_globals(argv, commands):
    """Accept common options before the subcommand too (`run.sh --context X health`): move them after it."""
    i, front = 0, []
    while i < len(argv) and argv[i] not in commands:
        opt = argv[i].split("=", 1)[0]
        if opt in GLOBAL_OPTS and "=" not in argv[i] and i + 1 < len(argv):
            front += argv[i:i + 2]; i += 2
        elif opt in GLOBAL_OPTS or opt in GLOBAL_FLAGS:
            front.append(argv[i]); i += 1
        else:
            return argv
    if i == len(argv) or not front:
        return argv
    return [argv[i]] + front + argv[i + 1:]


def main(argv=None):
    p = argparse.ArgumentParser(prog="kubegraph", description=__doc__.split("\n\n")[0])
    p.add_argument("--version", action="version", version=f"kubegraph {VERSION}")
    sub = p.add_subparsers(dest="cmd", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--context", help="kubectl context (default: the current one)")
    common.add_argument("--db", help="snapshot database (default: ~/.cache/kubegraph/<context>.db)")
    common.add_argument("--timeout", type=int, default=30, help="per-call kubectl timeout, seconds")
    common.add_argument("--jobs", type=int, default=12, help="parallel list calls")

    s = sub.add_parser("snapshot", parents=[common], help="collect the cluster (read-only) and build the graph")
    s.add_argument("-n", "--namespace", action="append", help="limit namespaced kinds to these namespaces")
    s.add_argument("--from", dest="from_dir", help="build from saved `kubectl get -o json` files instead")
    s.add_argument("--save", help="also save the sanitized lists here (input for --from, fixtures)")
    s.add_argument("--include", action="append", help=f"collect a resource normally skipped ({', '.join(sorted(SKIP))})")
    s.add_argument("--exclude", action="append", help="skip a resource type (e.g. secrets)")

    q = argparse.ArgumentParser(add_help=False, parents=[common])
    q.add_argument("-n", "--namespace", action="append")
    q.add_argument("--refresh", action="store_true", help="re-snapshot before answering")
    q.add_argument("--no-refresh", action="store_true", help="never re-snapshot (offline)")
    q.add_argument("--max-age", type=int, default=MAX_AGE, help="re-snapshot when older (seconds)")
    q.add_argument("--from", dest="from_dir",
                   help="a saved snapshot directory, built in memory for this one call (nothing written)")
    q.add_argument("--max-rows", type=int, default=None)
    q.add_argument("--all", action="store_true", help="lift section caps")
    q.add_argument("--repo", help="repository whose YAML manifests define the objects (default: the git checkout of the cwd)")
    q.add_argument("--no-repo", action="store_true", help="do not look for manifests")

    for name, fn, hlp in (("health", q_health, "unhealthy objects grouped by top owner"),
                          ("why", q_why, "cause chain for objects"),
                          ("show", q_show, "object cards"),
                          ("used-by", q_used_by, "what depends on an object"),
                          ("tree", q_tree, "ownership tree of objects or a namespace"),
                          ("find", q_find, "objects by name"),
                          ("events", q_events, "recent events"),
                          ("crds", q_crds, "custom resource types"),
                          ("overview", q_overview, "namespaces: pods, requests vs usage, unhealthy"),
                          ("waste", q_waste, "live cost waste: idle requests, unmounted disks, LBs, TTL-less envs, blockers"),
                          ("reach", q_reach, "NetworkPolicy reachability from one workload to another"),
                          ("netpol", q_netpol, "audit NetworkPolicies (CNI, default-deny, uncovered, broad rules, DNS) and author least-privilege YAML"),
                          ("upgrade", q_upgrade, "what blocks an upgrade: removed APIs, drain blockers, single replicas, kubelet skew"),
                          ("rbac", q_rbac, "who can do what: risky grants, a namespace's access, who-can, one subject's rights"),
                          ("pss", q_pss, "Pod Security Standards (baseline/restricted), namespace labels, and admission webhooks"),

                          ("scaling", q_scaling, "autoscaling and PDB audit: HPAs, VPAs, PDBs, multi-replica resilience"),

                          ("ingress", q_ingress, "audit Ingress, Gateway API, backend Services/ports, TLS Secrets and Certificates"),

                          ("hygiene", q_hygiene, "Secret and ConfigMap hygiene: unused objects, secret-like keys, envFrom, immutability, repo Secrets, SA automount")):
        sp = sub.add_parser(name, parents=[q], help=hlp)
        sp.set_defaults(fn=fn)
        if name in ("why", "show", "used-by"):
            sp.add_argument("objects", nargs="+", help="kind/name, kind/ns/name, a printed id or a bare name")
        if name in ("tree", "events"):
            sp.add_argument("objects", nargs="*")
        if name == "find":
            sp.add_argument("pattern", nargs="?", default="")
            sp.add_argument("--kind")
            sp.add_argument("--unhealthy", action="store_true")
            sp.add_argument("--wide", action="store_true", help="include creation timestamp, annotations, and node pool/machine details")
        if name == "why":
            sp.add_argument("--no-logs", action="store_true", help="do not fetch logs of the failing container")
            sp.add_argument("--tail", type=int, default=LOG_TAIL)
        if name == "used-by":
            sp.add_argument("--depth", type=int, default=4)
        if name == "waste":
            sp.add_argument("--env-ns", default=ENV_NS, help="globs of test-environment namespaces (comma-separated)")
            sp.add_argument("--min-age", type=float, default=4, help="hours before a TTL-less environment is listed")
        if name == "scaling":
            sp.add_argument("--env-ns", default=ENV_NS, help="globs of test-environment namespaces (comma-separated)")
        if name == "upgrade":
            sp.add_argument("--to", help="target Kubernetes version, e.g. 1.29 (default: the next minor of the server)")
        if name == "rbac":
            sp.add_argument("--who-can", nargs=2, metavar=("VERB", "RESOURCE"),
                            help="subjects that may VERB RESOURCE (secrets, pods/exec, deployments.apps)")
            sp.add_argument("--subject", help="everything one subject may do: sa/NAMESPACE/NAME, user/NAME, group/NAME")
        if name == "reach":
            sp.add_argument("source", help="pod, workload or Service the traffic comes from")
            sp.add_argument("dest", help="pod, workload or Service it goes to")
            sp.add_argument("--port", type=int, help="destination port (default: the Service's targetPort)")
            sp.add_argument("--protocol", default="TCP")
        if name == "pss":
            sp.add_argument("--profile", choices=["baseline", "restricted"], default=None,
                            help="evaluate against baseline or restricted (default: both)")
        if name == "netpol":
            sp.add_argument("target", nargs="?", help="workload or namespace to audit/author a least-privilege NetworkPolicy for")
            sp.add_argument("--author", action="store_true", help="output least-privilege NetworkPolicy YAML drafts")
        if name == "ingress":
            sp.add_argument("--expiry-days", type=float, default=30.0,
                            help="flag TLS certs/Certificates expiring within N days (default: 30)")

    a = p.parse_args(hoist_globals(sys.argv[1:] if argv is None else list(argv), sub.choices))
    if a.cmd == "snapshot":
        cmd_snapshot(a)
        return 0
    defaults = {"health": CAP_GROUPS, "find": CAP_FIND, "events": 30, "tree": 30, "used-by": 25, "overview": 30, "waste": 25,
                "rbac": 25, "pss": 25, "netpol": 25, "scaling": 25, "ingress": 25, "hygiene": 25}
    a.max_rows = a.max_rows or (10 ** 6 if a.all else defaults.get(a.cmd, CAP_GROUPS))
    a.cap = 10 ** 6 if a.all else CAP_LIST
    a.events = 10 ** 6 if a.all else CAP_EVENTS
    a.scope = None
    g = open_graph(a)
    if a.cmd in ("why", "show", "reach", "netpol", "upgrade", "rbac", "pss", "scaling", "ingress", "hygiene") and not a.no_repo:
        root = repo_root(a.repo)
        g.repo_root = root
        g.manifests = scan_manifests(root) if root else None
    try:
        a.fn(g, a)
    except QueryError as e:
        print(f"kubegraph: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
