# OPS (pentest-carryover, one-command production setup): ClamAV in the redis pod, derived trusted networks, setup-owned defaults, preflight wiring.
# Run: python3 -m unittest tests.test_one_command_setup -v
# Config-read and fixture proofs only: nothing here talks to a cluster. They prove wiring, never that a live cluster accepts it.
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DERIVE = ROOT / "scripts/derive-network-config.py"
PREPARE = ROOT / "scripts/prepare-k8s-env.py"
PREFLIGHT = ROOT / "scripts/preflight-k8s-config.py"
VAULT_TEMPLATE = ROOT / "env-templates/env.vault.sync.template"
CLAMAV_IMAGE = re.compile(r"^clamav/clamav:\d+\.\d+\.\d+@sha256:[0-9a-f]{64}$")


def docs(path):
    return [d for d in yaml.safe_load_all((ROOT / path).read_text()) if d]


def run(script, *args, env=None):
    p = subprocess.run([sys.executable, "-I", str(script), *map(str, args)], capture_output=True, text=True,
                       env=dict(os.environ, **(env or {})))
    return p.returncode, p.stdout + p.stderr


class RedisPodCarriesClamAvTests(unittest.TestCase):
    def setUp(self):
        self.docs = docs("K8S/base/infra/redis.yaml")
        self.sts = next(d for d in self.docs if d["kind"] == "StatefulSet")
        self.pod = self.sts["spec"]["template"]["spec"]
        self.containers = {c["name"]: c for c in self.pod["containers"]}

    def test_one_statefulset_two_containers_and_redis_itself_is_unchanged(self):
        self.assertEqual(["redis", "clamav"], [c["name"] for c in self.pod["containers"]])
        redis = self.containers["redis"]
        self.assertEqual("redis:7-alpine", redis["image"])
        self.assertEqual([6379], [p["containerPort"] for p in redis["ports"]])
        self.assertEqual("768Mi", redis["resources"]["limits"]["memory"])
        # A volumeClaimTemplate cannot be added to or changed on an existing StatefulSet: the claim list must stay exactly as it was.
        self.assertEqual(["data"], [v["metadata"]["name"] for v in self.sts["spec"]["volumeClaimTemplates"]])

    def test_clamav_container_is_pinned_probed_limited_and_updates_signatures(self):
        c = self.containers["clamav"]
        self.assertRegex(c["image"], CLAMAV_IMAGE)
        env = {e["name"]: e["value"] for e in c["env"]}
        self.assertEqual("false", env["CLAMAV_NO_FRESHCLAMD"])   # freshclam daemon on: signatures keep updating
        self.assertEqual("false", env["CLAMAV_NO_CLAMD"])
        for probe in ("startupProbe", "livenessProbe", "readinessProbe"):
            self.assertEqual(3310, c[probe]["tcpSocket"]["port"], probe)
        self.assertGreaterEqual(c["startupProbe"]["periodSeconds"] * c["startupProbe"]["failureThreshold"], 600)
        self.assertEqual("1536Mi", c["resources"]["requests"]["memory"])
        self.assertEqual("2Gi", c["resources"]["limits"]["memory"])
        self.assertEqual([{"name": "clamav-signatures", "mountPath": "/var/lib/clamav"}], c["volumeMounts"])
        self.assertEqual([{"name": "clamav-signatures", "emptyDir": {}}], self.pod["volumes"])

    def test_services_redis_stays_reachable_while_clamd_loads_and_clamav_is_clusterip_only(self):
        services = {d["metadata"]["name"]: d for d in self.docs if d["kind"] == "Service"}
        self.assertEqual("None", services["redis"]["spec"]["clusterIP"])
        self.assertTrue(services["redis"]["spec"]["publishNotReadyAddresses"])
        clam = services["clamav"]
        self.assertEqual("taz-infra", clam["metadata"]["namespace"])
        self.assertEqual("ClusterIP", clam["spec"]["type"])
        self.assertEqual({"app": "redis"}, clam["spec"]["selector"])
        self.assertEqual([3310], [p["port"] for p in clam["spec"]["ports"]])

    def test_network_policy_keeps_redis_open_as_before_and_clamd_to_content_and_agent_only(self):
        policy = next(d for d in self.docs if d["kind"] == "NetworkPolicy")
        self.assertEqual({"app": "redis"}, policy["spec"]["podSelector"]["matchLabels"])
        redis_rule, clam_rule = policy["spec"]["ingress"]
        self.assertNotIn("from", redis_rule)   # no `from` = every source, exactly the reachability Redis had without any policy
        self.assertEqual([6379], [p["port"] for p in redis_rule["ports"]])
        self.assertEqual([3310], [p["port"] for p in clam_rule["ports"]])
        # Content (CV upload) and Agent (files of the widget chat), both in taz-prod, nobody else. Compared whole: namespace AND pod selector stay in ONE item,
        # and a third source, a wider selector or an address block fails.
        def pods(app):
            return {"namespaceSelector": {"matchLabels": {"kubernetes.io/metadata.name": "taz-prod"}}, "podSelector": {"matchLabels": {"app": app}}}
        self.assertEqual([pods("agent"), pods("content")], sorted(clam_rule["from"], key=str))

    def test_content_waits_a_bounded_time_for_clamav_and_overlays_point_at_the_new_service(self):
        content = next(d for d in docs("K8S/base/backend/content.yaml") if d["kind"] == "Deployment")
        init = {c["name"]: c for c in content["spec"]["template"]["spec"]["initContainers"]}
        command = " ".join(init["wait-clamav"]["command"])
        self.assertIn("nc -z clamav.taz-infra.svc.cluster.local 3310", command)
        self.assertIn("exit 0", command)   # bounded: a dead scanner must not block every other Content route (CV upload fails closed with 503)
        for env in ("prod", "dev"):
            text = (ROOT / f"K8S/overlays/{env}/.env.config").read_text()
            self.assertRegex(text, r"(?m)^Careers__Malware__ClamAv__Host=clamav\.taz-infra\.svc\.cluster\.local$")
            self.assertRegex(text, r"(?m)^Careers__Malware__ClamAv__Port=3310$")
            self.assertNotIn("clamav.taz-prod", text)
        for path in (ROOT / "K8S").rglob("*"):
            if path.is_file() and path.suffix in {".yaml", ".config", ".md", ".sh"}:
                self.assertNotIn("clamav.taz-prod", path.read_text(), path)


def node(*cidrs):
    return {"items": [{"spec": {"podCIDRs": list(cidrs)}}]}


def pod(ip, **labels):
    return {"metadata": {"labels": labels}, "spec": {}, "status": {"podIP": ip}}


def traefik(*args):
    return {"items": [{"spec": {"template": {"spec": {"containers": [{"args": list(args)}]}}}}]}


class DeriveNetworkConfigTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)

    def derive(self, nodes, pods=None, deployment=None, setup=None, env=None, extra=()):
        # Harness only (SEC-S5-2): an absent Traefik document is now "not verified" and stops the run, so a test that is not about the Traefik
        # guard supplies a Traefik Deployment without any forwardedHeaders override (tests/test_traefik_guards.py covers the unverified paths).
        if deployment is None:
            deployment = traefik("--entryPoints.web.address=:8000")
        files = {"nodes": nodes, "pods": pods, "tr": deployment}
        for name, value in files.items():
            if value is not None:
                (self.dir / f"{name}.json").write_text(json.dumps(value))
        args = ["--env", "prod", "--nodes", self.dir / "nodes.json", "--output", self.dir / ".env.network", *extra]
        if pods is not None:
            args += ["--kube-system-pods", self.dir / "pods.json"]
        if deployment is not None:
            args += ["--traefik", self.dir / "tr.json"]
        if setup is not None:
            (self.dir / ".env.setup").write_text(setup)
            args += ["--setup-file", self.dir / ".env.setup"]
        return run(DERIVE, *args, env=env)

    def written(self):
        return (self.dir / ".env.network").read_text()

    def test_single_node_pod_cidr_feeds_both_keys_and_the_file_is_private(self):
        code, out = self.derive(node("10.42.0.0/24"), {"items": [pod("10.42.0.7", **{"app.kubernetes.io/name": "traefik"})]},
                                traefik("--entryPoints.web.address=:8000"))
        self.assertEqual(0, code, out)
        self.assertIn("Gateway__TrustedProxyNetworks__0=10.42.0.0/24\n", self.written())
        self.assertIn("Content__TrustedGatewayNetworks__0=10.42.0.0/24\n", self.written())
        self.assertEqual(0o600, (self.dir / ".env.network").stat().st_mode & 0o777)

    def test_rerun_is_idempotent_and_multi_node_lists_every_pod_network(self):
        code, _ = self.derive(node("10.42.0.0/24"), None)
        before = self.written()
        code2, out = self.derive(node("10.42.0.0/24"), None)
        self.assertEqual((0, 0), (code, code2))
        self.assertIn("değişiklik yok", out)
        self.assertEqual(before, self.written())
        self.derive({"items": node("10.42.0.0/24", "fd00::/64")["items"] + node("10.42.1.0/24")["items"]}, None)
        self.assertRegex(self.written(), r"TrustedProxyNetworks__0=10\.42\.0\.0/24\nGateway__TrustedProxyNetworks__1=fd00::/64\nGateway__TrustedProxyNetworks__2=10\.42\.1\.0/24")

    def test_node_and_service_addresses_are_never_included(self):
        nodes = {"items": [{"spec": {"podCIDRs": ["10.42.0.0/24"]},
                            "status": {"addresses": [{"type": "InternalIP", "address": "203.0.113.10"}]}}]}
        self.derive(nodes, None)
        self.assertNotIn("203.0.113", self.written())

    def test_no_pod_cidrs_falls_back_to_the_k3s_default_only_when_observed_pods_prove_it(self):
        proof = {"items": [pod("10.42.0.3", **{"k8s-app": "kube-dns"})]}
        code, out = self.derive({"items": [{"spec": {}}]}, proof)
        self.assertEqual(0, code, out)
        self.assertIn("=10.42.0.0/16\n", self.written())
        code, out = self.derive({"items": [{"spec": {}}]}, {"items": [pod("192.168.5.3", **{"k8s-app": "kube-dns"})]})
        self.assertEqual(1, code)
        self.assertIn("TAZ_TRUSTED_PROXY_CIDRS", out)
        code, out = self.derive({"items": [{"spec": {}}]}, None)
        self.assertEqual(1, code)

    def test_traefik_outside_the_trust_list_is_refused(self):
        code, out = self.derive(node("10.42.0.0/24"), {"items": [pod("10.99.0.4", **{"app.kubernetes.io/name": "traefik"})]})
        self.assertEqual(1, code)
        self.assertIn("one rate-limit bucket", out)

    def test_traefik_trusting_client_forwarded_headers_is_refused(self):
        for arg in ("--entryPoints.websecure.forwardedHeaders.insecure=true", "--entryPoints.web.forwardedHeaders.insecure",
                    "--entryPoints.web.forwardedHeaders.trustedIPs=0.0.0.0/0", "--entryPoints.web.forwardedHeaders.trustedIPs=10.0.0.0/24,::/0"):
            code, out = self.derive(node("10.42.0.0/24"), None, traefik(arg))
            self.assertEqual(1, code, arg)
            self.assertIn("Traefik", out)
        code, out = self.derive(node("10.42.0.0/24"), None, traefik("--entryPoints.web.forwardedHeaders.trustedIPs=203.0.113.0/28"))
        self.assertEqual(0, code, out)

    def test_human_pin_wins_over_detection_and_unsafe_pins_are_refused(self):
        code, out = self.derive(node("10.42.0.0/24"), None, setup="Gateway__TrustedProxyNetworks__0=10.60.0.0/20\n")
        self.assertEqual(0, code, out)
        self.assertIn("Gateway__TrustedProxyNetworks__0=10.60.0.0/20\n", self.written())
        self.assertIn("Content__TrustedGatewayNetworks__0=10.42.0.0/24\n", self.written())
        for bad in ("0.0.0.0/0", "10.0.0.0/7", "not-a-cidr", "::/0"):
            code, out = self.derive(node("10.42.0.0/24"), None, env={"TAZ_TRUSTED_PROXY_CIDRS": bad})
            self.assertEqual(1, code, bad)
        code, out = self.derive(node("10.42.0.0/24"), None, env={"TAZ_TRUSTED_GATEWAY_CIDRS": "10.50.0.0/16"})
        self.assertIn("Content__TrustedGatewayNetworks__0=10.50.0.0/16\n", self.written())

    def test_check_only_writes_nothing(self):
        code, out = self.derive(node("10.42.0.0/24"), None, extra=("--check-only",))
        self.assertEqual(0, code, out)
        self.assertFalse((self.dir / ".env.network").exists())


class SetupDefaultsAndPreflightFlowTests(unittest.TestCase):
    """prepare-k8s-env.py (real overlay + derived networks) followed by the deploy-mode preflight, the sequence ./setup.sh runs before any apply."""

    NAMES = ["JWTSETTINGS__SECRET", "JWTSETTINGS__GUESTSECRET", "JWTSETTINGS__CHANNELSECRET", "JWTSETTINGS__INTERNALSECRET", "CHANNELLINK__CODEPEPPER"]

    def make_root(self, env="prod"):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        overlay = root / "K8S/overlays" / env
        overlay.mkdir(parents=True)
        for name in (".env.config", ".env.setup"):
            shutil.copy(ROOT / "K8S/overlays" / env / name, overlay / name)
        (root / ".env").write_text("TAZ_BASE_DOMAIN=example.test\n")
        (root / ".env.web").write_text("NODE_ENV=production\n")
        (root / ".env.infra").write_text("RABBITMQ_DEFAULT_USER=taz\nRABBITMQ_DEFAULT_PASS=" + secrets.token_hex(8) + "\n")
        password = (root / ".env.infra").read_text().split("RABBITMQ_DEFAULT_PASS=")[1].strip()
        key = secrets.token_hex(16)
        (root / ".env.services").write_text(f"VAULT_INTERNAL_API_KEY={key}\n")
        lines = [f"VAULT_INTERNAL_API_KEY={key}", "RABBITMQ__USERNAME=taz", f"RABBITMQ__PASSWORD={password}",
                 "CONNECTIONSTRINGS__DEFAULTCONNECTION=Host=db.example.test;Database=x", "S3__ENDPOINT=http://s3.example.test:9000",
                 "S3__ACCESSKEY=" + secrets.token_hex(4), "S3__SECRETKEY=" + secrets.token_hex(8)]
        lines += [f"{n}={secrets.token_hex(32)}" for n in self.NAMES]
        (root / ".env.vault.sync").write_text("\n".join(lines) + "\n")
        return root, overlay

    def network(self, root, cidr):
        (root / ".env.network").write_text(f"Gateway__TrustedProxyNetworks__0={cidr}\nContent__TrustedGatewayNetworks__0={cidr}\n")

    def prepare_and_preflight(self, root, overlay, env="prod"):
        code, out = run(PREPARE, root, env)
        self.assertEqual(0, code, out)
        return run(PREFLIGHT, "--overlay", overlay, "--mode", "deploy", "--vault-template", VAULT_TEMPLATE,
                   "--vault-sync-file", root / ".env.vault.sync")

    def test_with_derived_networks_the_committed_overlay_is_deployable_in_deploy_mode(self):
        root, overlay = self.make_root()
        self.network(root, "10.42.0.0/24")
        code, out = self.prepare_and_preflight(root, overlay)
        self.assertEqual(0, code, out)
        self.assertNotIn("HUMAN-BLANK", out)

    def test_without_derived_networks_it_stops_early_naming_the_keys(self):
        root, overlay = self.make_root()
        code, out = self.prepare_and_preflight(root, overlay)
        self.assertEqual(1, code, out)
        self.assertIn("FAIL        Gateway__TrustedProxyNetworks__0", out)
        self.assertIn("FAIL        Content__TrustedGatewayNetworks__0", out)
        self.assertNotRegex(out, r"FAIL\s+Careers__QuarantineRetentionDays|FAIL\s+ChannelLink__")   # decided defaults fill these

    def test_a_changed_derived_network_replaces_the_value_written_back_by_the_previous_run(self):
        root, overlay = self.make_root()
        self.network(root, "10.42.0.0/24")
        self.prepare_and_preflight(root, overlay)
        self.network(root, "10.43.7.0/24")
        code, out = self.prepare_and_preflight(root, overlay)
        self.assertEqual(0, code, out)
        merged = (overlay / ".env.config").read_text()
        self.assertIn("GATEWAY__TRUSTEDPROXYNETWORKS__0=10.43.7.0/24", merged)
        self.assertNotIn("10.42.0.0/24", merged)

    def test_decided_defaults_are_the_conservative_documented_values(self):
        for env in ("prod", "dev"):
            values = dict(line.split("=", 1) for line in (ROOT / f"K8S/overlays/{env}/.env.setup").read_text().splitlines()
                          if line and not line.startswith("#"))
            self.assertEqual("7", values["Careers__QuarantineRetentionDays"])
            self.assertEqual("7", values["ChannelLink__TokenRetentionDays"])
            self.assertEqual("Required", values["ChannelLink__VerificationCode__Mode"])
            self.assertNotIn("Gateway__TrustedProxyNetworks__0", values)   # derived, never defaulted
        committed = (ROOT / "K8S/overlays/prod/.env.config").read_text()
        self.assertRegex(committed, r"(?m)^Careers__Malware__UnavailablePolicy=Reject$")
        self.assertRegex(committed, r"(?m)^JwtSettings__Verify__Mode=Hs256Only$")
        self.assertRegex(committed, r"(?m)^JwtSettings__Issue__Algorithm=HS256$")
        self.assertRegex(committed, r"(?m)^JwtSettings__Families__Mint=false$")
        self.assertRegex(committed, r"(?m)^JwtSettings__Legacy__AcceptFamilyTokens=true$")

    def test_no_secret_value_in_the_tracked_setup_files(self):
        for env in ("prod", "dev"):
            keys = [line.split("=", 1)[0] for line in (ROOT / f"K8S/overlays/{env}/.env.setup").read_text().splitlines()
                    if line and not line.startswith("#")]
            self.assertEqual(["Careers__QuarantineRetentionDays", "ChannelLink__VerificationCode__Mode", "ChannelLink__TokenRetentionDays"], keys)
        self.assertRegex((ROOT / ".gitignore").read_text(), r"(?m)^!K8S/overlays/\*\*/\.env\.setup$")


class SetupScriptWiringTests(unittest.TestCase):
    def test_setup_derives_networks_then_preflights_before_anything_is_applied(self):
        runtime = (ROOT / "scripts/install-runtime.sh").read_text()
        self.assertLess(runtime.index("derive_network_config \"$environment\"\n    DEPLOY_ENV"), runtime.index("bash K3S/scripts/02-sync-env.sh"))
        self.assertLess(runtime.index("ensure_client_ip_preserved\n"), runtime.index("derive_network_config \"$environment\"\n    DEPLOY_ENV"))
        sync = (ROOT / "K3S/scripts/02-sync-env.sh").read_text()
        self.assertLess(sync.index("prepare-k8s-env.py"), sync.index("preflight-k8s-config.py"))
        self.assertLess(sync.index("preflight-k8s-config.py"), sync.index("kubectl apply"))
        self.assertIn("--mode deploy", sync)
        self.assertIn(".env.vault.sync", sync)

    def test_setup_has_a_check_action_that_applies_nothing(self):
        setup = (ROOT / "setup.sh").read_text()
        self.assertIn("check) readiness_check ;;", setup)
        runtime = (ROOT / "scripts/install-runtime.sh").read_text()
        body = runtime[runtime.index("readiness_check() {"):]
        body = body[:body.index("\n}\n")]
        for forbidden in ("kubectl apply", "kubectl patch", "kubectl create", "kubectl delete", "rollout", "helm"):
            self.assertNotIn(forbidden, body)

    def test_traefik_client_ip_patch_only_targets_loadbalancer_or_nodeport(self):
        runtime = (ROOT / "scripts/install-runtime.sh").read_text()
        body = runtime[runtime.index("ensure_client_ip_preserved() {"):]
        body = body[:body.index("\n}\n")]
        self.assertIn("LoadBalancer|NodePort)", body)
        self.assertIn('{"spec":{"externalTrafficPolicy":"Local"}}', body)

    def test_postgres_older_than_11_stops_the_install(self):
        text = (ROOT / "scripts/check-postgres.py").read_text()
        self.assertIn("MIN_MAJOR = 11", text)
        sys.path.insert(0, str(ROOT / "scripts"))
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location("check_postgres", ROOT / "scripts/check-postgres.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        finally:
            sys.path.pop(0)
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        (root / ".env.vault.sync").write_text("CONNECTIONSTRINGS__DEFAULTCONNECTION=Host=db;Port=5432;Database=d;User Id=u;Password=" + secrets.token_hex(6) + "\n")
        for stdout, expected in (("version|10\nok\n", 1), ("version|11\nok\n", 0), ("version|18\nok\n", 0)):
            result = module.check(root, "k3s", run=lambda command, **kw: subprocess.CompletedProcess(command, 0, stdout=stdout, stderr=""))
            self.assertEqual(expected, result, stdout)


if __name__ == "__main__":
    unittest.main()
