#!/usr/bin/env python3
"""Check that the PostgreSQL extensions the service migrations need can be created.

Migrations run `CREATE EXTENSION IF NOT EXISTS ...` as the application user. That user is
usually not a superuser, so an untrusted extension (pgvector) that does not exist yet makes
the service crash at startup. This check runs psql from a throwaway container (the same
network path the services use) and stops the install with the exact fix when an extension
is missing. If the check itself cannot run, it only warns.
"""
import os
from pathlib import Path
import subprocess
import sys

# Extension -> services whose migrations create it.
EXTENSIONS = {
    "vector": "llmgateway, knowledge, agent, toolregistry",
    "pg_trgm": "business",
    "pgcrypto": "workflow",
}
PSQL_IMAGE = "postgres:18-alpine"
# Content migration M-2 (AddCareerApplicationScanStatus) adds `scan_status smallint NOT NULL DEFAULT 0`: before PostgreSQL 11 that
# rewrites the whole career_applications table under an ACCESS EXCLUSIVE lock; from 11 on it is a metadata-only change.
MIN_MAJOR = 11
HOST_ALIASES = ("host.docker.internal", "host.containers.internal")
CONNECTION_KEY = "CONNECTIONSTRINGS__DEFAULTCONNECTION"

# One row per extension the application user cannot create itself:
#   <name>|available  -> package installed, needs CREATE EXTENSION as superuser
#   <name>|missing    -> package (e.g. postgresql-NN-pgvector) not installed
#   version|<major> -> server major version, used in the package name
# The trailing "ok" row proves the query ran.
QUERY = """
SELECT r.name || '|' || CASE WHEN a.name IS NULL THEN 'missing' ELSE 'available' END
FROM (VALUES {values}) AS r(name)
LEFT JOIN pg_extension x ON x.extname = r.name
LEFT JOIN pg_available_extensions a ON a.name = r.name
WHERE x.extname IS NULL
  AND NOT (SELECT rolsuper FROM pg_roles WHERE rolname = current_user)
  AND NOT COALESCE((SELECT bool_or(v.trusted) FROM pg_available_extension_versions v
                    WHERE v.name = r.name), false)
UNION ALL SELECT 'version|' || (current_setting('server_version_num')::int / 10000)
UNION ALL SELECT 'ok';
""".format(values=", ".join(f"('{name}')" for name in EXTENSIONS))

# Password arrives on the first stdin line, never on a command line or in a pod spec.
SCRIPT = ('IFS= read -r PGPASSWORD; export PGPASSWORD; '
          'exec psql -X -A -t -q -v ON_ERROR_STOP=1 '
          '"host=$1 port=$2 dbname=$3 user=$4 connect_timeout=10"')


def read_env(path):
    values = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            values[key.upper()] = value
    return values


def parse_connection(value):
    parts = {}
    for item in (value or "").split(";"):
        if "=" in item:
            key, val = item.split("=", 1)
            parts[key.strip().lower().replace(" ", "")] = val.strip()
    return {
        "host": parts.get("host") or parts.get("server", ""),
        "port": parts.get("port") or "5432",
        "database": parts.get("database", ""),
        "user": parts.get("userid") or parts.get("username") or parts.get("user", ""),
        "password": parts.get("password", ""),
    }


def runner_command(runtime, pg):
    args = [pg["host"], pg["port"], pg["database"], pg["user"]]
    if runtime in ("k3s", "k8s"):
        pod = f"taz-pgcheck-{os.getpid()}"
        return ["kubectl", "run", pod, "-n", "taz-infra", "--rm", "-i", "--quiet",
                "--restart=Never", f"--image={PSQL_IMAGE}", "--command", "--",
                "sh", "-c", SCRIPT, "sh", *args]
    host_gateway = [f"--add-host={alias}:host-gateway" for alias in HOST_ALIASES
                    if pg["host"] == alias]
    return [runtime, "run", "--rm", "-i", *host_gateway, PSQL_IMAGE, "sh", "-c", SCRIPT, "sh", *args]


def problems(output):
    """Return ({extension: 'available'|'missing'}, server major) or None if the query did not complete."""
    rows = [line.strip() for line in output.splitlines() if line.strip()]
    if "ok" not in rows:
        return None
    found, major = {}, ""
    for row in rows:
        name, _, state = row.partition("|")
        if name in EXTENSIONS and state in ("available", "missing"):
            found[name] = state
        elif name == "version" and state.isdigit():
            major = state
    return found, major


def instructions(found, pg, major=""):
    names = sorted(found)
    lines = ["PostgreSQL'de servislerin ihtiyaç duyduğu eklenti(ler) eksik ve "
             f"'{pg['user']}' kullanıcısı bunları oluşturamaz (süper kullanıcı gerekir):"]
    lines += [f"  - {name}  (kullanan: {EXTENSIONS[name]})" for name in names]
    if any(found[name] == "missing" for name in names):
        lines += ["", f"Önce paketi PostgreSQL {major or '<SÜRÜM>'} sunucusuna kurun:",
                  f"  sudo apt install -y postgresql-{major or '<SÜRÜM>'}-pgvector"]
    statement = " ".join(f"CREATE EXTENSION IF NOT EXISTS {name};" for name in names)
    lines += ["", "Sonra PostgreSQL sunucusunda süper kullanıcıyla bir kez çalıştırın:",
              f"  sudo -u postgres psql -d {pg['database']} -c \"{statement}\"",
              "", "Ardından ./setup.sh komutunu tekrar çalıştırın."]
    return "\n".join(lines)


def check(root, runtime, run=subprocess.run):
    source = root / ".env.vault.sync"
    pg = parse_connection(read_env(source).get(CONNECTION_KEY, "")) if source.is_file() else None
    if not pg or not all(pg[key] for key in ("host", "database", "user", "password")):
        print(f"UYARI: {CONNECTION_KEY} okunamadı; PostgreSQL eklenti kontrolü atlandı.")
        return 0
    try:
        result = run(runner_command(runtime, pg), input=pg["password"] + "\n" + QUERY,
                     capture_output=True, text=True, timeout=300)
        output = result.stdout if result.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        output = ""
    parsed = problems(output)
    if parsed is None:
        print(f"UYARI: PostgreSQL eklenti kontrolü çalıştırılamadı ({pg['host']}:{pg['port']}); "
              "servisler veritabanına bağlanamazsa pod loglarına bakın.")
        return 0
    found, major = parsed
    if not major:
        print("UYARI: PostgreSQL sürümü okunamadı; M-2 migration'ı için en az "
              f"{MIN_MAJOR} gerekir, sürümü elle doğrulayın.")
    elif int(major) < MIN_MAJOR:
        print(f"PostgreSQL {major} çok eski: Content migration'ı (career_applications.scan_status, NOT NULL DEFAULT) "
              f"en az PostgreSQL {MIN_MAJOR} ister (aksi halde tablo yeniden yazılır ve kilitlenir). "
              "Sunucuyu yükseltin, sonra ./setup.sh komutunu tekrar çalıştırın.", file=sys.stderr)
        return 1
    if found:
        print(instructions(found, pg, major), file=sys.stderr)
        return 1
    print(f"PostgreSQL {major or '?'} (>= {MIN_MAJOR}) ve eklentiler hazır: " + ", ".join(EXTENSIONS) + ".")
    return 0


if __name__ == "__main__":
    sys.exit(check(Path(sys.argv[1]).resolve(), sys.argv[2]))
