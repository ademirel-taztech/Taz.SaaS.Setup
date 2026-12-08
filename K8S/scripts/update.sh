#!/usr/bin/env bash
# =============================================================
# Taz.SaaS — Güncelleme Scripti
#
# Tüm servisleri veya tek bir servisi yeni image tag ile günceller.
#
# Kullanım:
#   # Tüm stack güncelle:
#   export KUBECONFIG=~/.kube/taz-k3s.yaml
#   bash infra/k8s/scripts/update.sh TAG=v1.2.3
#
#   # Tek servis güncelle:
#   bash infra/k8s/scripts/update.sh SVC=gateway TAG=v1.2.4
#
#   # Frontend güncelle:
#   bash infra/k8s/scripts/update.sh SVC=fe-app TAG=v1.2.3
#
#   # Sadece infra config güncelle (image yok):
#   bash infra/k8s/scripts/update.sh CONFIG_ONLY=true
# =============================================================
set -euo pipefail

# Argümanları parse et (KEY=VALUE formatı)
for arg in "$@"; do
  case "${arg}" in
    TAG=*)    TAG="${arg#TAG=}" ;;
    SVC=*)    SVC="${arg#SVC=}" ;;
    ENV=*)    ENV="${arg#ENV=}" ;;
    CONFIG_ONLY=*) CONFIG_ONLY="${arg#CONFIG_ONLY=}" ;;
  esac
done

ENV="${ENV:-prod}"
TAG="${TAG:-latest}"
SVC="${SVC:-}"
CONFIG_ONLY="${CONFIG_ONLY:-false}"
REGISTRY="${REGISTRY:-ghcr.io}"
NAMESPACE_NS="${NAMESPACE_NS:-ademirel-taztech}"
IMAGE_BASE="${REGISTRY}/${NAMESPACE_NS}"

K8S_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OVERLAY_DIR="${K8S_DIR}/overlays/${ENV}"

BACKEND_SVCS="vault identity payment content bcm llmgateway prompt knowledge toolregistry conversation agent analytics gateway"
FRONTEND_APPS="fe-web fe-app fe-admin fe-landing fe-widget fe-docs"

echo "╔══════════════════════════════════════════════════════╗"
echo "║  Taz.SaaS — Güncelleme (ENV=${ENV}, TAG=${TAG})   ║"
echo "╚══════════════════════════════════════════════════════╝"

if [ "${CONFIG_ONLY}" = "true" ]; then
  echo ""
  echo "📋 Sadece config güncelleniyor..."
  kubectl apply -k "${OVERLAY_DIR}"
  echo "✅ Config güncellendi."
  exit 0
fi

if [ -n "${SVC}" ]; then
  # ── Tek servis güncelleme ─────────────────────────────────
  echo ""
  echo "🔄 Tek servis güncelleniyor: ${SVC} → ${TAG}"

  if [[ "${SVC}" == fe-* ]]; then
    APP_NAME="${SVC#fe-}"
    IMAGE="${IMAGE_BASE}/taz-${APP_NAME}:${TAG}"
    NS="taz-prod"
  elif [ "${SVC}" = "vault" ]; then
    IMAGE="${IMAGE_BASE}/vault:${TAG}"
    NS="taz-infra"
  else
    IMAGE="${IMAGE_BASE}/${SVC}:${TAG}"
    NS="taz-prod"
  fi

  echo "  Image: ${IMAGE}"
  kubectl set image deployment/${SVC} ${SVC}=${IMAGE} -n ${NS}
  kubectl rollout status deployment/${SVC} -n ${NS} --timeout=180s
  echo "✅ ${SVC} güncellendi → ${TAG}"

else
  # ── Tüm stack güncelleme ──────────────────────────────────
  echo ""
  echo "🏷  Image tag'leri ${TAG} olarak güncelleniyor..."
  cd "${OVERLAY_DIR}"

  for svc in ${BACKEND_SVCS}; do
    kustomize edit set image ${IMAGE_BASE}/${svc}:${TAG}
  done
  for app in ${FRONTEND_APPS}; do
    APP_NAME="${app#fe-}"
    kustomize edit set image ${IMAGE_BASE}/taz-${APP_NAME}:${TAG}
  done

  echo ""
  echo "🚀 Deploy ediliyor..."
  kubectl apply -k .

  echo ""
  echo "⏳ Rollout bekleniyor..."
  kubectl rollout status deployment -n taz-infra --timeout=120s 2>/dev/null || true
  kubectl rollout status deployment -n taz-prod  --timeout=600s

  echo ""
  echo "📊 Güncel durum:"
  kubectl get pods -n taz-prod -o wide 2>/dev/null || true

  echo ""
  echo "✅ Güncelleme tamamlandı (TAG=${TAG})"
fi

echo ""
echo "Rollback gerekirse:"
echo "  kubectl rollout undo deployment/<servis-adı> -n <namespace>"
echo "  veya: task k8s:rollback SVC=<servis-adı>"
