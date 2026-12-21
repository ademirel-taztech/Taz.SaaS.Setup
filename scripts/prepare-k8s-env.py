#!/usr/bin/env python3
"""Build Kustomize env files without printing secret values."""
import os
from pathlib import Path
import re
import sys
import tempfile


def read_env(path):
    values = {}
    for number, line in enumerate(path.read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", line):
            raise ValueError(f"{path}:{number}: invalid env assignment")
        key, value = line.split("=", 1)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key.upper()] = value
    return values


def prepare(root, environment):
    overlay = root / "K8S" / "overlays" / environment
    infra = read_env(root / ".env.infra")
    services = read_env(root / ".env.services")
    sync = read_env(root / ".env.vault.sync")
    config = {**read_env(root / ".env"), **read_env(root / ".env.web"),
              **read_env(overlay / ".env.config")}
    config = {key: value for key, value in config.items() if not key.startswith("VAULT__SYNCKEYS__")}
    # Highest-precedence layers, applied in this order (only non-blank values; an indexed list such as
    # GATEWAY__TRUSTEDPROXYNETWORKS__0..n is replaced as a whole, never merged with a stale entry):
    #   overlay/.env.setup  tracked, human-decided defaults and pins for the keys the code refuses to default
    #   root/.env.network   script-owned (scripts/derive-network-config.py), rewritten on every setup.sh run
    # They win over overlay/.env.config because prepare() writes the merged result back into that file: without a
    # layer on top, the value of the first run would silently override every later change.
    for layer in (overlay / ".env.setup", root / ".env.network"):
        if not layer.is_file():
            continue
        # TAZ_* keys in .env.setup are setup.sh switches (e.g. TAZ_SET_TRAEFIK_EXTERNAL_TRAFFIC_POLICY), not service configuration: never into the ConfigMap.
        values = {key: value for key, value in read_env(layer).items() if value != "" and not key.startswith("TAZ_")}
        for prefix in {re.sub(r"__\d+$", "", key) for key in values if re.search(r"__\d+$", key)}:
            for key in [k for k in config if re.fullmatch(re.escape(prefix) + r"__\d+", k)]:
                del config[key]
        config.update(values)
    runtime = "Production" if environment == "prod" else "Development"
    bootstrap = dict(ASPNETCORE_ENVIRONMENT=runtime, DOTNET_ENVIRONMENT=runtime,
                     VAULT_DEFAULT_ENV=environment, VAULT__ENVIRONMENT=environment,
                     VAULT_SERVICE_URL="http://vault.taz-infra.svc.cluster.local:5001")
    # Services read Vault:ServiceUrl / Vault:InternalApiKey (env: Vault__ServiceUrl /
    # Vault__InternalApiKey); docker-compose maps them from VAULT_* in its environment
    # blocks, Kubernetes envFrom has no such mapping, so write them here. Exact casing:
    # .NET matches case-insensitively but Speech (Python os.environ) does not.
    bootstrap["Vault__ServiceUrl"] = bootstrap["VAULT_SERVICE_URL"]
    services.update(bootstrap)
    api_key = services.get("VAULT_INTERNAL_API_KEY", "")
    if not api_key or sync.get("VAULT_INTERNAL_API_KEY", api_key) != api_key:
        raise ValueError("Set matching VAULT_INTERNAL_API_KEY in .env.services and .env.vault.sync")
    services["Vault__InternalApiKey"] = api_key
    vault = {**services, **sync, **bootstrap, "Vault__InternalApiKey": api_key}
    config.update(bootstrap)
    for target, source in (("RABBITMQ_DEFAULT_USER", "RABBITMQ__USERNAME"),
                           ("RABBITMQ_DEFAULT_PASS", "RABBITMQ__PASSWORD")):
        infra.setdefault(target, infra.get(source, ""))
        if not infra[target] or infra[target] != vault.get(source):
            raise ValueError(f"RabbitMQ credentials must match: {target} / {source}")
    for key in ("CONNECTIONSTRINGS__DEFAULTCONNECTION", "S3__ENDPOINT",
                "S3__ACCESSKEY", "S3__SECRETKEY"):
        if not vault.get(key):
            raise ValueError(f".env.vault.sync: {key} is required")
    for values in (infra, services, vault):
        for key, value in values.items():
            if "CHANGE_ME" in value:
                raise ValueError(f"Fill the placeholder for {key}")
    keys = sorted({re.sub(r"^(DEV_|PROD_)", "", key) for key in sync
                   if not key.startswith("VAULT__SYNCKEYS__")})
    sync_config = {f"Vault__SyncKeys__{index}": key for index, key in enumerate(keys)}
    config.update(sync_config)
    outputs = {".env.config": config,
               "infra.secrets.env": infra, "vault.secrets.env": vault,
               "backend.secrets.env": services}
    for name, values in outputs.items():
        with tempfile.NamedTemporaryFile(mode="w", dir=overlay, delete=False) as handle:
            temp = Path(handle.name)
            os.chmod(temp, 0o600)
            handle.write("".join(f"{key}={value}\n" for key, value in sorted(values.items())))
        os.replace(temp, overlay / name)
    print(f"Kubernetes env files prepared for {environment}; {len(keys)} Vault sync keys.")


if __name__ == "__main__":
    try:
        prepare(Path(sys.argv[1]).resolve(), sys.argv[2])
    except (ValueError, OSError) as error:
        sys.exit(str(error))
