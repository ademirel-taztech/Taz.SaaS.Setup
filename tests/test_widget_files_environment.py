# TAA-099, 100: what test_widget_files_settings.py does not cover: which source wins, the way through Traefik, the names Speech needs, the licence address.
# Run: TAZ_BACKEND_ROOT=<backend> python3 -m unittest tests.test_widget_files_environment -v
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

from tests.test_widget_files_settings import BACKEND, ROOT, compose, environment, settings

READ_TIMEOUT = "respondingTimeouts.readTimeout=180s"
SCRIPT = ROOT / "scripts/preflight-k8s-config.py"
PROD = ROOT / "K8S/overlays/prod/.env.config"


class SwitchInVault(unittest.TestCase):
    """A filled Vault entry wins over the ConfigMap, so the pre-check must judge that value."""

    def report(self, vault, config=None):
        with tempfile.TemporaryDirectory() as folder:
            overlay = Path(folder) / "prod"
            overlay.mkdir()
            (overlay / ".env.config").write_text(PROD.read_text(encoding="utf-8") if config is None else config, encoding="utf-8")
            sync = Path(folder) / ".env.vault.sync"
            sync.write_text(vault, encoding="utf-8")
            done = subprocess.run([sys.executable, "-I", str(SCRIPT), "--overlay", str(overlay), "--mode", "deploy", "--vault-sync-file", str(sync)], capture_output=True, text=True)
        return [line.strip() for line in done.stdout.splitlines() if "WidgetFiles__" in line or "WIDGETFILES__" in line]

    def test_switched_on_in_vault_with_the_address_of_the_overlay_passes(self):
        lines = self.report("WIDGETFILES__ENABLED=true\nWIDGETFILES__CLAMAV__HOST=\n")
        self.assertTrue(any(re.match(r"OK\s+WidgetFiles__Enabled: on", line) for line in lines), lines)
        self.assertFalse([line for line in lines if line.startswith("FAIL")], lines)

    def test_switched_on_in_vault_without_any_address_fails_although_the_overlay_says_off(self):
        lines = self.report("WIDGETFILES__ENABLED=true\n", "WidgetFiles__Enabled=false\nWidgetFiles__ClamAv__Host=\n")
        self.assertTrue(any(re.match(r"FAIL\s+WidgetFiles__ClamAv__Host", line) for line in lines), lines)

    def test_switched_off_in_vault_wins_over_the_overlay(self):
        lines = self.report("WIDGETFILES__ENABLED=false\n", "WidgetFiles__Enabled=true\n")
        self.assertTrue(any("off" in line for line in lines), lines)
        self.assertFalse([line for line in lines if line.startswith("FAIL")], lines)

    def test_a_value_that_is_no_switch_fails(self):
        self.assertTrue(any(line.startswith("FAIL") for line in self.report("WIDGETFILES__ENABLED=yes\n")))

    def test_the_template_keeps_the_address_empty_and_both_overlays_have_it(self):
        self.assertEqual(settings(ROOT / "env-templates/env.vault.sync.template")["WIDGETFILES__CLAMAV__HOST"], "")
        for env in ("dev", "prod"):
            self.assertEqual(settings(ROOT / "K8S/overlays" / env / ".env.config")["WIDGETFILES__CLAMAV__HOST"], "clamav.taz-infra.svc.cluster.local", env)


class WayThroughTraefik(unittest.TestCase):
    def test_every_new_traefik_gives_a_slow_upload_180_seconds_and_keeps_its_certificate_settings(self):
        text = (ROOT / "K8S/scripts/vps-setup.sh").read_text(encoding="utf-8")
        blocks = [yaml.safe_load(yaml.safe_load(b)["spec"]["valuesContent"]) for b in re.findall(r"<< HEREDOC\n(apiVersion: helm\.cattle\.io.*?)\nHEREDOC", text, re.S)]
        self.assertEqual(len(blocks), 3)
        for block in blocks:
            self.assertEqual(len([a for a in block["additionalArguments"] if a.endswith(READ_TIMEOUT)]), 1)
        self.assertEqual(len([a for a in blocks[0]["additionalArguments"] if "letsencrypt.acme" in a]), 3)

    def test_the_helm_arguments_have_no_gap_and_no_double_number(self):
        text = (ROOT / "scripts/install-runtime.sh").read_text(encoding="utf-8")
        found = re.findall(r'additionalArguments\[(\d+)\]=(\S+)"', text)
        self.assertEqual([int(n) for n, _ in found], list(range(6)))
        self.assertTrue(found[2][1].endswith(READ_TIMEOUT))
        self.assertEqual(len([a for _, a in found if "letsencrypt.acme" in a]), 3)

    def test_the_k3s_file_sets_it_and_no_file_limits_the_body(self):
        manifest = yaml.safe_load((ROOT / "K8S/config/traefik-helmchartconfig.k3s.yaml").read_text(encoding="utf-8"))
        self.assertTrue(yaml.safe_load(manifest["spec"]["valuesContent"])["additionalArguments"][0].endswith(READ_TIMEOUT))
        for path in (ROOT / "K8S").rglob("*.yaml"):
            self.assertNotRegex(path.read_text(encoding="utf-8"), r"(?i)maxRequestBodyBytes|proxy-body-size", str(path))


class BackendCompose(unittest.TestCase):
    def test_production_speech_has_the_exact_names_it_reads_at_the_start(self):
        env = compose(BACKEND / "docker-compose.prod.yml")["speech"]["environment"]
        self.assertEqual({"Vault__ServiceUrl", "Vault__InternalApiKey", "ASPNETCORE_ENVIRONMENT"} - set(env), set())

    def test_every_service_of_the_file_way_gets_the_internal_key(self):
        for name in ("docker-compose.apps.yml", "docker-compose.prod.yml"):
            services = compose(BACKEND / name)
            for service in ("gateway", "identity", "payment", "conversation", "agent", "toolregistry", "workflow", "llmgateway", "speech"):
                self.assertTrue({"VAULT__INTERNALAPIKEY", "VAULT_INTERNAL_API_KEY"} & set(environment(services[service])), f"{name}: {service}")

    def test_production_agent_and_conversation_know_identity(self):
        services = compose(BACKEND / "docker-compose.prod.yml")
        for service in ("agent", "conversation"):
            self.assertEqual(environment(services[service])["SERVICES__IDENTITY__BASEURL"], "http://identity:5002", service)

    def test_the_new_switches_have_their_safe_values(self):
        for name in ("docker-compose.apps.yml", "docker-compose.prod.yml"):
            services = compose(BACKEND / name)
            for service, key, value in (("agent", "WIDGETFILES__ENABLED", "false"), ("agent", "WIDGETFILES__DEFAULTSTORAGEGB", "1"), ("identity", "LICENSING__PAYGUPGRADEENABLED", "false"),
                                        ("identity", "TENANTCHATPURGE__DELAYDAYS", "7"), ("conversation", "TENANTCHATPURGE__ENABLED", "true"), ("payment", "INVOICING__KDVONALLPLANCHECKOUTS", "false")):
                self.assertRegex(environment(services[service]).get(key, "missing"), rf"^\$\{{\w+:-{value}\}}$", f"{name}: {service} {key}")

    def test_no_new_name_reaches_production_agent_in_two_spellings(self):
        names = [e.split("=", 1)[0] for e in compose(BACKEND / "docker-compose.prod.yml")["agent"]["environment"] if e.upper().startswith("WIDGETFILES")]
        self.assertEqual(names, [n.upper() for n in names], "the env_file has the upper case names")


if __name__ == "__main__":
    unittest.main()
