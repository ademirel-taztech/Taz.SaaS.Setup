# DEST: Taz.SaaS.Setup/tests/test_widget_speech_settings.py      Run: cd Taz.SaaS.Setup && python3 -m unittest tests.test_widget_speech_settings -v
# Covers TAA-076 | SPEC NFR-14 | ARCH 6.4: "limits are configured in every environment definition". All environments read these names from Vault; the
# template is the one list the deployer fills Vault from. Whether a running Vault holds them is release check M-24.
# TAA-142: ENABLED was "true" until 2026-12-27. The human changed the requirement: voice typing ships off until a lawyer approves its text.
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "env-templates" / "env.vault.sync.template"
EXPECTED = {
    "WIDGETSPEECH__ENABLED": "false", "WIDGETSPEECH__MAXREQUESTBYTES": "5242880", "WIDGETSPEECH__PERSESSIONLIMIT": "10", "WIDGETSPEECH__WINDOWMINUTES": "10", "WIDGETSPEECH__TIMEOUTSECONDS": "25",
    "RATELIMITERPOLICIES__WIDGETSPEECHPOLICY__LIMIT": "30", "RATELIMITERPOLICIES__WIDGETSPEECHPOLICY__PERIOD": "10m",
    "SPEECH_GUEST_MAX_MB": "5", "SPEECH_GUEST_MAX_SECONDS": "62", "SPEECH_GUEST_SLOTS": "1", "SPEECH_GUEST_QUEUE": "3", "SPEECH_GUEST_QUEUE_WAIT_SECONDS": "6",
}


def settings(path):
    pairs = (line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines() if re.match(r"^[A-Za-z_][\w]*=", line))
    return {name.upper(): value.strip() for name, value in pairs}


class WidgetSpeechSettings(unittest.TestCase):
    def test_every_limit_is_listed_once_with_the_agreed_value(self):
        found = settings(TEMPLATE)
        self.assertEqual({k: found.get(k) for k in EXPECTED}, EXPECTED)
        names = [line.split("=", 1)[0].upper() for line in TEMPLATE.read_text(encoding="utf-8").splitlines() if "=" in line and not line.startswith("#")]
        self.assertEqual([n for n in EXPECTED if names.count(n) != 1], [])

    def test_the_time_limits_fit_into_each_other(self):
        found = settings(TEMPLATE)
        self.assertTrue(set(EXPECTED) <= set(found), "settings are missing")
        agent, wait = int(found["WIDGETSPEECH__TIMEOUTSECONDS"]), int(found["SPEECH_GUEST_QUEUE_WAIT_SECONDS"])
        self.assertLess(wait, agent)
        self.assertLess(agent, 30, "the widget gives up after 30 s")
        self.assertLess(int(found["SPEECH_GUEST_SLOTS"]), int(found["WHISPER_WORKERS"]), "one worker stays free for signed-in callers")

    def test_no_deploy_definition_overrides_them_with_another_value(self):
        wrong = []
        for path in [p for d in ("K8S", "K3S", "docker", "env-templates") for p in (ROOT / d).rglob("*") if p.is_file()] + list(ROOT.glob("docker-compose*.yml")):
            text = path.read_text(encoding="utf-8", errors="ignore")
            for name, value in EXPECTED.items():
                for hit in re.finditer(rf"(?im)^\s*-?\s*\"?{name}\"?\s*[=:]\s*\"?([^\"\s#]+)", text):
                    if hit.group(1) != value:
                        wrong.append(f"{path.relative_to(ROOT)}: {name}={hit.group(1)}")
        self.assertEqual(wrong, [])
        self.assertIn("WIDGETSPEECH__ENABLED", settings(TEMPLATE))


if __name__ == "__main__":
    unittest.main()
