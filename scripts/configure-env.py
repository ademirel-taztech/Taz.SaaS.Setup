#!/usr/bin/env python3
"""Interactive first-install configuration for the five Taz.SaaS env files.

Usage: configure-env.py ROOT RUNTIME [--mode auto|reconfigure] [--non-interactive]

* auto        — only asks for values that are missing (first install asks everything).
* reconfigure — asks every question again; Enter keeps the current value.

Files are rendered from env-templates/*.template. Values the user changed by hand are
kept; only the keys this wizard owns (answers, runtime topology) are rewritten.
Internal secrets are generated once and never regenerated. Secret values are never
printed. Every answer can also be supplied as TAZ_SETUP_<QUESTION_ID> (CI/automation).
"""
import argparse
import base64
import getpass
import os
from pathlib import Path
import re
import secrets
import socket
import sys
import tempfile
from urllib.parse import urlparse

FILES = (
    (".env", "env.template"),
    (".env.infra", "env.infra.template"),
    (".env.services", "env.services.template"),
    (".env.web", "env.web.template"),
    (".env.vault.sync", "env.vault.sync.template"),
)
RUNTIMES = ("docker", "podman", "k3s", "k8s")
DEFAULT_DOMAIN = "taztech.tr"
HOST_ALIASES = ("host.docker.internal", "host.containers.internal")
SECRET_KEY = re.compile(r"(SECRET|PASSWORD|TOKEN|KEY|HMAC|PROTECTION|ACOUNTSID|CONNECTIONSTRINGS)", re.I)
KEY_LINE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$")
SAFE_SECRET = re.compile(r"^[^\s'\"#$\\`;]+$")
MICROSOFT_ID = re.compile(r"^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$")
SAFE_TEXT = re.compile(r"^[^'\"#$\\`\n]*$")

# name in compose, name of the Kubernetes Service, port
SERVICES = {
    "IDENTITY": ("identity", "identity", 5002),
    "PAYMENT": ("payment", "payment", 5003),
    "LLMGATEWAY": ("llmgateway-service", "llmgateway", 5011),
    "CONVERSATION": ("conversation-service", "conversation", 5015),
    "TOOLREGISTRY": ("toolregistry-service", "toolregistry", 5014),
    "PROMPT": ("prompt-service", "prompt", 5012),
    "KNOWLEDGE": ("knowledge-service", "knowledge", 5013),
    "AGENT": ("agent-service", "agent", 5010),
    "WEBSCRAPING": ("webscraping-service", "webscraping", 5018),
    "SPEECH": ("speech-service", "speech", 5023),
    "CONTENT": ("content", "content", 5004),
    "GUARDRAIL": ("guardrail", "guardrail", 5020),
    "EMBEDDING": ("embedding", "embedding", 5021),
    "SLM": ("slm", "slm", 5022),
    "CONNECTOR": ("connector", "connector", 5017),
    "BCM": ("bcm", "bcm", 5005),
    "ANALYTICS": ("analytics", "analytics", 5016),
    "WORKFLOW": ("workflow", "workflow", 5019),
    "BUSINESS": ("business", "business", 5006),
    "PLATFORMCONTROLPLANE": ("platform-control-plane", "platform-control-plane", 5024),
}

# PlatformControlPlane's internal clients reuse existing secrets (docs/config-contract.md:
# JwtSecret must equal JWTSETTINGS__SECRET, InternalApiKey must equal Vault:InternalApiKey).
MIRRORS = {
    "SERVICES__PLATFORMCONTROLPLANE__PROVISIONING__JWTSECRET": "JWTSETTINGS__SECRET",
    "SERVICES__PLATFORMCONTROLPLANE__PROVISIONING__INTERNALAPIKEY": "VAULT_INTERNAL_API_KEY",
    "SERVICES__PLATFORMCONTROLPLANE__TENANTEXISTENCE__JWTSECRET": "JWTSETTINGS__SECRET",
    "SERVICES__PLATFORMCONTROLPLANE__TENANTEXISTENCE__INTERNALAPIKEY": "VAULT_INTERNAL_API_KEY",
    # GuardRail admin tenant-settings fail-closed tenant-existence call to Identity (X-Internal-ApiKey).
    "SERVICES__GUARDRAIL__TENANTEXISTENCE__INTERNALAPIKEY": "VAULT_INTERNAL_API_KEY",
}

# key -> (file, generator). Generated once when empty, never regenerated.
GENERATED = {
    "VAULT_INTERNAL_API_KEY": (".env.services", "hex16"),
    "VAULT__ENCRYPTIONKEY": (".env.vault.sync", "b64_32"),
    "AI__ENCRYPTIONKEY": (".env.vault.sync", "b64_32"),
    "AUTH_SECRET": (".env.vault.sync", "hex32"),
    "AUTH__SECRET": (".env.vault.sync", "hex32"),
    "JWTSETTINGS__SECRET": (".env.vault.sync", "hex32"),
    "JWTSETTINGS__GUESTSECRET": (".env.vault.sync", "hex32"),
    "JWTSETTINGS__CHANNELSECRET": (".env.vault.sync", "hex32"),
    "JWTSETTINGS__INTERNALSECRET": (".env.vault.sync", "hex32"),
    "Workflow__ApprovalTokenSecret": (".env.vault.sync", "hex32"),
    "SURVEYPLATFORM__RESPONDENTPROTECTION": (".env.vault.sync", "hex32"),
    "SURVEYPLATFORM__EMAILHMACKEY": (".env.vault.sync", "hex64"),
    "CHANNELLINK__CODEPEPPER": (".env.vault.sync", "hex32"),
    "AUDIT__PSEUDONYMISATION__KEYBASE64": (".env.vault.sync", "b64_32"),
}
ENCRYPTION_KEYS = ("VAULT__ENCRYPTIONKEY", "AI__ENCRYPTIONKEY", "AUTH__SECRET", "AUDIT__PSEUDONYMISATION__KEYBASE64")


class SetupError(Exception):
    pass


def generate(kind):
    if kind == "b64_32":
        return base64.b64encode(secrets.token_bytes(32)).decode()
    return secrets.token_hex(int(kind[3:]))


def generate_password():
    return secrets.token_hex(16)


def is_secret(key):
    return bool(SECRET_KEY.search(key))


def read_env_file(path):
    values = {}
    if not path.exists():
        return values
    for line in path.read_text().splitlines():
        match = KEY_LINE.match(line.strip())
        if match:
            values[match[1]] = match[2]
    return values


def empty(value):
    return value is None or value.strip() == "" or "CHANGE_ME" in value


def parse_connection(value):
    parts = {}
    for item in (value or "").split(";"):
        if "=" in item:
            key, val = item.split("=", 1)
            parts[key.strip().lower().replace(" ", "")] = val.strip()
    return {
        "host": parts.get("host") or parts.get("server", ""),
        "port": parts.get("port", ""),
        "database": parts.get("database", ""),
        "user": parts.get("userid") or parts.get("username") or parts.get("user", ""),
        "password": parts.get("password", ""),
    }


def build_connection(pg):
    return "Host={host};Port={port};Database={database};User Id={user};Password={password}".format(**pg)


def detect_host_ip():
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("10.255.255.255", 1))  # UDP connect: no packet is sent
        return probe.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        probe.close()


def domain_from(values):
    web = values.get(".env.web", {})
    for key, prefix in (("APP_URL", "app."), ("NEXT_PUBLIC_SITE_URL", "www.")):
        raw = web.get(key, "").split()
        host = urlparse(raw[0]).hostname if raw else None
        if host:
            return host[len(prefix):] if host.startswith(prefix) else host
    return DEFAULT_DOMAIN


def topology(runtime):
    if runtime in ("docker", "podman"):
        infra = dict(rabbit="taz-rabbitmq", redis="taz-redis:6379", seq="http://taz-seq:5341",
                     vault="http://vault-service:5001", chrome="http://chrome:9222")
        services = {name: f"http://{compose}:{port}" for name, (compose, _, port) in SERVICES.items()}
    else:
        def svc(name, namespace, port):
            return f"{name}.{namespace}.svc.cluster.local:{port}"
        infra = dict(rabbit="rabbitmq.taz-infra.svc.cluster.local",
                     redis=svc("redis", "taz-infra", 6379),
                     seq="http://" + svc("seq", "taz-infra", 5341),
                     vault="http://" + svc("vault", "taz-infra", 5001),
                     chrome="http://" + svc("chrome", "taz-infra", 9222))
        services = {name: "http://" + svc(k8s, "taz-prod", port) for name, (_, k8s, port) in SERVICES.items()}
    owned = {
        (".env.vault.sync", "RABBITMQ__HOST"): infra["rabbit"],
        (".env.vault.sync", "CONNECTIONSTRINGS__REDIS"): infra["redis"],
        (".env.vault.sync", "SEQ__URL"): infra["seq"],
        (".env.vault.sync", "GATEWAY__VAULTURL"): infra["vault"],
        (".env.vault.sync", "BROWSERSERVICE__ENDPOINT"): infra["chrome"],
        (".env.services", "VAULT_SERVICE_URL"): infra["vault"],
    }
    for name, url in services.items():
        owned[(".env.vault.sync", f"SERVICES__{name}__BASEURL")] = url
    return owned


class Prompter:
    """Reads answers from TAZ_SETUP_* env vars, then from the terminal (if any)."""

    def __init__(self, interactive, ask=input, ask_secret=getpass.getpass, out=print):
        self.interactive = interactive
        self.ask, self.ask_secret, self.out = ask, ask_secret, out
        self.missing = []

    def value(self, qid, label, current="", default="", secret=False, required=True,
              validate=None, keep_current=True, generator=None):
        env_value = os.environ.get(f"TAZ_SETUP_{qid}")
        if env_value is not None:
            error = validate(env_value) if validate else None
            if error:
                raise SetupError(f"TAZ_SETUP_{qid}: {error}")
            return env_value
        if keep_current and not empty(current):
            return current
        if not self.interactive:
            fallback = current if not empty(current) else default
            if not empty(fallback):
                return fallback
            if generator:
                return generator()
            if required:
                self.missing.append(f"TAZ_SETUP_{qid} ({label})")
            return ""
        shown = current if not empty(current) else default
        while True:
            if secret:
                hint = " [Enter = mevcut değeri koru]" if not empty(current) else (
                    " [Enter = otomatik üret]" if generator else (" [Enter = boş bırak]" if not required else ""))
                answer = self.ask_secret(f"{label}{hint}: ")
            else:
                hint = f" [{shown}]" if not empty(shown) else (" [Enter = boş bırak]" if not required else "")
                answer = self.ask(f"{label}{hint}: ").strip()
            if answer == "":
                if secret and not empty(current):
                    return current
                if not secret and not empty(shown):
                    return shown
                if generator:
                    return generator()
                if not required:
                    return ""
                self.out("  Bu değer zorunlu.")
                continue
            error = validate(answer) if validate else None
            if error:
                self.out(f"  Geçersiz: {error}")
                continue
            return answer

    def yes_no(self, qid, label, default=False):
        env_value = os.environ.get(f"TAZ_SETUP_{qid}")
        if env_value is not None:
            return env_value.lower() in ("1", "e", "evet", "y", "yes", "true")
        if not self.interactive:
            return default
        suffix = "[E/h]" if default else "[e/H]"
        answer = self.ask(f"{label} {suffix}: ").strip().lower()
        return default if answer == "" else answer in ("e", "evet", "y", "yes")


def v_secret(value):
    return None if SAFE_SECRET.match(value) else "boşluk, tırnak, #, $, \\, ` ve ; kullanılamaz"


def v_text(value):
    return None if SAFE_TEXT.match(value) else "tırnak, #, $, \\ ve ` kullanılamaz"


def v_microsoft_id(value):
    return None if MICROSOFT_ID.match(value) else "8-4-4-4-12 haneli kimlik olmalı (Entra: Application (client) ID)"


def v_microsoft_tenant(value):
    """The same rule as MicrosoftAuthOptions.Problem() in Identity."""
    return (None if value in ("organizations", "common") or MICROSOFT_ID.match(value)
            else "organizations, common veya şirketin tenant kimliği (8-4-4-4-12 hane) olmalı")


def v_port(value):
    return None if value.isdigit() and 0 < int(value) < 65536 else "1-65535 arası sayı girin"


def v_url(value):
    parsed = urlparse(value)
    return None if parsed.scheme in ("http", "https") and parsed.hostname and v_text(value) is None \
        else "http(s)://host[:port] biçiminde olmalı"


def v_host(value):
    return None if re.match(r"^[A-Za-z0-9.-]+$", value) else "geçerli bir host adı / IP girin"


def v_tax_number(value):
    return None if re.match(r"^[0-9]{10}$", value) else "tam 10 haneli vergi numarası olmalı"


def v_percent(value):
    return None if value.isdigit() and 0 <= int(value) <= 100 else "0-100 arası tam sayı olmalı"


def v_domain(value):
    return None if re.match(r"^(?=.{3,253}$)([a-z0-9-]+\.)+[a-z]{2,}$", value) else "örn. taztech.tr"


def v_origins(value):
    for origin in [item.strip() for item in value.split(",") if item.strip()]:
        if v_url(origin):
            return f"{origin}: http(s)://host biçiminde olmalı"
    return None


class Wizard:
    def __init__(self, root, runtime, mode, prompter):
        self.root, self.runtime, self.mode, self.p = root, runtime, mode, prompter
        self.values = {name: read_env_file(root / name) for name, _ in FILES}
        self.fresh = not (root / ".env.vault.sync").exists()
        self.reconfigure = mode == "reconfigure"
        self.owned = {}
        self.lists = {}
        self.notes = []

    def cur(self, name, key):
        return self.values[name].get(key, "")

    def ask(self, qid, label, name, key, **kwargs):
        kwargs.setdefault("keep_current", not self.reconfigure)
        value = self.p.value(qid, label, current=self.cur(name, key), **kwargs)
        self.owned[(name, key)] = value
        return value

    def section(self, title):
        if self.p.interactive:
            self.p.out(f"\n── {title} " + "─" * max(4, 56 - len(title)))

    # ── steps ────────────────────────────────────────────────────────────
    def domain(self):
        self.section("Alan adı")
        old = self.cur(".env", "TAZ_BASE_DOMAIN") or domain_from(self.values)
        new = self.p.value("BASE_DOMAIN", "Ana alan adı (api./app./admin. alt alan adları bundan türetilir)",
                           current=self.cur(".env", "TAZ_BASE_DOMAIN"), default=old, validate=v_domain,
                           keep_current=not self.reconfigure)
        if new != old:
            pattern = re.compile(r"(?<![A-Za-z0-9-])" + re.escape(old) + r"(?![A-Za-z0-9-])")
            for name in self.values:
                for key, value in self.values[name].items():
                    if not is_secret(key):
                        self.values[name][key] = pattern.sub(new, value)
            self.notes.append(f"Alan adı {old} → {new} olarak tüm adreslerde güncellendi.")
        self.domain_name = new
        self.owned[(".env", "TAZ_BASE_DOMAIN")] = new
        self.owned[(".env", "TAZ_INSTALL_RUNTIME")] = self.runtime

    def runtime_changed_alias(self, value):
        """Docker host aliases do not resolve inside Kubernetes pods."""
        return self.runtime in ("k3s", "k8s") and any(alias in (value or "") for alias in HOST_ALIASES)

    def postgres(self):
        self.section("PostgreSQL (host'ta çalışan)")
        current = self.cur(".env.vault.sync", "CONNECTIONSTRINGS__DEFAULTCONNECTION")
        pg = parse_connection(current)
        host_default = HOST_ALIASES[0] if self.runtime in ("docker", "podman") else detect_host_ip()
        if self.runtime_changed_alias(pg["host"]):
            self.notes.append("PostgreSQL host'u Kubernetes pod'larından erişilemeyen bir Docker adıydı; yeniden belirlendi.")
            pg["host"] = ""
        keep = not self.reconfigure
        result = {
            "host": self.p.value("POSTGRES_HOST", "PostgreSQL host / IP", pg["host"], host_default,
                                 validate=v_host, keep_current=keep),
            "port": self.p.value("POSTGRES_PORT", "PostgreSQL port", pg["port"], "5432",
                                 validate=v_port, keep_current=keep),
            "database": self.p.value("POSTGRES_DATABASE", "PostgreSQL veritabanı adı", pg["database"], "TazSaaS",
                                     validate=v_secret, keep_current=keep),
            "user": self.p.value("POSTGRES_USER", "PostgreSQL kullanıcı adı", pg["user"],
                                 validate=v_secret, keep_current=keep),
            "password": self.p.value("POSTGRES_PASSWORD", "PostgreSQL şifresi", pg["password"], secret=True,
                                     validate=v_secret, keep_current=keep),
        }
        if all(result.values()):
            self.owned[(".env.vault.sync", "CONNECTIONSTRINGS__DEFAULTCONNECTION")] = build_connection(result)
        self.checks = [("PostgreSQL", result["host"], result["port"])]

    def storage(self):
        self.section("RustFS / S3 (host'ta çalışan)")
        host = HOST_ALIASES[0] if self.runtime in ("docker", "podman") else detect_host_ip()
        current = self.cur(".env.vault.sync", "S3__ENDPOINT")
        if self.runtime_changed_alias(current):
            self.notes.append("S3 endpoint'i Kubernetes pod'larından erişilemeyen bir Docker adıydı; yeniden belirlendi.")
            self.values[".env.vault.sync"]["S3__ENDPOINT"] = ""
        endpoint = self.ask("S3_ENDPOINT", "RustFS S3 API endpoint'i (servislerin erişeceği)", ".env.vault.sync",
                            "S3__ENDPOINT", default=f"http://{host}:9000", validate=v_url)
        self.ask("S3_PUBLIC_ENDPOINT", "RustFS public endpoint'i (tarayıcının erişeceği)", ".env.vault.sync",
                 "S3__PUBLICENDPOINT", default=f"https://dm.{self.domain_name}", validate=v_url)
        self.ask("S3_ACCESS_KEY", "RustFS access key", ".env.vault.sync", "S3__ACCESSKEY", validate=v_secret)
        self.ask("S3_SECRET_KEY", "RustFS secret key", ".env.vault.sync", "S3__SECRETKEY", secret=True,
                 validate=v_secret)
        parsed = urlparse(endpoint) if endpoint else None
        if parsed and parsed.hostname:
            self.checks.append(("RustFS", parsed.hostname, str(parsed.port or (443 if parsed.scheme == "https" else 80))))

    def messaging(self):
        self.section("RabbitMQ ve Seq")
        user = self.p.value("RABBITMQ_USER", "RabbitMQ kullanıcı adı", self.cur(".env.infra", "RABBITMQ__USERNAME"),
                            "taz", validate=v_secret, keep_current=not self.reconfigure)
        password = self.p.value("RABBITMQ_PASSWORD", "RabbitMQ şifresi", self.cur(".env.infra", "RABBITMQ__PASSWORD"),
                                secret=True, validate=v_secret, generator=generate_password,
                                keep_current=not self.reconfigure)
        for name in (".env.infra", ".env.vault.sync"):
            self.owned[(name, "RABBITMQ__USERNAME")] = user
            self.owned[(name, "RABBITMQ__PASSWORD")] = password
        self.ask("SEQ_ADMIN_PASSWORD", "Seq ilk admin şifresi", ".env.infra", "SEQ_FIRSTRUN_ADMINPASSWORD",
                 secret=True, validate=v_secret, generator=generate_password)
        self.ask("SEQ_API_KEY", "Seq API key (opsiyonel)", ".env.vault.sync", "SEQ__APIKEY", secret=True,
                 required=False, validate=v_secret)

    def cors(self):
        self.section("CORS")
        sync = self.values[".env.vault.sync"]
        current = [sync[k] for k in sorted((k for k in sync if re.match(r"CORS__ALLOWEDORIGINS__\d+$", k)),
                                           key=lambda k: int(k.rsplit("__", 1)[1])) if sync[k]]
        d = self.domain_name
        derived = [f"https://app.{d}", f"https://admin.{d}", f"https://www.{d}", f"https://bcm.{d}", f"https://{d}"]
        answer = self.p.value("CORS_ORIGINS", "İzin verilen CORS origin'leri (virgülle)", ",".join(current),
                              ",".join(derived), validate=v_origins, keep_current=not self.reconfigure)
        self.lists[(".env.vault.sync", "CORS__ALLOWEDORIGINS")] = [o.strip() for o in answer.split(",") if o.strip()]

    def invoicing(self):
        self.section("Fatura satıcı bilgileri (Payment bunlar olmadan açılmaz)")
        sync = ".env.vault.sync"
        self.ask("INVOICE_TITLE", "Satıcı ünvanı", sync, "INVOICING__SELLER__TITLE", validate=v_text)
        self.ask("INVOICE_TAX_NUMBER", "Vergi numarası (10 hane)", sync, "INVOICING__SELLER__TAXNUMBER",
                 validate=v_tax_number)
        self.ask("INVOICE_TAX_OFFICE", "Vergi dairesi", sync, "INVOICING__SELLER__TAXOFFICE", validate=v_text)
        self.ask("INVOICE_ADDRESS", "Adres", sync, "INVOICING__SELLER__ADDRESS", validate=v_text)
        self.ask("INVOICE_CITY", "İl", sync, "INVOICING__SELLER__CITY", validate=v_text)
        self.ask("INVOICE_DISTRICT", "İlçe", sync, "INVOICING__SELLER__DISTRICT", validate=v_text)
        self.ask("INVOICE_KDV_RATE", "KDV oranı (%)", sync, "INVOICING__KDVRATEPERCENT", default="20",
                 validate=v_percent)

    def generated(self):
        manual = False
        if self.p.interactive and (self.fresh or self.reconfigure):
            self.section("İç anahtarlar")
            manual = self.p.yes_no("MANUAL_SECRETS", "JWT, Vault şifreleme anahtarı gibi iç anahtarlar otomatik "
                                   "üretilecek. Kendiniz girmek ister misiniz?")
        for key, (name, kind) in GENERATED.items():
            current = self.cur(name, key)
            if manual:
                if key in ENCRYPTION_KEYS and not empty(current):
                    self.p.out(f"  UYARI: {key} değişirse daha önce şifrelenmiş veriler okunamaz.")
                validate = v_secret
                if kind == "b64_32":
                    def validate(value):
                        try:
                            ok = len(base64.b64decode(value, validate=True)) == 32
                        except ValueError:
                            ok = False
                        return None if ok else "base64 kodlu 32 bayt olmalı"
                value = self.p.value(f"GEN_{key.upper()}", key, current, secret=True, validate=validate,
                                     keep_current=False, generator=lambda kind=kind: generate(kind))
            else:
                env_value = os.environ.get(f"TAZ_SETUP_GEN_{key.upper()}")
                value = env_value if env_value else (current if not empty(current) else generate(kind))
            self.owned[(name, key)] = value
        for key, source in MIRRORS.items():
            self.owned[(".env.vault.sync", key)] = self.owned[(GENERATED[source][0], source)]

    def optional(self, qid, title, fields, extra=None):
        configured = any(not empty(self.cur(name, key)) for _, _, name, key, _ in fields)
        if configured and not self.reconfigure:
            return
        if not (self.fresh or self.reconfigure) and os.environ.get(f"TAZ_SETUP_{qid}") is None:
            return
        self.section(title)
        if not self.p.yes_no(qid, f"{title} yapılandırılsın mı?", default=configured):
            return
        answers = {}
        for fid, label, name, key, opts in fields:
            answers[key] = self.ask(fid, label, name, key, keep_current=False, **opts)
        if extra:
            extra(answers)

    def integrations(self):
        sync = ".env.vault.sync"
        s = dict(secret=True, validate=v_secret)
        t = dict(validate=v_text)

        def google(a):
            self.owned[(".env.web", "GOOGLE_CLIENT_ID")] = a["EXTERNALAUTH__GOOGLE__CLIENTID"]

        def microsoft(a):
            self.owned[(".env.web", "MICROSOFT_CLIENT_ID")] = a["EXTERNALAUTH__MICROSOFT__CLIENTID"]
            self.owned[(".env.web", "MICROSOFT_TENANT_ID")] = a["EXTERNALAUTH__MICROSOFT__TENANTID"]

        stripe_was_configured = not empty(self.cur(sync, "STRIPE__SECRETKEY"))

        def stripe(a):
            self.owned[(sync, "STRIPE_SECRET_KEY")] = a["STRIPE__SECRETKEY"]
            # A newly configured Stripe is switched on; an existing on/off choice is kept.
            if not stripe_was_configured or empty(self.cur(sync, "STRIPE__ENABLED")):
                self.owned[(sync, "STRIPE__ENABLED")] = "true"

        self.optional("GOOGLE", "Google ile giriş (OAuth)", [
            ("GOOGLE_CLIENT_ID", "Google client ID", sync, "EXTERNALAUTH__GOOGLE__CLIENTID", dict(validate=v_secret)),
            ("GOOGLE_CLIENT_SECRET", "Google client secret", sync, "EXTERNALAUTH__GOOGLE__CLIENTSECRET", s),
        ], google)
        self.optional("MICROSOFT", "Microsoft ile giriş (Entra)", [
            ("MICROSOFT_CLIENT_ID", "Microsoft Entra application (client) ID", sync,
             "EXTERNALAUTH__MICROSOFT__CLIENTID", dict(validate=v_microsoft_id)),
            ("MICROSOFT_TENANT_ID", "Kimler girebilir: organizations (bütün şirketler), common (kişisel hesaplar da) "
             "veya tek şirketin tenant kimliği", sync, "EXTERNALAUTH__MICROSOFT__TENANTID",
             dict(default="organizations", validate=v_microsoft_tenant)),
        ], microsoft)
        self.optional("SMTP", "E-posta (SMTP)", [
            ("SMTP_HOST", "SMTP host", sync, "EMAILSETTINGS__SMTPHOST", dict(default=f"mail.{self.domain_name}",
                                                                             validate=v_host)),
            ("SMTP_PORT", "SMTP port", sync, "EMAILSETTINGS__SMTPPORT", dict(default="587", validate=v_port)),
            ("SMTP_USER", "SMTP kullanıcı adı", sync, "EMAILSETTINGS__SMTPUSERNAME",
             dict(default=f"no-reply@{self.domain_name}", validate=v_secret)),
            ("SMTP_PASSWORD", "SMTP şifresi", sync, "EMAILSETTINGS__SMTPPASSWORD", s),
            ("SMTP_FROM_EMAIL", "Gönderen e-posta", sync, "EMAILSETTINGS__FROMEMAIL",
             dict(default=f"no-reply@{self.domain_name}", validate=v_secret)),
            ("SMTP_FROM_NAME", "Gönderen adı", sync, "EMAILSETTINGS__FROMNAME",
             dict(default="Taz.SaaS Platform", **t)),
        ])
        self.optional("STRIPE", "Stripe ödemeleri", [
            ("STRIPE_SECRET_KEY", "Stripe secret key", sync, "STRIPE__SECRETKEY", s),
            ("STRIPE_WEBHOOK_SECRET", "Stripe webhook secret", sync, "STRIPE__WEBHOOKSECRET", s),
            ("STRIPE_PUBLISHABLE_KEY", "Stripe publishable key", sync, "STRIPE__PUBLISHABLEKEY",
             dict(validate=v_secret)),
        ], stripe)
        self.optional("IYZICO", "Iyzico ödemeleri", [
            ("IYZICO_API_KEY", "Iyzico API key", sync, "IYZICO__APIKEY", s),
            ("IYZICO_SECRET_KEY", "Iyzico secret key", sync, "IYZICO__SECRETKEY", s),
        ])
        self.optional("TWILIO", "SMS (Twilio)", [
            ("TWILIO_ACCOUNT_SID", "Twilio account SID", sync, "SMSSETTINGS__TWILIOACOUNTSID", s),
            ("TWILIO_AUTH_TOKEN", "Twilio auth token", sync, "SMSSETTINGS__TWILIOAUTHTOKEN", s),
            ("TWILIO_FROM_NUMBER", "Twilio gönderen numara", sync, "SMSSETTINGS__TWILIOFROMNUMBER",
             dict(validate=v_secret)),
        ])
        self.optional("DISCORD", "Discord bot", [
            ("DISCORD_BOT_TOKEN", "Discord bot token", sync, "DISCORD__BOTTOKEN", s),
        ])
        if empty(self.cur(sync, "STRIPE__ENABLED")) and (sync, "STRIPE__ENABLED") not in self.owned:
            self.owned[(sync, "STRIPE__ENABLED")] = "false"

    # ── output ───────────────────────────────────────────────────────────
    def render(self, name, template):
        existing = self.values[name]
        lines, seen = [], set()
        for raw in (self.root / "env-templates" / template).read_text().splitlines():
            match = KEY_LINE.match(raw)
            if not match:
                lines.append(raw)
                continue
            key, default = match[1], match[2]
            list_prefix = re.sub(r"__\d+$", "", key)
            if (name, list_prefix) in self.lists and key.endswith("__0"):
                for index, item in enumerate(self.lists[(name, list_prefix)]):
                    lines.append(f"{list_prefix}__{index}={item}")
                seen.update(k for k in existing if re.match(re.escape(list_prefix) + r"__\d+$", k))
                continue
            if (name, key) in self.owned:
                value = self.owned[(name, key)]
            elif key in existing:
                value = existing[key]
            else:
                value = default.replace("@DOMAIN@", self.domain_name)
            seen.add(key)
            lines.append(f"{key}={value}")
        extra = [key for key in existing if key not in seen]
        if extra:
            lines += ["", "# --- Şablonda olmayan, mevcut dosyadan korunan anahtarlar ---"]
            lines += [f"{key}={existing[key]}" for key in extra]
        return "\n".join(lines) + "\n"

    def write(self):
        changed = []
        for name, template in FILES:
            path = self.root / name
            content = self.render(name, template)
            new_values = {}
            for line in content.splitlines():
                match = KEY_LINE.match(line)
                if match:
                    new_values[match[1]] = match[2]
            old_values = read_env_file(path)
            if path.exists() and new_values == old_values:
                os.chmod(path, 0o600)
                continue
            created = not path.exists()
            keys = sorted(k for k in new_values if old_values.get(k) != new_values[k])
            keys += sorted(f"-{k}" for k in old_values if k not in new_values)
            with tempfile.NamedTemporaryFile("w", dir=self.root, delete=False) as handle:
                temp = Path(handle.name)
                os.chmod(temp, 0o600)
                handle.write(content)
            os.replace(temp, path)
            changed.append((name, [f"oluşturuldu ({len(new_values)} anahtar)"] if created else keys))
        return changed

    def run(self):
        if self.p.interactive and (self.fresh or self.reconfigure):
            self.p.out(f"Taz.SaaS kurulum yapılandırması ({self.runtime}). Şifreler ekrana yazılmaz;"
                       " dosyalar yalnızca bu kullanıcı tarafından okunabilir (600) kaydedilir.")
        self.owned.update(topology(self.runtime))
        self.domain()
        self.postgres()
        self.storage()
        self.messaging()
        self.cors()
        self.invoicing()
        self.generated()
        self.integrations()
        if self.p.missing:
            raise SetupError("Etkileşimsiz modda eksik değerler var; terminalden çalıştırın veya şu ortam "
                             "değişkenlerini verin:\n  " + "\n  ".join(self.p.missing))
        changed = self.write()
        for name, keys in changed:
            shown = ", ".join(keys[:12]) + (f" … (+{len(keys) - 12})" if len(keys) > 12 else "")
            self.p.out(f"{name}: {shown}")
        for note in self.notes:
            self.p.out(note)
        for label, host, port in getattr(self, "checks", []):
            probe = "127.0.0.1" if host in HOST_ALIASES else host
            try:
                with socket.create_connection((probe, int(port)), timeout=3):
                    pass
            except (OSError, ValueError):
                self.p.out(f"UYARI: {label} {host}:{port} adresine bu makineden bağlanılamadı; "
                           "servisler başlarken erişilebilir olmalı.")
        if not changed:
            self.p.out("Env dosyaları güncel; değişiklik yok.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("root")
    parser.add_argument("runtime", choices=RUNTIMES)
    parser.add_argument("--mode", choices=("auto", "reconfigure"), default="auto")
    parser.add_argument("--non-interactive", action="store_true")
    args = parser.parse_args(argv)
    interactive = not args.non_interactive and sys.stdin.isatty()
    wizard = Wizard(Path(args.root).resolve(), args.runtime, args.mode, Prompter(interactive))
    wizard.run()


if __name__ == "__main__":
    try:
        main()
    except (SetupError, OSError) as error:
        sys.exit(f"Yapılandırma hatası: {error}")
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nYapılandırma iptal edildi; dosyalar değiştirilmedi.")
