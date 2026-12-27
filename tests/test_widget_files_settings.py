# DEST: Taz.SaaS.Setup/tests/test_widget_files_settings.py      Run: cd Taz.SaaS.Setup && python3 -m unittest tests.test_widget_files_settings -v
# Covers TAA-099, 100 | SPEC FR-27, AC-12.2, 15.4, 12.5, NFR-19 | ARCH 15.3, 20, 22.3. Files only, no cluster. The running Vault, the real network rule and Traefik are release checks (metrics.md M-31, M-45).
# The backend compose files are in the other repo: set TAZ_BACKEND_ROOT, otherwise ../Taz.SaaS.Backend is used; without it those tests fail on purpose.
import os
import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
BACKEND = Path(os.environ.get("TAZ_BACKEND_ROOT", ROOT.parent / "Taz.SaaS.Backend"))
TEMPLATE = ROOT / "env-templates" / "env.vault.sync.template"
EXPECTED = {
    "WIDGETFILES__ENABLED": "false", "WIDGETFILES__CLAMAV__PORT": "3310", "WIDGETFILES__DEFAULTSTORAGEGB": "1",
    "RATELIMITERPOLICIES__WIDGETFILEUPLOADPOLICY__LIMIT": "40", "RATELIMITERPOLICIES__WIDGETFILEUPLOADPOLICY__PERIOD": "1h",
    "RATELIMITERPOLICIES__WIDGETFILEREADPOLICY__LIMIT": "120", "RATELIMITERPOLICIES__WIDGETFILEREADPOLICY__PERIOD": "1m",
    "SPEECH_FILE_MAX_MB": "5", "SPEECH_FILE_MAX_SECONDS": "120", "SPEECH_FILE_SLOTS": "1", "SPEECH_FILE_QUEUE": "2", "SPEECH_FILE_QUEUE_WAIT_SECONDS": "30",
    "INVOICING__KDVONALLPLANCHECKOUTS": "false", "TENANTCHATPURGE__DELAYDAYS": "7", "TENANTCHATPURGE__ENABLED": "true", "LICENSING__PAYGUPGRADEENABLED": "false",
}


def settings(path):
    pairs = (line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines() if re.match(r"^[A-Za-z_]\w*=", line))
    return {name.upper(): value.strip() for name, value in pairs}


def documents(path):
    return [d for d in yaml.safe_load_all(path.read_text(encoding="utf-8")) if d]


def compose(path):
    if not path.exists():
        raise AssertionError(f"{path} not found: set TAZ_BACKEND_ROOT")
    return yaml.safe_load(path.read_text(encoding="utf-8"))["services"]


def environment(service):
    env = service.get("environment") or {}
    pairs = env.items() if isinstance(env, dict) else (e.split("=", 1) for e in env)
    return {str(k).upper(): str(v) for k, v in pairs}


class WidgetFilesSettings(unittest.TestCase):
    def test_every_setting_is_listed_once_with_its_safe_value(self):
        found = settings(TEMPLATE)
        self.assertEqual({k: found.get(k) for k in EXPECTED}, EXPECTED)
        self.assertIn("WIDGETFILES__CLAMAV__HOST", found)
        names = [line.split("=", 1)[0].upper() for line in TEMPLATE.read_text(encoding="utf-8").splitlines() if re.match(r"^[A-Za-z_]\w*=", line)]
        self.assertEqual([n for n in [*EXPECTED, "WIDGETFILES__CLAMAV__HOST"] if names.count(n) != 1], [])

    def test_the_speech_places_fit(self):
        found = settings(TEMPLATE)
        self.assertIn("SPEECH_FILE_SLOTS", found)
        workers, guests, files = (int(found[name]) for name in ("WHISPER_WORKERS", "SPEECH_GUEST_SLOTS", "SPEECH_FILE_SLOTS"))
        app = BACKEND / "src/AI/Speech/app.py"
        self.assertTrue(app.exists(), f"{app} not found: set TAZ_BACKEND_ROOT")
        # Speech adds the file places itself. If this line changes, the sum below has to be thought over again.
        self.assertIn("STT_WORKERS = max(WHISPER_WORKERS, GUEST_SLOTS + 1) + FILE_SLOTS\n", app.read_text(encoding="utf-8"))
        self.assertGreaterEqual(files, 1)
        # Speech would raise a smaller number silently; then the template, and the memory planned from it, would be wrong.
        self.assertGreaterEqual(workers, guests + 1, "the template itself leaves one worker for signed-in callers")
        self.assertGreaterEqual(max(workers, guests + 1) + files, guests + files + 1)

    def test_no_overlay_switches_files_or_the_payment_button_on(self):
        for env in ("dev", "prod"):
            path = ROOT / "K8S/overlays" / env / ".env.config"
            found = settings(path)
            for name in ("WIDGETFILES__ENABLED", "LICENSING__PAYGUPGRADEENABLED", "INVOICING__KDVONALLPLANCHECKOUTS"):
                self.assertEqual(found.get(name), "false", f"{env}: {name}")

    def test_the_scanner_is_reached_only_by_content_and_agent(self):
        policy = next(d for d in documents(ROOT / "K8S/base/infra/redis.yaml") if d["kind"] == "NetworkPolicy")
        apps = []
        for rule in policy["spec"]["ingress"]:
            if any(p.get("port") == 3310 for p in rule.get("ports", [])):
                self.assertTrue(rule.get("from"), "port 3310 open for everybody")
                for source in rule["from"]:
                    self.assertEqual(source["namespaceSelector"]["matchLabels"], {"kubernetes.io/metadata.name": "taz-prod"})
                    selector = source["podSelector"]
                    apps += [selector["matchLabels"]["app"]] if "matchLabels" in selector else selector["matchExpressions"][0]["values"]
        self.assertEqual(sorted(apps), ["agent", "content"])
        redis = [r for r in policy["spec"]["ingress"] if any(p.get("port") == 6379 for p in r["ports"])]
        self.assertEqual([r.get("from") for r in redis], [None], "Redis stays reachable as before")

    def test_agent_and_reader_have_the_memory_of_the_architecture(self):
        for name, wanted in (("agent", "768Mi"), ("toolregistry", "2Gi")):
            files = [p for p in (ROOT / "K8S/base").rglob("*.yaml") if p.stem.replace("-", "") == name]
            self.assertEqual(len(files), 1, name)
            deployment = next(d for d in documents(files[0]) if d["kind"] == "Deployment")
            self.assertEqual(deployment["spec"]["template"]["spec"]["containers"][0]["resources"]["limits"]["memory"], wanted, name)

    def test_the_k3s_setup_has_no_scanner_and_files_stay_off(self):
        for path in [p for p in (ROOT / "K3S").rglob("*") if p.is_file()]:
            text = path.read_text(encoding="utf-8", errors="ignore")
            self.assertNotRegex(text, r"(?i)clamav|3310", str(path))
            self.assertNotRegex(text, r"(?i)WidgetFiles__Enabled\"?\s*[:=]\s*\"?true", str(path))
        self.assertIn("WIDGETFILES__ENABLED", settings(TEMPLATE))

    def test_setup_compose_takes_the_scanner_address_as_a_setting(self):
        services = compose(ROOT / "docker-compose.apps.yml")
        self.assertNotIn("clamav", services)
        env = environment(services["agent"])
        self.assertRegex(env.get("WIDGETFILES__CLAMAV__HOST", "missing"), r"^\$\{\w+:-\}$")
        self.assertRegex(env.get("WIDGETFILES__ENABLED", "missing"), r"^\$\{\w+:-false\}$")

    def test_backend_compose_gives_agent_the_scanner_and_publishes_no_port(self):
        for name in ("docker-compose.apps.yml", "docker-compose.prod.yml"):
            services = compose(BACKEND / name)
            self.assertEqual(environment(services["agent"]).get("WIDGETFILES__CLAMAV__HOST"), "clamav", name)
            self.assertNotIn("ports", services["clamav"], name)
            waits = services["agent"].get("depends_on") or {}
            self.assertFalse(isinstance(waits, dict) and (waits.get("clamav") or {}).get("condition") == "service_healthy", f"{name}: a slow scanner must not stop Agent")

    def test_the_guide_says_how_to_switch_files_and_how_large_the_store_must_be(self):
        text = (ROOT / "K8S/README.md").read_text(encoding="utf-8") + (ROOT / "K8S/ENV-SOURCE-MAP.md").read_text(encoding="utf-8")
        for word in ("WidgetFiles__Enabled", "K3S"):
            self.assertIn(word, text)
        self.assertRegex(text, r"(?s)WidgetFiles__Enabled.{0,1500}(20 GB|storage)")


class Preflight(unittest.TestCase):
    def run_it(self, extra):
        import importlib.util
        spec = importlib.util.spec_from_file_location("preflight", ROOT / "scripts/preflight-k8s-config.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        found = []
        module.check_config({**module.read_env(ROOT / "K8S/overlays/prod/.env.config"), **extra}, "prod", "deploy", found)
        return {key: level for level, key, _ in found if key.startswith("WidgetFiles")}

    def test_files_on_without_a_scanner_address_is_an_error(self):
        self.assertEqual(self.run_it({"WidgetFiles__Enabled": "true", "WidgetFiles__ClamAv__Host": ""}).get("WidgetFiles__ClamAv__Host"), "FAIL")
        self.assertNotIn("FAIL", self.run_it({"WidgetFiles__Enabled": "false", "WidgetFiles__ClamAv__Host": ""}).values())
        self.assertNotIn("FAIL", self.run_it({"WidgetFiles__Enabled": "true", "WidgetFiles__ClamAv__Host": "clamd.taz-infra"}).values())


if __name__ == "__main__":
    unittest.main()
