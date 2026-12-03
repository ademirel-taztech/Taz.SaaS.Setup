#!/usr/bin/env bash
set -euo pipefail

SETUP_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
K8S_ROOT="$SETUP_ROOT/K8S"
PROD_ROOT="$K8S_ROOT/overlays/prod"
REGISTRY="${REGISTRY:-ghcr.io}"
NAMESPACE="${NAMESPACE:-ademirel-taztech}"

[ "$REGISTRY" = "ghcr.io" ] || { echo "Bu paket GitHub Container Registry kullanır: REGISTRY=ghcr.io" >&2; exit 1; }
[ -n "${GH_USER:-}" ] || { echo "GH_USER gerekli" >&2; exit 1; }
[ -n "${GH_TOKEN:-}" ] || { echo "GH_TOKEN gerekli" >&2; exit 1; }

for f in \
  "$SETUP_ROOT/.env" \
  "$SETUP_ROOT/.env.infra" \
  "$SETUP_ROOT/.env.services" \
  "$SETUP_ROOT/.env.web" \
  "$SETUP_ROOT/.env.vault.sync" \
  "$PROD_ROOT/.env.config" \
  "$PROD_ROOT/.env.secrets.example"; do
  [ -f "$f" ] || { echo "Eksik env kaynağı: $f" >&2; exit 1; }
done

# Kustomize envGenerator dosyalarını sunucu üzerinde üretir. Değerler stdout'a
# yazılmaz ve dosyalar 0600 olur. .env.vault.sync yalnızca Vault Secret'ına girer;
# backend-secret'e kopyalanmaz.
umask 077
CONFIG_TMP="$(mktemp "$PROD_ROOT/.env.config.XXXXXX")"
trap 'rm -f "$CONFIG_TMP"' EXIT
awk -F= '/^[A-Za-z_][A-Za-z0-9_]*=/{key=$1; value=substr($0, index($0, "=") + 1); values[key]=value} END {for (key in values) print key "=" values[key]}' \
  "$SETUP_ROOT/.env" "$SETUP_ROOT/.env.web" "$PROD_ROOT/.env.config" | sort > "$CONFIG_TMP"
mv "$CONFIG_TMP" "$PROD_ROOT/.env.config"
trap - EXIT

awk -F= '/^[A-Za-z_][A-Za-z0-9_]*=/{key=$1; value=substr($0, index($0, "=") + 1); values[key]=value} END {for (key in values) print key "=" values[key]}' \
  "$SETUP_ROOT/.env.infra" | sort > "$PROD_ROOT/infra.secrets.env"
awk -F= '/^[A-Za-z_][A-Za-z0-9_]*=/{key=$1; value=substr($0, index($0, "=") + 1); values[key]=value} END {for (key in values) print key "=" values[key]}' \
  "$SETUP_ROOT/.env.services" "$SETUP_ROOT/.env.vault.sync" | sort > "$PROD_ROOT/vault.secrets.env"
awk -F= '/^[A-Za-z_][A-Za-z0-9_]*=/{key=$1; value=substr($0, index($0, "=") + 1); values[key]=value} END {for (key in values) print key "=" values[key]}' \
  "$SETUP_ROOT/.env.services" | sort > "$PROD_ROOT/backend.secrets.env"

if grep -q 'CHANGE_ME' "$PROD_ROOT"/*.secrets.env; then
  echo "Secret dosyalarında CHANGE_ME değeri var; production deploy durduruldu." >&2
  exit 1
fi

while IFS='=' read -r key _; do
  case "$key" in
    ''|'#'*) continue ;;
  esac
  grep -q "^${key}=" "$PROD_ROOT/vault.secrets.env" "$PROD_ROOT/backend.secrets.env" "$PROD_ROOT/infra.secrets.env" || {
    echo "Eksik secret key: $key" >&2
    exit 1
  }
done < <(grep -E '^[A-Za-z_][A-Za-z0-9_]*=' "$PROD_ROOT/.env.secrets.example")

kubectl create secret docker-registry ghcr-registry \
  --docker-server=ghcr.io \
  --docker-username="$GH_USER" \
  --docker-password="$GH_TOKEN" \
  -n taz-infra --dry-run=client -o yaml | kubectl apply -f -
kubectl create secret docker-registry ghcr-registry \
  --docker-server=ghcr.io \
  --docker-username="$GH_USER" \
  --docker-password="$GH_TOKEN" \
  -n taz-prod --dry-run=client -o yaml | kubectl apply -f -

echo "GHCR imagePullSecret hazır."
echo "Env kaynakları birleştirildi; gerçek değerler stdout'a yazdırılmadı."
echo "Registry: $REGISTRY/$NAMESPACE"
