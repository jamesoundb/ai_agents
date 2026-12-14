#!/usr/bin/env python3
"""Regression tests for kubegraph.py against tests/fixture/ (a sanitized snapshot of a minikube cluster with
the failures planted by faults.yaml + testenvs.yaml). One test per troubleshooting case; the snapshot is
built into a temp dir, never into ~/.cache. Stdlib only:  python3 tests/test_kubegraph.py
"""
import base64
import contextlib
import copy
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import kubegraph as kg  # noqa: E402

FIXTURE = os.path.join(HERE, "fixture")


def run(*argv):
    """Run the CLI in-process; returns (exit code, stdout)."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
        try:
            rc = kg.main(list(argv))
        except SystemExit as e:
            rc = e.code
    return rc, buf.getvalue()


class Fixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="kubegraph-test-")
        cls.db = os.path.join(cls.tmp, "fixture.db")
        rc, out = run("snapshot", "--from", FIXTURE, "--db", cls.db)
        assert rc == 0, out
        cls.g = kg.Graph(cls.db)

    @classmethod
    def tearDownClass(cls):
        cls.g.db.close()
        shutil.rmtree(cls.tmp)

    def q(self, *argv):
        rc, out = run(*argv, "--db", self.db, "--no-refresh")
        self.assertEqual(rc, 0, out)
        return out

    def health(self, oid):
        return self.g.h(oid)[:2]

    # ---- healthy control: never reported
    def test_healthy_control_not_reported(self):
        self.assertEqual(self.health("Deployment/kg-faults/ok-web"), ("ok", "Ready"))
        self.assertEqual(self.health("Service/kg-faults/ok-web")[0], "ok")
        out = self.q("health")
        self.assertNotIn("ok-web ", out)
        system = out.split("\nkube-system\n")[1].split("\n\n")[0] if "\nkube-system\n" in out else ""
        fails = [l for l in system.splitlines() if "FAIL" in l]
        self.assertTrue(all("NodeLost" in l for l in fails), fails)   # only pods stranded on the stopped node
        self.assertNotIn("etcd", system)   # restarts of long-lived instances (node reboot) are not reported

    # ---- pod failure classes
    def test_crashloop(self):
        pod = self.g.resolve("crashy", "kg-faults") and [i for i in self.g.nodes if i.startswith("Pod/kg-faults/crashy-")][0]
        self.assertEqual(self.health(pod), ("fail", "CrashLoopBackOff"))
        self.assertEqual(self.health("Service/kg-faults/crashy"), ("fail", "NoReadyEndpoints"))
        out = self.q("why", "svc/crashy")
        self.assertIn(f"cause: {pod} CrashLoopBackOff", out)
        self.assertIn("advice: the container exits right after start", out)

    def test_image_pull(self):
        pod = [i for i in self.g.nodes if i.startswith("Pod/kg-faults/badimage-")][0]
        self.assertIn(self.health(pod)[1], ("ImagePullBackOff", "ErrImagePull"))
        self.assertIn("registry.invalid/team/api:1.0", self.g.h(pod)[2])

    def test_unschedulable(self):
        pod = [i for i in self.g.nodes if i.startswith("Pod/kg-faults/toobig-")][0]
        self.assertEqual(self.health(pod), ("fail", "Unschedulable"))
        self.assertIn("Insufficient cpu", self.g.h(pod)[2])

    def test_missing_configmap(self):
        self.assertEqual(self.health("ConfigMap/kg-faults/app-settings"), ("fail", "missing"))
        out = self.q("why", "deploy/missing-config")
        self.assertIn("cause: ConfigMap/kg-faults/app-settings missing", out)
        self.assertIn("env LOG_LEVEL key log_level", out)

    def test_missing_key(self):
        self.assertEqual(self.health("ConfigMap/kg-faults/web-cfg"), ("fail", "missing key"))
        self.assertIn("feature_flags", self.g.h("ConfigMap/kg-faults/web-cfg")[2])
        out = self.q("why", "deploy/missing-key")
        self.assertIn("cause: ConfigMap/kg-faults/web-cfg missing key", out)

    def test_memory_kill(self):
        # the docker runtime on minikube records this kill as OOMKilled on some restarts and as exit 137
        # "Error" on others; both must name the memory limit
        pod = [i for i in self.g.nodes if i.startswith("Pod/kg-faults/oomer-")][0]
        h, r, s = self.g.h(pod)
        self.assertEqual(h, "fail")
        self.assertIn(r, ("OOMKilled", "Killed"))
        self.assertIn("memory limit 16Mi", s)

    def oomer_with(self, reason):
        o = json.loads(sqlite3.connect(self.db).execute(
            "SELECT raw FROM nodes WHERE id LIKE 'Pod/kg-faults/oomer-%'").fetchone()[0])
        cs = o["status"]["containerStatuses"][0]
        cs["lastState"] = {"terminated": {"reason": reason, "exitCode": 137}}
        cs["state"] = {"waiting": {"reason": "CrashLoopBackOff"}}
        return kg.pod_health(o, kg.ts(o["metadata"]["creationTimestamp"]) + 600)

    def test_oomkilled_recorded(self):
        h, r, s = self.oomer_with("OOMKilled")
        self.assertEqual((h, r), ("fail", "OOMKilled"))
        self.assertIn("memory limit 16Mi", s)

    def test_sigkill_without_oom_record(self):
        h, r, s = self.oomer_with("Error")
        self.assertEqual((h, r), ("fail", "Killed"))
        self.assertIn("137 = SIGKILL: out of memory, memory limit 16Mi", s)

    def test_probe_failing(self):
        pod = [i for i in self.g.nodes if i.startswith("Pod/kg-faults/unready-")][0]
        self.assertEqual(self.health(pod), ("fail", "ProbeFailing"))
        self.assertEqual(self.health("Service/kg-faults/unready"), ("fail", "NoReadyEndpoints"))
        out = self.q("why", "deploy/unready")
        self.assertIn("selects its pods: FAIL Service/kg-faults/unready", out)

    def test_selector_matches_nothing(self):
        self.assertEqual(self.health("Service/kg-faults/web-typo"), ("fail", "NoPods"))
        out = self.q("why", "svc/web-typo")
        first = out.split("closest pod labels")[1].splitlines()[1]
        self.assertIn("Deployment/kg-faults/ok-web", first)   # nearest label value ranked first

    def test_pvc_chain_to_missing_storageclass(self):
        self.assertEqual(self.health("PersistentVolumeClaim/kg-faults/data-pending"), ("fail", "ProvisioningFailed"))
        out = self.q("why", "deploy/uses-pvc")
        self.assertIn("cause: StorageClass/does-not-exist missing", out)

    def test_immutable_fix_notes(self):
        # Live run 2026-11-26: the agent changed storageClassName on the Pending claim without saying the API
        # server rejects that on the existing claim; a client dry-run passed it.
        out = self.q("why", "deploy/uses-pvc", "--no-logs")
        imm = [l for l in out.splitlines() if l.startswith("immutable: ")]
        self.assertEqual(len(imm), 1, out)
        self.assertIn("does not apply over PersistentVolumeClaim/kg-faults/data-pending", imm[0])
        self.assertIn("An operator deletes the claim (Pending, never bound: no data lost)", imm[0])
        self.assertIn("creating StorageClass/does-not-exist instead needs no recreate", imm[0])
        self.assertIn("--dry-run=server", imm[0])
        # A standalone Job's pod template is immutable too: the fix for its failing pod
        out = self.q("why", "job/migrate-db", "--no-logs")
        self.assertIn("immutable: a Job's pod template is fixed at creation", out)
        self.assertIn("does not apply over Job/kg-faults/migrate-db", out)
        # A Deployment's pod template and a missing ConfigMap need no recreate
        out = self.q("why", "deploy/crashy", "deploy/missing-config", "--no-logs")
        self.assertNotIn("immutable:", out)

    def test_job_backoff(self):
        self.assertEqual(self.health("Job/kg-faults/migrate-db"), ("fail", "BackoffLimitExceeded"))

    def test_hpa(self):
        self.assertEqual(self.health("HorizontalPodAutoscaler/kg-faults/no-requests"), ("fail", "FailedGetResourceMetric"))
        out = self.q("why", "hpa/orphan-hpa")
        self.assertIn("cause: Deployment/kg-faults/renamed-away missing", out)

    def test_ingress_backend_missing(self):
        self.assertEqual(self.health("Ingress/kg-faults/shop"), ("fail", "BackendUnavailable"))
        self.assertEqual(self.health("Service/kg-faults/shop-frontend"), ("fail", "missing"))

    def test_quota(self):
        self.assertEqual(self.health("Deployment/kg-quota/quota-hit"), ("fail", "ReplicaFailure"))
        self.assertEqual(self.health("ResourceQuota/kg-quota/pods"), ("warn", "QuotaExhausted"))

    # ---- cluster-scoped components
    def test_apiservice_unavailable(self):
        self.assertEqual(self.health("APIService/v1beta1.broken.kg.example.com"), ("fail", "ServiceNotFound"))
        out = self.q("health")
        self.assertLess(out.index("(cluster-scoped)"), out.index("\nkg-faults"))   # cluster-wide causes first

    def test_webhook_without_backend(self):
        h, r, s = self.g.h("ValidatingWebhookConfiguration/kg-policy")
        self.assertEqual((h, r), ("fail", "WebhookUnavailable"))
        self.assertIn("blocks admission", s)

    def test_released_pv(self):
        self.assertEqual(self.health("PersistentVolume/kg-retained"), ("warn", "Released"))

    def test_custom_resources(self):
        self.assertEqual(self.health("TestEnv/kg-faults/te-broken"), ("fail", "Ready=False ProvisionFailed"))
        self.assertEqual(self.health("TestEnv/kg-faults/te-ok")[0], "ok")
        self.assertEqual(self.g.resolve("te/te-broken"), "TestEnv/kg-faults/te-broken")   # CRD short name
        out = self.q("crds")
        self.assertIn("TestEnv (kg.example.com, Namespaced): 2 instances, 1 unhealthy", out)
        self.assertIn("uses -    Secret/kg-faults/db-credentials", self.q("why", "te/te-broken"))  # spec.secretName

    def test_unavailable_api_group_reported(self):
        self.assertIn("broken.kg.example.com/v1beta1", " ".join(self.g.meta["errors"]))

    # ---- graph questions
    def test_used_by(self):
        out = self.q("used-by", "cm/web-cfg")
        self.assertIn("Deployment/kg-faults/ok-web", out)
        self.assertIn("Deployment/kg-faults/missing-key", out)
        self.assertIn("Ingress/kg-faults/shop", self.q("used-by", "svc/ok-web"))

    def test_options_before_the_command(self):
        rc, out = run("--db", self.db, "--no-refresh", "why", "deploy/uses-pvc")
        self.assertEqual(rc, 0, out)
        self.assertIn("cause: StorageClass/does-not-exist missing", out)

    def test_resolve(self):
        self.assertEqual(self.g.resolve("deploy/crashy"), "Deployment/kg-faults/crashy")
        self.assertEqual(self.g.resolve("crashy"), "Deployment/kg-faults/crashy")   # workload wins a bare name
        with self.assertRaises(kg.QueryError):
            self.g.resolve("svc/nope")

    def test_health_groups_under_root(self):
        out = self.q("health", "-n", "kg-faults")
        block = out.split("FAIL Deployment/kg-faults/crashy")[1].split("\n  FAIL")[0]
        self.assertIn("└ FAIL Pod/kg-faults/crashy-", block)
        self.assertNotIn("FAIL ReplicaSet/", block)   # intermediate owners mirror the root: hidden

    # ---- rollout, candidates, manifests, webhooks, waste, reach
    def test_rollout_stuck(self):
        h, r, s = self.g.h("Deployment/kg-faults/checkout")
        self.assertEqual((h, r), ("fail", "RolloutStuck"))
        self.assertRegex(s, r"revision \d+ 0/1 ready, its pods (ImagePullBackOff|ErrImagePull|NodeLost); revision \d+ still serving 2 pods")

    def test_reboot_restart_is_not_the_cause(self):
        # the unready pod's previous instance ran ~4h and died with the node: still a readiness problem
        pod = [i for i in self.g.nodes if i.startswith("Pod/kg-faults/unready-")][0]
        self.assertEqual(self.health(pod), ("fail", "ProbeFailing"))

    def test_missing_candidates(self):
        out = self.q("why", "deploy/uses-pvc", "deploy/missing-config", "deploy/missing-key", "--no-logs")
        self.assertIn("no StorageClass named does-not-exist in any namespace; existing: StorageClass/standard (default)", out)
        self.assertIn("no ConfigMap named app-settings in any namespace; existing: ConfigMap/kg-faults/web-cfg", out)
        self.assertNotIn("kube-root-ca.crt", out)
        self.assertIn("keys present: index.html, mode", out)

    def test_manifest_locations(self):
        repo = os.path.join(self.tmp, "repo")
        os.makedirs(os.path.join(repo, "k8s"), exist_ok=True)
        shutil.copy(os.path.join(HERE, "faults.yaml"), os.path.join(repo, "k8s", "app.yaml"))
        out = self.q("why", "deploy/missing-config", "--repo", repo, "--no-logs")
        self.assertIn("defined at k8s/app.yaml:103", out)                         # block metadata
        self.assertIn("ConfigMap/kg-faults/app-settings not defined in this repository", out)
        out = self.q("why", "ingress/shop", "--repo", repo, "--no-logs")
        self.assertIn("Ingress/kg-faults/shop defined at k8s/app.yaml:", out)       # flow metadata
        self.assertNotIn("defined at", self.q("why", "deploy/crashy", "--no-repo", "--no-logs"))

    def test_manifest_locations_outside_a_checkout(self):
        # A workspace that is not a git checkout is searched as the repository, without --repo ...
        ws = os.path.join(self.tmp, "workspace")
        os.makedirs(os.path.join(ws, "k8s"), exist_ok=True)
        shutil.copy(os.path.join(HERE, "faults.yaml"), os.path.join(ws, "k8s", "app.yaml"))
        cwd, home = os.getcwd(), os.environ.get("HOME")
        try:
            os.chdir(ws)
            self.assertIn("defined at k8s/app.yaml:103", self.q("why", "deploy/missing-config", "--no-logs"))
            # ... but a home directory never is
            os.environ["HOME"] = ws
            self.assertNotIn("defined at", self.q("why", "deploy/missing-config", "--no-logs"))
        finally:
            os.chdir(cwd)
            if home is None:
                os.environ.pop("HOME", None)
            else:
                os.environ["HOME"] = home

    def test_webhook_scope(self):
        out = self.q("show", "ValidatingWebhookConfiguration/kg-policy")
        self.assertIn("CREATE/UPDATE deployments; failurePolicy Fail; matches no namespace now", out)

    def test_waste(self):
        out = self.q("waste", "--min-age", "0")
        self.assertIn("Deployment/kg-faults/crashy  1 pod(s) CrashLoopBackOff", out)          # held requests
        self.assertIn("Deployment/kg-preview-123/preview-app  2 pod(s) request cpu 1.00", out)  # over-requested
        self.assertIn("PersistentVolumeClaim/kg-preview-123/orphan-data  Bound 5Gi, no pod mounts it", out)
        self.assertNotIn("used-data", out)                                                    # mounted: not waste
        self.assertIn("PersistentVolume/kg-retained  Released 1Gi", out)
        self.assertIn("Service/kg-preview-123/preview-lb", out)
        self.assertIn("Job/kg-preview-123/seed-data  Complete, no ttlSecondsAfterFinished", out)
        self.assertNotIn("Job/kg-faults/migrate-db", out)                                     # has a TTL
        self.assertIn("Deployment/kg-preview-123/preview-app  up", out)                       # env without TTL
        self.assertNotIn("preview-ttl", out)                                                  # env with TTL
        self.assertIn("Pod/kg-preview-123/debug-shell  no controller (bare pod), local storage", out)
        self.assertIn("safe-to-evict=false", out)
        self.assertIn("PodDisruptionBudget/kg-preview-123/pinned  allows 0 disruptions", out)

    def test_waste_itemizes_a_small_cluster_in_one_call(self):
        # the fixture holds 12 idle-request rows; a cut list sent every eval run back for --max-rows
        out = self.q("waste", "--min-age", "0")
        self.assertNotIn("more (--max-rows N)", out)

    def test_reach(self):
        out = self.q("reach", "deploy/frontend", "svc/api", "-n", "kg-net")
        self.assertIn("port: Service port 80 -> targetPort http = 8080", out)       # named targetPort resolved
        self.assertIn("allowed by NetworkPolicy/kg-net/api-from-frontend ingress rule 1", out)
        self.assertIn("verdict: allowed", out)
        self.assertIn("no policy-enforcing CNI found", out)
        out = self.q("reach", "deploy/tester", "svc/api", "-n", "kg-net")
        self.assertIn("ingress to destination: DENIED", out)
        self.assertIn("NetworkPolicy/kg-net/default-deny-ingress: no ingress rules (deny all)", out)
        self.assertIn("verdict: denied", out)
        out = self.q("reach", "deploy/api", "svc/db", "-n", "kg-net")
        self.assertIn("egress from source: allowed by NetworkPolicy/kg-net/api-egress", out)
        self.assertIn("ingress to destination: allowed by NetworkPolicy/kg-net/db-from-api", out)   # named port pg
        self.assertIn("dns from source (kube-dns 53/UDP): DENIED", out)
        self.assertIn("podSelector: {matchLabels: {k8s-app: kube-dns}}", out)       # the rule to add
        repo = os.path.join(self.tmp, "netrepo")
        os.makedirs(repo, exist_ok=True)
        shutil.copy(os.path.join(HERE, "faults-2.yaml"), os.path.join(repo, "net.yaml"))
        out = self.q("reach", "deploy/api", "svc/db", "-n", "kg-net", "--repo", repo)
        self.assertIn("NetworkPolicy/kg-net/api-egress defined at net.yaml:", out)
        self.assertNotIn("pod-template-hash", out)

    # ---- Helm releases, GitOps objects, node failure
    def test_helm_release_failed_upgrade(self):
        h, r, s = self.g.h("Release/kg-helm/kg-shop")
        self.assertEqual((h, r), ("fail", "UpgradeFailed"))
        self.assertIn("revision 2 failed", s)
        self.assertIn("last good revision 1", s)
        out = self.q("why", "Release/kg-helm/kg-shop", "--no-logs", "--no-repo")
        self.assertRegex(out, r"cause: Pod/kg-helm/kg-shop-\S+ (ImagePullBackOff|ErrImagePull)")
        self.assertNotIn("(via Service", out)                        # the pod is the release's own descendant
        self.assertEqual(len(out.split("children:")[1].split("depends on:")[0].splitlines()),
                         len(set(out.split("children:")[1].split("depends on:")[0].splitlines())))   # no duplicates

    def test_helm_lock(self):
        # Flux reports Helm's lock: the pending revision is the cause, whatever its age
        self.assertEqual(self.health("Release/kg-helm/kg-cart"), ("fail", "PendingOperation"))
        out = self.q("why", "HelmRelease/kg-helm/cart", "--no-logs", "--no-repo")
        self.assertIn("cause: Release/kg-helm/kg-cart PendingOperation", out)
        self.assertIn("advice: a helm operation was interrupted", out)
        # without a manager: pending under helm's 5-minute timeout warns, past it fails
        rel = {"apiVersion": "helm.sh/v3", "revisions": [[1, "deployed", 1000.0], [2, "pending-upgrade", 2000.0]]}
        self.assertEqual(kg.release_health(rel, 2100.0)[:2], ("warn", "pending-upgrade"))
        self.assertEqual(kg.release_health(rel, 2400.0)[:2], ("fail", "PendingOperation"))

    def test_argo_application(self):
        out = self.q("why", "Application/kg-gitops/shop", "--no-logs", "--no-repo")
        self.assertIn("manages FAIL ConfigMap/kg-helm/kg-shop-flags  missing", out)   # Argo health Missing
        self.assertIn("[argo health Degraded, sync Synced]", out)
        self.assertRegex(out, r"cause: Pod/kg-helm/kg-shop-\S+ (ImagePullBackOff|ErrImagePull)")
        self.assertIn("also: ConfigMap/kg-helm/kg-shop-flags missing", out)

    def test_node_failure(self):
        self.assertEqual(self.health("Node/agents-test-m02"), ("fail", "NodeNotReady"))
        pods = [i for i in self.g.nodes if i.startswith("Pod/kg-faults/on-m02-")]
        self.assertTrue(pods and all(self.health(p) == ("fail", "NodeLost") for p in pods), pods)
        out = self.q("why", "deploy/on-m02", "--no-logs", "--no-repo")
        self.assertIn("cause: Node/agents-test-m02 NodeNotReady", out)
        out = self.q("why", "Node/agents-test-m02", "--no-logs", "--no-repo")
        self.assertNotIn("children:\nused by", out)                 # no empty section header
        self.assertIn("runs-on by FAIL Pod/kg-faults/on-m02-", out)
        self.assertRegex(out, r"taints: .*node.kubernetes.io/unreachable:NoExecute")    # no describe node needed
        self.assertIn("next: the machine and its kubelet", out)
        self.assertRegex(out, r"last heartbeat \d+m ago; Ready=Unknown")

    # ---- secrets never stored
    def test_no_secret_values_stored(self):
        dump = "\n".join(r[0] or "" for r in sqlite3.connect(self.db).execute("SELECT raw FROM nodes"))
        for needle in ("hunter2", "aHVudGVyMg"):
            self.assertNotIn(needle, dump)
        for name in os.listdir(FIXTURE):
            with open(os.path.join(FIXTURE, name)) as f:
                self.assertNotIn("hunter2", f.read(), name)
        sec = json.loads(sqlite3.connect(self.db).execute(
            "SELECT raw FROM nodes WHERE id='Secret/kg-faults/db-credentials'").fetchone()[0])
        self.assertNotIn("data", sec)
        self.assertEqual(sec["dataKeys"], ["password", "username"])


class Units(unittest.TestCase):
    def test_sanitize_secret_and_env(self):
        o = {"kind": "Secret", "metadata": {"name": "s", "managedFields": [1],
                                            "annotations": {kg.LAST_APPLIED: '{"stringData":{"p":"x"}}'}},
             "data": {"p": "eA=="}, "stringData": {"q": "y"}}
        kg.sanitize(o)
        self.assertEqual(o["dataKeys"], ["p", "q"])
        self.assertNotIn("data", o)
        self.assertNotIn("managedFields", o["metadata"])
        self.assertEqual(o["metadata"]["annotations"][kg.LAST_APPLIED], "<dropped>")
        pod = {"kind": "Pod", "spec": {"containers": [{"env": [{"name": "API_TOKEN", "value": "abc"},
                                                              {"name": "MODE", "value": "prod"}]}]},
               "status": {}, "metadata": {}}
        kg.sanitize(pod)
        env = pod["spec"]["containers"][0]["env"]
        self.assertEqual((env[0]["value"], env[1]["value"]), ("<redacted>", "prod"))
        cr = {"kind": "Db", "metadata": {}, "spec": {"password": "pw", "secretName": "keep-me"}}
        kg.sanitize(cr)
        self.assertEqual((cr["spec"]["password"], cr["spec"]["secretName"]), ("<redacted>", "keep-me"))

    def test_read_only_guard(self):
        for args in (["delete", "pod", "x"], ["apply", "-f", "x"], ["config", "use-context", "prod"],
                     ["scale", "deploy/x", "--replicas=0"], ["exec", "x", "--", "sh"]):
            with self.assertRaises(SystemExit, msg=args):
                kg.kubectl(None, args)

    def test_api_resources_columns(self):
        new = ("NAME          SHORTNAMES   APIVERSION   NAMESPACED   KIND        VERBS          CATEGORIES\n"
               "bindings                   v1           true         Binding     [create]\n"
               "pods          po           v1           true         Pod         [get list]     all\n"
               "deployments   deploy       apps/v1      true         Deployment  [get list]     all\n")
        rows = kg.parse_api_resources(new)
        self.assertEqual([(r["name"], r["group"], r["short"]) for r in rows],
                         [("bindings", "", []), ("pods", "", ["po"]), ("deployments", "apps", ["deploy"])])
        old = ("NAME     SHORTNAMES   APIGROUP   NAMESPACED   KIND   VERBS\n"
               "nodes    no                      false        Node   [get list]\n")
        self.assertEqual(kg.parse_api_resources(old)[0]["namespaced"], False)

    def test_quantities(self):
        self.assertAlmostEqual(kg.cpu("250m"), 0.25)
        self.assertAlmostEqual(kg.cpu("1500000n"), 0.0015)
        self.assertEqual(kg.mem("1Gi"), 1024 ** 3)
        self.assertEqual(kg.mem("128M"), 128e6)
        self.assertEqual(kg.pod_requests({"containers": [{"resources": {"limits": {"cpu": "1", "memory": "1Gi"}}}],
                                          "initContainers": [{"resources": {"requests": {"cpu": "2"}}}]}),
                         (2.0, 1024 ** 3))

    def test_node_conditions(self):
        base = json.load(open(os.path.join(FIXTURE, "nodes.json")))["items"][0]
        n = copy.deepcopy(base)
        n["spec"]["unschedulable"] = True
        self.assertEqual(kg.node_health(n)[:2], ("warn", "Cordoned"))
        n = copy.deepcopy(base)
        for c in n["status"]["conditions"]:
            if c["type"] == "Ready":
                c.update(status="Unknown", message="Kubelet stopped posting node status.")
        self.assertEqual(kg.node_health(n)[:2], ("fail", "NodeNotReady"))
        n = copy.deepcopy(base)
        for c in n["status"]["conditions"]:
            if c["type"] == "DiskPressure":
                c["status"] = "True"
        self.assertEqual(kg.node_health(n)[:2], ("fail", "DiskPressure"))

    def test_generic_custom_resource_shapes(self):
        argo = {"status": {"health": {"status": "Degraded", "message": "Deployment api unavailable"},
                           "sync": {"status": "Synced"}}}
        self.assertEqual(kg.generic_health(argo)[:2], ("fail", "health Degraded"))
        lag = {"metadata": {"generation": 4}, "status": {"observedGeneration": 3}}
        self.assertEqual(kg.generic_health(lag)[:2], ("warn", "NotReconciled"))
        self.assertEqual(kg.generic_health({"spec": {}})[0], "-")


class OfflineContext(unittest.TestCase):
    """A saved snapshot is queried by the context it was taken from, which is not a kubeconfig context
    here. Agents given only `cluster-snapshot/` read the engine source to find it (eval 2026-10-12)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="kubegraph-offline-")
        self.saved = kg.DB_DIR, os.environ.get("KUBECONFIG"), getattr(kg, "DB_DIRS", None)
        kg.DB_DIR, kg.DB_DIRS = self.tmp, [self.tmp]
        os.environ["KUBECONFIG"] = os.path.join(self.tmp, "no-kubeconfig")   # no current context

    def tearDown(self):
        kg.DB_DIR, kg.DB_DIRS = self.saved[0], self.saved[2]
        if self.saved[1] is None:
            os.environ.pop("KUBECONFIG", None)
        else:
            os.environ["KUBECONFIG"] = self.saved[1]
        shutil.rmtree(self.tmp)

    def test_snapshot_from_names_the_context_to_query(self):
        rc, out = run("snapshot", "--from", FIXTURE)
        self.assertEqual(rc, 0, out)
        self.assertIn("query it with --context agents-test", out)

    def test_no_context_lists_saved_snapshots(self):
        run("snapshot", "--from", FIXTURE)
        rc, _ = run("health", "-n", "kg-faults")
        self.assertIn("pass --context", str(rc))
        self.assertIn("agents-test", str(rc))

    def test_no_kubectl_lists_saved_snapshots(self):
        # a machine with saved snapshots and no kubectl (CI, offline review) gets the same hint
        run("snapshot", "--from", FIXTURE)
        saved_kubectl, kg.KUBECTL = kg.KUBECTL, "kubegraph-test-no-such-kubectl"
        try:
            rc, _ = run("health", "-n", "kg-faults")
        finally:
            kg.KUBECTL = saved_kubectl
        self.assertIn("pass --context", str(rc))
        self.assertIn("agents-test", str(rc))


class ReadOnlyCache(unittest.TestCase):
    """In a Claude Code sandbox ~/.cache is read-only (`claude plugin eval`, 2026-11-24): `snapshot`
    died on the default ~/.cache/kubegraph and an agent spent five calls finding a writable --db.
    The default falls back to the temp dir; queries resolve the same directory, so no --db is needed."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="kubegraph-rocache-")
        self.home, self.tmpdir = os.path.join(self.tmp, "home"), os.path.join(self.tmp, "tmp")
        os.makedirs(self.home)
        os.makedirs(self.tmpdir)
        # ~/.cache as a plain file: nothing can be created under it, root included (CI runs as root,
        # where a read-only mode would not stop the write).
        open(os.path.join(self.home, ".cache"), "w").close()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def cli(self, *argv, tmpdir=None, cwd=None):
        # A fresh process per call, as each Bash call is: the directory is resolved at import.
        import subprocess
        env = {k: v for k, v in os.environ.items() if k != "KUBEGRAPH_DIR"}
        env.update(HOME=self.home, TMPDIR=tmpdir or self.tmpdir, KUBECONFIG=os.path.join(self.tmp, "none"))
        return subprocess.run([sys.executable, os.path.join(HERE, "..", "scripts", "kubegraph.py"), *argv],
                              capture_output=True, text=True, env=env, cwd=cwd)

    def test_snapshot_and_query_without_db_when_cache_is_read_only(self):
        r = self.cli("snapshot", "--from", FIXTURE)
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        self.assertTrue(os.path.isfile(os.path.join(self.tmpdir, "kubegraph", "agents-test.db")),
                        r.stdout + r.stderr)
        q = self.cli("--context", "agents-test", "--no-refresh", "health", "-n", "kg-faults")
        self.assertEqual(q.returncode, 0, q.stderr[-800:])

    def test_unwritable_tmpdir_falls_back_to_the_working_directory(self):
        # `claude plugin eval` also makes $TMPDIR read-only, and its /tmp is private to each Bash
        # call: a snapshot written to /tmp/kubegraph was gone by the next query (2026-11-24). The
        # working directory is the one place every call sees and keeps.
        bad_tmp = os.path.join(self.tmp, "tmpfile")
        open(bad_tmp, "w").close()                               # a file: nothing goes under it
        ws = os.path.join(self.tmp, "ws")
        os.makedirs(ws)
        r = self.cli("snapshot", "--from", FIXTURE, tmpdir=bad_tmp, cwd=ws)
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        self.assertTrue(os.path.isfile(os.path.join(ws, ".kubegraph", "agents-test.db")), r.stdout + r.stderr)
        q = self.cli("--context", "agents-test", "health", "-n", "kg-faults", tmpdir=bad_tmp, cwd=ws)
        self.assertEqual(q.returncode, 0, q.stderr[-800:])

    def nothing_writable(self):
        """~/.cache, $TMPDIR and ./.kubegraph all unusable: `claude plugin eval` 2026-11-26, where the
        workspace is read-only to Bash too and /tmp is emptied between calls."""
        bad_tmp = os.path.join(self.tmp, "tmpfile")
        open(bad_tmp, "w").close()
        ws = os.path.join(self.tmp, "ws")
        os.makedirs(ws)
        open(os.path.join(ws, ".kubegraph"), "w").close()
        return bad_tmp, ws

    def test_snapshot_with_nothing_writable_says_how_to_ask_in_one_call(self):
        # It died with an OSError traceback in Builder.write; the agent then read the JSON by hand.
        bad_tmp, ws = self.nothing_writable()
        r = self.cli("snapshot", "--from", FIXTURE, tmpdir=bad_tmp, cwd=ws)
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("kubegraph: cannot write the snapshot", r.stderr)
        self.assertIn(f"`why OBJ --from {FIXTURE}`", r.stderr)

    def test_query_from_a_saved_snapshot_in_one_call_writes_nothing(self):
        bad_tmp, ws = self.nothing_writable()
        before = sorted(os.walk(self.tmp))
        q = self.cli("why", "deploy/uses-pvc", "--from", FIXTURE, "--no-logs", tmpdir=bad_tmp, cwd=ws)
        self.assertEqual(q.returncode, 0, q.stderr[-800:])
        self.assertIn("cause: StorageClass/does-not-exist missing", q.stdout)
        self.assertEqual(sorted(os.walk(self.tmp)), before)                  # no database anywhere
        w = self.cli("--from", FIXTURE, "waste", tmpdir=bad_tmp, cwd=ws)    # option before the command too
        self.assertEqual(w.returncode, 0, w.stderr[-800:])
        self.assertIn("disks nothing mounts", w.stdout)

    def test_query_snapshot_that_cannot_be_written_is_kept_in_memory(self):
        # A query's own (live) snapshot: answered from memory rather than failing.
        sa = argparse_ns(context=None, from_dir=FIXTURE, save=None, namespace=None, include=None, exclude=None,
                         timeout=30, jobs=1)
        sa.db = os.path.join(self.home, ".cache", "kubegraph", "x.db")        # under a plain file
        with contextlib.redirect_stderr(io.StringIO()) as err:
            got = kg.cmd_snapshot(sa, quiet=True)
        self.assertIsInstance(got, sqlite3.Connection)
        self.assertIn("kept in memory for this call", err.getvalue())
        self.assertEqual(kg.Graph(got).h("PersistentVolumeClaim/kg-faults/data-pending")[:2], ("fail", "ProvisioningFailed"))


class SnapshotDirs(unittest.TestCase):
    """A sandbox can read ~/.cache/kubegraph but not write it, so snapshot writes elsewhere ($TMPDIR).
    A query has to read the newest snapshot it can see wherever it is: reading only the write
    directory ignored a snapshot taken outside the sandbox and served a 48-day-old one from $TMPDIR
    instead (live probe 2026-11-26)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="kubegraph-dirs-")
        self.home, self.sbx = os.path.join(self.tmp, "home"), os.path.join(self.tmp, "sbx")
        self.saved = kg.DB_DIR, getattr(kg, "DB_DIRS", None)
        kg.DB_DIRS, kg.DB_DIR = [self.home, self.sbx], self.sbx   # home readable only, as in the sandbox

    def tearDown(self):
        kg.DB_DIR, kg.DB_DIRS = self.saved
        shutil.rmtree(self.tmp)

    def snapshot_in(self, d, taken_at):
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "agents-test.db")
        rc, out = run("snapshot", "--from", FIXTURE, "--db", path)
        self.assertEqual(rc, 0, out)
        db = sqlite3.connect(path)
        db.execute("UPDATE meta SET value=? WHERE key='taken_at'", (json.dumps(taken_at),))
        db.commit()
        db.close()
        return path

    def query_header(self):
        rc, out = run("--context", "agents-test", "--no-refresh", "health", "-n", "kg-faults")
        self.assertEqual(rc, 0, out)
        return out.splitlines()[0]

    def test_query_reads_the_newest_snapshot_in_any_directory(self):
        day = 86400
        self.snapshot_in(self.sbx, time.time() - 10 * day)        # old one where snapshot writes
        self.snapshot_in(self.home, time.time() - 1 * day)        # newer one taken outside the sandbox
        self.assertIn("snapshot 1d old", self.query_header())
        self.snapshot_in(self.sbx, time.time() - 3600)            # newer still, in the write dir
        self.assertIn("snapshot 1h old", self.query_header())

    def test_query_with_no_snapshot_says_where_it_looked(self):
        rc, _ = run("--context", "agents-test", "--no-refresh", "health", "-n", "kg-faults")
        self.assertIn(os.path.join(self.sbx, "agents-test.db"), str(rc))

    def test_snapshot_writes_to_the_writable_directory(self):
        self.assertEqual(kg.db_path(argparse_ns(), "agents-test"), os.path.join(self.sbx, "agents-test.db"))


class SandboxProxy(unittest.TestCase):
    """A Claude Code sandbox reaches the network only through its proxy (HTTPS_PROXY) and sets
    NO_PROXY to every private range, so kubectl dials a private API server (minikube, a private GKE
    endpoint) directly and fails: "dial tcp 192.168.49.2:8443: connect: network is unreachable"
    (live probe 2026-11-26). With the address in sandbox.network.allowedDomains and NO_PROXY cleared,
    the same call works through the proxy."""

    FAKE = """#!/bin/sh
# Fake kubectl inside a sandbox: the API server is reachable only through the proxy.
case ",$NO_PROXY,$no_proxy," in
  *192.168.0.0/16*) echo 'Unable to connect to the server: dial tcp 192.168.49.2:8443: connect: network is unreachable' >&2; exit 1 ;;
esac
echo "via-proxy $*"
"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="kubegraph-proxy-")
        fake = os.path.join(self.tmp, "kubectl")
        with open(fake, "w") as f:
            f.write(self.FAKE)
        os.chmod(fake, 0o755)
        self.saved = kg.KUBECTL, dict(os.environ), getattr(kg, "_VIA_PROXY", False)
        kg.KUBECTL, kg._VIA_PROXY = fake, False
        os.environ.update(NO_PROXY="localhost,127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16",
                          no_proxy="localhost,127.0.0.1,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16")

    def tearDown(self):
        kg.KUBECTL, kg._VIA_PROXY = self.saved[0], self.saved[2]
        os.environ.clear()
        os.environ.update(self.saved[1])
        shutil.rmtree(self.tmp)

    def test_unreachable_direct_route_retries_through_the_proxy(self):
        os.environ["HTTPS_PROXY"] = "http://127.0.0.1:3128"
        rc, out, _ = kg.kubectl("agents-test", ["get", "nodes"])
        self.assertEqual((rc, out.strip()), (0, "via-proxy --context agents-test get nodes"))
        rc, out, _ = kg.kubectl("agents-test", ["get", "pods"])     # later calls go straight via the proxy
        self.assertEqual(rc, 0)

    def test_no_proxy_set_means_no_retry(self):
        os.environ.pop("HTTPS_PROXY", None)
        os.environ.pop("https_proxy", None)
        rc, _, err = kg.kubectl("agents-test", ["get", "nodes"])
        self.assertEqual(rc, 1)
        self.assertIn("network is unreachable", err)

    def test_unreachable_error_names_the_sandbox_setting(self):
        hint = kg.reach_hint("Unable to connect to the server: dial tcp 192.168.49.2:8443: connect: network is unreachable")
        self.assertIn('sandbox.network.allowedDomains', hint)
        self.assertIn('"192.168.49.2:8443"', hint)

    def test_proxy_refusal_names_the_sandbox_setting_but_rbac_does_not(self):
        refused = ('err="couldn\'t get current server API group list: Get "https://192.168.49.2:8443/api?timeout=32s": '
                   'user denied"\nUnable to connect to the server: user denied')
        kg._VIA_PROXY = True                                  # the call went through the sandbox proxy
        self.assertIn('"192.168.49.2:8443"', kg.reach_hint(refused))
        kg._VIA_PROXY = False                                 # a direct call refused by RBAC
        self.assertEqual(kg.reach_hint('Error from server (Forbidden): pods is forbidden: User "dev" cannot list'), "")


class StatefulSetClaim(unittest.TestCase):
    """A Pending claim stamped from a StatefulSet's volumeClaimTemplates: the template is immutable on the
    StatefulSet too, so the fix needs the StatefulSet recreated (--cascade=orphan), not only the claim."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="kubegraph-sts-")
        snap = os.path.join(self.tmp, "snap")
        shutil.copytree(FIXTURE, snap)
        ns = "kg-faults"
        sts = {"apiVersion": "apps/v1", "kind": "StatefulSet",
               "metadata": {"name": "db", "namespace": ns, "uid": "sts-db-uid"},
               "spec": {"replicas": 1, "serviceName": "db", "selector": {"matchLabels": {"app": "db"}},
                        "template": {"metadata": {"labels": {"app": "db"}},
                                     "spec": {"containers": [{"name": "db", "image": "busybox:1.36"}]}},
                        "volumeClaimTemplates": [{"metadata": {"name": "data"},
                                                  "spec": {"storageClassName": "does-not-exist"}}]},
               "status": {"replicas": 1, "readyReplicas": 0}}
        pvc = {"apiVersion": "v1", "kind": "PersistentVolumeClaim",
               "metadata": {"name": "data-db-0", "namespace": ns, "labels": {"app": "db"}},
               "spec": {"accessModes": ["ReadWriteOnce"], "storageClassName": "does-not-exist",
                        "resources": {"requests": {"storage": "1Gi"}}},
               "status": {"phase": "Pending"}}
        pod = {"apiVersion": "v1", "kind": "Pod",
               "metadata": {"name": "db-0", "namespace": ns, "labels": {"app": "db"},
                            "ownerReferences": [{"kind": "StatefulSet", "name": "db", "uid": "sts-db-uid",
                                                 "controller": True}]},
               "spec": {"containers": [{"name": "db", "image": "busybox:1.36"}],
                        "volumes": [{"name": "data", "persistentVolumeClaim": {"claimName": "data-db-0"}}]},
               "status": {"phase": "Pending", "conditions": [
                   {"type": "PodScheduled", "status": "False", "reason": "Unschedulable",
                    "message": "0/2 nodes are available: 2 pod has unbound immediate PersistentVolumeClaims."}]}}
        with open(os.path.join(snap, "statefulsets.apps.json"), "w") as f:
            json.dump({"kind": "List", "items": [sts]}, f)
        for fn, obj in (("persistentvolumeclaims.json", pvc), ("pods.json", pod)):
            p = os.path.join(snap, fn)
            with open(p) as f:
                data = json.load(f)
            data["items"].append(obj)
            with open(p, "w") as f:
                json.dump(data, f)
        self.db = os.path.join(self.tmp, "sts.db")
        rc, out = run("snapshot", "--from", snap, "--db", self.db)
        self.assertEqual(rc, 0, out)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_template_claim_names_the_statefulset_recreate(self):
        rc, out = run("--db", self.db, "--no-refresh", "why", "sts/db", "--no-logs")
        self.assertEqual(rc, 0, out)
        self.assertIn("cause: StorageClass/does-not-exist missing", out)
        imm = [l for l in out.splitlines() if l.startswith("immutable: ")]
        self.assertEqual(len(imm), 1, out)
        self.assertIn("PersistentVolumeClaim/kg-faults/data-db-0 comes from StatefulSet/kg-faults/db "
                      "volumeClaimTemplates", imm[0])
        self.assertIn("deletes the StatefulSet with --cascade=orphan", imm[0])
        self.assertIn("--dry-run=server", imm[0])


def helm_release_secret(meta, chart, version, manifest, configmap=False):
    """A Helm 3 release storage object as the API returns it: base64(gzip(release JSON)), base64 once more
    as Secret data. The values carry a credential that must never be stored."""
    import base64
    import gzip
    rel = {"name": meta["labels"]["name"], "version": int(meta["labels"]["version"]),
           "chart": {"metadata": {"name": chart, "version": version}, "templates": [{"name": "x", "data": "e30="}]},
           "config": {"password": "hunter2-values"}, "manifest": manifest, "hooks": [
               {"name": "seed", "kind": "Job", "path": f"{chart}/templates/hooks/seed.yaml", "manifest": "secret: hunter2"}]}
    blob = base64.b64encode(gzip.compress(json.dumps(rel).encode())).decode()
    if configmap:
        return {"apiVersion": "v1", "kind": "ConfigMap", "metadata": meta, "data": {"release": blob}}
    return {"apiVersion": "v1", "kind": "Secret", "type": "helm.sh/release.v1", "metadata": meta,
            "data": {"release": base64.b64encode(blob.encode()).decode()}}


def rendered(app):
    return (f"---\n# Source: kg-shop/templates/service.yaml\napiVersion: v1\nkind: Service\nmetadata:\n  name: {app}\n"
            f"spec:\n  selector: {{app: {app}}}\n---\n# Source: kg-shop/templates/deployment.yaml\napiVersion: apps/v1\n"
            f"kind: Deployment\nmetadata:\n  name: {app}\n  labels: {{app: {app}}}\nspec:\n  replicas: 1\n")


class RenderedSources(unittest.TestCase):
    """`defined at` for objects a Helm chart or a Kustomize overlay renders. Before 2026-11-30 the scan read plain
    YAML only: kg-cart (chart template `name: {{ .Values.app }}`) was 'not defined in this repository' and agents
    fell back to grep."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="kubegraph-rendered-")
        snap = os.path.join(cls.tmp, "snap")
        shutil.copytree(FIXTURE, snap)
        p = os.path.join(snap, "secrets.json")
        with open(p) as f:
            data = json.load(f)
        items = []
        for it in data["items"]:   # the fixture's release Secrets were saved sanitized: give them their payload back
            md = it["metadata"]
            if it.get("type") == "helm.sh/release.v1" and md.get("namespace") == "kg-helm":
                meta = {k: md[k] for k in ("name", "namespace", "labels", "creationTimestamp") if k in md}
                it = helm_release_secret(meta, "kg-shop", "0.1.0", rendered(meta["labels"]["name"]))
            items.append(it)
        data["items"] = items
        with open(p, "w") as f:
            json.dump(data, f)
        cls.db = os.path.join(cls.tmp, "r.db")
        rc, out = run("snapshot", "--from", snap, "--db", cls.db)
        assert rc == 0, out
        # a repository holding the chart the releases were installed from
        cls.repo = os.path.join(cls.tmp, "repo")
        shutil.copytree(os.path.join(HERE, "..", "..", "..", "evals", "fixtures", "helm-releases"), cls.repo)
        # and one that builds ok-web with Kustomize: base `web`, an overlay adds the prefix, namespace and a patch
        k = os.path.join(cls.tmp, "kust")
        os.makedirs(os.path.join(k, "base"))
        os.makedirs(os.path.join(k, "overlays", "kg"))
        os.makedirs(os.path.join(k, "overlays", "other"))
        files = {
            "base/web.yaml": "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: web\nspec:\n  replicas: 3\n",
            "base/kustomization.yaml": "resources:\n  - web.yaml\n",
            "overlays/kg/kustomization.yaml": ("apiVersion: kustomize.config.k8s.io/v1beta1\nkind: Kustomization\n"
                                               "namespace: kg-faults\nnamePrefix: ok-\nresources:\n  - ../../base\n"
                                               "patches:\n  - path: replicas.yaml\n"),
            "overlays/kg/replicas.yaml": "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: web\nspec:\n  replicas: 1\n",
            "overlays/other/kustomization.yaml": ("bases: [../../base]\nnameSuffix: -x\nnamespace: other\n"
                                                  "patchesStrategicMerge:\n- ../kg/replicas.yaml\n"),
        }
        for rel, text in files.items():
            with open(os.path.join(k, rel), "w") as f:
                f.write(text)
        cls.kust = k

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def q(self, *argv):
        rc, out = run(*argv, "--db", self.db, "--no-refresh")
        self.assertEqual(rc, 0, out)
        return out

    def test_release_payload_keeps_template_paths_only(self):
        meta = {"name": "sh.helm.release.v1.api.v3", "namespace": "shop",
                "labels": {"owner": "helm", "name": "api", "version": "3", "status": "deployed"}}
        for cm in (False, True):
            o = kg.sanitize(helm_release_secret(dict(meta), "kg-shop", "0.1.0", rendered("api"), configmap=cm))
            self.assertEqual(o["helmRelease"], {"chart": "kg-shop", "version": "0.1.0", "sources": [
                ["Service", "api", "kg-shop/templates/service.yaml", "v1"],
                ["Deployment", "api", "kg-shop/templates/deployment.yaml", "apps/v1"],
                ["Job", "seed", "kg-shop/templates/hooks/seed.yaml", ""]]})
            stored = json.dumps(o)
            self.assertNotIn("hunter2", stored)        # values and hook manifests are never kept
            self.assertNotIn("replicas", stored)       # nor the rendered manifest
            self.assertEqual(o["dataKeys"], ["release"])

    def test_helm_object_points_at_its_chart_template(self):
        out = self.q("why", "deploy/kg-cart", "--repo", self.repo, "--no-logs")
        self.assertIn("defined at chart/templates/deployment.yaml:2 (template of chart kg-shop 0.1.0, "
                      "Release/kg-helm/kg-cart; values: chart/values.yaml)", out)
        out = self.q("show", "svc/kg-shop", "--repo", self.repo)
        self.assertIn("defined at chart/templates/service.yaml:", out)

    def test_helm_chart_outside_the_repository_is_named(self):
        empty = os.path.join(self.tmp, "empty")
        os.makedirs(empty, exist_ok=True)
        out = self.q("why", "deploy/kg-cart", "--repo", empty, "--no-logs")
        self.assertIn("not defined in this repository: rendered by kg-shop/templates/deployment.yaml "
                      "(chart kg-shop 0.1.0, Release/kg-helm/kg-cart)", out)

    def test_kustomize_overlay_points_at_the_base(self):
        out = self.q("why", "deploy/ok-web", "--repo", self.kust, "--no-logs")
        self.assertIn("defined at base/web.yaml:2 (kustomize overlays/kg: namePrefix ok-, patch "
                      "overlays/kg/replicas.yaml, namespace kg-faults)", out)
        idx = kg.scan_manifests(self.kust)
        self.assertIn(("base/web.yaml", 2, "other", "kustomize overlays/other: nameSuffix -x, patch "
                       "overlays/kg/replicas.yaml, namespace other"), idx[("Deployment", "web-x")])


class Upgrade(unittest.TestCase):
    """`upgrade`: what blocks or breaks an upgrade to a target version, from one snapshot (2026-11-30)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="kubegraph-upgrade-")
        snap = os.path.join(cls.tmp, "snap")
        shutil.copytree(FIXTURE, snap)
        # a PodSecurityPolicy still stored (removed outright in 1.25)
        psp = {"apiVersion": "policy/v1beta1", "kind": "PodSecurityPolicy",
               "metadata": {"name": "restricted", "creationTimestamp": "2026-10-01T00:00:00Z"}, "spec": {"privileged": False}}
        with open(os.path.join(snap, "podsecuritypolicies.policy.json"), "w") as f:
            json.dump({"kind": "List", "items": [psp]}, f)
        # a Helm release whose last revision rendered a policy/v1beta1 PDB
        p = os.path.join(snap, "secrets.json")
        with open(p) as f:
            data = json.load(f)
        meta = {"name": "sh.helm.release.v1.legacy.v1", "namespace": "kg-faults", "creationTimestamp": "2026-10-01T00:00:00Z",
                "labels": {"owner": "helm", "name": "legacy", "version": "1", "status": "deployed"}}
        pdb = ("---\n# Source: legacy/templates/pdb.yaml\napiVersion: policy/v1beta1\nkind: PodDisruptionBudget\n"
               "metadata:\n  name: legacy\nspec:\n  minAvailable: 1\n")
        data["items"].append(helm_release_secret(meta, "legacy", "2.0.0", pdb))
        with open(p, "w") as f:
            json.dump(data, f)
        # preview-app (2 replicas, both on agents-test): one pod gets scratch space, a PDB guards the other copy
        p = os.path.join(snap, "pods.json")
        with open(p) as f:
            data = json.load(f)
        for it in data["items"]:
            if it["metadata"]["name"] == "preview-app-78d47bfc8f-5mvdd":
                it["spec"]["volumes"].append({"name": "scratch", "emptyDir": {}})
        with open(p, "w") as f:
            json.dump(data, f)
        cls.snap = snap
        cls.db = os.path.join(cls.tmp, "u.db")
        rc, out = run("snapshot", "--from", snap, "--db", cls.db)
        assert rc == 0, out
        cls.repo = os.path.join(cls.tmp, "repo")
        os.makedirs(cls.repo)
        with open(os.path.join(cls.repo, "jobs.yaml"), "w") as f:
            f.write("apiVersion: batch/v1beta1\nkind: CronJob\nmetadata:\n  name: nightly\nspec:\n  schedule: '0 2 * * *'\n"
                    "---\napiVersion: autoscaling/v2beta2\nkind: HorizontalPodAutoscaler\nmetadata: {name: web}\n"
                    "---\napiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: fine\n")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def q(self, *argv):
        rc, out = run("upgrade", *argv, "--db", self.db, "--no-refresh")
        self.assertEqual(rc, 0, out)
        return out

    def test_next_minor_removed_apis_drain_and_downtime(self):
        out = self.q("--repo", self.repo)
        self.assertIn("upgrade to 1.25 (server v1.24.1)", out)
        self.assertIn("jobs.yaml:2  CronJob/nightly in batch/v1beta1: removed in 1.25; use batch/v1", out)
        self.assertNotIn("HorizontalPodAutoscaler/web", out)          # autoscaling/v2beta2 goes in 1.26
        self.assertNotIn("Deployment/fine", out)
        self.assertIn("Release/kg-faults/legacy  its last revision rendered PodDisruptionBudget/legacy in policy/v1beta1 "
                      "(legacy/templates/pdb.yaml): removed in 1.25; the chart needs policy/v1", out)
        self.assertIn("PodSecurityPolicy/restricted  stored as policy/v1beta1: removed in 1.25; use nothing: Pod Security "
                      "Admission", out)
        self.assertIn("PodDisruptionBudget/kg-preview-123/pinned  allows 0 disruptions (1/1 healthy)", out)
        self.assertIn("Pod/kg-preview-123/debug-shell  bare pod (no controller): evicted and never recreated", out)
        self.assertIn("Deployment/kg-faults/ok-web  1 replica: unavailable while its node drains", out)
        self.assertNotIn("Deployment/kg-faults/crashy  1 replica", out)    # already down: not an upgrade risk
        self.assertNotIn("coredns", out)                                   # the provider's
        self.assertIn("nodes: 2 on kubelet v1.24.1", out)
        self.assertIn("blockers: 4", out)                                  # CronJob, release, PSP, PDB

    def test_target_further_out(self):
        out = self.q("--to", "1.27", "--repo", self.repo)
        self.assertIn("the control plane moves one minor at a time: 1.24 -> 1.25 -> 1.26 -> 1.27", out)
        self.assertIn("HorizontalPodAutoscaler/web in autoscaling/v2beta2: removed in 1.26; use autoscaling/v2", out)
        self.assertIn("kubelet v1.24.1: more than 2 minors behind 1.27; upgrade its node pool first", out)
        out = self.q("--to", "1.26", "--no-repo")
        self.assertIn("(no repository scanned: pass --repo DIR to check the manifests)", out)
        self.assertNotIn("more than 2 minors behind", out)

    def test_local_data_and_replicas_on_one_node(self):
        out = self.q("--no-repo")
        self.assertIn("Pod/kg-preview-123/preview-app-78d47bfc8f-5mvdd  local data in scratch (emptyDir/hostPath): "
                      "deleted with the pod", out)
        self.assertNotIn("kube-api-access", out)    # projected token volumes are not local data
        self.assertIn("Deployment/kg-preview-123/preview-app  all 2 replicas on agents-test and no PDB: down together", out)
        # a PDB that lets them go one at a time takes it off the list
        guarded = os.path.join(self.tmp, "guarded")
        shutil.copytree(self.snap, guarded)
        p = os.path.join(guarded, "poddisruptionbudgets.policy.json")
        with open(p) as f:
            data = json.load(f)
        data["items"].append({"apiVersion": "policy/v1", "kind": "PodDisruptionBudget",
                              "metadata": {"name": "preview-app", "namespace": "kg-preview-123"},
                              "spec": {"maxUnavailable": 1, "selector": {"matchLabels": {"app": "preview-app"}}},
                              "status": {"disruptionsAllowed": 1, "expectedPods": 2, "currentHealthy": 2}})
        with open(p, "w") as f:
            json.dump(data, f)
        db = os.path.join(self.tmp, "g.db")
        rc, out = run("snapshot", "--from", guarded, "--db", db)
        self.assertEqual(rc, 0, out)
        rc, out = run("upgrade", "--no-repo", "--db", db, "--no-refresh")
        self.assertNotIn("Deployment/kg-preview-123/preview-app  all 2 replicas", out)
        self.assertIn("Deployment/kg-helm/kg-shop  all 2 replicas on agents-test", out)

    def test_bad_target(self):
        rc, out = run("upgrade", "--to", "latest", "--db", self.db, "--no-refresh")
        self.assertEqual(rc, 1)


def rbac_obj(kind, name, ns=None, defaults=False, **body):
    md = {"name": name, "creationTimestamp": "2026-10-01T00:00:00Z"}
    if ns:
        md["namespace"] = ns
    if defaults:
        md["labels"] = {"kubernetes.io/bootstrapping": "rbac-defaults"}
    return {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": kind, "metadata": md, **body}


def binding(kind, name, role_kind, role, subjects, ns=None, defaults=False):
    subs = []
    for s in subjects:
        k, _, rest = s.partition(":")
        if k == "sa":
            sns, sname = rest.split("/")
            subs.append({"kind": "ServiceAccount", "namespace": sns, "name": sname})
        else:
            subs.append({"kind": k, "apiGroup": "rbac.authorization.k8s.io", "name": rest})
    return rbac_obj(kind, name, ns, defaults, roleRef={"apiGroup": "rbac.authorization.k8s.io", "kind": role_kind,
                                                        "name": role}, subjects=subs)


class Rbac(unittest.TestCase):
    """`rbac`: who can do what, risky grants first, from one snapshot (2026-12-01). The fixture leaves out the
    cluster-scoped RBAC objects (too many), so the risky ones are added here."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="kubegraph-rbac-")
        snap = os.path.join(cls.tmp, "snap")
        shutil.copytree(FIXTURE, snap)

        def write(name, items, append=False):
            p = os.path.join(snap, name)
            data = {"kind": "List", "items": []}
            if append:
                with open(p) as f:
                    data = json.load(f)
            data["items"] += items
            with open(p, "w") as f:
                json.dump(data, f)

        R = "rbac.authorization.k8s.io"
        write("clusterroles.rbac.authorization.k8s.io.json", [
            rbac_obj("ClusterRole", "cluster-admin", defaults=True, rules=[
                {"apiGroups": ["*"], "resources": ["*"], "verbs": ["*"]}, {"nonResourceURLs": ["*"], "verbs": ["*"]}]),
            rbac_obj("ClusterRole", "view", defaults=True, rules=[
                {"apiGroups": [""], "resources": ["pods", "services", "configmaps"], "verbs": ["get", "list", "watch"]}]),
            rbac_obj("ClusterRole", "rbac-manager", rules=[
                {"apiGroups": [R], "resources": ["roles", "rolebindings"], "verbs": ["get", "list", "create", "bind", "escalate"]}]),
            rbac_obj("ClusterRole", "node-debug", rules=[{"apiGroups": [""], "resources": ["nodes/proxy"], "verbs": ["get"]}]),
            rbac_obj("ClusterRole", "secret-reader-all", rules=[
                {"apiGroups": [""], "resources": ["secrets"], "verbs": ["get", "list", "watch"]}]),
            rbac_obj("ClusterRole", "token-minter", rules=[
                {"apiGroups": [""], "resources": ["serviceaccounts/token"], "verbs": ["create"]}]),
            rbac_obj("ClusterRole", "impersonator", rules=[
                {"apiGroups": [""], "resources": ["users", "groups", "serviceaccounts"], "verbs": ["impersonate"]}]),
        ])
        write("clusterrolebindings.rbac.authorization.k8s.io.json", [
            binding("ClusterRoleBinding", "system:basic-user", "ClusterRole", "system:basic-user",
                    ["Group:system:authenticated"], defaults=True),
            binding("ClusterRoleBinding", "minikube-rbac", "ClusterRole", "cluster-admin", ["sa:kube-system/default"]),
            binding("ClusterRoleBinding", "ci-admin", "ClusterRole", "cluster-admin", ["sa:kg-faults/default"]),
            binding("ClusterRoleBinding", "everyone-view", "ClusterRole", "view", ["Group:system:authenticated"]),
            binding("ClusterRoleBinding", "rbac-manager", "ClusterRole", "rbac-manager", ["User:ops@example.com"]),
            binding("ClusterRoleBinding", "node-debug", "ClusterRole", "node-debug", ["sa:kg-faults/ghost"]),
            binding("ClusterRoleBinding", "secret-sync", "ClusterRole", "secret-reader-all", ["sa:kg-helm/deployer"]),
            binding("ClusterRoleBinding", "impersonate", "ClusterRole", "impersonator", ["Group:platform-team"]),
        ])
        write("roles.rbac.authorization.k8s.io.json", [
            rbac_obj("Role", "deployer", "kg-helm", rules=[
                {"apiGroups": ["apps"], "resources": ["deployments"], "verbs": ["create", "get", "list", "patch"]},
                {"apiGroups": [""], "resources": ["secrets"], "resourceNames": ["kg-shop-db"], "verbs": ["get"]},
                {"apiGroups": [""], "resources": ["pods/exec"], "verbs": ["create"]}]),
            rbac_obj("Role", "ns-admin", "kg-net", rules=[{"apiGroups": ["*"], "resources": ["*"], "verbs": ["*"]}]),
            rbac_obj("Role", "wide", "kg-net", rules=[{"apiGroups": [""], "resources": ["*"], "verbs": ["get", "list"]}]),
        ], append=True)
        write("rolebindings.rbac.authorization.k8s.io.json", [
            binding("RoleBinding", "deployer", "Role", "deployer", ["sa:kg-helm/deployer"], ns="kg-helm"),
            binding("RoleBinding", "alice-admin", "Role", "ns-admin", ["User:alice@example.com"], ns="kg-net"),
            binding("RoleBinding", "wide-reader", "Role", "wide", ["sa:kg-net/default"], ns="kg-net"),
            binding("RoleBinding", "stale", "Role", "gone", ["sa:kg-quota/default"], ns="kg-quota"),
            binding("RoleBinding", "old-ci", "Role", "ci-runner", ["sa:kg-quota/old-ci"], ns="kg-quota"),
            binding("RoleBinding", "token-minter", "ClusterRole", "token-minter", ["User:ci-bot@example.com"], ns="kg-faults"),
        ], append=True)
        write("serviceaccounts.json", [{"apiVersion": "v1", "kind": "ServiceAccount", "metadata": {
            "name": "deployer", "namespace": "kg-helm", "creationTimestamp": "2026-10-01T00:00:00Z"}}], append=True)
        # kg-shop's pods run as the deployer service account
        p = os.path.join(snap, "pods.json")
        with open(p) as f:
            data = json.load(f)
        for it in data["items"]:
            if it["metadata"]["name"].startswith("kg-shop-"):
                it["spec"]["serviceAccountName"] = "deployer"
        with open(p, "w") as f:
            json.dump(data, f)
        cls.db = os.path.join(cls.tmp, "r.db")
        rc, out = run("snapshot", "--from", snap, "--db", cls.db)
        assert rc == 0, out
        cls.repo = os.path.join(cls.tmp, "repo")
        os.makedirs(cls.repo)
        with open(os.path.join(cls.repo, "rbac.yaml"), "w") as f:
            f.write("apiVersion: rbac.authorization.k8s.io/v1\nkind: ClusterRoleBinding\nmetadata:\n  name: ci-admin\n"
                    "roleRef: {apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: cluster-admin}\n"
                    "subjects: [{kind: ServiceAccount, name: default, namespace: kg-faults}]\n"
                    "---\napiVersion: rbac.authorization.k8s.io/v1\nkind: Role\nmetadata:\n  name: deployer\n"
                    "  namespace: kg-helm\n")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def q(self, *argv, rc=0):
        code, out = run("rbac", *argv, "--db", self.db, "--no-refresh")
        self.assertEqual(code, rc, out)
        return out

    def test_risky_grants_most_dangerous_first(self):
        out = self.q("--repo", self.repo)
        order = ["1. cluster-admin  ServiceAccount kg-faults/default (the default service account: every pod in "
                 "kg-faults without serviceAccountName gets this) via ClusterRoleBinding/ci-admin -> "
                 "ClusterRole/cluster-admin: full control of the cluster",
                 "namespace admin  User alice@example.com via RoleBinding/kg-net/alice-admin -> Role/ns-admin: full "
                 "control of namespace kg-net",
                 "broad group  Group system:authenticated via ClusterRoleBinding/everyone-view -> ClusterRole/view: "
                 "every authenticated user and service account gets ClusterRole/view in the whole cluster",
                 "impersonation  Group platform-team via ClusterRoleBinding/impersonate",
                 "kubelet access  ServiceAccount kg-faults/ghost via ClusterRoleBinding/node-debug",
                 "escalation  User ops@example.com via ClusterRoleBinding/rbac-manager",
                 "wildcard  ServiceAccount kg-net/default",
                 "secrets read  ServiceAccount kg-helm/deployer via ClusterRoleBinding/secret-sync -> "
                 "ClusterRole/secret-reader-all: reads every secret in the whole cluster (list/watch return their values)",
                 "secrets read  ServiceAccount kg-net/default",
                 "token minting  User ci-bot@example.com via RoleBinding/kg-faults/token-minter -> "
                 "ClusterRole/token-minter: mints tokens for any service account in namespace kg-faults",
                 "pod exec  ServiceAccount kg-helm/deployer",
                 "starts pods  ServiceAccount kg-helm/deployer",
                 "missing subject  ServiceAccount kg-faults/ghost via ClusterRoleBinding/node-debug -> ClusterRole/node-debug: "
                 "ServiceAccount kg-faults/ghost does not exist: whoever creates it gets ClusterRole/node-debug",
                 "missing role  ServiceAccount kg-quota/default (the default service account: every pod in kg-quota "
                 "without serviceAccountName gets this) via RoleBinding/kg-quota/stale -> Role/gone: Role/gone does not "
                 "exist: the binding grants nothing now"]
        at = [out.find(s) for s in order]
        self.assertTrue(all(x >= 0 for x in at), [s for s, x in zip(order, at, strict=True) if x < 0])
        self.assertEqual(at, sorted(at))
        self.assertIn("findings, most dangerous first: 17", out)
        # get limited to named secrets is the recommended form, not a finding
        self.assertNotIn("secrets read  ServiceAccount kg-helm/deployer via RoleBinding/kg-helm/deployer", out)
        # a Role cannot grant cluster-scoped nodes/proxy, even through `*`
        self.assertNotIn("kubelet access  ServiceAccount kg-net/default", out)
        self.assertIn("missing subject  ServiceAccount kg-quota/old-ci via RoleBinding/kg-quota/old-ci", out)
        self.assertIn("missing role  ServiceAccount kg-quota/old-ci via RoleBinding/kg-quota/old-ci", out)
        self.assertIn("   rule: create pods/exec", out)                     # the rule quoted as evidence
        self.assertIn("   rule: create,get,list,patch deployments (apps)", out)
        self.assertIn("   used by: Deployment/kg-helm/kg-shop", out)        # pods running as the subject
        self.assertIn("   binding defined at rbac.yaml:2", out)
        self.assertIn("role defined at rbac.yaml:9", out)
        self.assertIn("fix: bind a Role listing only the verbs and resources it uses", out)
        # the provider's defaults and system subjects are counted, not listed
        self.assertNotIn("minikube-rbac", out)
        self.assertNotIn("system:basic-user", out)
        self.assertNotIn("token-cleaner", out)
        self.assertIn("grants by the provider's defaults or to system subjects not shown (--all)", out)

    def test_namespace_access_table(self):
        out = self.q("-n", "kg-helm", "--no-repo")
        self.assertIn("in kg-helm (RoleBindings there and every ClusterRoleBinding)", out)
        self.assertIn("  ServiceAccount kg-helm/deployer: namespace kg-helm, RoleBinding/kg-helm/deployer -> Role/deployer: "
                      "create,get,list,patch deployments (apps); get secrets named kg-shop-db; create pods/exec", out)
        self.assertIn("  ServiceAccount kg-faults/default: the whole cluster, ClusterRoleBinding/ci-admin", out)
        self.assertNotIn("alice", out)                                     # her RoleBinding is in kg-net
        self.assertIn("service accounts with no binding (only what every service account gets): default", out)

    def test_who_can(self):
        out = self.q("--who-can", "get", "secrets", "-n", "kg-helm", "--no-repo")
        self.assertIn("who can get secrets in kg-helm: 3 (+1 system or provider subjects; --all lists them)", out)
        self.assertIn("ServiceAccount kg-helm/deployer  in namespace kg-helm: RoleBinding/kg-helm/deployer -> Role/deployer: "
                      "get secrets named kg-shop-db (only those names)", out)
        self.assertIn("ServiceAccount kg-faults/default  in the whole cluster: ClusterRoleBinding/ci-admin", out)
        self.assertNotIn("kg-net/default", out)                            # its Role is in kg-net
        out = self.q("--who-can", "create", "deployments", "--no-repo")
        self.assertIn("who can create deployments (apps):", out)
        self.assertIn("Role/deployer: create,get,list,patch deployments (apps)", out)
        self.assertNotIn("kg-net/default ", out)                           # core-group wildcard: not apps

    def test_one_subject(self):
        out = self.q("--subject", "sa/kg-faults/default", "--no-repo")
        self.assertIn("ServiceAccount kg-faults/default: 3 grants", out)    # with system:basic-user, a default
        self.assertIn("used by: ", out)
        self.assertIn("the whole cluster: ClusterRoleBinding/everyone-view -> ClusterRole/view (as member of "
                      "system:authenticated)", out)
        self.assertIn("1. cluster-admin  ServiceAccount kg-faults/default", out)
        out = self.q("--subject", "user/ops@example.com", "--no-repo")
        self.assertIn("User ops@example.com: 3 grants", out)            # its own + 2 through system:authenticated
        self.assertIn("1. escalation  User ops@example.com", out)
        out = self.q("--subject", "group/platform-team", "--no-repo")
        self.assertIn("Group platform-team: 1 grants", out)              # a group is in no other group
        self.assertNotIn("system:authenticated", out)
        self.q("--subject", "kg-faults/default", rc=1)

    def test_no_cluster_bindings_collected(self):
        rc, out = run("snapshot", "--from", FIXTURE, "--db", os.path.join(self.tmp, "plain.db"))
        self.assertEqual(rc, 0, out)
        rc, out = run("rbac", "--db", os.path.join(self.tmp, "plain.db"), "--no-refresh", "--no-repo")
        self.assertIn("note: no ClusterRoleBinding in the snapshot", out)
        self.assertIn("findings: none", out)


class Pss(unittest.TestCase):
    """`pss`: Pod Security Standards (baseline/restricted), namespace labels, and admission webhooks."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="kubegraph-pss-")
        cls.snap = os.path.join(cls.tmp, "snap")
        shutil.copytree(FIXTURE, cls.snap)

        def write(name, items, append=False):
            p = os.path.join(cls.snap, name)
            data = {"apiVersion": "v1", "kind": "List", "items": []}
            if append and os.path.exists(p):
                with open(p) as f:
                    data = json.load(f)
            data["items"] += items
            with open(p, "w") as f:
                json.dump(data, f)

        write("namespaces.json", [
            {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "apps-open"}},
            {"apiVersion": "v1", "kind": "Namespace", "metadata": {
                "name": "apps-priv",
                "labels": {"pod-security.kubernetes.io/enforce": "privileged",
                           "pod-security.kubernetes.io/warn": "baseline"},
            }},
            {"apiVersion": "v1", "kind": "Namespace", "metadata": {
                "name": "apps-restricted",
                "labels": {"pod-security.kubernetes.io/enforce": "restricted",
                           "pod-security.kubernetes.io/enforce-version": "latest",
                           "pod-security.kubernetes.io/warn": "restricted"},
            }},
        ], append=True)

        write("deployments.apps.json", [
            {"apiVersion": "apps/v1", "kind": "Deployment",
             "metadata": {"name": "priv-deploy", "namespace": "apps-open", "uid": "u-priv-dep"},
             "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "priv"}},
                      "template": {"metadata": {"labels": {"app": "priv"}},
                                   "spec": {
                                       "hostNetwork": True, "hostPID": True, "hostIPC": True,
                                       "securityContext": {"seccompProfile": {"type": "Unconfined"}},
                                       "volumes": [{"name": "host-root", "hostPath": {"path": "/var/log"}}],
                                       "containers": [{
                                           "name": "web", "image": "nginx:1.27",
                                           "securityContext": {
                                               "privileged": True, "procMount": "Unmasked",
                                               "capabilities": {"add": ["SYS_ADMIN", "NET_BIND_SERVICE"]},
                                           },
                                       }],
                                   }}}},
            {"apiVersion": "apps/v1", "kind": "Deployment",
             "metadata": {"name": "init-hostport", "namespace": "apps-restricted", "uid": "u-init-dep"},
             "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "init"}},
                      "template": {"metadata": {"labels": {"app": "init"}},
                                   "spec": {
                                       "securityContext": {"runAsNonRoot": True, "seccompProfile": {"type": "RuntimeDefault"}},
                                       "initContainers": [{
                                           "name": "init-net", "image": "busybox:1.36",
                                           "ports": [{"containerPort": 8080, "hostPort": 8080}],
                                           "securityContext": {"runAsUser": 0, "allowPrivilegeEscalation": True},
                                       }],
                                       "containers": [{
                                           "name": "app", "image": "nginx:1.27",
                                           "securityContext": {"allowPrivilegeEscalation": False,
                                                               "capabilities": {"drop": ["ALL"]},
                                                               "readOnlyRootFilesystem": True},
                                       }],
                                   }}}},
            {"apiVersion": "apps/v1", "kind": "Deployment",
             "metadata": {"name": "debugged-app", "namespace": "apps-restricted", "uid": "u-dbg-dep"},
             "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "dbg"}},
                      "template": {"metadata": {"labels": {"app": "dbg"}},
                                   "spec": {
                                       "securityContext": {"runAsNonRoot": True, "seccompProfile": {"type": "RuntimeDefault"}},
                                       "containers": [{
                                           "name": "app", "image": "nginx:1.27",
                                           "securityContext": {"allowPrivilegeEscalation": False,
                                                               "capabilities": {"drop": ["ALL"]},
                                                               "readOnlyRootFilesystem": True},
                                       }],
                                   }}}},
            {"apiVersion": "apps/v1", "kind": "Deployment",
             "metadata": {"name": "compliant-app", "namespace": "apps-restricted", "uid": "u-ok-dep"},
             "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "ok"}},
                      "template": {"metadata": {"labels": {"app": "ok"}},
                                   "spec": {
                                       "securityContext": {"runAsNonRoot": True, "seccompProfile": {"type": "RuntimeDefault"}},
                                       "containers": [{
                                           "name": "app", "image": "nginx:1.27",
                                           "securityContext": {"allowPrivilegeEscalation": False,
                                                               "capabilities": {"drop": ["ALL"]},
                                                               "readOnlyRootFilesystem": True},
                                       }],
                                   }}}},
        ], append=True)

        write("pods.json", [
            {"apiVersion": "v1", "kind": "Pod",
             "metadata": {"name": "debugged-app-pod", "namespace": "apps-restricted",
                          "ownerReferences": [{"apiVersion": "apps/v1", "kind": "Deployment",
                                               "name": "debugged-app", "uid": "u-dbg-dep"}]},
             "spec": {
                 "securityContext": {"runAsNonRoot": True, "seccompProfile": {"type": "RuntimeDefault"}},
                 "containers": [{
                     "name": "app", "image": "nginx:1.27",
                     "securityContext": {"allowPrivilegeEscalation": False,
                                         "capabilities": {"drop": ["ALL"]},
                                         "readOnlyRootFilesystem": True},
                 }],
                 "ephemeralContainers": [{
                     "name": "debugger", "image": "nicolaka/netshoot:latest",
                     "securityContext": {"capabilities": {"add": ["SYS_PTRACE"]}},
                 }],
             },
             "status": {"phase": "Running"}},
            {"apiVersion": "v1", "kind": "Pod",
             "metadata": {"name": "bare-root", "namespace": "apps-open"},
             "spec": {
                 "containers": [{"name": "shell", "image": "busybox:1.36"}],
             },
             "status": {"phase": "Running"}},
            {"apiVersion": "v1", "kind": "Pod",
             "metadata": {"name": "sys-priv", "namespace": "kube-system"},
             "spec": {
                 "hostNetwork": True,
                 "containers": [{"name": "cni", "image": "cni:1", "securityContext": {"privileged": True}}],
             },
             "status": {"phase": "Running"}},
        ], append=True)

        write("mutatingwebhookconfigurations.admissionregistration.k8s.io.json", [
            {"apiVersion": "admissionregistration.k8s.io/v1", "kind": "MutatingWebhookConfiguration",
             "metadata": {"name": "sidecar-injector"},
             "webhooks": [{"name": "inject.example.com", "failurePolicy": "Ignore",
                           "rules": [{"operations": ["CREATE"], "resources": ["pods"]}],
                           "clientConfig": {"service": {"namespace": "kube-system", "name": "injector"}}}]},
        ])
        write("validatingadmissionpolicies.admissionregistration.k8s.io.json", [
            {"apiVersion": "admissionregistration.k8s.io/v1", "kind": "ValidatingAdmissionPolicy",
             "metadata": {"name": "disallow-hostpath"},
             "spec": {"failurePolicy": "Fail",
                      "validations": [{"expression": "!has(object.spec.volumes)"}]}},
        ])
        write("validatingadmissionpolicybindings.admissionregistration.k8s.io.json", [
            {"apiVersion": "admissionregistration.k8s.io/v1", "kind": "ValidatingAdmissionPolicyBinding",
             "metadata": {"name": "disallow-hostpath-apps"},
             "spec": {"policyName": "disallow-hostpath", "validationActions": ["Deny"]}},
        ])

        cls.repo = os.path.join(cls.tmp, "repo")
        os.makedirs(cls.repo)
        with open(os.path.join(cls.repo, "apps.yaml"), "w") as f:
            f.write(
                "apiVersion: apps/v1\n"
                "kind: Deployment\n"
                "metadata:\n"
                "  name: priv-deploy\n"
                "  namespace: apps-open\n"
                "---\n"
                "apiVersion: apps/v1\n"
                "kind: Deployment\n"
                "metadata:\n"
                "  name: init-hostport\n"
                "  namespace: apps-restricted\n"
            )

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def q(self, *argv, rc=0):
        code, out = run("pss", *argv, "--from", self.snap, "--repo", self.repo)
        self.assertEqual(code, rc, out)
        return out

    def test_namespace_labels_and_admission_webhooks(self):
        out = self.q("--all")
        self.assertIn("apps-open", out)
        self.assertIn("no enforce label", out)
        self.assertIn("apps-priv", out)
        self.assertIn("enforce=privileged", out)
        self.assertIn("apps-restricted", out)
        self.assertIn("enforce=restricted", out)
        self.assertIn("ValidatingWebhookConfiguration/kg-policy", out)
        self.assertIn("MutatingWebhookConfiguration/sidecar-injector", out)
        self.assertIn("ValidatingAdmissionPolicy/disallow-hostpath", out)
        self.assertIn("ValidatingAdmissionPolicyBinding/disallow-hostpath-apps", out)
        self.assertIn("AdmissionConfiguration", out)

    def test_baseline_and_restricted_across_containers_init_ephemeral_and_defined_at(self):
        out = self.q("--all")
        self.assertIn("Deployment/apps-open/priv-deploy", out)
        self.assertIn("defined at apps.yaml:2", out)
        self.assertIn("privileged: true", out)
        self.assertIn("hostNetwork", out)
        self.assertIn("hostPID", out)
        self.assertIn("hostIPC", out)
        self.assertIn("hostPath", out)
        self.assertIn("SYS_ADMIN", out)
        self.assertNotIn("NET_BIND_SERVICE", out)
        self.assertIn("Unconfined", out)
        self.assertIn("Unmasked", out)

        self.assertIn("Deployment/apps-restricted/init-hostport", out)
        self.assertIn("defined at apps.yaml:8", out)
        self.assertIn("initContainer init-net", out)
        self.assertIn("hostPort 8080", out)
        self.assertIn("runAsUser: 0", out)
        self.assertIn("allowPrivilegeEscalation: true", out)

        self.assertIn("Deployment/apps-restricted/debugged-app", out)
        self.assertIn("ephemeralContainer debugger", out)
        self.assertIn("SYS_PTRACE", out)

        self.assertIn("Pod/apps-open/bare-root", out)
        self.assertIn("runAsNonRoot", out)
        self.assertIn("capabilities.drop missing ALL", out)
        self.assertIn("seccompProfile", out)
        self.assertIn("hardening", out)
        self.assertIn("readOnlyRootFilesystem", out)

        self.assertNotIn("Deployment/apps-restricted/compliant-app", out)
        self.assertNotIn("sys-priv", out)

    def test_profile_and_namespace_filters_and_baseline_fixture(self):
        base = self.q("--profile", "baseline", "--all")
        self.assertIn("Deployment/apps-open/priv-deploy", base)
        self.assertNotIn("Pod/apps-open/bare-root", base)
        scoped = self.q("-n", "apps-restricted", "--all")
        self.assertIn("Deployment/apps-restricted/init-hostport", scoped)
        self.assertNotIn("Deployment/apps-open/priv-deploy", scoped)
        rc, out = run("pss", "--from", FIXTURE, "--no-repo")
        self.assertEqual(rc, 0, out)
        self.assertIn("ValidatingWebhookConfiguration/kg-policy", out)


def argparse_ns(**kw):
    import argparse
    return argparse.Namespace(db=None, **kw)


def np_obj(name, ns, spec):
    return {"apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
            "metadata": {"name": name, "namespace": ns, "creationTimestamp": "2026-10-01T00:00:00Z"},
            "spec": spec, "status": {}}


class Netpol(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="kubegraph-netpol-")
        cls.snap = os.path.join(cls.tmp, "snap")
        shutil.copytree(FIXTURE, cls.snap)

        def write(name, items, append=False):
            p = os.path.join(cls.snap, name)
            data = {"kind": "List", "items": []}
            if append and os.path.exists(p):
                with open(p) as f:
                    data = json.load(f)
            data["items"] += items
            with open(p, "w") as f:
                json.dump(data, f)

        # Add a policy-capable CNI DaemonSet in kube-system
        write("daemonsets.apps.json", [{
            "apiVersion": "apps/v1", "kind": "DaemonSet",
            "metadata": {"name": "calico-node", "namespace": "kube-system"},
            "spec": {"selector": {"matchLabels": {"k8s-app": "calico-node"}},
                     "template": {"metadata": {"labels": {"k8s-app": "calico-node"}},
                                  "spec": {"containers": [{"name": "calico-node", "image": "calico/node:v3.26"}]}}},
            "status": {"desiredNumberScheduled": 1, "currentNumberScheduled": 1, "numberReady": 1},
        }], append=True)

        # Add namespace 'locked' with full default-deny + DNS egress + narrow policy (clean)
        # and namespace 'exposed' with broad rules, uncovered pod, partial DNS (UDP only)
        write("namespaces.json", [
            {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "locked", "labels": {"kubernetes.io/metadata.name": "locked"}}},
            {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "exposed", "labels": {"kubernetes.io/metadata.name": "exposed"}}},
        ], append=True)
        write("deployments.apps.json", [
            {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "web", "namespace": "locked"},
             "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "web"}},
                      "template": {"metadata": {"labels": {"app": "web"}},
                                   "spec": {"containers": [{"name": "web", "image": "nginx", "ports": [{"containerPort": 8080, "protocol": "TCP"}]}]}}}},
            {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "api", "namespace": "exposed"},
             "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "api"}},
                      "template": {"metadata": {"labels": {"app": "api"}},
                                   "spec": {"containers": [{"name": "api", "image": "app",
                                                            "env": [{"name": "DB_HOST", "value": "db"}],
                                                            "ports": [{"name": "http", "containerPort": 8080, "protocol": "TCP"}]}]}}}},
            {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "worker", "namespace": "exposed"},
             "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "worker"}},
                      "template": {"metadata": {"labels": {"app": "worker"}},
                                   "spec": {"containers": [{"name": "worker", "image": "worker"}]}}}},
        ], append=True)
        write("pods.json", [
            {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "web-1", "namespace": "locked",
             "labels": {"app": "web"}, "ownerReferences": [{"kind": "Deployment", "name": "web", "uid": "u-web"}]},
             "spec": {"containers": [{"name": "web", "image": "nginx", "ports": [{"containerPort": 8080, "protocol": "TCP"}]}]},
             "status": {"phase": "Running", "podIP": "10.0.1.10"}},
            {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "api-1", "namespace": "exposed",
             "labels": {"app": "api"}, "ownerReferences": [{"kind": "Deployment", "name": "api", "uid": "u-api"}]},
             "spec": {"containers": [{"name": "api", "image": "app",
                                      "env": [{"name": "DB_HOST", "value": "db"}],
                                      "ports": [{"name": "http", "containerPort": 8080, "protocol": "TCP"}]}]},
             "status": {"phase": "Running", "podIP": "10.0.2.10"}},
            {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "worker-1", "namespace": "exposed",
             "labels": {"app": "worker"}, "ownerReferences": [{"kind": "Deployment", "name": "worker", "uid": "u-worker"}]},
             "spec": {"containers": [{"name": "worker", "image": "worker"}]},
             "status": {"phase": "Running", "podIP": "10.0.2.11"}},
        ], append=True)
        write("services.json", [
            {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "api", "namespace": "exposed"},
             "spec": {"selector": {"app": "api"}, "ports": [{"port": 80, "targetPort": 8080, "protocol": "TCP"}]}},
            {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "db", "namespace": "exposed"},
             "spec": {"selector": {"app": "db"}, "ports": [{"port": 5432, "targetPort": 5432, "protocol": "TCP"}]}},
        ], append=True)
        write("networkpolicies.networking.k8s.io.json", [
            np_obj("default-deny-all", "locked", {"podSelector": {}, "policyTypes": ["Ingress", "Egress"]}),
            np_obj("web-dns", "locked", {
                "podSelector": {"matchLabels": {"app": "web"}}, "policyTypes": ["Egress"],
                "egress": [{"to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
                                    "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}}}],
                            "ports": [{"port": 53, "protocol": "UDP"}, {"port": 53, "protocol": "TCP"}]}]}),
            np_obj("broad-ingress", "exposed", {
                "podSelector": {"matchLabels": {"app": "api"}}, "policyTypes": ["Ingress"],
                "ingress": [
                    {"from": [{"ipBlock": {"cidr": "0.0.0.0/0"}}]},
                    {"from": [{}], "ports": [{"port": 8080, "protocol": "TCP"}]},
                    {"from": [{"namespaceSelector": {}}], "ports": [{"port": 8080, "protocol": "TCP"}]},
                ]}),
            np_obj("api-egress-udp-only", "exposed", {
                "podSelector": {"matchLabels": {"app": "api"}}, "policyTypes": ["Egress"],
                "egress": [{"to": [{"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}},
                                    "podSelector": {"matchLabels": {"k8s-app": "kube-dns"}}}],
                            "ports": [{"port": 53, "protocol": "UDP"}]}]}),
        ], append=True)

        cls.repo = os.path.join(cls.tmp, "repo")
        os.makedirs(cls.repo)
        with open(os.path.join(cls.repo, "netpol.yaml"), "w") as f:
            f.write("apiVersion: networking.k8s.io/v1\nkind: NetworkPolicy\nmetadata:\n  name: broad-ingress\n"
                    "  namespace: exposed\n---\napiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: worker\n"
                    "  namespace: exposed\n")
        cls.db = os.path.join(cls.tmp, "netpol.db")
        rc, out = run("snapshot", "--from", cls.snap, "--db", cls.db)
        assert rc == 0, out

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def q(self, *argv, rc=0):
        code, out = run("netpol", *argv, "--db", self.db, "--no-refresh")
        self.assertEqual(code, rc, out)
        return out

    def test_cni_detected_and_locked_namespace_clean(self):
        out = self.q("-n", "locked", "--no-repo")
        self.assertIn("policy-capable CNI found (calico)", out)
        self.assertIn("default-deny gaps: none", out)
        self.assertIn("uncovered workloads: none", out)
        self.assertIn("overly broad rules: none", out)
        self.assertIn("missing DNS egress: none", out)

    def test_exposed_namespace_gaps_broad_rules_and_partial_dns(self):
        out = self.q("-n", "exposed", "--repo", self.repo)
        self.assertIn("exposed: missing default-deny Ingress and Egress", out)
        self.assertIn("Deployment/exposed/worker: uncovered (no Ingress or Egress NetworkPolicy)", out)
        self.assertIn("defined at netpol.yaml:8", out)
        self.assertIn("0.0.0.0/0", out)
        self.assertIn("empty peer '{}'", out)
        self.assertIn("empty namespaceSelector '{}'", out)
        self.assertIn("missing ports restriction", out)
        self.assertIn("NetworkPolicy/exposed/broad-ingress", out)
        self.assertIn("defined at netpol.yaml:2", out)
        self.assertIn("53/TCP", out)

    def test_author_workload_and_offline_from_dir(self):
        # Verify --from DIR works completely offline with zero writes
        rc, out = run("netpol", "deploy/api", "-n", "exposed", "--author", "--from", self.snap, "--repo", self.repo)
        self.assertEqual(rc, 0, out)
        self.assertIn("kind: NetworkPolicy", out)
        self.assertIn("namespace: exposed", out)
        self.assertIn("app: api", out)
        self.assertIn("port: 8080", out)
        self.assertIn("k8s-app: kube-dns", out)
        self.assertIn("port: 53", out)
        self.assertIn("protocol: UDP", out)
        self.assertIn("protocol: TCP", out)
        # broad 0.0.0.0/0 / {} rules must NOT be copied into least-privilege authored output
        self.assertNotIn("0.0.0.0/0", out.split("authored least-privilege NetworkPolicies:")[-1])

    def test_not_collected_networkpolicies(self):
        nc_snap = os.path.join(self.tmp, "nc_snap")
        shutil.copytree(FIXTURE, nc_snap)
        os.remove(os.path.join(nc_snap, "networkpolicies.networking.k8s.io.json"))
        meta_p = os.path.join(nc_snap, "meta.json")
        with open(meta_p) as f:
            meta = json.load(f)
        meta["errors"] = ["networkpolicies.networking.k8s.io: forbidden"]
        with open(meta_p, "w") as f:
            json.dump(meta, f)
        rc, out = run("netpol", "--from", nc_snap, "--no-repo")
        self.assertEqual(rc, 0, out)
        self.assertIn("not collected: NetworkPolicy", out)



class Scaling(unittest.TestCase):
    """`scaling`: HPA, VPA, PDB, and multi-replica resilience audit (2026-12-12)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="kubegraph-scaling-")
        snap = os.path.join(cls.tmp, "snap")
        os.makedirs(snap)
        with open(os.path.join(snap, "meta.json"), "w") as f:
            json.dump({"context": "scaling-test", "server": "v1.29.2", "taken_at": time.time(), "errors": []}, f)
        with open(os.path.join(snap, "api-resources.json"), "w") as f:
            json.dump([
                {"kind": "Namespace", "group": "", "name": "namespaces", "namespaced": False, "short": ["ns"]},
                {"kind": "Deployment", "group": "apps", "name": "deployments", "namespaced": True, "short": ["deploy"]},
                {"kind": "StatefulSet", "group": "apps", "name": "statefulsets", "namespaced": True, "short": ["sts"]},
                {"kind": "Pod", "group": "", "name": "pods", "namespaced": True, "short": ["po"]},
                {"kind": "HorizontalPodAutoscaler", "group": "autoscaling", "name": "horizontalpodautoscalers", "namespaced": True, "short": ["hpa"]},
                {"kind": "VerticalPodAutoscaler", "group": "autoscaling.k8s.io", "name": "verticalpodautoscalers", "namespaced": True, "short": ["vpa"]},
                {"kind": "PodDisruptionBudget", "group": "policy", "name": "poddisruptionbudgets", "namespaced": True, "short": ["pdb"]},
            ], f)

        def write(fname, items):
            with open(os.path.join(snap, fname), "w") as f:
                json.dump({"apiVersion": "v1", "kind": "List", "items": items}, f)

        def deploy(ns, name, replicas, labels, reqs=None, spread=False, anti=False):
            ps = {"containers": [{"name": "app", "image": "app:1", "resources": {"requests": reqs} if reqs is not None else {}}]}
            if spread:
                ps["topologySpreadConstraints"] = [{"maxSkew": 1, "topologyKey": "topology.kubernetes.io/zone",
                                                    "whenUnsatisfiable": "DoNotSchedule", "labelSelector": {"matchLabels": labels}}]
            if anti:
                ps["affinity"] = {"podAntiAffinity": {"preferredDuringSchedulingIgnoredDuringExecution": [
                    {"weight": 100, "podAffinityTerm": {"labelSelector": {"matchLabels": labels}, "topologyKey": "kubernetes.io/hostname"}}
                ]}}
            return {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": name, "namespace": ns},
                    "spec": {"replicas": replicas, "selector": {"matchLabels": labels},
                             "template": {"metadata": {"labels": labels}, "spec": ps}},
                    "status": {"replicas": replicas, "readyReplicas": replicas, "availableReplicas": replicas}}

        def pod(ns, name, labels, reqs=None):
            return {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": name, "namespace": ns, "labels": labels},
                    "spec": {"nodeName": "node-a", "containers": [{"name": "app", "image": "app:1",
                             "resources": {"requests": reqs} if reqs is not None else {}}]},
                    "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}]}}

        write("namespaces.json", [
            {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "prod"}},
            {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "pr-42"}},
            {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "kube-system"}},
        ])
        write("deployments.apps.json", [
            deploy("prod", "v1-noreq", 2, {"app": "v1-noreq"}, spread=True),
            deploy("prod", "v2-nomem", 2, {"app": "v2-nomem"}, reqs={"cpu": "100m"}, spread=True),
            deploy("prod", "api-ok", 2, {"app": "api-ok"}, reqs={"cpu": "200m", "memory": "256Mi"}, spread=True),
            deploy("prod", "at-max", 5, {"app": "at-max"}, reqs={"cpu": "100m"}, spread=True),
            deploy("prod", "at-min", 1, {"app": "at-min"}, reqs={"cpu": "100m"}),
            deploy("prod", "vpa-auto", 2, {"app": "vpa-auto"}, reqs={"cpu": "100m", "memory": "128Mi"}, spread=True),
            deploy("prod", "vpa-rec", 2, {"app": "vpa-rec"}, reqs={"cpu": "100m", "memory": "128Mi"}, spread=True),
            deploy("prod", "vpa-off", 2, {"app": "vpa-off"}, reqs={"cpu": "100m", "memory": "128Mi"}, spread=True),
            deploy("prod", "unprotected", 3, {"app": "unprotected"}, reqs={"cpu": "100m"}),
            deploy("prod", "singleton", 1, {"app": "singleton"}, reqs={"cpu": "100m"}),
            deploy("prod", "guarded-anti", 2, {"app": "guarded-anti"}, reqs={"cpu": "100m"}, anti=True),
            deploy("pr-42", "preview-svc", 2, {"app": "preview-svc"}, reqs={"cpu": "100m"}),
            deploy("kube-system", "coredns", 2, {"k8s-app": "kube-dns"}, reqs={"cpu": "100m"}),
        ])
        write("statefulsets.apps.json", [
            {"apiVersion": "apps/v1", "kind": "StatefulSet", "metadata": {"name": "db-ok", "namespace": "prod"},
             "spec": {"replicas": 2, "selector": {"matchLabels": {"app": "db-ok"}},
                      "template": {"metadata": {"labels": {"app": "db-ok"}},
                                   "spec": {"affinity": {"podAntiAffinity": {"requiredDuringSchedulingIgnoredDuringExecution": [
                                       {"labelSelector": {"matchLabels": {"app": "db-ok"}}, "topologyKey": "kubernetes.io/hostname"}]}},
                                       "containers": [{"name": "db", "image": "db:1", "resources": {"requests": {"cpu": "100m"}}}]}}},
             "status": {"replicas": 2, "readyReplicas": 2}},
        ])
        write("pods.json", [
            pod("prod", "v1-noreq-0", {"app": "v1-noreq"}),
            pod("prod", "v2-nomem-0", {"app": "v2-nomem"}, {"cpu": "100m"}),
            pod("prod", "api-ok-0", {"app": "api-ok"}, {"cpu": "200m"}),
            pod("prod", "api-ok-1", {"app": "api-ok"}, {"cpu": "200m"}),
            pod("prod", "guarded-anti-0", {"app": "guarded-anti"}, {"cpu": "100m"}),
            pod("prod", "guarded-anti-1", {"app": "guarded-anti"}, {"cpu": "100m"}),
            pod("prod", "db-ok-0", {"app": "db-ok"}, {"cpu": "100m"}),
            pod("prod", "db-ok-1", {"app": "db-ok"}, {"cpu": "100m"}),
            pod("prod", "unprotected-0", {"app": "unprotected"}, {"cpu": "100m"}),
            pod("prod", "unprotected-1", {"app": "unprotected"}, {"cpu": "100m"}),
            pod("prod", "unprotected-2", {"app": "unprotected"}, {"cpu": "100m"}),
            pod("prod", "vpa-auto-0", {"app": "vpa-auto"}, {"cpu": "100m", "memory": "128Mi"}),
            pod("prod", "vpa-auto-1", {"app": "vpa-auto"}, {"cpu": "100m", "memory": "128Mi"}),
        ])
        write("horizontalpodautoscalers.autoscaling.json", [
            {"apiVersion": "autoscaling/v1", "kind": "HorizontalPodAutoscaler",
             "metadata": {"name": "v1-noreq-hpa", "namespace": "prod"},
             "spec": {"scaleTargetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": "v1-noreq"},
                      "maxReplicas": 1, "targetCPUUtilizationPercentage": 70},
             "status": {"currentReplicas": 1, "desiredReplicas": 1}},
            {"apiVersion": "autoscaling/v2", "kind": "HorizontalPodAutoscaler",
             "metadata": {"name": "v2-nomem-hpa", "namespace": "prod"},
             "spec": {"scaleTargetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": "v2-nomem"},
                      "minReplicas": 1, "maxReplicas": 4,
                      "metrics": [{"type": "Resource", "resource": {"name": "memory", "target": {"type": "Utilization", "averageUtilization": 75}}}]},
             "status": {"currentReplicas": 2, "desiredReplicas": 2,
                        "conditions": [{"type": "AbleToScale", "status": "True"}, {"type": "ScalingActive", "status": "True"}]}},
            {"apiVersion": "autoscaling/v2", "kind": "HorizontalPodAutoscaler",
             "metadata": {"name": "api-ok-hpa", "namespace": "prod"},
             "spec": {"scaleTargetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": "api-ok"},
                      "minReplicas": 2, "maxReplicas": 10,
                      "metrics": [{"type": "Resource", "resource": {"name": "cpu", "target": {"type": "Utilization", "averageUtilization": 80}}}]},
             "status": {"currentReplicas": 2, "desiredReplicas": 2,
                        "currentMetrics": [{"type": "Resource", "resource": {"name": "cpu", "current": {"averageUtilization": 30}}}],
                        "conditions": [{"type": "AbleToScale", "status": "True"}, {"type": "ScalingActive", "status": "True"}]}},
            {"apiVersion": "autoscaling/v2", "kind": "HorizontalPodAutoscaler",
             "metadata": {"name": "at-max-hpa", "namespace": "prod"},
             "spec": {"scaleTargetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": "at-max"},
                      "minReplicas": 2, "maxReplicas": 5,
                      "metrics": [{"type": "Resource", "resource": {"name": "cpu", "target": {"type": "Utilization", "averageUtilization": 70}}}]},
             "status": {"currentReplicas": 5, "desiredReplicas": 5,
                        "conditions": [{"type": "ScalingActive", "status": "True"},
                                       {"type": "ScalingLimited", "status": "True", "reason": "TooManyReplicas"}]}},
            {"apiVersion": "autoscaling/v2", "kind": "HorizontalPodAutoscaler",
             "metadata": {"name": "at-min-hpa", "namespace": "prod"},
             "spec": {"scaleTargetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": "at-min"},
                      "maxReplicas": 5,
                      "metrics": [{"type": "Resource", "resource": {"name": "cpu", "target": {"type": "Utilization", "averageUtilization": 70}}}]},
             "status": {"currentReplicas": 1, "desiredReplicas": 3,
                        "currentMetrics": [{"type": "Resource", "resource": {"name": "cpu", "current": {"averageUtilization": 95}}}],
                        "conditions": [{"type": "ScalingActive", "status": "True"}]}},
            {"apiVersion": "autoscaling/v2", "kind": "HorizontalPodAutoscaler",
             "metadata": {"name": "vpa-auto-hpa", "namespace": "prod"},
             "spec": {"scaleTargetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": "vpa-auto"},
                      "minReplicas": 2, "maxReplicas": 6,
                      "metrics": [{"type": "Resource", "resource": {"name": "cpu", "target": {"type": "Utilization", "averageUtilization": 75}}}]},
             "status": {"currentReplicas": 2, "desiredReplicas": 2,
                        "conditions": [{"type": "ScalingActive", "status": "True"}]}},
            {"apiVersion": "autoscaling/v2", "kind": "HorizontalPodAutoscaler",
             "metadata": {"name": "vpa-rec-hpa", "namespace": "prod"},
             "spec": {"scaleTargetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": "vpa-rec"},
                      "minReplicas": 2, "maxReplicas": 6,
                      "metrics": [{"type": "Resource", "resource": {"name": "cpu", "target": {"type": "Utilization", "averageUtilization": 75}}}]},
             "status": {"currentReplicas": 2, "desiredReplicas": 2,
                        "conditions": [{"type": "ScalingActive", "status": "True"}]}},
            {"apiVersion": "autoscaling/v2", "kind": "HorizontalPodAutoscaler",
             "metadata": {"name": "vpa-off-hpa", "namespace": "prod"},
             "spec": {"scaleTargetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": "vpa-off"},
                      "minReplicas": 2, "maxReplicas": 6,
                      "metrics": [{"type": "Resource", "resource": {"name": "cpu", "target": {"type": "Utilization", "averageUtilization": 75}}}]},
             "status": {"currentReplicas": 2, "desiredReplicas": 2,
                        "conditions": [{"type": "ScalingActive", "status": "True"}]}},
        ])
        write("verticalpodautoscalers.autoscaling.k8s.io.json", [
            {"apiVersion": "autoscaling.k8s.io/v1", "kind": "VerticalPodAutoscaler",
             "metadata": {"name": "vpa-auto", "namespace": "prod"},
             "spec": {"targetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": "vpa-auto"},
                      "updatePolicy": {"updateMode": "Auto"}}},
            {"apiVersion": "autoscaling.k8s.io/v1", "kind": "VerticalPodAutoscaler",
             "metadata": {"name": "vpa-rec", "namespace": "prod"},
             "spec": {"targetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": "vpa-rec"},
                      "updatePolicy": {"updateMode": "Recreate"}}},
            {"apiVersion": "autoscaling.k8s.io/v1", "kind": "VerticalPodAutoscaler",
             "metadata": {"name": "vpa-off", "namespace": "prod"},
             "spec": {"targetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": "vpa-off"},
                      "updatePolicy": {"updateMode": "Off"}}},
            {"apiVersion": "autoscaling.k8s.io/v1", "kind": "VerticalPodAutoscaler",
             "metadata": {"name": "vpa-orphan", "namespace": "prod"},
             "spec": {"targetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": "does-not-exist"},
                      "updatePolicy": {"updateMode": "Off"}}},
        ])
        write("poddisruptionbudgets.policy.json", [
            {"apiVersion": "policy/v1", "kind": "PodDisruptionBudget",
             "metadata": {"name": "api-ok-pdb", "namespace": "prod"},
             "spec": {"maxUnavailable": 1, "selector": {"matchLabels": {"app": "api-ok"}}},
             "status": {"currentHealthy": 2, "desiredHealthy": 1, "disruptionsAllowed": 1, "expectedPods": 2}},
            {"apiVersion": "policy/v1", "kind": "PodDisruptionBudget",
             "metadata": {"name": "blocking-pdb", "namespace": "prod"},
             "spec": {"minAvailable": 2, "selector": {"matchLabels": {"app": "vpa-auto"}}},
             "status": {"currentHealthy": 2, "desiredHealthy": 2, "disruptionsAllowed": 0, "expectedPods": 2}},
            {"apiVersion": "policy/v1", "kind": "PodDisruptionBudget",
             "metadata": {"name": "orphan-pdb", "namespace": "prod"},
             "spec": {"minAvailable": 1, "selector": {"matchLabels": {"app": "gone"}}},
             "status": {"currentHealthy": 0, "desiredHealthy": 0, "disruptionsAllowed": 0, "expectedPods": 0}},
            {"apiVersion": "policy/v1", "kind": "PodDisruptionBudget",
             "metadata": {"name": "guarded-anti-pdb", "namespace": "prod"},
             "spec": {"maxUnavailable": 1, "selector": {"matchLabels": {"app": "guarded-anti"}}},
             "status": {"currentHealthy": 2, "desiredHealthy": 1, "disruptionsAllowed": 1, "expectedPods": 2}},
            {"apiVersion": "policy/v1", "kind": "PodDisruptionBudget",
             "metadata": {"name": "db-ok-pdb", "namespace": "prod"},
             "spec": {"maxUnavailable": 1, "selector": {"matchLabels": {"app": "db-ok"}}},
             "status": {"currentHealthy": 2, "desiredHealthy": 1, "disruptionsAllowed": 1, "expectedPods": 2}},
            {"apiVersion": "policy/v1", "kind": "PodDisruptionBudget",
             "metadata": {"name": "all-others-pdb", "namespace": "prod"},
             "spec": {"maxUnavailable": 1, "selector": {"matchExpressions": [{"key": "app", "operator": "In",
                      "values": ["v1-noreq", "v2-nomem", "at-max", "vpa-rec", "vpa-off"]}]}}},
        ])
        cls.snap = snap
        cls.repo = os.path.join(cls.tmp, "repo")
        os.makedirs(cls.repo)
        with open(os.path.join(cls.repo, "scaling.yaml"), "w") as f:
            f.write(
                "apiVersion: autoscaling/v1\nkind: HorizontalPodAutoscaler\nmetadata:\n  name: v1-noreq-hpa\n  namespace: prod\n"
                "---\napiVersion: autoscaling.k8s.io/v1\nkind: VerticalPodAutoscaler\nmetadata:\n  name: vpa-auto\n  namespace: prod\n"
                "---\napiVersion: policy/v1\nkind: PodDisruptionBudget\nmetadata:\n  name: blocking-pdb\n  namespace: prod\n"
                "---\napiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: unprotected\n  namespace: prod\n"
            )

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def test_fixture_scaling(self):
        rc, out = run("scaling", "--from", FIXTURE, "--no-repo")
        self.assertEqual(rc, 0, out)
        self.assertIn("note: no VerticalPodAutoscaler", out)
        self.assertIn("HorizontalPodAutoscaler/kg-faults/orphan-hpa", out)
        self.assertIn("targets missing Deployment/kg-faults/renamed-away", out)
        self.assertIn("HorizontalPodAutoscaler/kg-faults/no-requests", out)
        self.assertIn("ScalingActive=False", out)
        self.assertIn("PodDisruptionBudget/kg-preview-123/pinned", out)
        self.assertIn("disruptionsAllowed=0", out)
        self.assertIn("Deployment/kg-helm/kg-shop", out)
        self.assertNotIn("Deployment/kg-preview-123/preview-app", out)
        self.assertNotIn("coredns", out)

    def test_vpa_linking_and_conflicts(self):
        rc, used = run("used-by", "deploy/vpa-auto", "-n", "prod", "--from", self.snap, "--no-repo")
        self.assertEqual(rc, 0, used)
        self.assertIn("recommends", used)
        self.assertIn("VerticalPodAutoscaler/prod/vpa-auto", used)

        rc, out = run("scaling", "--from", self.snap, "--repo", self.repo)
        self.assertEqual(rc, 0, out)
        self.assertIn("VerticalPodAutoscaler/prod/vpa-auto (updateMode: Auto) conflicts with HorizontalPodAutoscaler/prod/vpa-auto-hpa", out)
        self.assertIn("VerticalPodAutoscaler/prod/vpa-rec (updateMode: Recreate) conflicts with HorizontalPodAutoscaler/prod/vpa-rec-hpa", out)
        self.assertNotIn("vpa-off (updateMode: Off) conflicts", out)
        self.assertIn("VerticalPodAutoscaler/prod/vpa-orphan", out)
        self.assertIn("targets missing Deployment/prod/does-not-exist", out)
        self.assertIn("defined at scaling.yaml:8", out)

    def test_hpa_requests_and_pegged(self):
        rc, out = run("scaling", "--from", self.snap, "--repo", self.repo)
        self.assertEqual(rc, 0, out)
        self.assertIn("HorizontalPodAutoscaler/prod/v1-noreq-hpa", out)
        self.assertIn("app:cpu", out)
        self.assertIn("minReplicas == maxReplicas (1", out)
        self.assertIn("defined at scaling.yaml:2", out)
        self.assertIn("HorizontalPodAutoscaler/prod/v2-nomem-hpa", out)
        self.assertIn("app:memory", out)
        self.assertIn("HorizontalPodAutoscaler/prod/at-max-hpa", out)
        self.assertIn("pegged at maxReplicas (5/5", out)
        self.assertIn("HorizontalPodAutoscaler/prod/at-min-hpa", out)
        self.assertIn("pegged at minReplicas (1/1", out)
        self.assertNotIn("HorizontalPodAutoscaler/prod/api-ok-hpa", out)

    def test_pdb_and_multi_replica_resilience(self):
        rc, out = run("scaling", "--from", self.snap, "--repo", self.repo)
        self.assertEqual(rc, 0, out)
        self.assertIn("PodDisruptionBudget/prod/blocking-pdb", out)
        self.assertIn("disruptionsAllowed=0", out)
        self.assertNotIn("blocking-pdb  matches 0 pods", out)
        self.assertIn("defined at scaling.yaml:14", out)
        self.assertIn("PodDisruptionBudget/prod/orphan-pdb", out)
        self.assertIn("matches 0 pods", out)
        self.assertNotIn("PodDisruptionBudget/prod/api-ok-pdb", out)
        self.assertIn("Deployment/prod/unprotected (3 replicas): no PDB, no topologySpreadConstraints/podAntiAffinity", out)
        self.assertIn("defined at scaling.yaml:20", out)
        self.assertNotIn("Deployment/prod/api-ok", out)
        self.assertNotIn("Deployment/prod/guarded-anti", out)
        self.assertNotIn("StatefulSet/prod/db-ok", out)
        self.assertNotIn("Deployment/prod/singleton", out)
        self.assertNotIn("Deployment/pr-42/preview-svc", out)
        self.assertNotIn("coredns", out)

    def test_namespace_filter(self):
        rc, out = run("scaling", "-n", "pr-42", "--from", self.snap, "--no-repo")
        self.assertEqual(rc, 0, out)
        self.assertNotIn("blocking-pdb", out)
        self.assertNotIn("unprotected", out)



def _der_tlv(tag, body):
    n = len(body)
    if n < 0x80:
        len_bytes = bytes([n])
    else:
        lb = n.to_bytes((n.bit_length() + 7) // 8, "big")
        len_bytes = bytes([0x80 | len(lb)]) + lb
    return bytes([tag]) + len_bytes + body


def _fake_x509_pem(not_before, not_after, generalized=False):
    t = 0x18 if generalized else 0x17
    validity = _der_tlv(0x30, _der_tlv(t, not_before.encode("ascii")) + _der_tlv(t, not_after.encode("ascii")))
    alg = _der_tlv(0x30, _der_tlv(0x06, b"\x2a\x86\x48\xce\x3d\x04\x03\x02"))
    name = _der_tlv(0x30, b"")
    tbs = _der_tlv(
        0x30,
        _der_tlv(0xA0, _der_tlv(0x02, b"\x02"))
        + _der_tlv(0x02, b"\x01")
        + alg
        + name
        + validity
        + name
        + _der_tlv(0x30, _der_tlv(0x30, b"") + _der_tlv(0x03, b"\x00")),
    )
    cert = _der_tlv(0x30, tbs + alg + _der_tlv(0x03, b"\x00"))
    return "-----BEGIN CERTIFICATE-----\n" + base64.b64encode(cert).decode("ascii") + "\n-----END CERTIFICATE-----\n"


class IngressTls(unittest.TestCase):
    """`ingress`: Ingress, Gateway API, Service backends/ports, TLS Secrets & cert-manager Certificates."""

    PRIV_SENTINEL = "SUPER_SECRET_TLS_KEY_DO_NOT_STORE"

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="kubegraph-ingress-")
        cls.snap = os.path.join(cls.tmp, "snap")
        os.makedirs(cls.snap)
        # Fixed snapshot clock: 2026-10-10T00:00:00Z -> 1791590400
        cls.taken_at = 1791590400.0
        with open(os.path.join(cls.snap, "meta.json"), "w") as f:
            json.dump({"context": "ing-test", "taken_at": cls.taken_at, "server": "v1.29.4", "errors": []}, f)
        with open(os.path.join(cls.snap, "api-resources.json"), "w") as f:
            json.dump([
                {"name": "services", "short": ["svc"], "group": "", "namespaced": True, "kind": "Service"},
                {"name": "secrets", "short": [], "group": "", "namespaced": True, "kind": "Secret"},
                {"name": "pods", "short": ["po"], "group": "", "namespaced": True, "kind": "Pod"},
                {"name": "ingresses", "short": ["ing"], "group": "networking.k8s.io", "namespaced": True, "kind": "Ingress"},
                {"name": "ingressclasses", "short": [], "group": "networking.k8s.io", "namespaced": False, "kind": "IngressClass"},
                {"name": "gateways", "short": ["gtw"], "group": "gateway.networking.k8s.io", "namespaced": True, "kind": "Gateway"},
                {"name": "httproutes", "short": [], "group": "gateway.networking.k8s.io", "namespaced": True, "kind": "HTTPRoute"},
                {"name": "gatewayclasses", "short": [], "group": "gateway.networking.k8s.io", "namespaced": False, "kind": "GatewayClass"},
                {"name": "certificates", "short": ["cert"], "group": "cert-manager.io", "namespaced": True, "kind": "Certificate"},
                {"name": "clusterissuers", "short": [], "group": "cert-manager.io", "namespaced": False, "kind": "ClusterIssuer"},
            ], f)

        def write(name, items):
            with open(os.path.join(cls.snap, name), "w") as f:
                json.dump({"apiVersion": "v1", "kind": "List", "items": items}, f)

        write("pods.json", [
            {"apiVersion": "v1", "kind": "Pod",
             "metadata": {"name": "web-0", "namespace": "app", "labels": {"app": "web"}},
             "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}]}},
            {"apiVersion": "v1", "kind": "Pod",
             "metadata": {"name": "api-0", "namespace": "backend", "labels": {"app": "api"}},
             "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}]}},
        ])
        write("services.json", [
            {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "web", "namespace": "app"},
             "spec": {"selector": {"app": "web"}, "ports": [{"name": "http", "port": 80, "targetPort": 8080}]}},
            {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "empty-svc", "namespace": "app"},
             "spec": {"selector": {"app": "nobody"}, "ports": [{"name": "http", "port": 80, "targetPort": 8080}]}},
            {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "api", "namespace": "backend"},
             "spec": {"selector": {"app": "api"}, "ports": [{"name": "http", "port": 8080, "targetPort": 8080}]}},
        ])
        expiring_pem = _fake_x509_pem("260901000000Z", "261020000000Z") + _fake_x509_pem("200101000000Z", "350101000000Z")
        valid_pem = _fake_x509_pem("260101000000Z", "280101000000Z")
        key_b64 = base64.b64encode(cls.PRIV_SENTINEL.encode("ascii")).decode("ascii")
        write("secrets.json", [
            {"apiVersion": "v1", "kind": "Secret", "type": "kubernetes.io/tls",
             "metadata": {"name": "expiring-tls", "namespace": "app"},
             "data": {"tls.crt": base64.b64encode(expiring_pem.encode("ascii")).decode("ascii"), "tls.key": key_b64}},
            {"apiVersion": "v1", "kind": "Secret", "type": "kubernetes.io/tls",
             "metadata": {"name": "bad-tls", "namespace": "app"},
             "data": {"tls.crt": base64.b64encode(b"corrupt").decode("ascii"), "tls.key": key_b64}},
            {"apiVersion": "v1", "kind": "Secret", "type": "kubernetes.io/tls",
             "metadata": {"name": "incomplete-tls", "namespace": "app"},
             "data": {"tls.crt": base64.b64encode(valid_pem.encode("ascii")).decode("ascii")}},
            {"apiVersion": "v1", "kind": "Secret", "type": "kubernetes.io/tls",
             "metadata": {"name": "gw-tls", "namespace": "certs"},
             "data": {"tls.crt": base64.b64encode(valid_pem.encode("ascii")).decode("ascii"), "tls.key": key_b64}},
        ])
        write("ingressclasses.networking.k8s.io.json", [
            {"apiVersion": "networking.k8s.io/v1", "kind": "IngressClass",
             "metadata": {"name": "nginx"}, "spec": {"controller": "k8s.io/ingress-nginx"}},
        ])
        write("ingresses.networking.k8s.io.json", [
            # Port mismatch + expiring TLS + conflicting rule with ing-dup + missing IngressClass
            {"apiVersion": "networking.k8s.io/v1", "kind": "Ingress",
             "metadata": {"name": "ing-main", "namespace": "app"},
             "spec": {
                 "ingressClassName": "missing-class",
                 "defaultBackend": {"service": {"name": "fallback-missing", "port": {"number": 80}}},
                 "tls": [{"hosts": ["web.example.com"], "secretName": "expiring-tls"}],
                 "rules": [
                     {"host": "web.example.com", "http": {"paths": [
                         {"path": "/", "pathType": "Prefix",
                          "backend": {"service": {"name": "web", "port": {"number": 8443}}}},
                     ]}},
                     {"host": "plain.example.com", "http": {"paths": [
                         {"path": "/v1", "pathType": "Prefix",
                          "backend": {"service": {"name": "empty-svc", "port": {"name": "missing-port"}}}},
                     ]}},
                 ],
             }},
            # Duplicate host/path + unencrypted HTTP-only + missing TLS Secret + incomplete TLS Secret
            {"apiVersion": "networking.k8s.io/v1", "kind": "Ingress",
             "metadata": {"name": "ing-dup", "namespace": "app"},
             "spec": {
                 "ingressClassName": "nginx",
                 "tls": [{"hosts": ["bad.example.com"], "secretName": "bad-tls"},
                         {"hosts": ["inc.example.com"], "secretName": "incomplete-tls"},
                         {"hosts": ["gone.example.com"], "secretName": "missing-tls"}],
                 "rules": [
                     {"host": "web.example.com", "http": {"paths": [
                         {"path": "/", "pathType": "Prefix",
                          "backend": {"service": {"name": "web", "port": {"number": 80}}}},
                     ]}},
                 ],
             }},
        ])
        write("gatewayclasses.gateway.networking.k8s.io.json", [
            {"apiVersion": "gateway.networking.k8s.io/v1", "kind": "GatewayClass",
             "metadata": {"name": "gke-l7"},
             "status": {"conditions": [{"type": "Accepted", "status": "True"}]}},
        ])
        write("gateways.gateway.networking.k8s.io.json", [
            {"apiVersion": "gateway.networking.k8s.io/v1", "kind": "Gateway",
             "metadata": {"name": "main-gw", "namespace": "app"},
             "spec": {
                 "gatewayClassName": "missing-gwclass",
                 "listeners": [
                     {"name": "http", "port": 80, "protocol": "HTTP"},
                     {"name": "https", "port": 443, "protocol": "HTTPS",
                      "tls": {"mode": "Terminate", "certificateRefs": [
                          {"name": "gw-tls", "namespace": "certs"}
                      ]}},
                 ],
             }},
        ])
        write("httproutes.gateway.networking.k8s.io.json", [
            {"apiVersion": "gateway.networking.k8s.io/v1", "kind": "HTTPRoute",
             "metadata": {"name": "api-route", "namespace": "app"},
             "spec": {
                 "parentRefs": [{"name": "main-gw", "namespace": "app"}],
                 "hostnames": ["api.example.com"],
                 "rules": [
                     {"matches": [{"path": {"type": "PathPrefix", "value": "/api"}}],
                      "backendRefs": [{"name": "api", "namespace": "backend", "port": 9090}]},
                 ],
             }},
        ])
        write("clusterissuers.cert-manager.io.json", [
            {"apiVersion": "cert-manager.io/v1", "kind": "ClusterIssuer",
             "metadata": {"name": "letsencrypt-prod"},
             "status": {"conditions": [{"type": "Ready", "status": "False", "reason": "ErrVerifyACMEAccount",
                                        "message": "ACME registration failed"}]}},
        ])
        write("certificates.cert-manager.io.json", [
            {"apiVersion": "cert-manager.io/v1", "kind": "Certificate",
             "metadata": {"name": "api-cert", "namespace": "app"},
             "spec": {"secretName": "api-cert-secret", "issuerRef": {"name": "letsencrypt-prod", "kind": "ClusterIssuer"}},
             "status": {
                 "notAfter": "2026-10-15T00:00:00Z",
                 "renewalTime": "2026-10-05T00:00:00Z",
                 "conditions": [{"type": "Ready", "status": "False", "reason": "Issuing", "message": "Waiting for issuer"}],
             }},
        ])

        cls.repo = os.path.join(cls.tmp, "repo")
        os.makedirs(cls.repo)
        with open(os.path.join(cls.repo, "ingress.yaml"), "w") as f:
            f.write("apiVersion: networking.k8s.io/v1\nkind: Ingress\nmetadata:\n  name: ing-main\n  namespace: app\n")
        cls.saved_dir = os.path.join(cls.tmp, "saved")
        cls.db = os.path.join(cls.tmp, "ing.db")
        rc, out = run("snapshot", "--from", cls.snap, "--db", cls.db, "--save", cls.saved_dir)
        assert rc == 0, out

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def test_private_key_never_stored_in_sqlite_or_save_dir(self):
        key_b64 = base64.b64encode(self.PRIV_SENTINEL.encode("ascii")).decode("ascii")
        con = sqlite3.connect(self.db)
        dump = "\n".join(r[0] or "" for r in con.execute("SELECT raw FROM nodes"))
        con.close()
        for needle in (self.PRIV_SENTINEL, key_b64):
            self.assertNotIn(needle, dump)
        for fn in os.listdir(self.saved_dir):
            with open(os.path.join(self.saved_dir, fn)) as f:
                txt = f.read()
            for needle in (self.PRIV_SENTINEL, key_b64):
                self.assertNotIn(needle, txt, fn)

    def test_gateway_and_certmanager_linking(self):
        rc, out = run("used-by", "svc/backend/api", "--db", self.db, "--no-refresh", "--no-repo")
        self.assertEqual(rc, 0, out)
        self.assertIn("HTTPRoute/app/api-route", out)
        rc, out = run("used-by", "Secret/certs/gw-tls", "--db", self.db, "--no-refresh", "--no-repo")
        self.assertEqual(rc, 0, out)
        self.assertIn("Gateway/app/main-gw", out)
        rc, out = run("why", "Certificate/app/api-cert", "--db", self.db, "--no-refresh", "--no-repo")
        self.assertEqual(rc, 0, out)
        self.assertIn("ClusterIssuer/letsencrypt-prod", out)

    def test_ingress_audit_all_checks(self):
        rc, out = run("ingress", "--db", self.db, "--no-refresh", "--repo", self.repo)
        self.assertEqual(rc, 0, out)
        # Missing defaultBackend, dangling Service, port mismatches (Ingress + HTTPRoute)
        self.assertIn("Service/app/fallback-missing", out)
        self.assertIn("Service/app/empty-svc", out)
        self.assertIn("8443", out)
        self.assertIn("missing-port", out)
        self.assertIn("9090", out)
        # Unencrypted HTTP-only routes
        self.assertIn("plain.example.com", out)
        self.assertIn("Gateway/app/main-gw", out)
        # TLS Secrets (expiring, malformed, incomplete, missing) + Certificate/ClusterIssuer
        self.assertIn("Secret/app/expiring-tls", out)
        self.assertIn("Secret/app/bad-tls", out)
        self.assertIn("Secret/app/incomplete-tls", out)
        self.assertIn("Secret/app/missing-tls", out)
        self.assertIn("Certificate/app/api-cert", out)
        self.assertIn("ClusterIssuer/letsencrypt-prod", out)
        # Conflicting host/path rules
        self.assertIn("web.example.com", out)
        self.assertIn("ing-dup", out)
        # Missing IngressClass & GatewayClass
        self.assertIn("missing-class", out)
        self.assertIn("missing-gwclass", out)
        # Manifest mapping
        self.assertIn("defined at ingress.yaml:2", out)
        # Private key never printed
        self.assertNotIn(self.PRIV_SENTINEL, out)

    def test_ingress_from_dir_offline_and_absent_crds(self):
        rc, out = run("ingress", "--from", FIXTURE, "--no-repo")
        self.assertEqual(rc, 0, out)
        self.assertIn("Gateway API CRDs", out)
        self.assertIn("cert-manager CRDs", out)
        self.assertIn("Ingress/kg-faults/shop", out)
        self.assertIn("shop-frontend", out)


class Hygiene(unittest.TestCase):
    """`hygiene`: Secret and ConfigMap hygiene without reading or storing Secret values."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="kubegraph-hygiene-")
        cls.snap = os.path.join(cls.tmp, "snap")
        shutil.copytree(FIXTURE, cls.snap)

        def write(name, items, append=False):
            p = os.path.join(cls.snap, name)
            data = {"kind": "List", "items": []}
            if append and os.path.exists(p):
                with open(p) as f:
                    data = json.load(f)
            data["items"] += items
            with open(p, "w") as f:
                json.dump(data, f)

        write("secrets.json", [
            {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
             "metadata": {"name": "unused-secret", "namespace": "app", "creationTimestamp": "2026-10-01T00:00:00Z"},
             "data": {"token": "c3VwZXJfc2VjcmV0X3B3"}},
            {"apiVersion": "v1", "kind": "Secret", "type": "Opaque", "immutable": True,
             "metadata": {"name": "used-secret", "namespace": "app", "creationTimestamp": "2026-10-01T00:00:00Z"},
             "data": {"api_key": "bGl2ZV9zZWNyZXQ="}},
            {"apiVersion": "v1", "kind": "Secret", "type": "kubernetes.io/service-account-token",
             "metadata": {"name": "sa-tok-abc", "namespace": "app",
                          "annotations": {"kubernetes.io/service-account.name": "api-sa"},
                          "creationTimestamp": "2026-10-01T00:00:00Z"},
             "data": {"token": "dG9r"}},
        ], append=True)
        write("configmaps.json", [
            {"apiVersion": "v1", "kind": "ConfigMap",
             "metadata": {"name": "unused-cm", "namespace": "app", "creationTimestamp": "2026-10-01T00:00:00Z"},
             "data": {"DB_PASSWORD": "super_secret_pw", "AUTH_URL": "https://auth.example.com", "TOKEN_TTL": "3600"}},
            {"apiVersion": "v1", "kind": "ConfigMap", "immutable": True,
             "metadata": {"name": "benign-cm", "namespace": "app", "creationTimestamp": "2026-10-01T00:00:00Z"},
             "data": {"AUTH_URL": "https://auth.example.com", "AUTH_MODE": "oidc", "TOKEN_TTL": "60",
                      "KEY_PREFIX": "v1", "PUBLIC_KEY": "ssh-ed25519 AAAA", "OAUTH_ISSUER": "https://idp.example.com",
                      "ca.crt": "PEM", "Corefile": ".:53", "index.html": "ok", "mode": "prod", "config.conf": "a=1"}},
        ], append=True)
        write("serviceaccounts.json", [
            {"apiVersion": "v1", "kind": "ServiceAccount", "automountServiceAccountToken": False,
             "metadata": {"name": "hardened-sa", "namespace": "app", "creationTimestamp": "2026-10-01T00:00:00Z"}},
            {"apiVersion": "v1", "kind": "ServiceAccount",
             "metadata": {"name": "api-sa", "namespace": "app", "creationTimestamp": "2026-10-01T00:00:00Z"}},
        ], append=True)
        write("roles.rbac.authorization.k8s.io.json", [
            rbac_obj("Role", "pod-reader", "app", rules=[{"apiGroups": [""], "resources": ["pods"], "verbs": ["get"]}]),
        ], append=True)
        write("rolebindings.rbac.authorization.k8s.io.json", [
            binding("RoleBinding", "api-sa-read", "Role", "pod-reader", ["sa:app/api-sa"], ns="app"),
        ], append=True)
        write("deployments.apps.json", [
            {"apiVersion": "apps/v1", "kind": "Deployment",
             "metadata": {"name": "api", "namespace": "app", "creationTimestamp": "2026-10-01T00:00:00Z"},
             "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "api"}},
                      "template": {"metadata": {"labels": {"app": "api"}},
                                   "spec": {"serviceAccountName": "api-sa",
                                            "containers": [{"name": "api", "image": "app:1.0",
                                                            "envFrom": [{"secretRef": {"name": "used-secret"}},
                                                                        {"configMapRef": {"name": "benign-cm"}}],
                                                            "env": [{"name": "API_TOKEN", "value": "live_secret"},
                                                                    {"name": "AUTH_URL", "value": "https://auth.example.com"},
                                                                    {"name": "AUTH_MODE", "value": "oidc"},
                                                                    {"name": "TOKEN_TTL", "value": "300"},
                                                                    {"name": "KEY_PREFIX", "value": "k_"},
                                                                    {"name": "PUBLIC_KEY", "value": "pub"},
                                                                    {"name": "OAUTH_ISSUER", "value": "https://idp"}]}]}}}},
            {"apiVersion": "apps/v1", "kind": "Deployment",
             "metadata": {"name": "worker", "namespace": "app", "creationTimestamp": "2026-10-01T00:00:00Z"},
             "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "worker"}},
                      "template": {"metadata": {"labels": {"app": "worker"}},
                                   "spec": {"serviceAccountName": "hardened-sa",
                                            "containers": [{"name": "worker", "image": "worker:1.0"}]}}}},
            {"apiVersion": "apps/v1", "kind": "Deployment",
             "metadata": {"name": "override-pod", "namespace": "app", "creationTimestamp": "2026-10-01T00:00:00Z"},
             "spec": {"replicas": 1, "selector": {"matchLabels": {"app": "override-pod"}},
                      "template": {"metadata": {"labels": {"app": "override-pod"}},
                                   "spec": {"serviceAccountName": "hardened-sa", "automountServiceAccountToken": True,
                                            "containers": [{"name": "c", "image": "worker:1.0"}]}}}},
        ], append=True)
        write("pods.json", [
            {"apiVersion": "v1", "kind": "Pod",
             "metadata": {"name": "api-1", "namespace": "app", "creationTimestamp": "2026-10-01T00:00:00Z",
                          "ownerReferences": [{"kind": "Deployment", "name": "api", "uid": ""}]},
             "spec": {"serviceAccountName": "api-sa",
                      "containers": [{"name": "api", "image": "app:1.0",
                                      "envFrom": [{"secretRef": {"name": "used-secret"}},
                                                  {"configMapRef": {"name": "benign-cm"}}],
                                      "env": [{"name": "API_TOKEN", "value": "live_secret"},
                                              {"name": "AUTH_URL", "value": "https://auth.example.com"},
                                              {"name": "AUTH_MODE", "value": "oidc"},
                                              {"name": "TOKEN_TTL", "value": "300"},
                                              {"name": "KEY_PREFIX", "value": "k_"},
                                              {"name": "PUBLIC_KEY", "value": "pub"},
                                              {"name": "OAUTH_ISSUER", "value": "https://idp"}]}]}},
            {"apiVersion": "v1", "kind": "Pod",
             "metadata": {"name": "worker-1", "namespace": "app", "creationTimestamp": "2026-10-01T00:00:00Z",
                          "ownerReferences": [{"kind": "Deployment", "name": "worker", "uid": ""}]},
             "spec": {"serviceAccountName": "hardened-sa",
                      "containers": [{"name": "worker", "image": "worker:1.0"}]}},
            {"apiVersion": "v1", "kind": "Pod",
             "metadata": {"name": "override-pod-1", "namespace": "app", "creationTimestamp": "2026-10-01T00:00:00Z",
                          "ownerReferences": [{"kind": "Deployment", "name": "override-pod", "uid": ""}]},
             "spec": {"serviceAccountName": "hardened-sa", "automountServiceAccountToken": True,
                      "containers": [{"name": "c", "image": "worker:1.0"}]}},
        ], append=True)

        cls.db = os.path.join(cls.tmp, "h.db")
        rc, out = run("snapshot", "--from", cls.snap, "--db", cls.db)
        assert rc == 0, out
        cls.repo = os.path.join(cls.tmp, "repo")
        os.makedirs(cls.repo)
        with open(os.path.join(cls.repo, "secrets.yaml"), "w") as f:
            f.write("apiVersion: v1\nkind: Secret\nmetadata:\n  name: unused-secret\n  namespace: app\n"
                    "data:\n  token: dG9r\n"
                    "---\napiVersion: external-secrets.io/v1beta1\nkind: ExternalSecret\n"
                    "metadata:\n  name: used-secret\n  namespace: app\n"
                    "---\napiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: api\n  namespace: app\n")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def test_hygiene_findings_and_benign_exclusions(self):
        rc, out = run("hygiene", "-n", "app", "--db", self.db, "--no-refresh", "--repo", self.repo)
        self.assertEqual(rc, 0, out)
        # Unused Secret & ConfigMap, excluding SA token secret
        self.assertIn("Secret/app/unused-secret", out)
        self.assertIn("ConfigMap/app/unused-cm", out)
        self.assertNotIn("Secret/app/sa-tok-abc", out)
        self.assertNotIn("ConfigMap/app/benign-cm", out.split("unused")[1].split("\n\n")[0])
        # Secret-like key in ConfigMap & literal Pod env, excluding benign names
        self.assertIn("DB_PASSWORD", out)
        self.assertIn("API_TOKEN", out)
        for benign in ("AUTH_URL", "AUTH_MODE", "TOKEN_TTL", "KEY_PREFIX", "PUBLIC_KEY", "OAUTH_ISSUER",
                       "ca.crt", "Corefile", "index.html", "config.conf"):
            self.assertNotIn(benign, out)
        # envFrom over-exposure
        self.assertIn("envFrom", out)
        self.assertIn("used-secret", out)
        # Missing immutable: true on unused-secret & unused-cm, not on immutable benign-cm/used-secret
        imm_sec = out.split("immutable")[1]
        self.assertIn("ConfigMap/app/unused-cm", imm_sec)
        self.assertNotIn("ConfigMap/app/benign-cm", imm_sec.split("\n\n")[0])
        # Unencrypted repo Secret manifest vs ExternalSecret
        self.assertIn("secrets.yaml:2", out)
        self.assertIn("ExternalSecret", out)
        # SA automount inheritance: api (api-sa with RBAC) & override-pod flagged; worker (hardened-sa) NOT flagged
        sa_sec = out.split("\nautomounted ServiceAccount tokens:")[1]
        self.assertIn("Deployment/app/api", sa_sec)
        self.assertIn("Deployment/app/override-pod", sa_sec)
        self.assertNotIn("Deployment/app/worker", sa_sec.split("Limits:")[0])
        # Limits note & secret values never stored/printed
        self.assertIn("Limits:", out)
        self.assertIn("dataKeys", out)
        self.assertIn("k8s-manifest-review", out)
        dump = "\n".join(r[0] or "" for r in sqlite3.connect(self.db).execute("SELECT raw FROM nodes"))
        for secret_val in ("live_secret", "super_secret_pw", "c3VwZXJfc2VjcmV0X3B3", "bGl2ZV9zZWNyZXQ"):
            self.assertNotIn(secret_val, dump)
            self.assertNotIn(secret_val, out)

    def test_hygiene_from_dir_offline_and_not_collected(self):
        nosnap = os.path.join(self.tmp, "nosec")
        shutil.copytree(FIXTURE, nosnap)
        os.remove(os.path.join(nosnap, "secrets.json"))
        rc, out = run("hygiene", "--from", nosnap, "--no-repo")
        self.assertEqual(rc, 0, out)
        self.assertIn("not collected: secrets", out)
        rc2, out2 = run("hygiene", "--from", FIXTURE, "--no-repo")
        self.assertEqual(rc2, 0, out2)
        self.assertIn("Limits:", out2)


class CrdAndPodspecLinking(unittest.TestCase):
    """CRD/GitOps linking (ExternalSecret, Certificate, Gateway/HTTPRoute, Flux, ScaledObject)
    and Pod ephemeralContainers + imagePullSecrets."""

    def build_graph(self, items):
        b = kg.Builder([], 1_700_000_000.0)
        b.add_items(items)
        b.link()
        return b

    def test_external_secret_and_certificate_and_gateway_and_flux_links(self):
        items = [
            {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "app"}},
            {"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": "infra"}},
            {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "db-creds", "namespace": "app"}, "data": {"pw": "eA=="}},
            {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "tls-secret", "namespace": "app"}, "data": {"tls.crt": "YQ==", "tls.key": "Yg=="}},
            {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "gw-tls", "namespace": "infra"}, "data": {"tls.crt": "YQ==", "tls.key": "Yg=="}},
            {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "chart-vals", "namespace": "app"}, "data": {"k": "v"}},
            {"apiVersion": "external-secrets.io/v1beta1", "kind": "ClusterSecretStore", "metadata": {"name": "gcp-sm"}, "spec": {}},
            {"apiVersion": "external-secrets.io/v1beta1", "kind": "ExternalSecret", "metadata": {"name": "db-es", "namespace": "app"},
             "spec": {"secretStoreRef": {"name": "gcp-sm", "kind": "ClusterSecretStore"}, "target": {"name": "db-creds"}}},
            {"apiVersion": "cert-manager.io/v1", "kind": "ClusterIssuer", "metadata": {"name": "letsencrypt"}, "spec": {}},
            {"apiVersion": "cert-manager.io/v1", "kind": "Certificate", "metadata": {"name": "web-cert", "namespace": "app"},
             "spec": {"secretName": "tls-secret", "issuerRef": {"name": "letsencrypt", "kind": "ClusterIssuer"}}},
            {"apiVersion": "gateway.networking.k8s.io/v1", "kind": "GatewayClass", "metadata": {"name": "gke-l7"}, "spec": {}},
            {"apiVersion": "gateway.networking.k8s.io/v1", "kind": "Gateway", "metadata": {"name": "main-gw", "namespace": "infra"},
             "spec": {"gatewayClassName": "gke-l7", "listeners": [{"name": "https", "tls": {"certificateRefs": [{"name": "gw-tls"}]}}]}},
            {"apiVersion": "v1", "kind": "Service", "metadata": {"name": "api-svc", "namespace": "app"}, "spec": {"selector": {"app": "api"}}},
            {"apiVersion": "gateway.networking.k8s.io/v1", "kind": "HTTPRoute", "metadata": {"name": "api-route", "namespace": "app"},
             "spec": {"parentRefs": [{"name": "main-gw", "namespace": "infra"}],
                      "rules": [{"backendRefs": [{"name": "api-svc", "port": 80}]}]}},
            {"apiVersion": "source.toolkit.fluxcd.io/v1", "kind": "GitRepository", "metadata": {"name": "platform-repo", "namespace": "app"}, "spec": {}},
            {"apiVersion": "kustomize.toolkit.fluxcd.io/v1", "kind": "Kustomization", "metadata": {"name": "base-infra", "namespace": "app"},
             "spec": {"sourceRef": {"kind": "GitRepository", "name": "platform-repo"}}},
            {"apiVersion": "kustomize.toolkit.fluxcd.io/v1", "kind": "Kustomization", "metadata": {"name": "app-kust", "namespace": "app"},
             "spec": {"sourceRef": {"kind": "GitRepository", "name": "platform-repo"}, "dependsOn": [{"name": "base-infra"}]}},
            {"apiVersion": "source.toolkit.fluxcd.io/v1", "kind": "HelmRepository", "metadata": {"name": "bitnami", "namespace": "app"}, "spec": {}},
            {"apiVersion": "helm.toolkit.fluxcd.io/v2", "kind": "HelmRelease", "metadata": {"name": "redis", "namespace": "app"},
             "spec": {"chart": {"spec": {"chart": "redis", "sourceRef": {"kind": "HelmRepository", "name": "bitnami"}}},
                      "valuesFrom": [{"kind": "ConfigMap", "name": "chart-vals"}]}},
            {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": "worker", "namespace": "app"}, "spec": {"replicas": 1}},
            {"apiVersion": "keda.sh/v1alpha1", "kind": "ScaledObject", "metadata": {"name": "worker-scaler", "namespace": "app"},
             "spec": {"scaleTargetRef": {"name": "worker"}}},
        ]
        b = self.build_graph(items)
        edges = {(s, d, t) for s, d, t, _ in b.edges}
        self.assertIn(("ExternalSecret/app/db-es", "ClusterSecretStore/gcp-sm", "uses"), edges)
        self.assertIn(("ExternalSecret/app/db-es", "Secret/app/db-creds", "manages"), edges)
        self.assertIn(("Certificate/app/web-cert", "ClusterIssuer/letsencrypt", "uses"), edges)
        self.assertIn(("Certificate/app/web-cert", "Secret/app/tls-secret", "uses"), edges)
        self.assertIn(("Gateway/infra/main-gw", "GatewayClass/gke-l7", "uses"), edges)
        self.assertIn(("Gateway/infra/main-gw", "Secret/infra/gw-tls", "uses"), edges)
        self.assertIn(("HTTPRoute/app/api-route", "Gateway/infra/main-gw", "uses"), edges)
        self.assertIn(("HTTPRoute/app/api-route", "Service/app/api-svc", "routes-to"), edges)
        self.assertIn(("Kustomization/app/app-kust", "GitRepository/app/platform-repo", "uses"), edges)
        self.assertIn(("Kustomization/app/app-kust", "Kustomization/app/base-infra", "uses"), edges)
        self.assertIn(("HelmRelease/app/redis", "HelmRepository/app/bitnami", "uses"), edges)
        self.assertIn(("HelmRelease/app/redis", "ConfigMap/app/chart-vals", "uses"), edges)
        self.assertIn(("ScaledObject/app/worker-scaler", "Deployment/app/worker", "scales"), edges)

    def test_ephemeral_containers_and_image_pull_secrets_linked(self):
        items = [
            {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "dbg-cfg", "namespace": "app"}, "data": {"a": "1"}},
            {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "reg-cred", "namespace": "app"}, "data": {"k": "dg=="}},
            {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "dbg-sec", "namespace": "app"}, "data": {"t": "dg=="}},
            {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "app-pod", "namespace": "app"},
             "spec": {"imagePullSecrets": [{"name": "reg-cred"}],
                      "containers": [{"name": "app", "image": "nginx:1.25"}],
                      "ephemeralContainers": [{"name": "debug", "image": "busybox:1.36",
                                               "envFrom": [{"configMapRef": {"name": "dbg-cfg"}}],
                                               "env": [{"name": "TOK", "valueFrom": {"secretKeyRef": {"name": "dbg-sec", "key": "t"}}}]}]}}
        ]
        b = self.build_graph(items)
        edges = {(s, d, t) for s, d, t, _ in b.edges}
        self.assertIn(("Pod/app/app-pod", "Secret/app/reg-cred", "uses"), edges)
        self.assertIn(("Pod/app/app-pod", "ConfigMap/app/dbg-cfg", "uses"), edges)
        self.assertIn(("Pod/app/app-pod", "Secret/app/dbg-sec", "uses"), edges)


class KustomizeAndHelmResolution(unittest.TestCase):
    """Kustomize inline target patches, multi-doc patches, generators/images, and Helm subchart/.yml/indented templates."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="kubegraph-kh-")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_kustomize_inline_patch_multidoc_and_generators(self):
        k = os.path.join(self.tmp, "kust")
        for d in ("base", "overlays/prod"):
            os.makedirs(os.path.join(k, d))
        files = {
            "base/app.yaml": (
                "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: api\nspec:\n  replicas: 1\n"
                "---\napiVersion: v1\nkind: Service\nmetadata:\n  name: api\nspec:\n  ports: [{port: 80}]\n"
            ),
            "base/kustomization.yaml": "resources:\n  - app.yaml\n",
            "overlays/prod/multi-patch.yaml": (
                "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: api\nspec:\n  replicas: 3\n"
                "---\napiVersion: v1\nkind: Service\nmetadata:\n  name: api\nspec:\n  type: ClusterIP\n"
            ),
            "overlays/prod/kustomization.yaml": (
                "apiVersion: kustomize.config.k8s.io/v1beta1\nkind: Kustomization\nnamespace: prod\n"
                "resources:\n  - ../../base\n"
                "images:\n  - name: acme/api\n    newTag: v2.1.0\n"
                "configMapGenerator:\n  - name: app-cfg\n    literals:\n      - MODE=prod\n"
                "patches:\n"
                "  - target:\n      kind: Deployment\n      name: api\n    patch: |-\n"
                "      - op: replace\n        path: /spec/replicas\n        value: 4\n"
                "  - path: multi-patch.yaml\n"
            ),
        }
        for rel, text in files.items():
            with open(os.path.join(k, rel), "w") as f:
                f.write(text)
        idx = kg.scan_manifests(k)
        dep_rows = idx[("Deployment", "api")]
        svc_rows = idx[("Service", "api")]
        self.assertTrue(any("patch inline" in r[3] and "patch overlays/prod/multi-patch.yaml" in r[3] and "images" in r[3]
                            for r in dep_rows if len(r) > 3), dep_rows)
        self.assertTrue(any("patch overlays/prod/multi-patch.yaml" in r[3] for r in svc_rows if len(r) > 3), svc_rows)
        self.assertFalse(any("/spec/replicas" in str(r) for r in dep_rows), dep_rows)
        # Generated hashed ConfigMap resolution via manifest_of
        b = kg.Builder([], 1_700_000_000.0)
        b.add_items([{"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "app-cfg-7f9b2c4d8k", "namespace": "prod"}, "data": {"MODE": "prod"}}])
        b.link()
        db_path = os.path.join(self.tmp, "g.db")
        b.write(db_path, {"context": "test", "taken_at": 1_700_000_000.0, "server": "v1.29", "errors": []})
        g = kg.Graph(db_path)
        g.manifests = idx
        loc = kg.manifest_of(g, "ConfigMap/prod/app-cfg-7f9b2c4d8k")
        g.db.close()
        self.assertIsNotNone(loc)
        self.assertIn("overlays/prod/kustomization.yaml:", loc)
        self.assertIn("configMapGenerator app-cfg", loc)

    def test_helm_subchart_yml_and_conditional_template_resolution(self):
        repo = os.path.join(self.tmp, "repo")
        tdir = os.path.join(repo, "charts", "parent", "charts", "sub", "templates", "api")
        os.makedirs(tdir)
        with open(os.path.join(repo, "charts", "parent", "Chart.yaml"), "w") as f:
            f.write("apiVersion: v2\nname: parent\nversion: 1.0.0\n")
        with open(os.path.join(repo, "charts", "parent", "values.yaml"), "w") as f:
            f.write("enabled: true\n")
        with open(os.path.join(tdir, "deploy.yml"), "w") as f:
            f.write("{{- if .Values.enabled }}\n  apiVersion: apps/v1\n  kind: Deployment\n  metadata:\n    name: {{ .Release.Name }}-sub\n{{- end }}\n")
        rendered_manifest = "---\n# Source: parent/charts/sub/templates/api/deploy.yml\napiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: myrel-sub\n"
        rel_secret = helm_release_secret({"name": "sh.helm.release.v1.myrel.v1", "namespace": "shop",
                                          "labels": {"owner": "helm", "name": "myrel", "version": "1", "status": "deployed"}},
                                         "parent", "1.0.0", rendered_manifest)
        dep = {"apiVersion": "apps/v1", "kind": "Deployment",
               "metadata": {"name": "myrel-sub", "namespace": "shop",
                            "annotations": {"meta.helm.sh/release-name": "myrel", "meta.helm.sh/release-namespace": "shop"}},
               "spec": {"replicas": 1}}
        b = kg.Builder([], 1_700_000_000.0)
        b.add_items([rel_secret, dep])
        b.link()
        snap = os.path.join(self.tmp, "snap")
        kg.save_dir(snap, [{"name": "deployments", "short": ["deploy"], "namespaced": True, "group": "apps", "kind": "Deployment"}],
                    {"secrets.json": [rel_secret], "deployments.apps.json": [dep]},
                    {"context": "test", "taken_at": 1_700_000_000.0, "server": "v1.29", "errors": []})
        rc, out = run("why", "deploy/myrel-sub", "--from", snap, "--repo", repo)
        self.assertEqual(rc, 0, out)
        self.assertIn("defined at charts/parent/charts/sub/templates/api/deploy.yml:", out)


class HealthRuleAdditions(unittest.TestCase):
    """CronJob (with suspend guard), Pod Init/CreateContainerError/startupProbe, DaemonSet unavailable/rollout, StatefulSet partition/stuck."""

    def test_cronjob_suspend_guard_and_last_run_failed(self):
        now = 1_700_000_000.0
        suspended = {"apiVersion": "batch/v1", "kind": "CronJob",
                     "metadata": {"name": "paused", "namespace": "default"},
                     "spec": {"schedule": "0 * * * *", "suspend": True},
                     "status": {"lastScheduleTime": "2023-11-14T20:00:00Z"}}
        self.assertEqual(kg.own_health("CronJob", suspended, now)[:2], ("ok", "Suspended"))
        failed_last = {"apiVersion": "batch/v1", "kind": "CronJob",
                       "metadata": {"name": "nightly", "namespace": "default"},
                       "spec": {"schedule": "0 * * * *", "suspend": False},
                       "status": {"lastScheduleTime": "2023-11-14T22:00:00Z", "lastSuccessfulTime": "2023-11-14T21:00:00Z"}}
        self.assertEqual(kg.own_health("CronJob", failed_last, now)[:2], ("warn", "LastRunFailed"))

    def test_pod_init_create_error_and_startup_probe(self):
        now = 1_700_000_000.0
        init_err = {"metadata": {"name": "p1", "creationTimestamp": "2023-11-14T22:00:00Z"},
                    "spec": {"containers": [{"name": "app"}]},
                    "status": {"phase": "Pending",
                               "initContainerStatuses": [{"name": "migrate", "state": {"waiting": {"reason": "CreateContainerError", "message": "bad entrypoint"}}}]}}
        h, r, s = kg.pod_health(init_err, now)
        self.assertEqual((h, r), ("fail", "CreateContainerError"))
        self.assertIn("init container migrate", s)
        startup = {"metadata": {"name": "p2", "creationTimestamp": "2023-11-14T22:00:00Z"},
                   "spec": {"containers": [{"name": "app"}]},
                   "status": {"phase": "Running",
                              "containerStatuses": [{"name": "app", "ready": False, "started": False, "restartCount": 0,
                                                     "state": {"running": {"startedAt": "2023-11-14T22:00:05Z"}}}]}}
        h, r, s = kg.pod_health(startup, now)
        self.assertEqual((h, r), ("fail", "NotReady"))
        self.assertIn("startupProbe", s)

    def test_daemonset_unavailable_and_updated_scheduled(self):
        ds_unavail = {"status": {"desiredNumberScheduled": 3, "numberReady": 3, "numberUnavailable": 1, "updatedNumberScheduled": 3}}
        self.assertEqual(kg.daemonset_health(ds_unavail)[:2], ("warn", "Degraded"))
        ds_roll = {"status": {"desiredNumberScheduled": 3, "numberReady": 3, "numberUnavailable": 0, "updatedNumberScheduled": 1}}
        self.assertEqual(kg.daemonset_health(ds_roll)[:2], ("warn", "RollingOut"))

    def test_statefulset_partition_and_rollout_stuck(self):
        sts_part = {"spec": {"replicas": 3, "updateStrategy": {"type": "RollingUpdate", "rollingUpdate": {"partition": 2}}},
                    "status": {"replicas": 3, "readyReplicas": 3, "updatedReplicas": 1,
                               "currentRevision": "db-1", "updateRevision": "db-2"}}
        self.assertEqual(kg.replicas_health("StatefulSet", sts_part)[:2], ("warn", "RolloutPartitioned"))
        b = kg.Builder([], 1_700_000_000.0)
        b.add_items([
            {"apiVersion": "apps/v1", "kind": "StatefulSet", "metadata": {"name": "db", "namespace": "app", "uid": "sts1"},
             "spec": {"replicas": 3},
             "status": {"replicas": 3, "readyReplicas": 2, "updatedReplicas": 1, "currentRevision": "db-1", "updateRevision": "db-2"}},
            {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "db-2", "namespace": "app",
                                                             "ownerReferences": [{"kind": "StatefulSet", "name": "db", "uid": "sts1"}],
                                                             "creationTimestamp": "2023-11-14T22:00:00Z"},
             "spec": {"containers": [{"name": "db"}]},
             "status": {"phase": "Pending", "containerStatuses": [{"name": "db", "state": {"waiting": {"reason": "ImagePullBackOff"}}}]}},
        ])
        b.link()
        self.assertEqual(b.health["StatefulSet/app/db"][:2], ("warn", "RolloutStuck"))


class DiscoveryFields(unittest.TestCase):
    """Tests for ConfigMap redacted data, pod annotations/timestamps, and node pool/machine bulk views."""

    def _run_cmd(self, items, argv, now=1_797_256_800.0):
        res = [
            {"kind": "ConfigMap", "group": "", "name": "configmaps", "namespaced": True, "short": ["cm"]},
            {"kind": "Secret", "group": "", "name": "secrets", "namespaced": True, "short": []},
            {"kind": "Pod", "group": "", "name": "pods", "namespaced": True, "short": ["po"]},
            {"kind": "Node", "group": "", "name": "nodes", "namespaced": False, "short": ["no"]},
        ]
        b = kg.Builder(res, now)
        b.add_items([kg.sanitize(json.loads(json.dumps(it))) for it in items])
        b.link()
        b.node_requests()
        with tempfile.TemporaryDirectory() as td:
            db = os.path.join(td, "test.db")
            b.write(db, {"context": "test", "taken_at": now, "kube_version": "v1.31.0", "errors": []})
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = kg.main(argv + ["--db", db, "--no-refresh", "--no-repo"])
            return rc, buf.getvalue(), db

    def test_configmap_data_retained_redacted_and_shown(self):
        ca_status = (
            "Cluster-autoscaler status at 2026-12-14 09:00:00:\n"
            "Cluster-wide:\n"
            "  Health:      Healthy (ready=5 unready=0)\n"
            "  ScaleUp:     NoActivity\n"
            "  ScaleDown:   NoCandidates\n"
        )
        items = [
            {"apiVersion": "v1", "kind": "ConfigMap",
             "metadata": {"name": "cluster-autoscaler-status", "namespace": "kube-system",
                          "creationTimestamp": "2026-12-14T08:00:00Z"},
             "data": {"status": ca_status}},
            {"apiVersion": "v1", "kind": "ConfigMap",
             "metadata": {"name": "app-cfg", "namespace": "app",
                          "creationTimestamp": "2026-12-14T08:00:00Z"},
             "data": {
                 "LOG_LEVEL": "debug",
                 "TOKEN_TTL": "3600",
                 "DB_PASSWORD": "hunter2_cm_secret",
                 "app.yaml": (
                     "mode: prod\n"
                     "token_ttl: 60\n"
                     "password: inline_secret_val\n"
                     "gh: ghp_123456789012345678901234567890\n"
                 ),
                 "key.txt": "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\n-----END RSA PRIVATE KEY-----\n",
                 "huge.txt": "x" * 12000,
             }},
            {"apiVersion": "v1", "kind": "ConfigMap",
             "metadata": {"name": "kube-root-ca.crt", "namespace": "app"},
             "data": {"ca.crt": "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n"}},
            {"apiVersion": "v1", "kind": "Secret",
             "metadata": {"name": "db-sec", "namespace": "app"},
             "data": {"password": "c2VjcmV0X3ZhbA=="}},
        ]
        rc, out, db = self._run_cmd(items, ["show", "cm/cluster-autoscaler-status", "-n", "kube-system"])
        self.assertEqual(rc, 0)
        self.assertIn("Health:      Healthy", out)
        self.assertIn("ScaleDown:   NoCandidates", out)

        rc2, out2, _ = self._run_cmd(items, ["show", "cm/app-cfg", "-n", "app"])
        self.assertEqual(rc2, 0)
        self.assertIn("LOG_LEVEL: debug", out2)
        self.assertIn("TOKEN_TTL: 3600", out2)
        self.assertIn("DB_PASSWORD: <redacted>", out2)
        self.assertIn("mode: prod", out2)
        self.assertIn("token_ttl: 60", out2)
        self.assertNotIn("hunter2_cm_secret", out2)
        self.assertNotIn("inline_secret_val", out2)
        self.assertNotIn("ghp_123456789012345678901234567890", out2)
        self.assertNotIn("MIIEowIBAAKCAQEA", out2)
        self.assertIn("<truncated", out2)

        # Verify raw DB never stores Secret values or leaked ConfigMap secrets, and skips kube-root-ca.crt
        cm_ca = kg.sanitize({"apiVersion": "v1", "kind": "ConfigMap",
                             "metadata": {"name": "kube-root-ca.crt", "namespace": "app"},
                             "data": {"ca.crt": "-----BEGIN CERTIFICATE-----\nMIIB\n-----END CERTIFICATE-----\n"}})
        self.assertEqual(cm_ca["dataKeys"], ["ca.crt"])
        self.assertNotIn("cmData", cm_ca)
        sec = kg.sanitize({"apiVersion": "v1", "kind": "Secret",
                           "metadata": {"name": "db-sec", "namespace": "app"},
                           "data": {"password": "c2VjcmV0X3ZhbA=="}})
        self.assertNotIn("cmData", sec)
        self.assertNotIn("data", sec)

    def test_show_and_find_wide_pod_annotations_and_timestamps(self):
        items = [
            {"apiVersion": "v1", "kind": "Pod",
             "metadata": {"name": "run-1", "namespace": "platinum-tests",
                          "creationTimestamp": "2026-12-14T08:00:00Z",
                          "annotations": {
                              "janitor/ttl": "6h",
                              kg.LAST_APPLIED: '{"kind":"Pod"}',
                          }},
             "spec": {"nodeName": "sqa-sst-platinum-a", "containers": [{"name": "c", "image": "busybox"}]},
             "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}]}},
            {"apiVersion": "v1", "kind": "Pod",
             "metadata": {"name": "run-2", "namespace": "sqa-sst",
                          "creationTimestamp": "2026-12-14T02:00:00Z",
                          "annotations": {"janitor/ttl": "12h"}},
             "spec": {"nodeName": "sqa-sst-platinum-b", "containers": [{"name": "c", "image": "busybox"}]},
             "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}]}},
        ]
        rc, out, _ = self._run_cmd(items, ["show", "pod/run-1", "-n", "platinum-tests"])
        self.assertEqual(rc, 0)
        self.assertIn("2026-12-14T08:00:00Z", out)
        self.assertIn("janitor/ttl=6h", out)
        self.assertNotIn("<dropped>", out)

        rc2, out2, _ = self._run_cmd(items, ["find", "--kind", "pod", "-n", "platinum-tests", "-n", "sqa-sst", "--wide"])
        self.assertEqual(rc2, 0)
        self.assertIn("Pod/platinum-tests/run-1", out2)
        self.assertIn("2026-12-14T08:00:00Z", out2)
        self.assertIn("janitor/ttl=6h", out2)
        self.assertIn("Pod/sqa-sst/run-2", out2)
        self.assertIn("2026-12-14T02:00:00Z", out2)
        self.assertIn("janitor/ttl=12h", out2)

    def test_node_pool_and_machine_in_waste_find_wide_and_show_glob(self):
        def mk_node(name, pool, machine):
            return {
                "apiVersion": "v1", "kind": "Node",
                "metadata": {"name": name, "creationTimestamp": "2026-12-10T00:00:00Z",
                             "labels": {
                                 "cloud.google.com/gke-nodepool": pool,
                                 "node.kubernetes.io/instance-type": machine,
                                 "topology.kubernetes.io/zone": "us-central1-a",
                             }},
                "spec": {},
                "status": {
                    "allocatable": {"cpu": "8", "memory": "32Gi"},
                    "conditions": [{"type": "Ready", "status": "True"}],
                },
            }
        items = [
            mk_node("sqa-sst-platinum-a", "platinum-pool", "n2-standard-8"),
            mk_node("sqa-sst-platinum-b", "platinum-pool", "n2-standard-8"),
        ]
        rc, out, _ = self._run_cmd(items, ["waste"])
        self.assertEqual(rc, 0)
        self.assertIn("sqa-sst-platinum-a", out)
        self.assertIn("pool=platinum-pool", out)
        self.assertIn("machine=n2-standard-8", out)

        rc2, out2, _ = self._run_cmd(items, ["find", "sqa-sst-platinum-*", "--kind", "node", "--wide"])
        self.assertEqual(rc2, 0)
        self.assertIn("Node/sqa-sst-platinum-a", out2)
        self.assertIn("Node/sqa-sst-platinum-b", out2)
        self.assertIn("pool=platinum-pool", out2)
        self.assertIn("machine=n2-standard-8", out2)

        rc3, out3, _ = self._run_cmd(items, ["show", "node/sqa-sst-platinum-*"])
        self.assertEqual(rc3, 0)
        self.assertIn("Node/sqa-sst-platinum-a", out3)
        self.assertIn("Node/sqa-sst-platinum-b", out3)
        self.assertIn("pool platinum-pool", out3)
        self.assertIn("machine n2-standard-8", out3)


if __name__ == "__main__":
    unittest.main(verbosity=1)
