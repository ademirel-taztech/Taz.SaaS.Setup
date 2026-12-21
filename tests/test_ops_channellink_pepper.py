# OPS (pentest-carryover): the channel-link pepper must be provisionable through the same Vault-sync path as every other secret.
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KEY = "CHANNELLINK__CODEPEPPER"


class ChannelLinkPepperVaultWiringTests(unittest.TestCase):
    def test_template_declares_the_key_with_no_value(self):
        text = (ROOT / "env-templates/env.vault.sync.template").read_text()
        self.assertRegex(text, rf"(?m)^{KEY}=$")

    def test_configure_env_generates_at_least_32_chars(self):
        text = (ROOT / "scripts/configure-env.py").read_text()
        self.assertRegex(text, rf'"{KEY}": \(".env.vault.sync", "hex32"\)')

    def test_vault_secret_examples_hold_the_name_as_placeholder(self):
        for rel in ("K8S/config", "K8S/overlays/dev", "K8S/overlays/prod"):
            text = (ROOT / rel / "vault.secrets.example").read_text()
            self.assertRegex(text, rf"(?m)^{KEY}=CHANGE_ME$", rel)


if __name__ == "__main__":
    unittest.main()
