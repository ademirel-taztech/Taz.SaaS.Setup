#!/usr/bin/env bash
# =============================================================
# Taz.SaaS — İlk Kurulum Scripti
#
# Bu script VPS'e K3s kurulumundan SONRA local makineden çalıştırılır.
# Yapılanlar:
#   1. GHCR registry secret'ı oluştur (her iki namespace için)
#   2. .env.secrets dosyasını kontrol et
#   3. RabbitMQ custom image'ı push et
#   4. kubectl apply -k ile tüm stack'i deploy et
#   5. Rollout bekle
#
# Kullanım:
#   export KUBECONFIG=~/.kube/taz-k3s.yaml
#   export GH_USER=github_user
#   export GH_TOKEN=github_container_registry_token
#   export ENV=prod          # veya dev (varsayılan: prod)
#   bash infra/k8s/scripts/install.sh
# =============================================================
set -euo pipefail

ENV="${ENV:-prod}"
REGISTRY="${REGISTRY:-ghcr.io}"
NAMESPACE_NS="${NAMESPACE_NS:-ademirel-taztech}"
K8S_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OVERLAY_DIR="${K8S_DIR}/overlays/${ENV}"

echo "╔══════════════════════════════════════════════════════╗"
echo "║  Taz.SaaS — İlk Kurulum (ENV=${ENV})              ║"
echo "╚══════════════════════════════════════════════════════╝"

# ── Ön kontroller ────────────────────────────────────────────
echo ""
echo "🔍 Ön kontroller..."

if ! kubectl cluster-info &>/dev/null; then
  echo "❌ kubectl kümeye bağlanamıyor. KUBECONFIG ayarını kontrol et."
  exit 1
fi
echo "  ✅ K8s kümesi erişilebilir"

if [ -z "${GH_USER:-}" ] || [ -z "${GH_TOKEN:-}" ]; then
  echo "❌ GH_USER ve GH_TOKEN env değişkenlerini set et"
  exit 1
fi
echo "  ✅ GHCR credentials mevcut"

if [ ! -f "${OVERLAY_DIR}/.env.secrets" ]; then
  echo "❌ ${OVERLAY_DIR}/.env.secrets bulunamadı!"
  echo "   cp ${OVERLAY_DIR}/.env.secrets.example ${OVERLAY_DIR}/.env.secrets"
  echo "   Sonra değerleri doldur."
  exit 1
fi
echo "  ✅ .env.secrets mevcut"

# ── Namespace + Registry Secret ──────────────────────────────
echo ""
echo "📁 Namespace'ler oluşturuluyor..."
kubectl apply -f "${K8S_DIR}/base/namespaces.yaml"

echo ""
echo "🔑 Registry secret'ları ayarlanıyor (her iki namespace)..."
for NS in taz-infra taz-prod; do
  kubectl create secret docker-registry ghcr-registry \
    --docker-server="ghcr.io" \
    --docker-username="${GH_USER}" \
    --docker-password="${GH_TOKEN}" \
    --namespace="${NS}" \
    --dry-run=client -o yaml | kubectl apply -f -
  echo "  ✅ ${NS} → ghcr-registry secret hazır"
done

# ── RabbitMQ Custom Image ─────────────────────────────────────
echo ""
echo "🐰 RabbitMQ custom image kontrol ediliyor..."
RABBITMQ_IMAGE="ghcr.io/ademirel-taztech/rabbitmq:3.13-delayed"
if ! docker manifest inspect ghcr.io/ademirel-taztech/rabbitmq:3.13-delayed &>/dev/null 2>&1; then
  echo "  Image bulunamadı, build + push yapılıyor..."
  REPO_ROOT="$(cd "${K8S_DIR}/../.." && pwd)"
  if [ -f "${REPO_ROOT}/docker/rabbitmq-delayed/Dockerfile" ]; then
    docker build \
      -t ghcr.io/ademirel-taztech/rabbitmq:3.13-delayed \
      -f "${REPO_ROOT}/docker/rabbitmq-delayed/Dockerfile" \
      --build-arg RABBITMQ_DELAYED_PLUGIN_VERSION=3.13.0 \
      "${REPO_ROOT}"
    docker push ghcr.io/ademirel-taztech/rabbitmq:3.13-delayed
    echo "  ✅ RabbitMQ image push edildi"
  else
    echo "  ⚠️  docker/rabbitmq-delayed/Dockerfile bulunamadı, atlandı."
  fi
else
  echo "  ✅ RabbitMQ image zaten mevcut"
fi

# ── Deploy ───────────────────────────────────────────────────
echo ""
echo "🚀 Stack deploy ediliyor (ENV=${ENV})..."
kubectl apply -k "${OVERLAY_DIR}"

# ── Infra hazır olmasını bekle ────────────────────────────────
echo ""
echo "⏳ Infra servisleri bekleniyor..."
echo "   (PostgreSQL → Redis/RabbitMQ/MinIO/Seq → Vault)"
kubectl wait --for=condition=ready pod -l app=postgres  -n taz-infra --timeout=180s 2>/dev/null || \
  echo "  ⚠️  postgres pod timeout — devam ediliyor..."
kubectl wait --for=condition=ready pod -l app=redis     -n taz-infra --timeout=120s 2>/dev/null || true
kubectl wait --for=condition=ready pod -l app=rabbitmq  -n taz-infra --timeout=120s 2>/dev/null || true
kubectl wait --for=condition=ready pod -l app=vault     -n taz-infra --timeout=120s 2>/dev/null || \
  echo "  ⚠️  vault pod timeout — devam ediliyor..."

# ── App servisleri ────────────────────────────────────────────
echo ""
echo "⏳ Uygulama servisleri bekleniyor..."
kubectl rollout status deployment -n taz-prod --timeout=600s 2>/dev/null || true

# ── Durum ────────────────────────────────────────────────────
echo ""
echo "📊 Deployment durumu:"
echo ""
echo "══ taz-infra ══════════════════════════════════════════"
kubectl get pods -n taz-infra -o wide 2>/dev/null || true
echo ""
echo "══ taz-prod ═══════════════════════════════════════════"
kubectl get pods -n taz-prod -o wide 2>/dev/null || true
echo ""
echo "══ Ingress ════════════════════════════════════════════"
kubectl get ingress -A 2>/dev/null || true

echo ""
echo "╔══════════════════════════════════════════════════════╗"
echo "║  ✅ Kurulum tamamlandı!                             ║"
echo "╚══════════════════════════════════════════════════════╝"
echo ""
echo "Kullanışlı komutlar:"
echo "  task k8s:status          → Tüm pod'ların durumu"
echo "  task k8s:logs SVC=vault  → Servis logları"
echo "  task k8s:rollback SVC=gateway  → Rollback"
