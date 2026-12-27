#!/usr/bin/env python3
"""Preflight for the pentest-carryover (BL-005..BL-009) required configuration keys.

Fails (exit 1) when a required key of a Kubernetes overlay is blank, absent or invalid, and names every intentionally blank
HUMAN-owned value instead of passing silently. Prints key names only, never values of secrets.

Usage:
  preflight-k8s-config.py --overlay K8S/overlays/prod [--env prod|dev] [--vault-template env-templates/env.vault.sync.template]
                          [--vault-sync-file .env.vault.sync] [--mode template|deploy]

Modes:
  template  (CI, repo files): human-owned blanks are expected in the committed templates. They are LISTED (HUMAN-BLANK) and the
            exit code stays 0; any ops-owned key that is blank/absent/invalid is a FAIL (exit 1).
  deploy    (before `kubectl apply`, against the real overlay and the real .env.vault.sync): every blank required key is a FAIL.

The same file is mirrored byte-for-byte in Setup/scripts and Backend/infra/k8s/scripts (a Setup test enforces it).
"""
import argparse
import ipaddress
import re
import sys
from pathlib import Path

HUMAN, OPS = "human", "ops"
# Vault-delivered secrets: must be declared in the sync list (Backend: Vault__SyncKeys__N; Setup: .env.vault.sync template).
SECRET_NAMES = ["CHANNELLINK__CODEPEPPER", "JWTSETTINGS__GUESTSECRET", "JWTSETTINGS__CHANNELSECRET", "JWTSETTINGS__INTERNALSECRET"]
JWT_FAMILY_SECRETS = ["JWTSETTINGS__SECRET", "JWTSETTINGS__GUESTSECRET", "JWTSETTINGS__CHANNELSECRET", "JWTSETTINGS__INTERNALSECRET"]
PEPPER = "CHANNELLINK__CODEPEPPER"
LEGACY_SECRET = "JWTSETTINGS__SECRET"


def v_cidr(value):
    try:
        net = ipaddress.ip_network(value, strict=False)
    except ValueError:
        return "not a CIDR"
    if (net.version == 4 and net.prefixlen < 8) or (net.version == 6 and net.prefixlen < 32):
        return "network wider than IPv4 /8 or IPv6 /32 (the service refuses it)"
    return None


def v_posint(value):
    return None if re.fullmatch(r"[0-9]+", value) and int(value) >= 1 else "must be an integer >= 1"


def v_enum(*allowed):
    return lambda value: None if value in allowed else "must be one of " + "|".join(allowed)


def v_bool(value):
    return None if value.lower() in ("true", "false") else "must be true|false"


def v_nonblank(value):
    return None


# (key, owner, validator, required_in_development)
# Required outside Development per the service validators (TrustedNetworks, CareersOptions, ChannelLinkOptionsValidator, TazJwtSettings).
RULES = [
    ("Gateway__TrustedProxyNetworks__0", HUMAN, v_cidr, False),
    ("Content__TrustedGatewayNetworks__0", HUMAN, v_cidr, False),
    ("Careers__Malware__ClamAv__Host", OPS, v_nonblank, False),
    ("Careers__Malware__ClamAv__Port", OPS, v_posint, False),
    ("Careers__Malware__UnavailablePolicy", HUMAN, v_enum("Reject", "Quarantine"), False),
    ("Careers__Malware__InfectedPolicy", OPS, v_enum("Reject"), False),
    ("Careers__QuarantineRetentionDays", HUMAN, v_posint, False),
    ("ChannelLink__VerificationCode__Mode", HUMAN, v_enum("Off", "Required"), False),
    ("ChannelLink__TokenRetentionDays", HUMAN, v_posint, False),
    # Wave C: every verifier throws without these, in every environment including Development.
    ("JwtSettings__Legacy__AcceptFamilyTokens", OPS, v_bool, True),
    ("JwtSettings__Families__Mint", OPS, v_bool, True),
    ("JwtSettings__Verify__Mode", OPS, v_enum("Hs256Only", "Dual", "AsymmetricOnly"), True),
    ("JwtSettings__Issue__Algorithm", OPS, v_enum("HS256", "ES256", "RS256"), True),
]
# In Development a Trusted*Networks entry may be ABSENT but never BLANK (a blank entry throws in every environment, TAA_211).
NEVER_BLANK_WHEN_PRESENT = {"Gateway__TrustedProxyNetworks__0", "Content__TrustedGatewayNetworks__0"}


def read_env(path):
    values = {}
    for number, line in enumerate(Path(path).read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", line):
            raise ValueError(f"{path}:{number}: invalid env assignment")
        key, value = line.split("=", 1)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key] = value.strip()
    return values


def lookup(values, key):
    for k, v in values.items():
        if k.lower() == key.lower():
            return v
    return None


def check_widget_files(config, report):
    """Files in the widget chat need a scanner address. Off or absent is always allowed."""
    enabled = lookup(config, "WidgetFiles__Enabled") or ""
    if enabled and v_bool(enabled):
        report.append(("FAIL", "WidgetFiles__Enabled", v_bool(enabled)))
        return
    if enabled.lower() != "true":
        report.append(("OK", "WidgetFiles__Enabled", "off: visitors cannot send files"))
        return
    report.append(("OK", "WidgetFiles__Enabled", "on"))
    if lookup(config, "WidgetFiles__ClamAv__Host"):
        report.append(("OK", "WidgetFiles__ClamAv__Host", "set"))
    else:
        report.append(("FAIL", "WidgetFiles__ClamAv__Host", "blank or absent while files are on: no file would be accepted without the virus scanner"))
    port = lookup(config, "WidgetFiles__ClamAv__Port")
    if port and v_posint(port):
        report.append(("FAIL", "WidgetFiles__ClamAv__Port", v_posint(port)))


def with_vault_values(config, vault):
    """The settings of widget files as Agent sees them: a filled Vault entry wins over the ConfigMap, an empty one is never synced."""
    filled = {k: v for k, v in vault.items() if v and k.upper().startswith("WIDGETFILES__")}
    names = {k.lower() for k in filled}
    return {**{k: v for k, v in config.items() if k.lower() not in names}, **filled}


def check_config(config, env, mode, report):
    development = env == "dev"
    for key, owner, validator, needed_in_dev in RULES:
        value = lookup(config, key)
        required = needed_in_dev or not development
        if value is None:
            if key in NEVER_BLANK_WHEN_PRESENT and development:
                report.append(("OK", key, "absent (allowed in Development)"))
            elif required:
                report.append(("FAIL", key, f"absent (required, owner: {owner})"))
            else:
                report.append(("HUMAN-BLANK" if owner == HUMAN else "FAIL", key, "absent (not required in Development)"))
            continue
        if value == "":
            if key in NEVER_BLANK_WHEN_PRESENT and development:
                report.append(("FAIL", key, "blank entry present: a blank trusted-network entry throws in EVERY environment; remove the line"))
            elif owner == HUMAN and not required:
                report.append(("HUMAN-BLANK", key, "blank, human-owned, tolerated in Development only"))
            elif owner == HUMAN:
                report.append(("FAIL" if mode == "deploy" else "HUMAN-BLANK", key, "blank, human-owned (the service refuses to start until set)"))
            else:
                report.append(("FAIL", key, "blank, ops-owned"))
            continue
        problem = validator(value)
        report.append(("FAIL", key, problem) if problem else ("OK", key, "set"))
    check_widget_files(config, report)


def sync_names_from_config(config):
    return {v.upper() for k, v in config.items() if k.lower().startswith("vault__synckeys__")}


def sync_names_from_template(path):
    return {k.upper() for k in read_env(path)}


def check_secret_declarations(names, source, report):
    for name in SECRET_NAMES:
        report.append(("OK", name, f"declared in {source}") if name in names else ("FAIL", name, f"not declared in {source}: the secret would never reach the pods"))


def legacy_secret_retired(config):
    """True exactly in the C-c end state in which TazJwtSettings accepts an absent legacy secret (TAA-404 / SEC-L7)."""
    def flag(key):
        value = lookup(config, key)
        return None if value is None else value.lower()
    return (lookup(config, "JwtSettings__Verify__Mode") == "AsymmetricOnly"
            and flag("JwtSettings__Legacy__AcceptFamilyTokens") == "false"
            and flag("JwtSettings__Families__Mint") == "true")


def check_secret_values(path, report, config=None):
    values = {k.upper(): v for k, v in read_env(path).items()}
    seen = {}
    retired = bool(config) and legacy_secret_retired(config)
    for name in JWT_FAMILY_SECRETS + [PEPPER]:
        value = values.get(name, "")
        if name == LEGACY_SECRET and retired and not value:
            report.append(("OK", name, "absent: legacy secret retired (AsymmetricOnly, AcceptFamilyTokens=false, Families__Mint=true)"))
            continue
        if not value or "CHANGE_ME" in value:
            report.append(("FAIL", name, "blank or placeholder in the vault sync file"))
            continue
        if len(value) < 32:
            report.append(("FAIL", name, "shorter than 32 characters"))
            continue
        if name in JWT_FAMILY_SECRETS and value in seen:
            report.append(("FAIL", name, f"identical to {seen[value]} (the four JWT secrets must be pairwise distinct)"))
            continue
        seen.setdefault(value, name)
        report.append(("OK", name, "set (value not printed)"))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--overlay", required=True, help="overlay dir holding .env.config (e.g. K8S/overlays/prod)")
    ap.add_argument("--env", choices=["dev", "prod"], help="default: the overlay directory name")
    ap.add_argument("--mode", choices=["template", "deploy"], default="template")
    ap.add_argument("--vault-template", help="Setup: env-templates/env.vault.sync.template (secret names must be declared)")
    ap.add_argument("--vault-sync-file", help="deploy: the real .env.vault.sync (values checked, never printed)")
    args = ap.parse_args(argv)

    overlay = Path(args.overlay)
    env = args.env or overlay.name
    if env not in ("dev", "prod"):
        ap.error("cannot infer --env from the overlay directory name")
    config_file = overlay / ".env.config"
    if not config_file.is_file():
        print(f"FAIL {config_file}: missing", file=sys.stderr)
        return 1
    config = read_env(config_file)
    report = []
    check_config(with_vault_values(config, read_env(args.vault_sync_file)) if args.vault_sync_file else config, env, args.mode, report)
    sync_names = sync_names_from_config(config)
    if sync_names:
        check_secret_declarations(sync_names, "Vault__SyncKeys__N", report)
    elif args.vault_template:
        check_secret_declarations(sync_names_from_template(args.vault_template), args.vault_template, report)
    else:
        report.append(("FAIL", "secrets", "no Vault__SyncKeys__N in the overlay and no --vault-template given: cannot prove secret delivery"))
    if args.vault_sync_file:
        check_secret_values(args.vault_sync_file, report, config)
    elif args.mode == "deploy":
        report.append(("FAIL", "secrets", "deploy mode needs --vault-sync-file"))

    print(f"preflight {overlay} env={env} mode={args.mode}")
    for status, key, note in report:
        print(f"  {status:<11} {key}: {note}")
    fails = [r for r in report if r[0] == "FAIL"]
    humans = [r for r in report if r[0] == "HUMAN-BLANK"]
    if humans:
        print(f"\n  {len(humans)} HUMAN-OWNED value(s) still blank (a deploy to prod is blocked until a human sets them; dev tolerates the ones marked so above):")
        for _, key, _ in humans:
            print(f"    - {key}")
    if fails:
        print(f"\npreflight FAILED: {len(fails)} problem(s)")
        return 1
    print("\npreflight passed" + (" (with human-owned blanks listed above: NOT deployable yet)" if humans else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
