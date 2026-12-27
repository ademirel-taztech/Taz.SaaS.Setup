#!/usr/bin/env bash
# =============================================================
# Taz.SaaS — VPS K3s Kurulum Scripti
#
# Kullanım:
#   export VPS_IP=1.2.3.4
#   export EMAIL=admin@taztech.tr           # Let's Encrypt için
#   export TLS_MODE=letsencrypt             # letsencrypt | manual | none
#   bash vps-setup.sh
#
# TLS_MODE açıklaması:
#   letsencrypt  → Traefik otomatik sertifika alır (public domain gerekir)
#   manual       → Kendi sertifikanı kullan (script sertifika kurmaz,
#                  sonradan kubectl create secret tls ile eklersin)
#   none         → TLS yok, HTTP only (private/internal kurulumlar için)
# =============================================================
set -euo pipefail

# ── Değişkenler ──────────────────────────────────────────────
VPS_IP="${VPS_IP:?'Hata: export VPS_IP=1.2.3.4'}"
EMAIL="${EMAIL:-admin@taztech.tr}"
TLS_MODE="${TLS_MODE:-letsencrypt}"   # letsencrypt | manual | none
K3S_VERSION="${K3S_VERSION:-}"        # boş = latest stable

echo "╔══════════════════════════════════════════════════════╗"
echo "║  Taz.SaaS — VPS K3s Kurulumu                       ║"
echo "║  VPS IP   : ${VPS_IP}                               ║"
echo "║  TLS Mode : ${TLS_MODE}                             ║"
echo "╚══════════════════════════════════════════════════════╝"

# ── Sistem güncellemesi ──────────────────────────────────────
echo ""
echo "📦 Paket güncellemesi yapılıyor..."
apt-get update -qq && apt-get upgrade -y -qq
apt-get install -y -qq curl wget git ufw netcat-openbsd jq

# ── Firewall ─────────────────────────────────────────────────
echo ""
echo "🔥 Firewall ayarlanıyor..."
ufw --force reset
ufw default deny incoming
ufw default allow outgoing
ufw allow 4022/tcp    comment "SSH"
ufw allow 80/tcp    comment "HTTP"
ufw allow 443/tcp   comment "HTTPS"
ufw allow 6443/tcp  comment "K8s API"
ufw --force enable
echo "✅ Firewall aktif."

# ── K3s Kurulumu ─────────────────────────────────────────────
echo ""
echo "☸️  K3s kuruluyor..."
K3S_INSTALL_FLAGS="--write-kubeconfig-mode 644 --tls-san ${VPS_IP} --tls-san $(hostname -f 2>/dev/null || echo '')"

if [ -n "${K3S_VERSION}" ]; then
  INSTALL_K3S_VERSION="${K3S_VERSION}" curl -sfL https://get.k3s.io | sh -s - ${K3S_INSTALL_FLAGS}
else
  curl -sfL https://get.k3s.io | sh -s - ${K3S_INSTALL_FLAGS}
fi

echo "⏳ K3s'in hazır olması bekleniyor..."
sleep 15
kubectl wait --for=condition=ready node --all --timeout=180s
echo "✅ K3s hazır."

# ── kubectl alias + kustomize ─────────────────────────────────
echo ""
echo "🔧 kustomize kuruluyor..."
curl -s "https://raw.githubusercontent.com/kubernetes-sigs/kustomize/master/hack/install_kustomize.sh" | bash
mv kustomize /usr/local/bin/kustomize
echo "✅ kustomize $(kustomize version --short) kuruldu."

# ── Traefik TLS Konfigürasyonu ────────────────────────────────
echo ""
echo "🔐 Traefik TLS ayarlanıyor (mode=${TLS_MODE})..."

TRAEFIK_CONFIG_PATH="/var/lib/rancher/k3s/server/manifests/traefik-config.yaml"

if [ "${TLS_MODE}" = "letsencrypt" ]; then
  cat > "${TRAEFIK_CONFIG_PATH}" << HEREDOC
apiVersion: helm.cattle.io/v1
kind: HelmChartConfig
metadata:
  name: traefik
  namespace: kube-system
spec:
  valuesContent: |-
    # The gateway limits widget traffic per visitor: without Local the ServiceLB replaces the visitor address before Traefik sees it.
    service:
      spec:
        externalTrafficPolicy: Local
    additionalArguments:
      - "--certificatesresolvers.letsencrypt.acme.email=${EMAIL}"
      - "--certificatesresolvers.letsencrypt.acme.storage=/data/acme.json"
      - "--certificatesresolvers.letsencrypt.acme.tlschallenge=true"
      - "--log.level=INFO"
      # A widget file of 5 MB on a slow phone needs longer than the 60 s that Traefik gives a whole request.
      - "--entryPoints.websecure.transport.respondingTimeouts.readTimeout=180s"
    ports:
      web:
        redirectTo:
          port: websecure
      websecure:
        tls:
          enabled: true
    persistence:
      enabled: true
      size: 128Mi
    ingressRoute:
      dashboard:
        enabled: false
HEREDOC
  echo "✅ Let's Encrypt konfigürasyonu yazıldı (email: ${EMAIL})"

elif [ "${TLS_MODE}" = "manual" ]; then
  cat > "${TRAEFIK_CONFIG_PATH}" << HEREDOC
apiVersion: helm.cattle.io/v1
kind: HelmChartConfig
metadata:
  name: traefik
  namespace: kube-system
spec:
  valuesContent: |-
    # The gateway limits widget traffic per visitor: without Local the ServiceLB replaces the visitor address before Traefik sees it.
    service:
      spec:
        externalTrafficPolicy: Local
    additionalArguments:
      - "--log.level=INFO"
      # A widget file of 5 MB on a slow phone needs longer than the 60 s that Traefik gives a whole request.
      - "--entryPoints.websecure.transport.respondingTimeouts.readTimeout=180s"
    ports:
      web:
        redirectTo:
          port: websecure
      websecure:
        tls:
          enabled: true
    ingressRoute:
      dashboard:
        enabled: false
HEREDOC
  echo "✅ Manuel TLS konfigürasyonu yazıldı."
  echo ""
  echo "⚠️  Sertifikanızı sonradan yükleyin:"
  echo "   kubectl create secret tls taz-tls-prod \\"
  echo "     --cert=tls.crt --key=tls.key -n taz-prod"

else  # none
  cat > "${TRAEFIK_CONFIG_PATH}" << HEREDOC
apiVersion: helm.cattle.io/v1
kind: HelmChartConfig
metadata:
  name: traefik
  namespace: kube-system
spec:
  valuesContent: |-
    # The gateway limits widget traffic per visitor: without Local the ServiceLB replaces the visitor address before Traefik sees it.
    service:
      spec:
        externalTrafficPolicy: Local
    additionalArguments:
      - "--log.level=INFO"
      # A widget file of 5 MB on a slow phone needs longer than the 60 s that Traefik gives a whole request.
      - "--entryPoints.web.transport.respondingTimeouts.readTimeout=180s"
    ingressRoute:
      dashboard:
        enabled: false
HEREDOC
  echo "✅ HTTP-only Traefik konfigürasyonu yazıldı."
  echo "⚠️  TLS aktif değil. Prod için önerilmez."
fi

# ── Traefik Restart (config reload için) ─────────────────────
echo ""
echo "🔄 Traefik yeniden başlatılıyor..."
kubectl rollout restart deployment/traefik -n kube-system 2>/dev/null || true
sleep 5

# ── Helm kurulumu (isteğe bağlı) ──────────────────────────────
if ! command -v helm &>/dev/null; then
  echo ""
  echo "🎩 Helm kuruluyor..."
  curl https://raw.githubusercontent.com/helm/helm/main/scripts/get-helm-3 | bash
  echo "✅ Helm $(helm version --short) kuruldu."
fi

# ── Sonuç ────────────────────────────────────────────────────
echo ""
echo "╔══════════════════════════════════════════════════════╗"
echo "║  ✅ VPS Kurulumu Tamamlandı!                        ║"
echo "╚══════════════════════════════════════════════════════╝"
echo ""
echo "Local makinende şunu çalıştır:"
echo ""
echo "  scp root@${VPS_IP}:/etc/rancher/k3s/k3s.yaml ~/.kube/taz-k3s.yaml"
echo "  sed -i '' 's/127.0.0.1/${VPS_IP}/' ~/.kube/taz-k3s.yaml"
echo "  export KUBECONFIG=~/.kube/taz-k3s.yaml"
echo "  kubectl get nodes"
echo ""
echo "Sonraki adım — install.sh'i çalıştır:"
echo ""
echo "  export KUBECONFIG=~/.kube/taz-k3s.yaml"
echo "  export GH_USER=<github-kullanıcısı>  GH_TOKEN=<ghcr-token>"
echo "  bash infra/k8s/scripts/install.sh"
echo ""
if [ "${TLS_MODE}" = "letsencrypt" ]; then
echo "Let's Encrypt notu:"
echo "  • Domain'lerin DNS A kaydı ${VPS_IP}'ye yönlendirilmeli"
echo "  • Traefik sertifikaları ilk istek sırasında otomatik alır"
fi
