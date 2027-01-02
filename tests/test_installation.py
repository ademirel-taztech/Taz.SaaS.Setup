import base64
import contextlib
import importlib.util
import io
import os
import re
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import unittest.mock

ROOT = Path(__file__).resolve().parents[1]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


prep = load("prepare", "scripts/prepare-k8s-env.py")
configure = load("configure", "scripts/configure-env.py")
stage = load("stage", "scripts/k8s-stage.py")
pgcheck = load("pgcheck", "scripts/check-postgres.py")


class InstallationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        shutil.copytree(ROOT / "K8S", self.root / "K8S")
        fixtures = {
            ".env": "REGISTRY=ghcr.io\n",
            ".env.web": "API_URL=https://api.example.test\n",
            ".env.services": "VAULT_INTERNAL_API_KEY=test-api-key\nASPNETCORE_ENVIRONMENT=Development\n",
            ".env.infra": "RABBITMQ__USERNAME=test-user\nRABBITMQ__PASSWORD=test-password\n",
            ".env.vault.sync": (
                "VAULT_INTERNAL_API_KEY=test-api-key\n"
                "RABBITMQ__USERNAME=test-user\nRABBITMQ__PASSWORD=test-password\n"
                "CONNECTIONSTRINGS__DEFAULTCONNECTION=Host=10.0.0.10;Database=test\n"
                "S3__ENDPOINT=http://10.0.0.10:9000\n"
                "S3__ACCESSKEY=test-access\nS3__SECRETKEY=test-secret\n"
                "NEW_PROVIDER__TOKEN=extra-secret\nPROD_SPECIAL__KEY=production-only\n"
            ),
        }
        for name, content in fixtures.items():
            (self.root / name).write_text(content)

    def prepare(self, environment="prod"):
        with contextlib.redirect_stdout(io.StringIO()):
            prep.prepare(self.root, environment)
        return self.root / "K8S/overlays" / environment

    def test_sync_covers_new_keys_and_preserves_secret_boundary(self):
        overlay = self.prepare()
        config = prep.read_env(overlay / ".env.config")
        sync_keys = {v for k, v in config.items() if k.startswith("VAULT__SYNCKEYS__")}
        self.assertIn("NEW_PROVIDER__TOKEN", sync_keys)
        self.assertIn("SPECIAL__KEY", sync_keys)
        for name in (".env.config", "backend.secrets.env"):
            content = (overlay / name).read_text()
            self.assertNotIn("extra-secret", content)
            self.assertNotIn("test-secret", content)
        vault = prep.read_env(overlay / "vault.secrets.env")
        self.assertEqual("extra-secret", vault["NEW_PROVIDER__TOKEN"])
        self.assertEqual("Production", vault["ASPNETCORE_ENVIRONMENT"])
        self.assertEqual("prod", vault["VAULT_DEFAULT_ENV"])
        self.assertEqual(0o600, (overlay / "vault.secrets.env").stat().st_mode & 0o777)

    def test_vault_bootstrap_uses_dotnet_configuration_names(self):
        overlay = self.prepare()
        for name in ("vault.secrets.env", "backend.secrets.env"):
            values = prep.read_env(overlay / name)
            self.assertEqual("test-api-key", values["VAULT__INTERNALAPIKEY"])
            self.assertEqual("http://vault.taz-infra.svc.cluster.local:5001", values["VAULT__SERVICEURL"])
            raw = (overlay / name).read_text()
            # Speech (Python) reads these names case-sensitively.
            self.assertIn("Vault__InternalApiKey=test-api-key\n", raw)
            self.assertIn("Vault__ServiceUrl=http://vault.taz-infra.svc.cluster.local:5001\n", raw)
        config = prep.read_env(overlay / ".env.config")
        self.assertEqual("http://vault.taz-infra.svc.cluster.local:5001", config["VAULT__SERVICEURL"])
        self.assertNotIn("VAULT__INTERNALAPIKEY", config)
        self.assertNotIn("test-api-key", (overlay / ".env.config").read_text())

    def test_retry_removes_deleted_keys(self):
        overlay = self.prepare()
        source = self.root / ".env.vault.sync"
        source.write_text(source.read_text().replace("NEW_PROVIDER__TOKEN=extra-secret\n", ""))
        self.prepare()
        self.assertNotIn("NEW_PROVIDER__TOKEN", (overlay / ".env.config").read_text())
        self.assertNotIn("NEW_PROVIDER__TOKEN", (overlay / "vault.secrets.env").read_text())

    def test_validation_failure_preserves_previous_files(self):
        overlay = self.prepare()
        before = (overlay / "vault.secrets.env").read_bytes()
        (self.root / ".env.infra").write_text("RABBITMQ_DEFAULT_USER=wrong\nRABBITMQ_DEFAULT_PASS=wrong\n")
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertEqual(before, (overlay / "vault.secrets.env").read_bytes())

    def test_rendered_routes_services_and_stage_boundaries(self):
        for environment in ("dev", "prod"):
            overlay = self.prepare(environment)
            rendered = subprocess.check_output(["kubectl", "kustomize", str(overlay)], text=True)
            resources = list(stage.resources(rendered))
            ingress = [doc for kind, _, _, doc in resources if kind == "Ingress"]
            # api + frontend; Vault/Seq/RabbitMQ arayüzleri dışarı açılmaz.
            self.assertEqual(2, len(ingress))
            for document in ingress:
                self.assertIn("- host:", document)
                self.assertNotIn("rules: []", document)
            workloads = {(kind, name): stage.stage_for(kind, name, ns)
                         for kind, name, ns, _ in resources if kind in ("Deployment", "StatefulSet")}
            self.assertEqual(2, workloads["Deployment", "platform-control-plane"])
            self.assertEqual(2, workloads["Deployment", "vault"])
            self.assertEqual(1, workloads["StatefulSet", "redis"])
            self.assertEqual(3, workloads["Deployment", "fe-app"])
            for number in (1, 2, 3):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    stage.select(rendered, number, "delete")
                for kind, _, _, _ in stage.resources(output.getvalue()):
                    self.assertNotIn(kind, ("Namespace", "PersistentVolumeClaim", "Secret", "ConfigMap"))


    def test_storage_route_is_read_only_and_points_at_the_host_rustfs(self):
        rendered = subprocess.check_output(["kubectl", "kustomize", str(self.prepare())], text=True)
        with contextlib.redirect_stderr(io.StringIO()):
            routed = stage.storage_endpoint(stage.localize(rendered, "taztechnology.tr", ""),
                                            str(self.root / ".env.vault.sync"))
        docs = {(kind, name): doc for kind, name, _, doc in stage.resources(routed)}
        route = docs["IngressRoute", "storage-public"]
        self.assertEqual(["Host(`dm.taztechnology.tr`) && (Method(`GET`) || Method(`HEAD`))"],
                         re.findall(r"match: (.+)", route))
        self.assertIn("certResolver: letsencrypt", route)
        endpoint = docs["EndpointSlice", "rustfs-public-host"]
        self.assertIn("- 10.0.0.10\n", endpoint)
        self.assertNotIn(stage.STORAGE_IP_PLACEHOLDER, routed)
        self.assertEqual(2, stage.stage_for("IngressRoute", "storage-public", "taz-prod"))
        local = stage.selfsigned_tls(routed)
        route = {(k, n): d for k, n, _, d in stage.resources(local)}["IngressRoute", "storage-public"]
        self.assertIn("secretName: taz-tls", route)
        self.assertNotIn("certResolver", route)

    def test_storage_route_follows_the_endpoint_port_and_is_dropped_when_unusable(self):
        rendered = subprocess.check_output(["kubectl", "kustomize", str(self.prepare())], text=True)
        source = self.root / ".env.vault.sync"
        content = source.read_text()
        source.write_text(content.replace("S3__ENDPOINT=http://10.0.0.10:9000", 'S3__ENDPOINT="http://10.0.0.11:9100"'))
        with contextlib.redirect_stderr(io.StringIO()):
            routed = stage.storage_endpoint(rendered, str(source))
        endpoint = {(k, n): d for k, n, _, d in stage.resources(routed)}["EndpointSlice", "rustfs-public-host"]
        self.assertIn("- 10.0.0.11\n", endpoint)
        self.assertIn("port: 9100\n", endpoint)
        for value in ("http://127.0.0.1:9000", "http://rustfs.invalid:9000"):
            source.write_text(content.replace("S3__ENDPOINT=http://10.0.0.10:9000", f"S3__ENDPOINT={value}"))
            warning = io.StringIO()
            with contextlib.redirect_stderr(warning):
                routed = stage.storage_endpoint(rendered, str(source))
            names = {name for _, name, _, _ in stage.resources(routed)}
            self.assertFalse(names & set(stage.STORAGE_ROUTE), value)
            self.assertIn("dm.<domain>", warning.getvalue())
            self.assertIn("gateway", names)

    def test_entrypoints_dispatch_all_four_modes(self):
        overlay = self.prepare()
        rendered = subprocess.check_output(["kubectl", "kustomize", str(overlay)], text=True)
        (self.root / "rendered.yaml").write_text(rendered)
        for directory in ("scripts", "K3S"):
            shutil.copytree(ROOT / directory, self.root / directory)
        for pattern in ("0*.sh", "docker-compose*.yml"):
            for path in ROOT.glob(pattern):
                shutil.copy(path, self.root / path.name)
        binaries = self.root / "bin"
        binaries.mkdir()
        fake = binaries / "fake"
        fake.write_text("""#!/usr/bin/env python3
import os, sys
from pathlib import Path
root = Path(os.environ['TEST_ROOT'])
a = sys.argv[1:]
with (root / 'calls').open('a') as f:
    f.write(Path(sys.argv[0]).name + ' ' + ' '.join(a) + '\\n')
if a[:2] == ['get', 'pvc']:
    sys.exit(1)  # fresh cluster: no legacy vault-data PVC
if a and a[0] == 'kustomize':
    print((root / 'rendered.yaml').read_text())
elif a[:3] == ['get', 'deployment', '-A']:
    print('deployment.apps/traefik')  # Traefik already runs
elif a[:2] == ['get', 'nodes'] and a[-2:] == ['-o', 'json']:
    print('{"items": [{"spec": {"podCIDRs": ["10.42.0.0/24"]}}]}')  # one node: pod network the Gateway/Content trust lists are derived from
elif a[:2] == ['get', 'deployment,daemonset'] and a[-2:] == ['-o', 'json']:
    print('{"items": [{"kind": "Deployment", "metadata": {"name": "traefik", "namespace": "kube-system", "labels": {"app.kubernetes.io/name": "traefik"}}, "spec": {"template": {"spec": {"containers": [{"image": "traefik:v3", "args": ["--entryPoints.web.address=:8000"]}]}}}}]}')  # Traefik runs without a forwardedHeaders override: verified safe
elif a[:1] == ['get'] and a[-2:] == ['-o', 'json']:
    print('{"items": []}')  # kube-system pods / Traefik deployment: nothing observed
elif a == ['config', 'current-context']:
    print('test-context')
elif a and a[0] == 'ps':
    print('Up (healthy)')
if '-f' in a and a[a.index('-f') + 1] == '-':
    sys.stdin.read()
""")
        fake.chmod(0o755)
        for name in ("kubectl", "docker", "podman", "podman-compose"):
            (binaries / name).symlink_to(fake)
        shutil.copytree(ROOT / "env-templates", self.root / "env-templates")
        env = dict(os.environ, PATH=str(binaries) + os.pathsep + os.environ['PATH'],
                   TEST_ROOT=str(self.root), DEPLOY_ENV='prod',
                   TAZ_SETUP_POSTGRES_USER='test-user', TAZ_SETUP_POSTGRES_PASSWORD='test-db-password',
                   TAZ_DATA_NODE='test-node',
                   **{k: v for k, v in ANSWERS.items() if k.startswith('TAZ_SETUP_INVOICE_')})
        for key in ('GH_USER', 'GH_TOKEN', 'INSTALL_MODE'):
            env.pop(key, None)
        for mode in ('docker', 'podman', 'k3s', 'k8s'):
            for script in ('01-infra.sh', '02-services.sh', '03-webapps.sh'):
                subprocess.run(['bash', str(self.root / script), 'up', mode],
                               env=env, check=True, capture_output=True, text=True)
        calls = (self.root / 'calls').read_text()
        self.assertIn('docker compose', calls)
        self.assertIn('podman-compose', calls)
        self.assertIn('rollout restart deployment/platform-control-plane', calls)
        self.assertIn('label node test-node taz.saas/host-data=true --overwrite', calls)
        self.assertTrue((self.root / '.data/toolregistry-keys').is_dir())
        self.assertLess(calls.index('base/namespaces.yaml'), calls.index('get secret ghcr-registry'))
        self.assertLess(calls.index('rollout status deployment/vault'),
                        calls.index('rollout restart deployment/platform-control-plane'))
        # Model services are started but never block the install on a rollout wait.
        for model in ('embedding', 'slm', 'guardrail', 'speech'):
            self.assertIn(f'rollout restart deployment/{model}', calls)
            self.assertNotIn(f'rollout status deployment/{model} ', calls)
        self.assertIn('rollout status deployment/agent ', calls)


ANSWERS = {
    "TAZ_SETUP_BASE_DOMAIN": "example.test",
    "TAZ_SETUP_POSTGRES_HOST": "10.20.0.5",
    "TAZ_SETUP_POSTGRES_USER": "taz_app",
    "TAZ_SETUP_POSTGRES_PASSWORD": "pg-Secret-123",
    "TAZ_SETUP_S3_ENDPOINT": "http://10.20.0.5:9000",
    "TAZ_SETUP_S3_ACCESS_KEY": "rustfs-access",
    "TAZ_SETUP_S3_SECRET_KEY": "rustfs-Secret-456",
    "TAZ_SETUP_INVOICE_TITLE": "Örnek Teknoloji Yazılım A.Ş.",
    "TAZ_SETUP_INVOICE_TAX_NUMBER": "1234567890",
    "TAZ_SETUP_INVOICE_TAX_OFFICE": "Kadıköy",
    "TAZ_SETUP_INVOICE_ADDRESS": "Caferağa Mah. Moda Cad. No:10",
    "TAZ_SETUP_INVOICE_CITY": "İstanbul",
    "TAZ_SETUP_INVOICE_DISTRICT": "Kadıköy",
}


def env_values(path):
    return configure.read_env_file(Path(path))


class ConfigureEnvTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        shutil.copytree(ROOT / "env-templates", self.root / "env-templates")
        shutil.copytree(ROOT / "K8S", self.root / "K8S")
        self.output = []

    def run_wizard(self, runtime, answers=ANSWERS, mode="auto", prompter=None):
        prompter = prompter or configure.Prompter(False, out=self.output.append)
        with unittest.mock.patch.dict(os.environ, answers, clear=False):
            for key in [k for k in os.environ if k.startswith("TAZ_SETUP_") and k not in answers]:
                os.environ.pop(key)
            configure.Wizard(self.root, runtime, mode, prompter).run()

    def test_fresh_kubernetes_install_generates_valid_files(self):
        self.run_wizard("k8s")
        for name, _ in configure.FILES:
            self.assertEqual(0o600, (self.root / name).stat().st_mode & 0o777, name)
        sync = env_values(self.root / ".env.vault.sync")
        self.assertEqual("Host=10.20.0.5;Port=5432;Database=TazSaaS;User Id=taz_app;Password=pg-Secret-123",
                         sync["CONNECTIONSTRINGS__DEFAULTCONNECTION"])
        self.assertEqual("rabbitmq.taz-infra.svc.cluster.local", sync["RABBITMQ__HOST"])
        self.assertEqual("http://identity.taz-prod.svc.cluster.local:5002", sync["SERVICES__IDENTITY__BASEURL"])
        self.assertEqual("https://api.example.test/api/checkout/iyzico/callback",
                         sync["IYZICO__CHECKOUTFORMCALLBACKURL"])
        self.assertEqual("https://app.example.test", sync["CORS__ALLOWEDORIGINS__0"])
        self.assertEqual("false", sync["STRIPE__ENABLED"])
        for key in ("VAULT__ENCRYPTIONKEY", "AI__ENCRYPTIONKEY"):
            self.assertEqual(32, len(base64.b64decode(sync[key], validate=True)))
        self.assertEqual(64, len(sync["JWTSETTINGS__SECRET"]))
        self.assertEqual(32, len(base64.b64decode(sync["AUDIT__PSEUDONYMISATION__KEYBASE64"], validate=True)))
        self.assertEqual("İstanbul", sync["INVOICING__SELLER__CITY"])
        self.assertEqual("true", sync["LICENSING__ENABLED"])
        infra = env_values(self.root / ".env.infra")
        self.assertEqual(infra["RABBITMQ__PASSWORD"], sync["RABBITMQ__PASSWORD"])
        self.assertEqual(32, len(infra["RABBITMQ__PASSWORD"]))
        web = env_values(self.root / ".env.web")
        self.assertEqual("https://api.example.test/api", web["API_URL"])
        self.assertEqual("k8s", env_values(self.root / ".env")["TAZ_INSTALL_RUNTIME"])
        for line in self.output:
            for secret in ("pg-Secret-123", "rustfs-Secret-456", sync["JWTSETTINGS__SECRET"]):
                self.assertNotIn(secret, line)
        with contextlib.redirect_stdout(io.StringIO()):
            prep.prepare(self.root, "prod")
        vault = prep.read_env(self.root / "K8S/overlays/prod/vault.secrets.env")
        self.assertEqual(sync["S3__SECRETKEY"], vault["S3__SECRETKEY"])

    def test_guardrail_tenant_existence_key_mirrors_identity_internal_key(self):
        for runtime in ("docker", "k8s"):
            self.run_wizard(runtime)
            sync = env_values(self.root / ".env.vault.sync")
            services = env_values(self.root / ".env.services")
            self.assertTrue(sync["SERVICES__IDENTITY__BASEURL"])
            self.assertEqual(services["VAULT_INTERNAL_API_KEY"],
                             sync["SERVICES__GUARDRAIL__TENANTEXISTENCE__INTERNALAPIKEY"])

    def test_platform_control_plane_is_wired_for_every_runtime(self):
        expected = {"docker": "http://platform-control-plane:5024",
                    "k8s": "http://platform-control-plane.taz-prod.svc.cluster.local:5024"}
        for runtime, url in expected.items():
            self.run_wizard(runtime)
            sync = env_values(self.root / ".env.vault.sync")
            services = env_values(self.root / ".env.services")
            self.assertEqual(url, sync["SERVICES__PLATFORMCONTROLPLANE__BASEURL"])
            for client in ("PROVISIONING", "TENANTEXISTENCE"):
                self.assertEqual(sync["JWTSETTINGS__SECRET"],
                                 sync[f"SERVICES__PLATFORMCONTROLPLANE__{client}__JWTSECRET"])
                self.assertEqual(services["VAULT_INTERNAL_API_KEY"],
                                 sync[f"SERVICES__PLATFORMCONTROLPLANE__{client}__INTERNALAPIKEY"])
        with contextlib.redirect_stdout(io.StringIO()):
            prep.prepare(self.root, "prod")
        overlay = self.root / "K8S/overlays/prod"
        config = prep.read_env(overlay / ".env.config")
        sync_keys = {v for k, v in config.items() if k.startswith("VAULT__SYNCKEYS__")}
        self.assertIn("SERVICES__PLATFORMCONTROLPLANE__PROVISIONING__JWTSECRET", sync_keys)
        self.assertIn("SERVICES__PLATFORMCONTROLPLANE__BASEURL", sync_keys)
        self.assertEqual("true", config["SESSIONCUTOFF__ENABLED"])
        self.assertNotIn(sync["JWTSETTINGS__SECRET"], (overlay / ".env.config").read_text())
        rendered = subprocess.check_output(["kubectl", "kustomize", str(overlay)], text=True)
        docs = {(kind, name): doc for kind, name, _, doc in stage.resources(rendered)}
        deployment = docs["Deployment", "platform-control-plane"]
        self.assertIn("image: ghcr.io/ademirel-taztech/ai.platform-control-plane:latest", deployment)
        self.assertIn("containerPort: 5024", deployment)
        self.assertIn("path: /health", deployment)
        self.assertIn(("Service", "platform-control-plane"), docs)

    def test_rerun_keeps_generated_secrets_and_manual_edits(self):
        self.run_wizard("docker")
        path = self.root / ".env.vault.sync"
        first = env_values(path)
        path.write_text(path.read_text().replace("RESILIENCE__BULKHEAD__MAXCONCURRENTPERTENANT=10",
                                                 "RESILIENCE__BULKHEAD__MAXCONCURRENTPERTENANT=25")
                        + "CUSTOM__OPERATOR__KEY=kept\n")
        before = path.read_text()
        self.output.clear()
        self.run_wizard("docker", answers={})
        self.assertEqual(before, path.read_text())
        self.assertIn("Env dosyaları güncel; değişiklik yok.", self.output)
        self.output.clear()
        self.run_wizard("docker", answers={}, mode="reconfigure")
        second = env_values(path)
        self.assertEqual("25", second["RESILIENCE__BULKHEAD__MAXCONCURRENTPERTENANT"])
        self.assertEqual("kept", second["CUSTOM__OPERATOR__KEY"])
        for key in configure.GENERATED:
            if configure.GENERATED[key][0] == ".env.vault.sync":
                self.assertEqual(first[key], second[key], key)

    def test_sign_in_with_microsoft_gives_the_site_and_the_service_the_same_two_values(self):
        """Identity accepts only an ID token for this client id, so it needs no secret and says itself who may sign in."""
        client, tenant = "7f0c6d0e-2b1f-4e35-9a57-0d5f3a1c9b42", "3f2a6c11-58d4-4b0e-8a63-1d7e90b5c2f4"
        service = ("EXTERNALAUTH__MICROSOFT__CLIENTID", "EXTERNALAUTH__MICROSOFT__TENANTID")
        site = ("MICROSOFT_CLIENT_ID", "MICROSOFT_TENANT_ID")

        def values():
            sync, web = env_values(self.root / ".env.vault.sync"), env_values(self.root / ".env.web")
            return [sync[key] for key in service], [web[key] for key in site]

        self.run_wizard("docker")
        self.assertEqual((["", ""], ["", ""]), values(), "off until somebody asks for it")
        asked = {"TAZ_SETUP_MICROSOFT": "evet", "TAZ_SETUP_MICROSOFT_CLIENT_ID": client}
        self.run_wizard("docker", answers=asked, mode="reconfigure")
        self.assertEqual(([client, "organizations"], [client, "organizations"]), values(), "the safe default")
        self.run_wizard("docker", answers=asked | {"TAZ_SETUP_MICROSOFT_TENANT_ID": tenant}, mode="reconfigure")
        self.assertEqual(([client, tenant], [client, tenant]), values())

        for name, wrong in (("TENANT_ID", "consumers"), ("TENANT_ID", "ege-gida.onmicrosoft.com"), ("CLIENT_ID", "taz-saas")):
            with self.subTest(wrong), self.assertRaisesRegex(configure.SetupError, f"TAZ_SETUP_MICROSOFT_{name}"):
                self.run_wizard("docker", answers=asked | {f"TAZ_SETUP_MICROSOFT_{name}": wrong}, mode="reconfigure")
        for path in (ROOT / "env-templates").iterdir():
            self.assertNotRegex(path.read_text(encoding="utf-8"), r"MICROSOFT\w*SECRET", path.name)
        for environment in ("dev", "prod"):
            example = env_values(ROOT / "K8S/overlays" / environment / ".env.secrets.example")
            self.assertTrue(set(service) <= set(example), environment)

    def test_non_interactive_missing_values_fail_without_writing(self):
        answers = {k: v for k, v in ANSWERS.items() if k != "TAZ_SETUP_POSTGRES_PASSWORD"}
        with self.assertRaises(configure.SetupError) as raised:
            self.run_wizard("docker", answers=answers)
        self.assertIn("TAZ_SETUP_POSTGRES_PASSWORD", str(raised.exception))
        for name, _ in configure.FILES:
            self.assertFalse((self.root / name).exists(), name)

    def test_interactive_prompts_hide_secrets_and_validate(self):
        plain = iter(["example.test", "10.20.0.5", "", "", "taz_app",
                      "http://10.20.0.5:9000", "", "rustfs-access", "", "",
                      "Örnek Teknoloji Yazılım A.Ş.", "123", "1234567890", "Kadıköy",
                      "Caferağa Mah. Moda Cad. No:10", "İstanbul", "Kadıköy", "",
                      "e"] + ["h"] * 7)
        # PostgreSQL (first invalid), RustFS, RabbitMQ, Seq admin, Seq API key, then the
        # manual internal secrets in GENERATED order: VAULT_INTERNAL_API_KEY, VAULT__/AI__
        # ENCRYPTIONKEY, AUTH_SECRET, AUTH__SECRET, JWTSETTINGS__SECRET, ...
        hidden = iter(["bad pass", "pg-Secret-123", "rustfs-Secret-456", "", "", "",
                       "", "", "", "", "", "x" * 64] + [""] * 8)
        asked, hidden_asked = [], []

        def ask(prompt):
            asked.append(prompt)
            return next(plain)

        def ask_secret(prompt):
            hidden_asked.append(prompt)
            return next(hidden)

        prompter = configure.Prompter(True, ask=ask, ask_secret=ask_secret, out=self.output.append)
        self.run_wizard("k8s", answers={}, prompter=prompter)
        sync = env_values(self.root / ".env.vault.sync")
        self.assertIn("Password=pg-Secret-123", sync["CONNECTIONSTRINGS__DEFAULTCONNECTION"])
        self.assertIn("Port=5432", sync["CONNECTIONSTRINGS__DEFAULTCONNECTION"])
        self.assertEqual("rustfs-Secret-456", sync["S3__SECRETKEY"])
        self.assertEqual("x" * 64, sync["JWTSETTINGS__SECRET"])
        self.assertEqual("1234567890", sync["INVOICING__SELLER__TAXNUMBER"])
        self.assertEqual("20", sync["INVOICING__KDVRATEPERCENT"])
        self.assertTrue(any("tam 10 haneli" in line for line in self.output))
        self.assertTrue(any("PostgreSQL şifresi" in p for p in hidden_asked))
        secret_labels = ("PostgreSQL şifresi", "RustFS secret key", "RabbitMQ şifresi", "Seq ilk admin şifresi",
                         "JWTSETTINGS__SECRET")
        for label in secret_labels:
            self.assertTrue(any(p.startswith(label) for p in hidden_asked), label)
            self.assertFalse(any(p.startswith(label) for p in asked), label)
        self.assertTrue(any(line.startswith("  Geçersiz:") for line in self.output))
        self.assertFalse(any("pg-Secret-123" in line for line in self.output))

    def test_switch_to_kubernetes_replaces_docker_host_aliases(self):
        self.run_wizard("docker", answers=dict(ANSWERS, TAZ_SETUP_POSTGRES_HOST="host.docker.internal",
                                               TAZ_SETUP_S3_ENDPOINT="http://host.docker.internal:9100"))
        sync = env_values(self.root / ".env.vault.sync")
        self.assertEqual("taz-rabbitmq", sync["RABBITMQ__HOST"])
        self.assertEqual("http://llmgateway-service:5011", sync["SERVICES__LLMGATEWAY__BASEURL"])
        self.run_wizard("k3s", answers={"TAZ_SETUP_POSTGRES_HOST": "192.168.10.4",
                                        "TAZ_SETUP_S3_ENDPOINT": "http://192.168.10.4:9000"})
        sync = env_values(self.root / ".env.vault.sync")
        self.assertIn("Host=192.168.10.4;", sync["CONNECTIONSTRINGS__DEFAULTCONNECTION"])
        self.assertIn("Password=pg-Secret-123", sync["CONNECTIONSTRINGS__DEFAULTCONNECTION"])
        self.assertEqual("http://192.168.10.4:9000", sync["S3__ENDPOINT"])
        self.assertEqual("http://llmgateway.taz-prod.svc.cluster.local:5011", sync["SERVICES__LLMGATEWAY__BASEURL"])
        self.assertEqual("http://vault.taz-infra.svc.cluster.local:5001",
                         env_values(self.root / ".env.services")["VAULT_SERVICE_URL"])

    def test_domain_change_rebases_addresses_but_not_secrets(self):
        self.run_wizard("docker")
        self.run_wizard("docker", answers={"TAZ_SETUP_BASE_DOMAIN": "acme.io"}, mode="reconfigure")
        sync = env_values(self.root / ".env.vault.sync")
        self.assertEqual("https://api.acme.io", sync["SERVICES__GATEWAY__PUBLICBASEURL"])
        self.assertEqual("sales@acme.io", sync["BCM__SENDING__MAIL"])
        self.assertEqual("https://app.acme.io", sync["CORS__ALLOWEDORIGINS__0"])
        self.assertEqual("https://admin.acme.io", env_values(self.root / ".env.web")["ADMIN_URL"])
        rebased = stage.localize("host: api.taztech.tr\nx: mytaztech.tr\ny: ghcr.io/ademirel-taztech/a\n",
                                 "acme.io", "/opt/taz-saas")
        self.assertEqual("host: api.acme.io\nx: mytaztech.tr\ny: ghcr.io/ademirel-taztech/a\n", rebased)

    def test_kubernetes_topology_points_at_rendered_services(self):
        self.run_wizard("k8s")
        with contextlib.redirect_stdout(io.StringIO()):
            prep.prepare(self.root, "prod")
        rendered = subprocess.check_output(["kubectl", "kustomize", str(self.root / "K8S/overlays/prod")], text=True)
        services = {(name, ns) for kind, name, ns, _ in stage.resources(rendered) if kind == "Service"}
        for (_, key), url in configure.topology("k8s").items():
            host = url.split("//")[-1].split(":")[0].split(".")
            self.assertIn((host[0], host[1]), services, key)


class HostDataTests(unittest.TestCase):
    def test_host_paths_follow_setup_root_and_are_pinned_to_data_node(self):
        rendered = subprocess.check_output(["kubectl", "kustomize", str(ROOT / "K8S/base")], text=True)
        localized = stage.localize(rendered, "taztech.tr", "/srv/taz/Taz.SaaS.Setup")
        self.assertNotIn("/opt/taz-saas", localized)
        expected = {
            "guardrail": ["models/guardrail", "models/embedding/guardrail-topic-v1"],
            "slm": ["models/slm", "models/guardrail"],
            "embedding": ["models/embedding"],
            "speech": ["models/whisper-small", "models/piper"],
            "toolregistry": [".data/toolregistry-keys"],
            "vault": [".data/vault"],
        }
        docs = {name: doc for kind, name, _, doc in stage.resources(localized) if kind == "Deployment"}
        for name, paths in expected.items():
            for path in paths:
                self.assertIn(f"path: /srv/taz/Taz.SaaS.Setup/{path}\n", docs[name], name)
            self.assertRegex(docs[name], r"nodeSelector:\n\s+taz.saas/host-data: \"true\"", name)
        self.assertIn("mountPath: /app/data-protection-keys", docs["toolregistry"])
        self.assertRegex(docs["vault"], r"strategy:\n\s+type: Recreate")
        self.assertNotIn(("PersistentVolumeClaim", "vault-data"),
                         {(kind, name) for kind, name, _, _ in stage.resources(localized)})
        self.assertNotIn("claimName: vault-data", localized)
        for name, doc in docs.items():
            if "hostPath:" in doc:
                self.assertIn(name, expected)


class VaultPvcMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        shutil.copytree(ROOT / "scripts", self.root / "scripts")
        source = self.root / "pvc"
        source.mkdir()
        (source / "vault.db").write_bytes(b"SQLite format 3\x00legacy-channel-credentials")
        (source / "vault.db-wal").write_bytes(b"wal")
        subprocess.run(["tar", "-C", str(source), "-cf", str(self.root / "pvc.tar"), "."], check=True)
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        fake = bin_dir / "kubectl"
        fake.write_text("""#!/usr/bin/env python3
import os, sys
from pathlib import Path
root = Path(os.environ['TEST_ROOT'])
with (root / 'calls').open('a') as f:
    f.write(' '.join(sys.argv[1:]) + '\\n')
if sys.argv[1] == 'exec':
    sys.stdout.buffer.write((root / 'pvc.tar').read_bytes())
""")
        fake.chmod(0o755)
        self.env = dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.environ["PATH"], TEST_ROOT=str(self.root))

    def migrate(self):
        subprocess.run(["bash", "-c", "set -euo pipefail; source scripts/install-runtime.sh; migrate_vault_pvc"],
                       cwd=self.root, env=self.env, check=True, capture_output=True, text=True)
        calls = self.root / "calls"
        content = calls.read_text() if calls.exists() else ""
        calls.unlink(missing_ok=True)
        return content

    def test_legacy_pvc_is_copied_once_and_kept(self):
        calls = self.migrate()
        self.assertEqual(b"SQLite format 3\x00legacy-channel-credentials",
                         (self.root / ".data/vault/vault.db").read_bytes())
        self.assertEqual(b"wal", (self.root / ".data/vault/vault.db-wal").read_bytes())
        self.assertLess(calls.index("scale deployment/vault -n taz-infra --replicas=0"),
                        calls.index("run vault-pvc-migrate"))
        self.assertIn('"claimName": "vault-data"', calls)
        self.assertIn('"readOnly": true', calls)
        self.assertNotIn("delete pvc", calls)
        self.assertEqual("", self.migrate())


class ModelLayoutTests(unittest.TestCase):
    def test_model_versions_and_mounts_agree_across_runtimes(self):
        template = configure.read_env_file(ROOT / "env-templates/env.vault.sync.template")
        self.assertEqual("v2", template["EMBEDDING_MODEL_VERSION"])
        self.assertEqual("1024", template["EMBEDDING__OUTPUTDIMENSIONS"])
        self.assertEqual("false", template["EMBEDDING__MATRYOSHKAENABLED"])
        self.assertEqual("v2", template["SLM_MODEL_VERSION"])
        rendered = subprocess.check_output(["kubectl", "kustomize", str(ROOT / "K8S/base")], text=True)
        docs = {name: doc for kind, name, _, doc in stage.resources(rendered) if kind == "Deployment"}
        for name, version in (("embedding", template["EMBEDDING_MODEL_VERSION"]), ("slm", template["SLM_MODEL_VERSION"])):
            self.assertRegex(docs[name], r"name: Inference__ActiveModelVersion\n\s+value: \"?" + version + r"\"?\n")
        compose = (ROOT / "docker-compose.apps.yml").read_text()
        self.assertIn("./models/embedding/guardrail-topic-v1:/models/embedding/guardrail-topic-v1:ro", compose)
        self.assertIn("Inference__ActiveModelVersion: ${SLM_MODEL_VERSION:-v2}", compose)
        self.assertIn("path: /opt/taz-saas/models/embedding/guardrail-topic-v1", docs["guardrail"])
        script = (ROOT / "scripts/install-runtime.sh").read_text()
        for path in ("models/guardrail/layer1-injection/v1", "models/guardrail/layer1-toxicity/v1",
                     "models/embedding/guardrail-topic-v1/v1", "models/embedding/v2", "models/slm/v2"):
            self.assertIn(path, script)


class RabbitMqDelayedPluginTests(unittest.TestCase):
    def test_kubernetes_installs_same_plugin_as_dockerfile(self):
        dockerfile = (ROOT / "docker/rabbitmq-delayed/Dockerfile").read_text()
        version = re.search(r"ARG RABBITMQ_DELAYED_PLUGIN_VERSION=(\S+)", dockerfile)[1]
        checksum = re.search(r"ARG RABBITMQ_DELAYED_PLUGIN_SHA256=(\S+)", dockerfile)[1]
        base = re.search(r"^FROM (\S+)", dockerfile, re.M)[1]
        rendered = subprocess.check_output(["kubectl", "kustomize", str(ROOT / "K8S/base")], text=True)
        docs = {(kind, name): doc for kind, name, _, doc in stage.resources(rendered)}
        statefulset = docs["StatefulSet", "rabbitmq"]
        self.assertIn(f"image: {base}", statefulset)
        self.assertNotIn("ghcr.io/ademirel-taztech/rabbitmq", rendered)
        self.assertRegex(statefulset, r"name: PLUGIN_VERSION\n\s+value: \"?" + re.escape(version) + r"\"?\n")
        self.assertRegex(statefulset, r"name: PLUGIN_SHA256\n\s+value: \"?" + checksum + r"\"?\n")
        self.assertIn("sha256sum -c -", statefulset)
        self.assertIn("RABBITMQ_PLUGINS_DIR", statefulset)
        self.assertIn("rabbitmq_delayed_message_exchange", docs["ConfigMap", "rabbitmq-plugins"])
        self.assertEqual(1, stage.stage_for("ConfigMap", "rabbitmq-plugins", "taz-infra"))



class SelfSignedTlsTests(unittest.TestCase):
    def test_resolver_replaced_by_secret_with_all_hosts(self):
        doc = (
            "apiVersion: networking.k8s.io/v1\nkind: Ingress\nmetadata:\n  annotations:\n"
            "    traefik.ingress.kubernetes.io/router.entrypoints: websecure\n"
            "    traefik.ingress.kubernetes.io/router.tls.certresolver: letsencrypt\n"
            "  name: api-ingress\n  namespace: taz-prod\nspec:\n  rules:\n"
            "  - host: api.taztech.local.tr\n    http: {}\n  - host: app.taztech.local.tr\n    http: {}\n"
        )
        other = "apiVersion: v1\nkind: Service\nmetadata:\n  name: x\n"
        out = stage.selfsigned_tls("---\n" + doc + "---\n" + other)
        self.assertNotIn("certresolver", out)
        self.assertIn("  tls:\n  - hosts:\n    - api.taztech.local.tr\n    - app.taztech.local.tr\n"
                      "    secretName: taz-tls\n", out)
        self.assertIn(other, out)


class LocalDnsAndCaTests(unittest.TestCase):
    def test_corefile_block_is_replaced_not_duplicated(self):
        base = ".:53 {\n    forward . /etc/resolv.conf\n}\n"
        once = stage.corefile_with_dns(base, "taztech.local.tr", "10.0.0.5")
        twice = stage.corefile_with_dns(once, "taztech.local.tr", "10.0.0.6")
        self.assertEqual(twice.count(stage.DNS_BEGIN), 1)
        self.assertIn("IN A 10.0.0.6", twice)
        self.assertNotIn("10.0.0.5", twice)
        self.assertTrue(twice.startswith(base))

    def test_frontend_deployment_trusts_local_ca(self):
        rendered = subprocess.run(["kubectl", "kustomize", str(ROOT / "K8S/base")],
                                  capture_output=True, text=True, check=True).stdout
        out = stage.selfsigned_tls(rendered)
        for _, name, _, document in stage.resources(out):
            if name.startswith("fe-") and "\nkind: Deployment" in "\n" + document:
                self.assertIn("NODE_EXTRA_CA_CERTS", document)
                self.assertIn("name: taz-local-ca", document)

if __name__ == "__main__":
    unittest.main()


class PostgresExtensionCheckTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / ".env.vault.sync").write_text(
            "CONNECTIONSTRINGS__DEFAULTCONNECTION=Host=10.20.0.5;Port=5432;Database=TazSaaS;"
            "User Id=taz_app;Password=pg-Secret-123\n")
        self.calls = []

    def run_check(self, runtime, stdout, returncode=0):
        def run(command, **kwargs):
            self.calls.append((command, kwargs))
            return subprocess.CompletedProcess(command, returncode, stdout=stdout, stderr="")
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = pgcheck.check(self.root, runtime, run=run)
        return code, out.getvalue(), err.getvalue()

    def test_missing_untrusted_extension_stops_with_superuser_fix(self):
        code, _, err = self.run_check("k3s", "vector|missing\nversion|18\nok\n")
        self.assertEqual(1, code)
        self.assertIn("sudo apt install -y postgresql-18-pgvector", err)
        self.assertIn('sudo -u postgres psql -d TazSaaS -c "CREATE EXTENSION IF NOT EXISTS vector;"', err)
        self.assertNotIn("pg_trgm", err)
        command, kwargs = self.calls[0]
        self.assertEqual(["kubectl", "run"], command[:2])
        self.assertIn("taz-infra", command)
        self.assertNotIn("pg-Secret-123", " ".join(command))
        self.assertTrue(kwargs["input"].startswith("pg-Secret-123\n"))

    def test_installed_package_only_needs_create_extension(self):
        code, _, err = self.run_check("docker", "vector|available\npgcrypto|available\nversion|18\nok\n")
        self.assertEqual(1, code)
        self.assertNotIn("apt install", err)
        self.assertIn("CREATE EXTENSION IF NOT EXISTS pgcrypto; CREATE EXTENSION IF NOT EXISTS vector;", err)
        self.assertEqual(["docker", "run"], self.calls[0][0][:2])

    def test_ready_database_passes(self):
        code, out, _ = self.run_check("k8s", "version|18\nok\n")
        self.assertEqual(0, code)
        self.assertIn("hazır", out)

    def test_check_that_cannot_run_only_warns(self):
        code, out, _ = self.run_check("podman", "", returncode=2)
        self.assertEqual(0, code)
        self.assertIn("UYARI", out)

    def test_docker_host_alias_resolves_to_host_gateway(self):
        (self.root / ".env.vault.sync").write_text(
            "CONNECTIONSTRINGS__DEFAULTCONNECTION=Host=host.docker.internal;Database=TazSaaS;"
            "Username=taz_app;Password=pw\n")
        self.run_check("docker", "ok\n")
        self.assertIn("--add-host=host.docker.internal:host-gateway", self.calls[0][0])


class SingleNodeRolloutTests(unittest.TestCase):
    def test_deployments_replace_instead_of_surge_but_keep_explicit_strategy(self):
        content = (
            "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: agent\nspec:\n  replicas: 1\n"
            "  template:\n    spec:\n      containers: []\n"
            "---\napiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: seq\nspec:\n"
            "  strategy:\n    type: Recreate\n  template:\n    spec: {}\n"
            "---\napiVersion: apps/v1\nkind: StatefulSet\nmetadata:\n  name: redis\nspec:\n"
            "  template:\n    spec: {}\n")
        result = stage.single_node(content)
        agent, seq, redis = result.split("---")
        self.assertIn("  strategy:\n    rollingUpdate:\n      maxSurge: 0\n      maxUnavailable: 1\n"
                      "    type: RollingUpdate\n  template:", agent)
        self.assertIn("type: Recreate", seq)
        self.assertNotIn("maxSurge", seq)
        self.assertNotIn("strategy", redis)
        self.assertIn("spec:\n  progressDeadlineSeconds: 1800\n", agent)
        self.assertIn("spec:\n  progressDeadlineSeconds: 1800\n", seq)
        self.assertNotIn("progressDeadlineSeconds", redis)
        self.assertEqual(result, stage.single_node(result))


class PublicIngressTests(unittest.TestCase):
    PUBLIC_HOSTS = ["taztech.tr", "www.taztech.tr", "app.taztech.tr", "admin.taztech.tr",
                    "web.taztech.tr", "widget.taztech.tr", "docs.taztech.tr", "api.taztech.tr"]

    def test_only_the_applications_are_exposed(self):
        hosts = []
        for path in sorted((ROOT / "K8S").rglob("*.yaml")):
            content = path.read_text()
            if "kind: Ingress\n" in content:
                hosts += re.findall(r"(?m)^    - host: (\S+)$", content)
                # Vault, Seq and the RabbitMQ management UI stay inside the cluster.
                self.assertNotIn("namespace: taz-infra", content, path.name)
        self.assertEqual(sorted(self.PUBLIC_HOSTS), sorted(hosts))

    def test_install_removes_the_old_infra_ingress(self):
        script = (ROOT / "scripts/install-runtime.sh").read_text()
        self.assertIn("kubectl delete ingress internal-ingress -n taz-infra --ignore-not-found", script)

    def test_traefik_counts_as_installed_only_when_it_runs(self):
        script = (ROOT / "scripts/install-runtime.sh").read_text()
        body = script[script.index("ensure_traefik() {"):]
        body = body[:body.index("\n}\n")]
        self.assertIn("kubectl get deployment -A -l app.kubernetes.io/name=traefik", body)
        self.assertNotIn("kubectl get crd middlewares.traefik.io >/dev/null 2>&1 && return 0", body)


class FrontendPortTests(unittest.TestCase):
    # Ports the Taz.SaaS.Frontends images listen on (package.json `next start -p`, widget: nginx default).
    IMAGE_PORTS = {"fe-web": 3000, "fe-app": 3001, "fe-admin": 3002, "fe-landing": 3005, "fe-widget": 8080,
                   "fe-docs": 3006}

    def test_container_probes_and_service_target_use_the_port_the_image_listens_on(self):
        for name, port in self.IMAGE_PORTS.items():
            content = (ROOT / f"K8S/base/frontend/{name}.yaml").read_text()
            self.assertEqual([port], [int(p) for p in re.findall(r"containerPort: (\d+)", content)], name)
            self.assertEqual([port, port], [int(p) for p in re.findall(r"(?m)^              port: (\d+)$", content)], name)
            self.assertEqual([port], [int(p) for p in re.findall(r"targetPort: (\d+)", content)], name)


class WidgetEmbedAddressTests(unittest.TestCase):
    def test_embed_snippet_script_url_is_served_by_the_widget_host_for_the_installation_domain(self):
        # Agent writes WidgetEmbed__ScriptUrl into the embed snippet; the widget image serves the bundle at its web root.
        config = stage.localize((ROOT / "K8S/overlays/prod/.env.config").read_text(), "acme.io", "/opt/taz-saas")
        values = dict(line.split("=", 1) for line in config.splitlines() if "=" in line and not line.startswith("#"))
        self.assertEqual("https://widget.acme.io/widget.iife.js", values.get("WidgetEmbed__ScriptUrl"))
        ingress = stage.localize((ROOT / "K8S/base/ingress/ingress.yaml").read_text(), "acme.io", "/opt/taz-saas")
        self.assertRegex(ingress, r"- host: widget\.acme\.io\n(?:.*\n){3,6}?\s+name: fe-widget")
        self.assertIn("name: backend-config", (ROOT / "K8S/base/backend/agent.yaml").read_text())


class AppArmorSignalTests(unittest.TestCase):
    def test_workloads_run_unconfined_and_keep_existing_security_context(self):
        content = (
            "apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: agent\nspec:\n"
            "  template:\n    metadata:\n      labels:\n        app: agent\n    spec:\n"
            "      containers:\n      - name: agent\n"
            "---\napiVersion: apps/v1\nkind: StatefulSet\nmetadata:\n  name: rabbitmq\nspec:\n"
            "  template:\n    spec:\n      containers: []\n      securityContext:\n        runAsUser: 999\n"
            "---\napiVersion: v1\nkind: Service\nmetadata:\n  name: agent\nspec:\n  ports: []\n")
        result = stage.apparmor_unconfined(content)
        agent, rabbitmq, service = result.split("---")
        self.assertIn("    spec:\n      securityContext:\n        appArmorProfile:\n          type: Unconfined\n"
                      "      containers:\n", agent)
        self.assertIn("      securityContext:\n        appArmorProfile:\n          type: Unconfined\n"
                      "        runAsUser: 999\n", rabbitmq)
        self.assertEqual(1, rabbitmq.count("securityContext:"))
        self.assertNotIn("appArmorProfile", service)
        self.assertEqual(result, stage.apparmor_unconfined(result))

    def test_k3s_install_applies_it_only_on_restricted_apparmor_hosts(self):
        script = (ROOT / "scripts/install-runtime.sh").read_text()
        self.assertIn('[ "$ENGINE" = k3s ] && [ "$(cat /proc/sys/kernel/apparmor_restrict_unprivileged_unconfined '
                      '2>/dev/null)" = 1 ]', script)
        self.assertIn("scripts/k8s-stage.py apparmor-unconfined", script)


class StartupStormTests(unittest.TestCase):
    def test_every_backend_container_with_liveness_has_a_startup_window(self):
        for path in sorted((ROOT / "K8S/base/backend").glob("*.yaml")):
            content = path.read_text()
            # HTTP liveness can fail while the service is still starting; the connector worker's
            # process-alive (exec pgrep) liveness cannot, so it needs no startup window.
            # A TCP liveness (clamav, pentest-carryover TAA-224) fails while clamd loads its signature DB just like HTTP does.
            http_liveness = content.count("livenessProbe:\n            httpGet:") + content.count("livenessProbe:\n            tcpSocket:")
            self.assertEqual(http_liveness, content.count("startupProbe:"), path.name)

    def test_gateway_probes_do_not_depend_on_downstream_services(self):
        content = (ROOT / "K8S/base/backend/gateway.yaml").read_text()
        self.assertEqual(3, content.count("path: /health/live"))
        self.assertNotIn("path: /health\n", content)

    def test_speech_gets_vault_bootstrap_env(self):
        content = (ROOT / "K8S/base/backend/speech.yaml").read_text()
        self.assertIn("name: backend-config", content)
        self.assertIn("name: backend-secret", content)

    def test_vault_readiness_tolerates_startup_load(self):
        content = (ROOT / "K8S/base/infra/vault.yaml").read_text()
        readiness = re.search(r"(?ms)^          readinessProbe:\n(.*?)^          \S", content)[1]
        self.assertIn("timeoutSeconds: 5", readiness)


class ProbeTimingTests(unittest.TestCase):
    def test_model_services_get_startup_window_before_liveness(self):
        for name, port in (("embedding", 5021), ("slm", 5022), ("guardrail", 5020), ("speech", 5023)):
            content = (ROOT / f"K8S/base/backend/{name}.yaml").read_text()
            probe = re.search(r"(?ms)^          startupProbe:\n(.*?)^          livenessProbe:", content)
            self.assertIsNotNone(probe, name)
            self.assertIn(f"port: {port}", probe[1])
            period = int(re.search(r"periodSeconds: (\d+)", probe[1])[1])
            failures = int(re.search(r"failureThreshold: (\d+)", probe[1])[1])
            self.assertGreaterEqual(period * failures, 600, name)
