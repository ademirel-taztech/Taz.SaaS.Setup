# SEC-S5-1 (opt-in Traefik externalTrafficPolicy patch, read-only report) and SEC-S5-2 (forwardedHeaders guard: verified safe vs not verified).
# Run: python3 -m unittest tests.test_traefik_guards -v
# Fixture proofs only (fake `kubectl get -o json` documents): nothing here talks to a cluster.
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DERIVE = ROOT / "scripts/derive-network-config.py"
POLICY = ROOT / "scripts/traefik-client-ip.py"
ACK = "TAZ_ACK_TRAEFIK_FORWARDED_HEADERS"
OPT = "TAZ_SET_TRAEFIK_EXTERNAL_TRAFFIC_POLICY"


def run(script, *args, env=None):
    base = {k: v for k, v in os.environ.items() if not k.startswith("TAZ_")}
    p = subprocess.run([sys.executable, "-I", str(script), *map(str, args)], capture_output=True, text=True, env=dict(base, **(env or {})))
    return p.returncode, p.stdout + p.stderr


def node(*cidrs):
    return {"items": [{"spec": {"podCIDRs": list(cidrs)}}]}


def workload(kind="Deployment", name="traefik", labels=None, args=(), command=None, env=None, image="rancher/mirrored-library-traefik:3.1"):
    container = {"image": image, "args": list(args)}
    if command:
        container["command"] = command
    if env:
        container["env"] = env
    return {"kind": kind, "metadata": {"name": name, "namespace": "kube-system", "labels": labels or {}},
            "spec": {"template": {"spec": {"containers": [container]}}}}


def items(*entries):
    return {"items": list(entries)}


class ForwardedHeadersGuardTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)

    def derive(self, traefik=None, workloads=None, pods=None, setup=None, env=None):
        args = ["--env", "prod", "--nodes", self.dir / "nodes.json", "--output", self.dir / ".env.network"]
        (self.dir / "nodes.json").write_text(json.dumps(node("10.42.0.0/24")))
        for flag, name, value in (("--traefik", "tr", traefik), ("--kube-system-workloads", "wl", workloads), ("--kube-system-pods", "pods", pods)):
            if value is not None:
                (self.dir / f"{name}.json").write_text(json.dumps(value))
                args += [flag, self.dir / f"{name}.json"]
        if setup is not None:
            (self.dir / ".env.setup").write_text(setup)
            args += ["--setup-file", self.dir / ".env.setup"]
        return run(DERIVE, *args, env=env)

    # --- verified safe --------------------------------------------------
    def test_a_traefik_deployment_with_no_trust_override_is_verified_safe(self):
        code, out = self.derive(traefik=items(workload(labels={"app.kubernetes.io/name": "traefik"}, args=["--entryPoints.web.address=:8000"])))
        self.assertEqual(0, code, out)
        self.assertNotIn("could not be verified", out)

    def test_label_variants_and_daemonsets_are_found_in_the_kube_system_workload_list(self):
        for entry in (workload(labels={"app": "traefik"}), workload(kind="DaemonSet", name="traefik", labels={"app.kubernetes.io/name": "traefik"}),
                      workload(name="ingress", labels={}, image="docker.io/library/traefik:v3.1"), workload(name="traefik-ingress-controller")):
            code, out = self.derive(workloads=items(workload(name="coredns", labels={"k8s-app": "kube-dns"}, image="coredns/coredns"), entry))
            self.assertEqual(0, code, out + json.dumps(entry))
            self.assertNotIn("could not be verified", out)

    def test_insecure_trust_is_refused_in_a_daemonset_label_variant_and_via_environment_variables(self):
        bad = ("--entryPoints.web.forwardedHeaders.insecure=true", "--entrypoints.web.forwardedheaders.trustedips=0.0.0.0/0")
        for arg in bad:
            code, out = self.derive(workloads=items(workload(kind="DaemonSet", labels={"app": "traefik"}, args=[arg])))
            self.assertEqual(1, code, arg)
            self.assertIn("Traefik", out)
        for env in ([{"name": "TRAEFIK_ENTRYPOINTS_WEB_FORWARDEDHEADERS_INSECURE", "value": "true"}],
                    [{"name": "TRAEFIK_ENTRYPOINTS_WEB_FORWARDEDHEADERS_TRUSTEDIPS", "value": "::/0"}]):
            code, out = self.derive(workloads=items(workload(labels={"app": "traefik"}, env=env)))
            self.assertEqual(1, code, env)
        # the same flags inside `command` count too
        code, out = self.derive(workloads=items(workload(command=["traefik", "--entryPoints.web.forwardedHeaders.insecure"])))
        self.assertEqual(1, code, out)

    # --- not verified: must fail unless acknowledged -----------------------
    def assert_unverified(self, **kwargs):
        code, out = self.derive(**kwargs)
        self.assertEqual(1, code, out)
        self.assertIn("could not be verified", out)
        self.assertIn(ACK, out)
        self.assertFalse((self.dir / ".env.network").exists(), "nothing may be written when the guard is not verified")
        return out

    def test_no_traefik_workload_found_is_not_the_same_as_no_error(self):
        self.assert_unverified(traefik=items(), workloads=items(workload(name="coredns", labels={"k8s-app": "kube-dns"}, image="coredns/coredns")))

    def test_missing_inputs_are_not_verified_either(self):
        self.assert_unverified()

    def test_a_config_file_traefik_cannot_be_read_so_it_is_not_verified(self):
        for arg in ("--configFile=/config/traefik.yaml", "--configfile=/config/traefik.yaml"):
            out = self.assert_unverified(traefik=items(workload(labels={"app": "traefik"}, args=[arg])))
            self.assertIn("configFile", out)

    # --- explicit acknowledgement ----------------------------------------
    def test_an_explicit_acknowledgement_proceeds_but_still_warns(self):
        for kwargs in ({"env": {ACK: "1"}}, {"setup": f"{ACK}=1\n"}):
            code, out = self.derive(traefik=items(), **kwargs)
            self.assertEqual(0, code, out)
            self.assertIn("UYARI", out)
            self.assertIn("acknowledged", out)
            (self.dir / ".env.network").unlink(missing_ok=True)

    def test_only_an_explicit_true_value_acknowledges(self):
        for value in ("", "0", "false", "maybe"):
            code, out = self.derive(traefik=items(), env={ACK: value})
            self.assertEqual(1, code, value)

    def test_an_acknowledgement_never_waves_through_a_proven_insecure_trust(self):
        code, out = self.derive(traefik=items(workload(args=["--entryPoints.web.forwardedHeaders.insecure=true"])), env={ACK: "1"})
        self.assertEqual(1, code, out)

    def test_no_traefik_pod_observed_prints_a_warning_for_the_pod_ip_check(self):
        code, out = self.derive(traefik=items(workload(labels={"app": "traefik"})), pods=items())
        self.assertEqual(0, code, out)
        self.assertIn("no Traefik pod observed", out)

    def test_traefik_pod_with_app_label_outside_the_trust_list_is_refused(self):
        pod = {"metadata": {"labels": {"app": "traefik"}}, "spec": {}, "status": {"podIP": "10.99.0.4"}}
        code, out = self.derive(traefik=items(workload()), pods=items(pod))
        self.assertEqual(1, code, out)
        self.assertIn("one rate-limit bucket", out)

    def test_setup_passes_deployments_and_daemonsets_and_stays_json_only(self):
        runtime = (ROOT / "scripts/install-runtime.sh").read_text()
        body = runtime[runtime.index("derive_network_config() {"):]
        body = body[:body.index("\n}\n")]
        self.assertRegex(body, r"kubectl get deployment,daemonset -n kube-system -o json")
        self.assertIn("--kube-system-workloads", body)
        source = DERIVE.read_text()
        self.assertNotRegex(source, r"\b(eval|exec|shell=True|os\.system|subprocess)\b")


def service(kind="LoadBalancer", policy="Cluster"):
    spec = {"type": kind}
    if policy:
        spec["externalTrafficPolicy"] = policy
    return {"metadata": {"name": "traefik", "namespace": "kube-system"}, "spec": spec}


class ExternalTrafficPolicyTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)

    def decide(self, svc, nodes=1, env=None, setup=None, engine="k3s"):
        (self.dir / "svc.json").write_text(json.dumps(svc if svc is not None else {}))
        (self.dir / "nodes.json").write_text(json.dumps({"items": [{"metadata": {"name": f"n{i}"}} for i in range(nodes)]}))
        args = ["--service", self.dir / "svc.json", "--nodes", self.dir / "nodes.json", "--engine", engine]
        if setup is not None:
            (self.dir / ".env.setup").write_text(setup)
            args += ["--setup-file", self.dir / ".env.setup"]
        return run(POLICY, *args, env=env)

    def test_the_default_never_patches_and_reports_the_policy_and_the_consequence(self):
        code, out = self.decide(service(policy="Cluster"))
        self.assertEqual(0, code, out)
        self.assertIn("externalTrafficPolicy: Cluster", out)
        self.assertIn("would be applied: no", out)
        self.assertIn("one rate-limit bucket", out)
        self.assertIn(OPT, out)

    def test_explicit_opt_in_patches_a_non_local_loadbalancer_or_nodeport(self):
        for kind in ("LoadBalancer", "NodePort"):
            code, out = self.decide(service(kind=kind, policy="Cluster"), env={OPT: "1"})
            self.assertEqual(10, code, out)
            self.assertIn("would be applied: yes", out)

    def test_opt_in_from_the_setup_file_works_and_the_environment_wins(self):
        code, out = self.decide(service(), setup=f"{OPT}=1\n")
        self.assertEqual(10, code, out)
        code, out = self.decide(service(), setup=f"{OPT}=1\n", env={OPT: "0"})
        self.assertEqual(0, code, out)

    def test_auto_patches_only_on_a_single_node_cluster(self):
        self.assertEqual(10, self.decide(service(), nodes=1, env={OPT: "auto"})[0])
        code, out = self.decide(service(), nodes=3, env={OPT: "auto"})
        self.assertEqual(0, code, out)
        self.assertIn("would be applied: no", out)
        self.assertIn("3 nodes", out)

    def test_explicit_one_on_a_multi_node_cluster_warns_about_nodes_without_a_traefik_pod(self):
        code, out = self.decide(service(), nodes=3, env={OPT: "1"})
        self.assertEqual(10, code, out)
        self.assertIn("without a Traefik pod", out)

    def test_already_local_is_a_no_op_and_says_so(self):
        code, out = self.decide(service(policy="Local"), env={OPT: "1"})
        self.assertEqual(0, code, out)
        self.assertIn("externalTrafficPolicy: Local", out)
        self.assertIn("would be applied: no", out)
        self.assertNotIn("one rate-limit bucket", out)

    def test_clusterip_hostport_install_needs_nothing(self):
        code, out = self.decide(service(kind="ClusterIP", policy=None), env={OPT: "1"})
        self.assertEqual(0, code, out)
        self.assertIn("nothing to do", out)

    def test_missing_service_warns_and_never_patches(self):
        code, out = self.decide(None, env={OPT: "1"})
        self.assertEqual(0, code, out)
        self.assertIn("UYARI", out)

    def test_an_unknown_option_value_is_an_error_not_a_silent_default(self):
        code, out = self.decide(service(), env={OPT: "yes please"})
        self.assertEqual(1, code, out)
        self.assertIn(OPT, out)

    def test_k3s_output_points_at_the_helmchartconfig_that_survives_a_reconcile(self):
        code, out = self.decide(service(), engine="k3s")
        self.assertIn("HelmChartConfig", out)
        self.assertIn("traefik-helmchartconfig.k3s.yaml", out)
        code, out = self.decide(service(), engine="k8s")
        self.assertNotIn("HelmChartConfig", out)

    def test_the_helmchartconfig_manifest_sets_local_and_holds_no_secret(self):
        path = ROOT / "K8S/config/traefik-helmchartconfig.k3s.yaml"
        doc = yaml.safe_load(path.read_text())
        self.assertEqual(("helm.cattle.io/v1", "HelmChartConfig", "traefik", "kube-system"),
                         (doc["apiVersion"], doc["kind"], doc["metadata"]["name"], doc["metadata"]["namespace"]))
        values = yaml.safe_load(doc["spec"]["valuesContent"])
        self.assertEqual("Local", values["service"]["spec"]["externalTrafficPolicy"])
        self.assertNotRegex(path.read_text(), r"(?i)(password|token|secret\s*[:=])")

    def test_script_is_json_only(self):
        self.assertNotRegex(POLICY.read_text(), r"\b(eval|exec|shell=True|os\.system|subprocess)\b")


class SetupWiringTests(unittest.TestCase):
    def runtime(self):
        return (ROOT / "scripts/install-runtime.sh").read_text()

    def function(self, name):
        text = self.runtime()
        body = text[text.index(f"{name}() {{"):]
        return body[:body.index("\n}\n")]

    def test_patch_is_only_reachable_through_the_opt_in_helper_exit_code_in_up_mode(self):
        body = self.function("ensure_client_ip_preserved")
        self.assertIn("scripts/traefik-client-ip.py", body)
        self.assertIn('"$status" = 10', body)
        self.assertIn('"$mode" = up', body)
        self.assertEqual(1, body.count("kubectl patch"))
        self.assertLess(body.index("traefik-client-ip.py"), body.index("kubectl patch"))

    def test_check_reports_the_policy_through_the_same_helper_and_still_patches_nothing(self):
        check = self.function("readiness_check")
        self.assertIn("ensure_client_ip_preserved check", check)
        for forbidden in ("kubectl patch", "kubectl apply"):
            self.assertNotIn(forbidden, check)

    def test_up_runs_the_helper_before_networks_are_derived(self):
        text = self.runtime()
        self.assertLess(text.index("    ensure_client_ip_preserved\n"), text.index('    derive_network_config "$environment"\n'))

    def test_setup_files_document_both_new_keys_without_enabling_the_patch_silently(self):
        for env in ("prod", "dev"):
            text = (ROOT / f"K8S/overlays/{env}/.env.setup").read_text()
            self.assertIn(OPT, text)
            self.assertIn(ACK, text)
            self.assertNotRegex(text, rf"(?m)^{ACK}=(1|true)")
            self.assertNotRegex(text, rf"(?m)^{OPT}=(1|true|yes)")

    def test_docs_name_the_keys(self):
        for name in ("K8S/README.md", "K8S/ENV-SOURCE-MAP.md"):
            text = (ROOT / name).read_text()
            self.assertIn(OPT, text, name)
            self.assertIn(ACK, text, name)


class SetupSwitchesStayOutOfTheConfigMapTests(unittest.TestCase):
    def test_taz_switch_keys_in_env_setup_are_not_merged_into_the_service_config(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        overlay = root / "K8S/overlays/prod"
        overlay.mkdir(parents=True)
        shutil.copy(ROOT / "K8S/overlays/prod/.env.config", overlay / ".env.config")
        (overlay / ".env.setup").write_text(f"{OPT}=1\n{ACK}=1\nCareers__QuarantineRetentionDays=7\n")
        (root / ".env").write_text("TAZ_BASE_DOMAIN=example.test\n")
        (root / ".env.web").write_text("NODE_ENV=production\n")
        (root / ".env.infra").write_text("RABBITMQ_DEFAULT_USER=taz\nRABBITMQ_DEFAULT_PASS=pw-test-1\n")
        (root / ".env.services").write_text("VAULT_INTERNAL_API_KEY=k-test\n")
        (root / ".env.vault.sync").write_text("\n".join(["VAULT_INTERNAL_API_KEY=k-test", "RABBITMQ__USERNAME=taz", "RABBITMQ__PASSWORD=pw-test-1",
                                                       "CONNECTIONSTRINGS__DEFAULTCONNECTION=Host=db;Database=x", "S3__ENDPOINT=http://s3:9000",
                                                       "S3__ACCESSKEY=a", "S3__SECRETKEY=b"]) + "\n")
        code, out = run(ROOT / "scripts/prepare-k8s-env.py", root, "prod")
        self.assertEqual(0, code, out)
        merged = (overlay / ".env.config").read_text()
        self.assertNotIn(OPT.upper(), merged.upper())
        self.assertNotIn(ACK.upper(), merged.upper())
        self.assertIn("CAREERS__QUARANTINERETENTIONDAYS=7", merged)
