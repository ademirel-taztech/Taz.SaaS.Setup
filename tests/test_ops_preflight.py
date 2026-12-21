# OPS (pentest-carryover G-2/G-1): the required-key preflight and the Setup agent.yaml pepper wiring.
# Run: python3 -m unittest tests.test_ops_preflight -v
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = Path(os.environ.get("TAZ_BACKEND_DIR") or ROOT.parent / "Taz.SaaS.Backend")   # TAZ_BACKEND_DIR: run against another Backend checkout/worktree
SCRIPT = ROOT / "scripts/preflight-k8s-config.py"
VAULT_TEMPLATE = ROOT / "env-templates/env.vault.sync.template"


def run(*args):
    p = subprocess.run([sys.executable, "-I", str(SCRIPT), *map(str, args)], capture_output=True, text=True)
    return p.returncode, p.stdout + p.stderr


def overlay_with(text, name="prod"):
    d = Path(tempfile.mkdtemp()) / name
    d.mkdir()
    (d / ".env.config").write_text(text, encoding="utf-8")
    return d


GOOD_PROD = """Gateway__TrustedProxyNetworks__0=10.42.0.0/16
Content__TrustedGatewayNetworks__0=10.42.0.0/16
Careers__Malware__ClamAv__Host=clamav.taz-prod.svc.cluster.local
Careers__Malware__ClamAv__Port=3310
Careers__Malware__UnavailablePolicy=Reject
Careers__Malware__InfectedPolicy=Reject
Careers__QuarantineRetentionDays=30
ChannelLink__VerificationCode__Mode=Off
ChannelLink__TokenRetentionDays=30
JwtSettings__Legacy__AcceptFamilyTokens=true
JwtSettings__Families__Mint=false
JwtSettings__Verify__Mode=Hs256Only
JwtSettings__Issue__Algorithm=HS256
"""


class PreflightTests(unittest.TestCase):
    def test_committed_setup_overlays_pass_template_mode_and_list_human_blanks(self):
        for env in ("dev", "prod"):
            code, out = run("--overlay", ROOT / "K8S/overlays" / env, "--vault-template", VAULT_TEMPLATE)
            self.assertEqual(code, 0, out)
            self.assertIn("HUMAN-BLANK", out)
        self.assertIn("Gateway__TrustedProxyNetworks__0", out)   # prod: pod CIDR is human-owned and blank in the Setup template

    def test_prod_template_is_not_deployable_in_deploy_mode(self):
        code, out = run("--overlay", ROOT / "K8S/overlays/prod", "--vault-template", VAULT_TEMPLATE, "--mode", "deploy", "--vault-sync-file", VAULT_TEMPLATE)
        self.assertEqual(code, 1, out)
        self.assertIn("FAIL        Careers__QuarantineRetentionDays", out)

    def test_backend_overlays_pass_template_mode(self):
        for env in ("dev", "prod"):
            overlay = BACKEND / "infra/k8s/overlays" / env
            if not overlay.exists():
                self.skipTest("Backend checkout not next to Setup")
            code, out = run("--overlay", overlay)
            self.assertEqual(code, 0, out)

    def test_ops_owned_blank_fails(self):
        d = overlay_with(GOOD_PROD.replace("JwtSettings__Verify__Mode=Hs256Only", "JwtSettings__Verify__Mode="))
        code, out = run("--overlay", d, "--vault-template", VAULT_TEMPLATE)
        self.assertEqual(code, 1, out)
        self.assertIn("FAIL        JwtSettings__Verify__Mode", out)

    def test_invalid_values_fail(self):
        for old, new in (("10.42.0.0/16\nContent", "0.0.0.0/0\nContent"), ("Mode=Off", "Mode=Maybe"), ("RetentionDays=30\nChannel", "RetentionDays=0\nChannel")):
            code, out = run("--overlay", overlay_with(GOOD_PROD.replace(old, new, 1)), "--vault-template", VAULT_TEMPLATE)
            self.assertEqual(code, 1, (old, out))

    def test_fully_provisioned_prod_passes_deploy_mode_with_distinct_secrets(self):
        d = overlay_with(GOOD_PROD)
        sync = Path(tempfile.mkdtemp()) / ".env.vault.sync"
        names = ["JWTSETTINGS__SECRET", "JWTSETTINGS__GUESTSECRET", "JWTSETTINGS__CHANNELSECRET", "JWTSETTINGS__INTERNALSECRET", "CHANNELLINK__CODEPEPPER"]
        sync.write_text("\n".join(f"{n}={i}" + "a" * 40 for i, n in enumerate(names)) + "\n", encoding="utf-8")
        code, out = run("--overlay", d, "--vault-template", VAULT_TEMPLATE, "--mode", "deploy", "--vault-sync-file", sync)
        self.assertEqual(code, 0, out)
        self.assertNotIn("a" * 40, out, "secret values must never be printed")
        sync.write_text(sync.read_text().replace("1" + "a" * 40, "0" + "a" * 40), encoding="utf-8")   # guest == legacy secret
        code, out = run("--overlay", d, "--vault-template", VAULT_TEMPLATE, "--mode", "deploy", "--vault-sync-file", sync)
        self.assertEqual(code, 1, out)
        self.assertIn("pairwise distinct", out)

    def test_blank_trusted_network_entry_in_dev_fails_but_absent_passes(self):
        base = GOOD_PROD.replace("Gateway__TrustedProxyNetworks__0=10.42.0.0/16\n", "").replace("Content__TrustedGatewayNetworks__0=10.42.0.0/16\n", "")
        code, out = run("--overlay", overlay_with(base, "dev"), "--vault-template", VAULT_TEMPLATE)
        self.assertEqual(code, 0, out)
        code, out = run("--overlay", overlay_with(base + "Content__TrustedGatewayNetworks__0=\n", "dev"), "--vault-template", VAULT_TEMPLATE)
        self.assertEqual(code, 1, out)

    def test_script_is_mirrored_byte_for_byte_in_backend(self):
        mirror = BACKEND / "infra/k8s/scripts/preflight-k8s-config.py"
        if not mirror.exists():
            self.skipTest("Backend checkout without the preflight mirror")
        self.assertEqual(SCRIPT.read_bytes(), mirror.read_bytes())


class AgentPepperWiringTests(unittest.TestCase):
    def test_setup_agent_manifest_has_no_secretKeyRef_for_the_pepper(self):   # G-1: backend-secret never holds it; Vault sync delivers it
        text = (ROOT / "K8S/base/backend/agent.yaml").read_text(encoding="utf-8")
        self.assertNotIn("CHANNELLINK__CODEPEPPER", text.replace("CHANNELLINK__CODEPEPPER)", ""))
        self.assertNotRegex(text, r"name:\s*ChannelLink__CodePepper")


if __name__ == "__main__":
    unittest.main()


RETIRED_PROD = (GOOD_PROD
                .replace("JwtSettings__Legacy__AcceptFamilyTokens=true", "JwtSettings__Legacy__AcceptFamilyTokens=false")
                .replace("JwtSettings__Families__Mint=false", "JwtSettings__Families__Mint=true")
                .replace("JwtSettings__Verify__Mode=Hs256Only", "JwtSettings__Verify__Mode=AsymmetricOnly")
                .replace("JwtSettings__Issue__Algorithm=HS256", "JwtSettings__Issue__Algorithm=ES256"))


class RetiredLegacySecretTests(unittest.TestCase):
    """TAA-404 (SEC-L7): the legacy HS256 secret is optional exactly in the retired end state (AsymmetricOnly + AcceptFamilyTokens=false + Mint=true)."""

    NAMES = ["JWTSETTINGS__SECRET", "JWTSETTINGS__GUESTSECRET", "JWTSETTINGS__CHANNELSECRET", "JWTSETTINGS__INTERNALSECRET", "CHANNELLINK__CODEPEPPER"]

    def deploy(self, config, drop=(), override=None):
        d = overlay_with(config)
        sync = Path(tempfile.mkdtemp()) / ".env.vault.sync"
        lines = [f"{n}={i}" + "a" * 40 for i, n in enumerate(self.NAMES) if n not in drop]
        for k, v in (override or {}).items():
            lines = [line for line in lines if not line.startswith(k + "=")] + [f"{k}={v}"]
        sync.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return run("--overlay", d, "--vault-template", VAULT_TEMPLATE, "--mode", "deploy", "--vault-sync-file", sync)

    def test_retired_end_state_deploys_without_the_legacy_secret(self):
        code, out = self.deploy(RETIRED_PROD, drop=("JWTSETTINGS__SECRET",))
        self.assertEqual(code, 0, out)
        self.assertIn("retired", out)

    def test_retired_end_state_with_the_legacy_secret_still_present_is_still_validated(self):
        code, out = self.deploy(RETIRED_PROD, override={"JWTSETTINGS__SECRET": "short"})
        self.assertEqual(code, 1, out)
        code, out = self.deploy(RETIRED_PROD, override={"JWTSETTINGS__SECRET": "1" + "a" * 40})   # equals the guest secret
        self.assertEqual(code, 1, out)
        self.assertIn("pairwise distinct", out)

    def test_the_other_secrets_stay_required_in_the_retired_end_state(self):
        for name in ("JWTSETTINGS__GUESTSECRET", "JWTSETTINGS__CHANNELSECRET", "JWTSETTINGS__INTERNALSECRET", "CHANNELLINK__CODEPEPPER"):
            code, out = self.deploy(RETIRED_PROD, drop=("JWTSETTINGS__SECRET", name))
            self.assertEqual(code, 1, f"{name}: {out}")

    def test_every_non_retired_state_still_requires_the_legacy_secret(self):
        partial = {
            "Dual": RETIRED_PROD.replace("AsymmetricOnly", "Dual"),
            "family tokens still accepted": RETIRED_PROD.replace("AcceptFamilyTokens=false", "AcceptFamilyTokens=true"),
            "family minting off": RETIRED_PROD.replace("Families__Mint=true", "Families__Mint=false"),
            "Hs256Only": GOOD_PROD,
        }
        for label, config in partial.items():
            code, out = self.deploy(config, drop=("JWTSETTINGS__SECRET",))
            self.assertEqual(code, 1, f"{label}: {out}")
            self.assertIn("JWTSETTINGS__SECRET", out)
