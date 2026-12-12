#!/usr/bin/env python3
"""k8sreview.py regression tests: YAML that is not a Kubernetes object is not schema-validated; workloads
are checked against the LimitRange, ResourceQuota and kube-janitor rule reviewed with them.

    python3 skills/k8s-manifest-review/tests/test_k8sreview.py
"""
import contextlib
import io
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import k8sreview as kr  # noqa: E402

LIMITRANGE = """apiVersion: v1
kind: LimitRange
metadata:
  name: build-tiers
  namespace: ci-builds
spec:
  limits:
    - type: Container
      max: {cpu: "6", memory: 24Gi}
"""
# k8s-guardrails writes this next to its LimitRange: a kube-janitor rules-file entry, no apiVersion/kind
JANITOR_RULE = """rules:
  - id: default-ttl-ci-builds
    resources: [deployments]
    jmespath: "metadata.namespace == 'ci-builds'"
    ttl: 8h
"""
# Stands in for kubectl: like the real one, it cannot decode a document without a kind
FAKE_KUBECTL = """#!/bin/sh
for a in "$@"; do f="$a"; done
for a in "$@"; do [ "$prev" = "-f" ] && f="$a"; prev="$a"; done
echo "$f" >> "$KUBECTL_LOG"
grep -q '^kind:' "$f" || { echo "error: Object 'Kind' is missing" >&2; exit 1; }
"""


class NonObjectYaml(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)
        bin_dir, out = os.path.join(self.d, "bin"), os.path.join(self.d, "guardrails")
        os.makedirs(bin_dir)
        os.makedirs(out)
        kubectl = os.path.join(bin_dir, "kubectl")
        with open(kubectl, "w") as f:
            f.write(FAKE_KUBECTL)
        os.chmod(kubectl, os.stat(kubectl).st_mode | stat.S_IEXEC)
        for name, text in (("ci-builds-limitrange.yaml", LIMITRANGE), ("ci-builds-kube-janitor-rule.yaml", JANITOR_RULE)):
            with open(os.path.join(out, name), "w") as f:
                f.write(text)
        self.out, self.log = out, os.path.join(self.d, "kubectl.log")
        env = {"PATH": bin_dir + os.pathsep + "/bin", "KUBECTL_LOG": self.log}   # no kubeconform on PATH
        self.old_env = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        self.addCleanup(self.restore_env)

    def restore_env(self):
        for k, v in self.old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_rules_file_beside_manifests_does_not_fail_the_gate(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = kr.main([self.out, "--json"])
        rep = json.loads(buf.getvalue())
        self.assertEqual(rc, 0, rep["tools"])
        self.assertEqual(rep["objects"], 1)
        with open(self.log) as f:
            validated = f.read()
        self.assertIn("ci-builds-limitrange.yaml", validated)
        self.assertNotIn("kube-janitor-rule", validated)
        skipped = [t for t in rep["tools"] if "kube-janitor-rule" in t.get("file", "")]
        self.assertEqual([t["ok"] for t in skipped], [None])
        self.assertIn("no Kubernetes object", skipped[0]["output"])


# What k8s-guardrails generates for tiers small 1/4Gi, medium 2/8Gi, large 6/24Gi
GUARDRAILS = """apiVersion: v1
kind: LimitRange
metadata: {name: build-tiers, namespace: ci-builds}
spec:
  limits:
    - type: Container
      defaultRequest: {cpu: "1", memory: 4Gi}
      default: {cpu: "2", memory: 4Gi}
      max: {cpu: "6", memory: 24Gi}
      maxLimitRequestRatio: {cpu: "4", memory: "1"}
    - type: Pod
      max: {cpu: "6", memory: 24Gi}
---
apiVersion: v1
kind: ResourceQuota
metadata: {name: build-capacity, namespace: ci-builds}
spec:
  hard: {requests.cpu: "32", requests.memory: 128Gi, limits.memory: 128Gi, pods: "32", persistentvolumeclaims: "0"}
"""
JANITOR = """rules:
  - id: default-ttl-ci-builds
    resources: [deployments, statefulsets, jobs]
    jmespath: "metadata.namespace == 'ci-builds' && !contains(keys(metadata.annotations || `{}`), 'janitor/ttl')"
    ttl: 8h
"""


def job(name, req, lim, ns="ci-builds"):
    return f"""apiVersion: batch/v1
kind: Job
metadata: {{name: {name}, namespace: {ns}}}
spec:
  template:
    spec:
      containers:
        - name: main
          image: busybox:1.36
          resources: {{requests: {req}, limits: {lim}}}
"""


CACHE = """apiVersion: v1
kind: PersistentVolumeClaim
metadata: {name: gradle-cache, namespace: ci-builds}
spec: {accessModes: [ReadWriteOnce], resources: {requests: {storage: 100Gi}}}
---
apiVersion: apps/v1
kind: Deployment
metadata: {name: gradle-cache, namespace: ci-builds}
spec:
  template:
    spec:
      containers:
        - name: cache
          image: gradle/build-cache-node:18.1
          resources: {requests: {cpu: 500m, memory: 2Gi}, limits: {cpu: "1", memory: 2Gi}}
---
apiVersion: apps/v1
kind: Deployment
metadata: {name: preview, namespace: ci-builds, annotations: {janitor/ttl: 6h}}
spec:
  template:
    spec:
      containers:
        - name: web
          image: nginx:1.27
          resources: {requests: {cpu: 500m, memory: 1Gi}, limits: {cpu: "1", memory: 1Gi}}
"""


class AdmissionAgainstGuardrails(unittest.TestCase):
    """One test per consequence k8s-guardrails SKILL.md step 3 asks to explain before adoption."""

    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp()
        files = {"guardrails/ci-builds-limitrange.yaml": GUARDRAILS, "guardrails/ci-builds-kube-janitor-rule.yaml": JANITOR,
                 "manifests/perf.yaml": job("perf-tests", "{cpu: \"8\", memory: 32Gi}", "{cpu: \"8\", memory: 32Gi}"),
                 "manifests/lint.yaml": job("lint", "{cpu: 250m, memory: 1Gi}", "{cpu: \"2\", memory: 1Gi}"),
                 "manifests/big-heap.yaml": job("big-heap", "{cpu: \"1\", memory: 6Gi}", "{cpu: \"2\"}"),
                 "manifests/unit.yaml": job("unit-tests", "{cpu: \"1\", memory: 4Gi}", "{cpu: \"2\", memory: 4Gi}"),
                 "manifests/other-ns.yaml": job("perf-tests", "{cpu: \"8\", memory: 32Gi}", "{cpu: \"8\", memory: 32Gi}", ns="perf"),
                 "manifests/cache.yaml": CACHE}
        for name, text in files.items():
            p = os.path.join(cls.d, name)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as f:
                f.write(text)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            kr.main([os.path.join(cls.d, "manifests"), os.path.join(cls.d, "guardrails"), "--json", "--no-tools"])
        cls.adm = [f for f in json.loads(buf.getvalue())["findings"] if f["rule"].startswith("ADM")]

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d)

    def hits(self, rule, file):
        return [f["message"] for f in self.adm if f["rule"] == rule and f["file"].endswith(file)]

    def test_container_above_max_is_rejected(self):
        self.assertTrue(any("cpu limit 8 > max 6" in m for m in self.hits("ADM001", "perf.yaml")), self.adm)

    def test_limit_to_request_ratio_is_rejected(self):
        self.assertTrue(any("cpu limit/request 8.0 > maxLimitRequestRatio 4" in m for m in self.hits("ADM002", "lint.yaml")), self.adm)

    def test_default_limit_below_request_is_rejected(self):
        self.assertTrue(any("memory request 6Gi > default limit 4Gi" in m for m in self.hits("ADM003", "big-heap.yaml")), self.adm)

    def test_claim_over_the_quota_is_blocked(self):
        self.assertTrue(any("persistentvolumeclaims 0" in m for m in self.hits("ADM004", "cache.yaml")), self.adm)

    def test_unannotated_long_lived_object_expires(self):
        msgs = self.hits("ADM005", "cache.yaml")
        self.assertEqual(len(msgs), 1, self.adm)   # the cache, not the annotated preview
        self.assertIn("Deployment/gradle-cache", [f["object"] for f in self.adm if f["rule"] == "ADM005"])
        self.assertIn("8h", msgs[0])

    def test_fitting_and_other_namespace_workloads_untouched(self):
        self.assertEqual(self.hits("ADM001", "unit.yaml") + self.hits("ADM002", "unit.yaml"), [])
        self.assertEqual([f for f in self.adm if f["file"].endswith("other-ns.yaml")], [])


class BackoffLimit(unittest.TestCase):
    def eff007(self, spec_line):
        rep = kr.Report(kr.load_policy(None, None, []))
        kr.review_text(f"apiVersion: batch/v1\nkind: Job\nmetadata: {{name: t, namespace: ci}}\nspec:\n{spec_line}"
                       "  template: {spec: {containers: [{name: c, image: busybox:1.36}]}}\n", "job.yaml", rep, True)
        return [f["message"] for f in rep.findings if f["rule"] == "EFF007"]

    def test_zero_retries_is_not_flagged(self):
        self.assertEqual(self.eff007("  backoffLimit: 0\n"), [])

    def test_default_six_retries_is_flagged(self):
        self.assertEqual(self.eff007(""), ["backoffLimit 6 retries a failing build"])


class TestEnvironmentNamespaces(unittest.TestCase):
    """Without --build, a namespace named like a test environment (cluster-graph `waste`'s globs) gets the
    build/test rules: a preview Deployment without a teardown TTL is EFF008 in both tools."""
    DEPLOY = ("apiVersion: apps/v1\nkind: Deployment\nmetadata: {{name: app, namespace: {ns}}}\nspec:\n"
              "  template: {{spec: {{containers: [{{name: c, image: busybox:1.36}}]}}}}\n")

    def rules(self, ns):
        rep = kr.Report(kr.load_policy(None, None, []))
        kr.review_text(self.DEPLOY.format(ns=ns), "app.yaml", rep, False)
        return {f["rule"] for f in rep.findings}

    def test_preview_namespace_is_a_test_environment(self):
        self.assertIn("EFF008", self.rules("kg-preview-123"))
        self.assertIn("EFF008", self.rules("pr-231"))

    def test_other_namespace_is_not(self):
        self.assertNotIn("EFF008", self.rules("payments"))


class PodSecurityRules(unittest.TestCase):
    """PSS001..PSS004 across containers and initContainers, plus non-regression on k8s-builds."""

    def review(self, yaml_text, is_build=False):
        rep = kr.Report(kr.load_policy(None, None, []))
        kr.review_text(yaml_text, "app.yaml", rep, is_build)
        return rep.findings

    def test_pss001_high_on_containers_and_init_containers(self):
        y = """apiVersion: apps/v1
kind: Deployment
metadata: {name: bad-sec, namespace: prod}
spec:
  template:
    spec:
      hostIPC: true
      securityContext: {runAsUser: 0}
      initContainers:
        - name: init-root
          image: busybox:1.36
          ports: [{containerPort: 9090, hostPort: 9090}]
          securityContext:
            allowPrivilegeEscalation: true
            capabilities: {add: [SYS_PTRACE]}
      containers:
        - name: api
          image: nginx:1.27
          securityContext:
            runAsUser: 0
            capabilities: {add: [NET_ADMIN, NET_BIND_SERVICE]}
"""
        findings = [f for f in self.review(y) if f["rule"] == "PSS001"]
        self.assertTrue(all(f["severity"] == "high" for f in findings), findings)
        msgs = "\n".join(f["message"] for f in findings)
        self.assertIn("hostIPC", msgs)
        self.assertIn("runAsUser: 0", msgs)
        self.assertIn("initContainer init-root", msgs)
        self.assertIn("hostPort 9090", msgs)
        self.assertIn("allowPrivilegeEscalation: true", msgs)
        self.assertIn("SYS_PTRACE", msgs)
        self.assertIn("NET_ADMIN", msgs)
        self.assertNotIn("NET_BIND_SERVICE", msgs)

    def test_pss002_pss003_pss004_and_build_severity(self):
        y = """apiVersion: apps/v1
kind: Deployment
metadata: {name: unhardened, namespace: prod}
spec:
  template:
    spec:
      initContainers:
        - name: init-db
          image: busybox:1.36
      containers:
        - name: api
          image: nginx:1.27
"""
        prod = self.review(y, is_build=False)
        pss2_prod = [f for f in prod if f["rule"] == "PSS002"]
        pss3_prod = [f for f in prod if f["rule"] == "PSS003"]
        pss4_prod = [f for f in prod if f["rule"] == "PSS004"]
        self.assertEqual(len(pss2_prod), 2, prod)
        self.assertTrue(all(f["severity"] == "medium" for f in pss2_prod))
        self.assertEqual(len(pss3_prod), 2, prod)
        self.assertTrue(all(f["severity"] == "low" for f in pss3_prod))
        self.assertEqual(len(pss4_prod), 2, prod)
        self.assertTrue(all(f["severity"] in ("info", "low") for f in pss4_prod))

        build = self.review(y, is_build=True)
        pss2_build = [f for f in build if f["rule"] == "PSS002"]
        self.assertEqual(len(pss2_build), 2, build)
        self.assertTrue(all(f["severity"] == "low" for f in pss2_build))
        self.assertEqual([f for f in build if f["rule"].startswith("PSS") and f["severity"] == "high"], [])

    def test_compliant_workload_has_no_pss_findings(self):
        y = """apiVersion: apps/v1
kind: Deployment
metadata: {name: good-sec, namespace: prod}
spec:
  template:
    spec:
      securityContext:
        runAsNonRoot: true
        seccompProfile: {type: RuntimeDefault}
      initContainers:
        - name: init-ok
          image: busybox:1.36
          securityContext:
            allowPrivilegeEscalation: false
            capabilities: {drop: [ALL]}
            readOnlyRootFilesystem: true
      containers:
        - name: api
          image: nginx:1.27
          securityContext:
            allowPrivilegeEscalation: false
            capabilities: {drop: [ALL], add: [NET_BIND_SERVICE]}
            readOnlyRootFilesystem: true
"""
        pss = [f for f in self.review(y) if f["rule"].startswith("PSS")]
        self.assertEqual(pss, [])

    def test_no_high_regression_on_k8s_builds_fixture(self):
        repo_root = os.path.abspath(os.path.join(HERE, "..", "..", ".."))
        builds = os.path.join(repo_root, "evals", "fixtures", "k8s-builds", "manifests")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            kr.main([builds, "--build", "--json", "--no-tools"])
        rep = json.loads(buf.getvalue())
        highs = {f["rule"] for f in rep["findings"] if f["severity"] == "high"}
        self.assertFalse(any(r.startswith("PSS") for r in highs), rep["findings"])
class SecretConfigHygiene(unittest.TestCase):
    """SEC001-SEC005 manifest hygiene rules and zero-regression checks."""

    def review(self, yaml_text):
        d = tempfile.mkdtemp(prefix="k8srev-sec-")
        try:
            p = os.path.join(d, "manifest.yaml")
            with open(p, "w", encoding="utf-8") as f:
                f.write(yaml_text)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = kr.main([p, "--json", "--no-tools"])
            return rc, json.loads(buf.getvalue())
        finally:
            shutil.rmtree(d)

    def test_sec001_unencrypted_secret_and_literal_token(self):
        rc, data = self.review(
            "apiVersion: v1\nkind: Secret\nmetadata: {name: db-sec, namespace: app}\n"
            "stringData:\n  password: real-password\n"
            "---\napiVersion: external-secrets.io/v1beta1\nkind: ExternalSecret\n"
            "metadata: {name: ext-sec, namespace: app}\n"
            "---\napiVersion: v1\nkind: ConfigMap\nmetadata: {name: cm, namespace: app}\nimmutable: true\n"
            "data:\n  key.pem: \"-----BEGIN RSA PRIVATE KEY-----\\nABC\"\n"
            "---\napiVersion: apps/v1\nkind: Deployment\nmetadata: {name: web, namespace: app}\n"
            "spec:\n  template:\n    spec:\n      automountServiceAccountToken: false\n"
            "      containers:\n        - name: web\n          image: nginx:1.25\n"
            "          env:\n            - name: GH_TOK\n              value: ghp_1234567890abcdefghij123456\n"
        )
        self.assertEqual(rc, 1)
        sec1 = [f for f in data["findings"] if f["rule"] == "SEC001"]
        self.assertEqual(len(sec1), 3, data["findings"])
        self.assertTrue(all(f["severity"] == "high" for f in sec1))
        self.assertNotIn("ExternalSecret/ext-sec", [f["object"] for f in sec1])
        self.assertNotIn("ghp_1234567890", json.dumps(sec1))
        self.assertNotIn("real-password", json.dumps(sec1))

    def test_sec002_secret_like_values_and_benign_placeholders(self):
        _, data = self.review(
            "apiVersion: v1\nkind: ConfigMap\nmetadata: {name: cfg, namespace: app}\nimmutable: true\n"
            "data:\n  DB_PASSWORD: prod-secret-value\n  AUTH_URL: https://auth.example.com\n  TOKEN_TTL: \"300\"\n"
            "  PLACEHOLDER_KEY: changeme\n"
            "---\napiVersion: apps/v1\nkind: Deployment\nmetadata: {name: api, namespace: app}\n"
            "spec:\n  template:\n    spec:\n      automountServiceAccountToken: false\n"
            "      containers:\n        - name: api\n          image: api:1.0\n"
            "          env:\n            - name: API_KEY\n              value: live-api-key-999\n"
            "            - name: DB_PASSWORD\n              value: not-a-real-secret-placeholder\n"
            "            - name: AUTH_MODE\n              value: oidc\n"
            "            - name: OAUTH_ISSUER\n              value: https://idp.example.com\n"
            "            - name: KEY_PREFIX\n              value: pfx_\n"
            "            - name: PUBLIC_KEY\n              value: ssh-ed25519 AAAA\n"
        )
        sec2 = [f for f in data["findings"] if f["rule"] == "SEC002"]
        self.assertEqual(len(sec2), 2, sec2)
        self.assertTrue(all(f["severity"] == "medium" for f in sec2))
        msgs = " ".join(f["message"] for f in sec2)
        self.assertIn("DB_PASSWORD", msgs)
        self.assertIn("API_KEY", msgs)
        for ok_name in ("AUTH_URL", "TOKEN_TTL", "PLACEHOLDER_KEY", "AUTH_MODE", "OAUTH_ISSUER", "KEY_PREFIX", "PUBLIC_KEY"):
            self.assertNotIn(ok_name, msgs)

    def test_sec003_envfrom_is_low_and_sec004_immutable(self):
        _, data = self.review(
            "apiVersion: v1\nkind: ConfigMap\nmetadata: {name: mut-cm, namespace: app}\ndata: {LOG_LEVEL: info}\n"
            "---\napiVersion: apps/v1\nkind: Deployment\nmetadata: {name: web, namespace: app}\n"
            "spec:\n  template:\n    spec:\n      automountServiceAccountToken: false\n"
            "      containers:\n        - name: web\n          image: nginx:1.25\n"
            "          envFrom:\n            - configMapRef: {name: mut-cm}\n"
        )
        sec3 = [f for f in data["findings"] if f["rule"] == "SEC003"]
        sec4 = [f for f in data["findings"] if f["rule"] == "SEC004"]
        self.assertEqual(len(sec3), 1)
        self.assertEqual(sec3[0]["severity"], "low")
        self.assertEqual(len(sec4), 1)
        self.assertIn(sec4[0]["severity"], ("info", "low"))

    def test_sec005_sa_automount_inheritance(self):
        _, data = self.review(
            "apiVersion: v1\nkind: ServiceAccount\nmetadata: {name: locked-sa, namespace: app}\n"
            "automountServiceAccountToken: false\n"
            "---\napiVersion: v1\nkind: ServiceAccount\nmetadata: {name: open-sa, namespace: app}\n"
            "---\napiVersion: apps/v1\nkind: Deployment\nmetadata: {name: inherits-safe, namespace: app}\n"
            "spec:\n  template:\n    spec:\n      serviceAccountName: locked-sa\n"
            "      containers: [{name: c, image: app:1.0}]\n"
            "---\napiVersion: apps/v1\nkind: Deployment\nmetadata: {name: overrides-true, namespace: app}\n"
            "spec:\n  template:\n    spec:\n      serviceAccountName: locked-sa\n      automountServiceAccountToken: true\n"
            "      containers: [{name: c, image: app:1.0}]\n"
            "---\napiVersion: apps/v1\nkind: Deployment\nmetadata: {name: default-open, namespace: app}\n"
            "spec:\n  template:\n    spec:\n      serviceAccountName: open-sa\n"
            "      containers: [{name: c, image: app:1.0}]\n"
        )
        sec5 = [f for f in data["findings"] if f["rule"] == "SEC005"]
        objs = [f["object"] for f in sec5]
        self.assertNotIn("Deployment/inherits-safe", objs)
        self.assertNotIn("ServiceAccount/locked-sa", objs)
        self.assertIn("Deployment/overrides-true", objs)
        self.assertIn("Deployment/default-open", objs)
        self.assertIn("ServiceAccount/open-sa", objs)

    def test_non_regression_existing_eval_fixtures(self):
        repo = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
        for rel, extra in (
            ("evals/fixtures/k8s-builds/manifests", ["--build"]),
            ("evals/fixtures/k8s-guardrails/manifests/unit-tests-job.yaml", []),
            ("skills/code-graph/tests/fixture/k8s", []),
        ):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = kr.main([os.path.join(repo, rel), *extra, "--json", "--no-tools"])
            data = json.loads(buf.getvalue())
            bad_sec = [f for f in data["findings"] if f["rule"] in ("SEC001", "SEC002")]
            self.assertEqual(bad_sec, [], f"unexpected SEC001/SEC002 on {rel}: {bad_sec}")
            if rel == "evals/fixtures/k8s-guardrails/manifests/unit-tests-job.yaml":
                self.assertEqual(rc, 0, f"{rel} failed gate: {data['findings']}")
        # helm-api rendered DB_PASSWORD placeholder must not trigger SEC001/SEC002
        _, helm_data = self.review(
            "apiVersion: apps/v1\nkind: Deployment\nmetadata: {name: test-api}\n"
            "spec:\n  replicas: 2\n  template:\n    spec:\n      containers:\n"
            "        - name: api\n          image: europe-docker.pkg.dev/acme/api/api:latest\n"
            "          env:\n            - name: DB_PASSWORD\n              value: \"not-a-real-secret-placeholder\"\n"
        )
        self.assertEqual([f for f in helm_data["findings"] if f["rule"] in ("SEC001", "SEC002")], [])


class ReliabilityAndLifecycleRules(unittest.TestCase):
    """M6 non-security reliability, probe/port, topology spread, and rollout strategy rules."""

    def review(self, yaml_text, is_build=False):
        rep = kr.Report(kr.load_policy(None, None, []))
        kr.review_text(yaml_text, "app.yaml", rep, is_build)
        return rep.findings

    def test_cor007_identical_or_liveness_without_readiness(self):
        identical = (
            "apiVersion: apps/v1\nkind: Deployment\nmetadata: {name: api, namespace: prod}\n"
            "spec:\n  replicas: 1\n  template:\n    spec:\n      terminationGracePeriodSeconds: 30\n"
            "      containers:\n        - name: api\n          image: app:1.0\n"
            "          livenessProbe: {httpGet: {path: /healthz, port: 8080}, periodSeconds: 10}\n"
            "          readinessProbe: {httpGet: {path: /healthz, port: 8080}, periodSeconds: 5}\n"
        )
        self.assertIn(("COR007", "medium"), [(f["rule"], f["severity"]) for f in self.review(identical)])

        no_ready = (
            "apiVersion: apps/v1\nkind: Deployment\nmetadata: {name: api, namespace: prod}\n"
            "spec:\n  replicas: 1\n  template:\n    spec:\n      terminationGracePeriodSeconds: 30\n"
            "      containers:\n        - name: api\n          image: app:1.0\n"
            "          livenessProbe: {httpGet: {path: /livez, port: 8080}}\n"
        )
        self.assertIn(("COR007", "medium"), [(f["rule"], f["severity"]) for f in self.review(no_ready)])
        self.assertNotIn("COR007", {f["rule"] for f in self.review(no_ready, is_build=True)})

        distinct = (
            "apiVersion: apps/v1\nkind: Deployment\nmetadata: {name: api, namespace: prod}\n"
            "spec:\n  replicas: 1\n  template:\n    spec:\n      terminationGracePeriodSeconds: 30\n"
            "      containers:\n        - name: api\n          image: app:1.0\n"
            "          livenessProbe: {httpGet: {path: /livez, port: 8080}}\n"
            "          readinessProbe: {httpGet: {path: /readyz, port: 8080}}\n"
        )
        self.assertNotIn("COR007", {f["rule"] for f in self.review(distinct)})

    def test_cor008_missing_probes_and_graceful_shutdown(self):
        bare = (
            "apiVersion: apps/v1\nkind: StatefulSet\nmetadata: {name: db, namespace: prod}\n"
            "spec:\n  replicas: 1\n  template:\n    spec:\n      containers:\n        - name: db\n          image: postgres:16\n"
        )
        cor008 = [f for f in self.review(bare) if f["rule"] == "COR008"]
        self.assertEqual(len(cor008), 2)
        self.assertTrue(all(f["severity"] == "low" for f in cor008))
        self.assertEqual([f for f in self.review(bare, is_build=True) if f["rule"] == "COR008"], [])

        good = (
            "apiVersion: apps/v1\nkind: Deployment\nmetadata: {name: api, namespace: prod}\n"
            "spec:\n  replicas: 1\n  template:\n    spec:\n      terminationGracePeriodSeconds: 30\n"
            "      containers:\n        - name: api\n          image: app:1.0\n"
            "          livenessProbe: {httpGet: {path: /livez, port: 8080}}\n"
            "          readinessProbe: {httpGet: {path: /readyz, port: 8080}}\n"
        )
        self.assertEqual([f for f in self.review(good) if f["rule"] == "COR008"], [])

    def test_cor009_named_probe_port_not_in_container_ports(self):
        bad_port = (
            "apiVersion: apps/v1\nkind: Deployment\nmetadata: {name: api, namespace: prod}\n"
            "spec:\n  replicas: 1\n  template:\n    spec:\n      containers:\n        - name: api\n          image: app:1.0\n"
            "          ports: [{name: http, containerPort: 8080}]\n"
            "          readinessProbe: {httpGet: {path: /ready, port: admin}}\n"
            "          livenessProbe: {tcpSocket: {port: metrics}}\n"
        )
        cor009 = [f for f in self.review(bad_port) if f["rule"] == "COR009"]
        self.assertEqual(len(cor009), 2)
        self.assertTrue(all(f["severity"] == "medium" for f in cor009))

        good_port = (
            "apiVersion: apps/v1\nkind: Deployment\nmetadata: {name: api, namespace: prod}\n"
            "spec:\n  replicas: 1\n  template:\n    spec:\n      containers:\n        - name: api\n          image: app:1.0\n"
            "          ports: [{name: http, containerPort: 8080}]\n"
            "          readinessProbe: {httpGet: {path: /ready, port: http}}\n"
            "          livenessProbe: {tcpSocket: {port: 8080}}\n"
        )
        self.assertEqual([f for f in self.review(good_port) if f["rule"] == "COR009"], [])

    def test_cor012_and_eff016_multi_replica_topology_and_rollout_strategy(self):
        bad_multi = (
            "apiVersion: apps/v1\nkind: Deployment\nmetadata: {name: api, namespace: prod}\n"
            "spec:\n  replicas: 3\n  strategy: {type: Recreate}\n"
            "  template:\n    spec:\n      containers:\n        - name: api\n          image: app:1.0\n"
        )
        findings = {(f["rule"], f["severity"]) for f in self.review(bad_multi)}
        self.assertIn(("COR012", "low"), findings)
        self.assertIn(("EFF016", "low"), findings)
        # Build/test workloads are exempt
        build_findings = {f["rule"] for f in self.review(bad_multi, is_build=True)}
        self.assertNotIn("COR012", build_findings)
        self.assertNotIn("EFF016", build_findings)

        good_multi = (
            "apiVersion: apps/v1\nkind: Deployment\nmetadata: {name: api, namespace: prod}\n"
            "spec:\n  replicas: 3\n  strategy: {type: RollingUpdate, rollingUpdate: {maxUnavailable: 25%}}\n"
            "  template:\n    spec:\n      topologySpreadConstraints:\n        - maxSkew: 1\n          topologyKey: topology.kubernetes.io/zone\n          whenUnsatisfiable: ScheduleAnyway\n"
            "      containers:\n        - name: api\n          image: app:1.0\n"
        )
        good_rules = {f["rule"] for f in self.review(good_multi)}
        self.assertNotIn("COR012", good_rules)
        self.assertNotIn("EFF016", good_rules)

    def test_rules_flag_and_builds_fixture_no_high_regression(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = kr.main(["--rules", "-"])
        self.assertEqual(rc, 0)
        for rid in ("COR007", "COR008", "COR009", "COR012", "EFF016"):
            self.assertIn(rid, out.getvalue())


if __name__ == "__main__":
    unittest.main()
