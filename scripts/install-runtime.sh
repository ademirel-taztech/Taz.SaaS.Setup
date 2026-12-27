#!/usr/bin/env bash
# Shared runtime selection and staged Kubernetes deployment for 01/02/03.
select_runtime() {
  local choice="${2:-${INSTALL_MODE:-}}"
  if [ -z "$choice" ]; then
    printf 'Kurulum modu seçin:\n  1) Docker\n  2) Podman\n  3) K3S\n  4) K8S\n'
    read -rp "Seçim [1/2/3/4]: " choice
  fi
  case "$choice" in
    1|docker) ENGINE=docker; COMPOSE=(docker compose) ;;
    2|podman) ENGINE=podman; COMPOSE=(podman-compose) ;;
    3|k3s) ENGINE=k3s ;;
    4|k8s) ENGINE=k8s ;;
    *) echo "Geçersiz kurulum modu: $choice" >&2; exit 1 ;;
  esac
  command -v python3 >/dev/null || { echo "python3 gerekli (env yapılandırması için)" >&2; exit 1; }
  if [ "$ENGINE" = docker ] || [ "$ENGINE" = podman ]; then
    command -v "$ENGINE" >/dev/null
    command -v "${COMPOSE[0]}" >/dev/null
  else
    command -v kubectl >/dev/null
    kubectl cluster-info >/dev/null
    echo "Kubernetes context: $(kubectl config current-context)"
  fi
  if [ "${ACTION:-}" = up ] || [ "${ACTION:-}" = check ]; then
    configure_env auto
  fi
}

# İlk kurulumda .env dosyalarını sorularla üretir; sonraki çalıştırmalarda yalnızca eksikleri sorar.
# reconfigure: tüm soruları yeniden sorar (Enter = mevcut değer korunur).
configure_env() {
  python3 scripts/configure-env.py "$PWD" "$ENGINE" --mode "${1:-auto}"
}

# .NET 8+ image'ları root olmayan "app" kullanıcısıyla (uid 1654) çalışır; host'taki
# .data dizinlerine yazabilmesi gerekir. Root ise sahipliği verilir, değilse (ör. macOS
# Docker Desktop) dizin herkese yazılabilir yapılır.
prepare_host_dirs() {
  local dir
  for dir in .data/vault .data/toolregistry-keys; do
    mkdir -p "$dir"
    if chown -R 1654:1654 "$dir" 2>/dev/null; then
      chmod -R u+rwX,go-rwx "$dir"
    else
      chmod -R a+rwX "$dir"
    fi
  done
}

# Eski kurulumlarda vault.db "vault-data" PVC'sindeydi. .data/vault'ta veritabanı yoksa
# ve PVC varsa içerik bir kez buraya kopyalanır; PVC yedek olarak bırakılır.
migrate_vault_pvc() {
  local namespace=taz-infra pod=vault-pvc-migrate waited=0
  [ -e .data/vault/vault.db ] && return 0
  kubectl get pvc vault-data -n "$namespace" >/dev/null 2>&1 || return 0
  echo "Vault verisi vault-data PVC'sinden .data/vault dizinine taşınıyor..."
  if kubectl get deployment/vault -n "$namespace" >/dev/null 2>&1; then
    kubectl scale deployment/vault -n "$namespace" --replicas=0 >/dev/null
  fi
  while [ -n "$(kubectl get pods -n "$namespace" -l app=vault -o name)" ]; do
    [ "$waited" -lt 180 ] || { echo "Vault pod'u 180s içinde durmadı; taşıma yapılmadı." >&2; exit 1; }
    sleep 3; waited=$((waited + 3))
  done
  kubectl delete pod "$pod" -n "$namespace" --ignore-not-found >/dev/null
  kubectl run "$pod" -n "$namespace" --image=busybox:1.36 --restart=Never --overrides='{
    "spec": {
      "volumes": [{"name": "data", "persistentVolumeClaim": {"claimName": "vault-data"}}],
      "containers": [{"name": "copy", "image": "busybox:1.36", "command": ["sleep", "600"],
                      "volumeMounts": [{"name": "data", "mountPath": "/data", "readOnly": true}]}]
    }}' >/dev/null
  kubectl wait --for=condition=Ready "pod/$pod" -n "$namespace" --timeout=300s >/dev/null
  mkdir -p .data/vault
  kubectl exec -n "$namespace" "$pod" -- tar -C /data -cf - . | tar -C .data/vault -xf -
  kubectl delete pod "$pod" -n "$namespace" --wait=false >/dev/null
  if [ -e .data/vault/vault.db ]; then
    echo "Vault verisi taşındı (.data/vault/vault.db). vault-data PVC'si yedek olarak duruyor."
  else
    echo "vault-data PVC'sinde vault.db yoktu; Vault yeni veritabanı oluşturacak."
  fi
}

# Servislerin yüklediği model paketleri (Taz.SaaS.Backend/models ile aynı yerleşim).
REQUIRED_MODELS=(models/guardrail/layer1-injection/v1 models/guardrail/layer1-toxicity/v1
                 models/embedding/guardrail-topic-v1/v1 models/embedding/v2 models/slm/v2
                 models/whisper-small models/piper)

# Servis migration'larının ihtiyaç duyduğu PostgreSQL eklentilerini (pgvector vb.) önceden
# doğrular; uygulama kullanıcısı oluşturamıyorsa düzeltme komutunu basıp durur.
check_postgres() {
  python3 scripts/check-postgres.py "$PWD" "$ENGINE"
}

check_models() {
  local dir
  for dir in "${REQUIRED_MODELS[@]}"; do
    [ -d "$dir" ] && [ -n "$(ls -A "$dir" 2>/dev/null)" ] || echo "UYARI: $dir boş/eksik — ilgili servis model yükleyemez"
  done
}

# models/ ve .data/ bu host'ta; hostPath kullanan pod'lar (nodeSelector taz.saas/host-data)
# yalnızca bu host'un node'una yerleşir. Node: TAZ_DATA_NODE, yoksa tek node, yoksa bu
# host'un adı/IP'si ile eşleşen node.
label_data_node() {
  local node="${TAZ_DATA_NODE:-}" nodes local_ids name addresses id
  if [ -z "$node" ]; then
    nodes="$(kubectl get nodes -o jsonpath='{range .items[*]}{.metadata.name}{" "}{range .status.addresses[*]}{.address}{" "}{end}{"\n"}{end}')"
    if [ "$(printf '%s\n' "$nodes" | grep -c .)" = 1 ]; then
      node="${nodes%% *}"
    else
      local_ids=" $(hostname) $(hostname -s 2>/dev/null) $(hostname -I 2>/dev/null) "
      while read -r name addresses; do
        [ -n "$name" ] || continue
        for id in $name $addresses; do
          case "$local_ids" in *" $id "*) node="$name"; break 2 ;; esac
        done
      done <<< "$nodes"
    fi
  fi
  if [ -z "$node" ]; then
    echo "Bu host'un hangi Kubernetes node'u olduğu bulunamadı; TAZ_DATA_NODE=<node-adı> verin." >&2
    echo "models/ ve .data/ dizinleri o node'da, bu Setup dizininde bulunmalı." >&2
    exit 1
  fi
  kubectl label nodes -l taz.saas/host-data=true taz.saas/host-data- >/dev/null
  kubectl label node "$node" taz.saas/host-data=true --overwrite >/dev/null
  echo "models/ ve .data/ için node: $node"
}

base_domain() {
  sed -n 's/^TAZ_BASE_DOMAIN=//p' .env 2>/dev/null | tail -1
}

# letsencrypt: public domain, Traefik ACME ile sertifika alır.
# selfsigned: /etc/hosts ile çözülen yerel domain (*.local.*, .lan, .test, .internal);
#   .data/tls altında yerel bir CA ve *.<domain> sertifikası üretilir.
# Otomatik seçimi TAZ_TLS_MODE=letsencrypt|selfsigned ile ezebilirsiniz.
tls_mode() {
  if [ -n "${TAZ_TLS_MODE:-}" ]; then echo "$TAZ_TLS_MODE"; return; fi
  case "$(base_domain)" in
    ""|*.local|*.local.*|*.lan|*.test|*.internal|*.localhost) echo selfsigned ;;
    *) echo letsencrypt ;;
  esac
}

# Ingress katmanı Traefik'e (traefik.io/v1alpha1 Middleware CRD'si) bağlı.
# Cluster'da yoksa Helm ile kurulur; varsa dokunulmaz.
# Tek node VPS varsayımı: Traefik 80/443'ü hostPort ile dinler (LoadBalancer gerekmez).
# Chart sürümü sabit: değer şeması sürümler arasında değişiyor (ör. service.type → service.spec.type).
TRAEFIK_CHART_VERSION=43.1.0
ensure_traefik() {
  # CRD'ler tek başına Traefik'in çalıştığını göstermez: k3s'in kendi Traefik'i kapatılınca
  # (config.yaml: disable: traefik) CRD'ler kalır ama 80/443'ü dinleyen pod kalmaz.
  if kubectl get deployment -A -l app.kubernetes.io/name=traefik -o name 2>/dev/null | grep -q . \
     && kubectl get crd middlewares.traefik.io >/dev/null 2>&1; then
    return 0
  fi
  if ! command -v helm >/dev/null; then
    curl -fsSL https://raw.githubusercontent.com/helm/helm/main/scripts/get-helm-3 | bash
  fi
  # Helm kubectl'in bağlantısını bilmez (k3s'te kubectl /etc/rancher/k3s/k3s.yaml okur,
  # KUBECONFIG boş kalır ve helm localhost:8080'e gider). kubectl'in kullandığı
  # kubeconfig'i özel bir geçici dosyaya yazıp helm'e onu veriyoruz.
  local kubeconfig
  kubeconfig="$(umask 077; mktemp)"
  kubectl config view --raw --minify > "$kubeconfig"
  taz_helm() { helm --kubeconfig "$kubeconfig" "$@"; }
  if kubectl get deployment traefik -n kube-system >/dev/null 2>&1 \
     && ! taz_helm status traefik -n kube-system >/dev/null 2>&1; then
    rm -f "$kubeconfig"
    echo "kube-system'de eski bir Traefik var ama traefik.io CRD'leri yok; k3s'i güncelleyin." >&2
    exit 1
  fi
  echo "Traefik bulunamadı; Helm ile kuruluyor..."
  local args=(
    --set service.spec.type=ClusterIP
    --set ports.web.hostPort=80
    --set ports.websecure.hostPort=443
    --set ingressClass.isDefaultClass=true
    --set "additionalArguments[0]=--entryPoints.web.http.redirections.entryPoint.to=websecure"
    --set "additionalArguments[1]=--entryPoints.web.http.redirections.entryPoint.scheme=https"
    # Yavaş bir telefondan 5 MB widget dosyası, Traefik'in tüm istek için tanıdığı 60 sn'ye sığmaz.
    --set "additionalArguments[2]=--entryPoints.websecure.transport.respondingTimeouts.readTimeout=180s"
  )
  if [ "$(tls_mode)" = letsencrypt ]; then
    # E-posta: TAZ_SETUP_ACME_EMAIL ya da soru (varsayılan admin@<TAZ_BASE_DOMAIN>).
    local domain email
    domain="$(base_domain)"
    email="${TAZ_SETUP_ACME_EMAIL:-}"
    if [ -z "$email" ]; then
      read -rp "Let's Encrypt e-postası [admin@${domain}]: " email
      email="${email:-admin@${domain}}"
    fi
    args+=(
      --set persistence.enabled=true
      --set persistence.size=128Mi
      --set "additionalArguments[3]=--certificatesresolvers.letsencrypt.acme.email=${email}"
      --set "additionalArguments[4]=--certificatesresolvers.letsencrypt.acme.storage=/data/acme.json"
      --set "additionalArguments[5]=--certificatesresolvers.letsencrypt.acme.tlschallenge=true"
    )
  fi
  local status=0
  {
    taz_helm repo add traefik https://traefik.github.io/charts >/dev/null 2>&1 || true
    taz_helm repo update traefik >/dev/null \
      && taz_helm upgrade --install traefik traefik/traefik --version "$TRAEFIK_CHART_VERSION" -n kube-system --wait --timeout 10m "${args[@]}"
  } || status=$?
  rm -f "$kubeconfig"
  [ "$status" = 0 ] || exit "$status"
  kubectl wait --for=condition=Established crd/middlewares.traefik.io --timeout=120s
}

# selfsigned modunda: yerel CA (bir kez) + *.<domain> sertifikası, taz-prod ve taz-infra'ya
# "taz-tls" secret'ı olarak yüklenir. Tarayıcı uyarısı istemiyorsanız .data/tls/ca.crt'yi
# kendi bilgisayarınızda güvenilir kök sertifika olarak ekleyin.
ensure_selfsigned_tls() {
  [ "$(tls_mode)" = selfsigned ] || return 0
  local domain dir=.data/tls ns
  domain="$(base_domain)"
  [ -n "$domain" ] || { echo "TAZ_BASE_DOMAIN boş; sertifika üretilemez" >&2; exit 1; }
  command -v openssl >/dev/null || { echo "openssl gerekli (yerel TLS sertifikası için)" >&2; exit 1; }
  ( umask 077; mkdir -p "$dir" )
  if [ ! -s "$dir/ca.crt" ] || [ ! -s "$dir/ca.key" ]; then
    openssl req -x509 -newkey rsa:4096 -nodes -sha256 -days 3650 \
      -keyout "$dir/ca.key" -out "$dir/ca.crt" -subj "/CN=Taz.SaaS Local CA" \
      -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign" 2>/dev/null
    echo "Yerel CA üretildi: $PWD/$dir/ca.crt (tarayıcıda güvenilir yapın)"
  fi
  if [ "$(cat "$dir/domain" 2>/dev/null)" != "$domain" ] || [ ! -s "$dir/tls.crt" ]; then
    openssl req -new -newkey rsa:2048 -nodes -keyout "$dir/tls.key" -out "$dir/tls.csr" \
      -subj "/CN=$domain" 2>/dev/null
    printf 'subjectAltName=DNS:%s,DNS:*.%s\nextendedKeyUsage=serverAuth\n' "$domain" "$domain" > "$dir/tls.ext"
    openssl x509 -req -in "$dir/tls.csr" -CA "$dir/ca.crt" -CAkey "$dir/ca.key" -CAcreateserial \
      -days 825 -sha256 -extfile "$dir/tls.ext" -out "$dir/tls.crt" 2>/dev/null
    echo "$domain" > "$dir/domain"
    echo "*.$domain için sertifika üretildi."
  fi
  for ns in taz-prod taz-infra; do
    kubectl create namespace "$ns" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
    kubectl create secret tls taz-tls -n "$ns" --cert="$dir/tls.crt" --key="$dir/tls.key" \
      --dry-run=client -o yaml | kubectl apply -f - >/dev/null
  done
  # Frontend pod'ları (Next.js server-side fetch) yerel CA'ya güvensin: NODE_EXTRA_CA_CERTS.
  kubectl create configmap taz-local-ca -n taz-prod --from-file=ca.crt="$dir/ca.crt" \
    --dry-run=client -o yaml | kubectl apply -f - >/dev/null
}

# selfsigned modunda domain /etc/hosts'ta yaşar; pod'lar onu göremez. CoreDNS'e
# <domain> ve *.<domain> → ingress node IP'si (Traefik 443 → gateway:5000 vb.) eklenir.
# k3s: coredns-custom ConfigMap'i (k3s Corefile'ı ezmesin diye); diğerleri: Corefile.
ensure_local_dns() {
  [ "$(tls_mode)" = selfsigned ] || return 0
  local domain ip corefile patch
  domain="$(base_domain)"
  ip="$(kubectl get pod -n kube-system -l app.kubernetes.io/name=traefik \
        -o jsonpath='{.items[0].status.hostIP}' 2>/dev/null || true)"
  [ -n "$ip" ] || ip="$(kubectl get nodes \
        -o jsonpath='{.items[0].status.addresses[?(@.type=="InternalIP")].address}')"
  corefile="$(kubectl get configmap coredns -n kube-system -o jsonpath='{.data.Corefile}')"
  if grep -q 'import /etc/coredns/custom/\*\.server' <<<"$corefile"; then
    kubectl get configmap coredns-custom -n kube-system >/dev/null 2>&1 \
      || kubectl create configmap coredns-custom -n kube-system >/dev/null
    patch="$(python3 scripts/k8s-stage.py dns-patch custom "$domain" "$ip")"
    kubectl patch configmap coredns-custom -n kube-system --type merge -p "$patch" >/dev/null
  else
    patch="$(python3 scripts/k8s-stage.py dns-patch corefile "$domain" "$ip" <<<"$corefile")"
    kubectl patch configmap coredns -n kube-system --type merge -p "$patch" >/dev/null
  fi
  kubectl rollout restart deployment/coredns -n kube-system >/dev/null
  kubectl rollout status deployment/coredns -n kube-system --timeout=120s
  echo "CoreDNS: $domain ve *.$domain → $ip"
}

# Gateway, ziyaretçi adresini yalnızca Traefik'in yazdığı X-Forwarded-For'dan alır. Traefik Service'i LoadBalancer/NodePort ise
# (k3s ServiceLB) `externalTrafficPolicy: Local` olmadan kaynak adres node adresine çevrilir ve herkes tek limiter kovasına düşer
# (sahte X-Forwarded-For yine de güvenilmez: fail safe). Local ise Traefik podu olmayan node'larda trafiği düşürür ve k3s'te Service'i
# HelmChart yönettiği için yama bir reconcile ile geri alınabilir; Service paylaşılan cluster durumu olduğundan setup.sh onu KENDİLİĞİNDEN
# DEĞİŞTİRMEZ: yama yalnızca TAZ_SET_TRAEFIK_EXTERNAL_TRAFFIC_POLICY=1|auto ile (ortam değişkeni veya overlays/<env>/.env.setup) uygulanır.
# Karar ve rapor scripts/traefik-client-ip.py'de (çıkış 10 = yama uygula). $1 = up|check (check hiçbir şey değiştirmez).
ensure_client_ip_preserved() {
  local mode="${1:-up}" environment="${environment:-${DEPLOY_ENV:-prod}}" dir type status=0
  dir="$(umask 077; mktemp -d)"
  kubectl get service traefik -n kube-system -o json > "$dir/service.json" 2>/dev/null || echo '{}' > "$dir/service.json"
  kubectl get nodes -o json > "$dir/nodes.json" 2>/dev/null || echo '{}' > "$dir/nodes.json"
  type="$(kubectl get service traefik -n kube-system -o jsonpath='{.spec.type}' 2>/dev/null || true)"
  python3 scripts/traefik-client-ip.py --service "$dir/service.json" --nodes "$dir/nodes.json" --engine "$ENGINE" \
    --setup-file "K8S/overlays/$environment/.env.setup" || status=$?
  rm -rf "$dir"
  case "$type" in
    LoadBalancer|NodePort)
      if [ "$status" = 10 ] && [ "$mode" = up ]; then
        kubectl patch service traefik -n kube-system --type merge -p '{"spec":{"externalTrafficPolicy":"Local"}}' >/dev/null
        echo "Traefik Service externalTrafficPolicy → Local uygulandı (ziyaretçi IP'si korunur)."
      elif [ "$status" = 10 ]; then
        echo "  (check: yama uygulanmadı; up uygulayacak)"
      fi
      ;;
  esac
  case "$status" in 0|10) ;; *) exit "$status" ;; esac
}

# Gateway:TrustedProxyNetworks ve Content:TrustedGatewayNetworks değerlerini canlı cluster'ın pod ağından türetir
# (scripts/derive-network-config.py) ve .env.network dosyasına yazar. Türetilemezse veya Traefik sahte
# X-Forwarded-For'a güveniyorsa açıklayıcı hata ile durur. $3 = --check-only (dosya yazmaz).
derive_network_config() {
  local environment="$1" output="${2:-.env.network}" dir status=0
  dir="$(umask 077; mktemp -d)"
  kubectl get nodes -o json > "$dir/nodes.json"
  kubectl get pods -n kube-system -o json > "$dir/pods.json"
  kubectl get deployment,daemonset -n kube-system -l app.kubernetes.io/name=traefik -o json > "$dir/traefik.json"
  kubectl get deployment,daemonset -n kube-system -o json > "$dir/workloads.json"
  echo "Güvenilir ağlar (pod CIDR) türetiliyor..."
  python3 scripts/derive-network-config.py --env "$environment" --nodes "$dir/nodes.json" \
    --kube-system-pods "$dir/pods.json" --traefik "$dir/traefik.json" \
    --kube-system-workloads "$dir/workloads.json" \
    --setup-file "K8S/overlays/$environment/.env.setup" --output "$output" ${3:+"$3"} || status=$?
  rm -rf "$dir"
  [ "$status" = 0 ] || exit "$status"
}

# Bir workload Ready olmazsa neden aranacağını söyler ve kurulumu durdurur.
rollout_failure_hint() {
  local namespace="$1" workload="$2"
  echo "HATA: $workload $namespace içinde hazır olmadı." >&2
  kubectl get pods -n "$namespace" -o wide 2>&1 | grep -v ' Running ' >&2 || true
  case "$workload" in
    statefulset/redis)
      echo "  Redis podu ClamAV'yi de taşır; imza indirilemiyorsa (database.clamav.net'e HTTPS çıkışı gerekir) pod hazır olmaz:" >&2
      echo "  kubectl -n $namespace logs redis-0 -c clamav --tail=50" >&2 ;;
  esac
  echo "  ImagePullBackOff görüyorsanız: image'lar ghcr.io/ademirel-taztech/<ad>:latest olarak GHCR'a push edilmiş" >&2
  echo "  ve ghcr-registry secret'ı geçerli olmalı (GH_USER/GH_TOKEN ile setup.sh'ı tekrar çalıştırın)." >&2
  exit 1
}

# ./setup.sh check <k3s|k8s>: `up`'ın cluster'ı değiştirmeden önce yaptığı her şeyi çalıştırır (env dosyaları, ağ türetme,
# Traefik güvenlik kontrolü, birleşik config + zorunlu anahtar ve secret preflight'ı) ama cluster'a hiçbir şey uygulamaz.
# Gizli dosyalar özel bir geçici dizinde birleştirilir ve çıkışta silinir.
readiness_check() {
  local environment="${DEPLOY_ENV:-prod}" tmp file
  case "$environment" in dev|prod) ;; *) echo "DEPLOY_ENV dev veya prod olmalı" >&2; exit 1 ;; esac
  case "$ENGINE" in k3s|k8s) ;; *) echo "check yalnızca k3s/k8s için" >&2; exit 1 ;; esac
  tmp="$(umask 077; mktemp -d)"
  # shellcheck disable=SC2064
  trap "rm -rf '$tmp'" EXIT
  mkdir -p "$tmp/K8S/overlays/$environment"
  for file in .env .env.infra .env.services .env.web .env.vault.sync; do
    [ -f "$file" ] || { echo "Eksik dosya: $PWD/$file" >&2; exit 1; }
    cp "$file" "$tmp/$file"
  done
  cp "K8S/overlays/$environment/.env.config" "K8S/overlays/$environment/.env.setup" "$tmp/K8S/overlays/$environment/"
  ensure_client_ip_preserved check
  derive_network_config "$environment" "$tmp/.env.network"
  python3 scripts/prepare-k8s-env.py "$tmp" "$environment"
  python3 scripts/preflight-k8s-config.py --overlay "$tmp/K8S/overlays/$environment" --mode deploy \
    --vault-template env-templates/env.vault.sync.template --vault-sync-file "$tmp/.env.vault.sync"
  echo "check başarılı: cluster'a hiçbir şey uygulanmadı."
}

# StatefulSet controller'ı Ready olmayan bir pod'u yeni revizyonla değiştirmez
# (OrderedReady/RollingUpdate): eski şablonla crash-loop'taki pod (ör. 1 sn probe
# timeout'lu rabbitmq-0) sonsuza dek eski revizyonda kalır, rollout status takılır.
# Restart sonrası Ready olmayan StatefulSet pod'ları silinir; yeni şablonla yeniden açılır.
# Model servisleri (yüzlerce MB model yükler) dakikalarca açılabilir ve hiçbir servis
# açılmak için onları beklemez: kurulumu durdurmazlar. Başlatılırlar, beklenmezler;
# durumları stage sonunda raporlanır. Liste TAZ_MODEL_WORKLOADS ile değiştirilebilir.
MODEL_WORKLOADS="${TAZ_MODEL_WORKLOADS:-deployment/embedding deployment/slm deployment/guardrail deployment/speech}"

is_model_workload() {
  case " $MODEL_WORKLOADS " in *" $1 "*) return 0 ;; esac
  return 1
}

report_model_workloads() {
  local entry namespace workload ready pending=0
  for entry in "$@"; do
    namespace="${entry%% *}"; workload="${entry#* }"
    ready="$(kubectl get "$workload" -n "$namespace" -o jsonpath='{.status.readyReplicas}' 2>/dev/null || true)"
    if [ "${ready:-0}" -ge 1 ] 2>/dev/null; then
      echo "Model servisi hazır: $workload"
    else
      echo "UYARI: $workload henüz hazır değil (model yükleniyor olabilir); kurulum devam ediyor."
      echo "  Durum: kubectl -n $namespace get pods -l app=${workload#*/}"
      echo "  Log:   kubectl -n $namespace logs $workload --tail=40"
      pending=1
    fi
  done
  [ "$pending" = 0 ] || echo "Hazır olmayan model servisleri yalnızca kendi özelliklerini etkiler (ör. guardrail → içerik güvenlik kontrolü)."
}

restart_workload() {
  local namespace="$1" workload="$2" name replicas i ready
  kubectl rollout restart "$workload" -n "$namespace"
  case "$workload" in
    statefulset/*)
      name="${workload#statefulset/}"
      replicas="$(kubectl get "$workload" -n "$namespace" -o jsonpath='{.spec.replicas}')"
      for ((i = 0; i < ${replicas:-0}; i++)); do
        ready="$(kubectl get pod "$name-$i" -n "$namespace" \
          -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}' 2>/dev/null || true)"
        if [ "$ready" != True ]; then
          kubectl delete pod "$name-$i" -n "$namespace" --ignore-not-found --wait=false
        fi
      done
      ;;
  esac
}

run_kubernetes_stage() {
  local stage="$1"
  local environment="${DEPLOY_ENV:-prod}"
  local overlay="$PWD/K8S/overlays/$environment"
  case "$environment" in dev|prod) ;; *) echo "DEPLOY_ENV dev veya prod olmalı" >&2; exit 1 ;; esac
  case "$ACTION" in up|down|pull|ps|logs) ;; *) echo "Bilinmeyen aksiyon: $ACTION" >&2; exit 1 ;; esac
  if [ "$ACTION" = up ]; then
    ensure_traefik
    ensure_client_ip_preserved
    ensure_selfsigned_tls
    ensure_local_dns
    derive_network_config "$environment"
    DEPLOY_ENV="$environment" bash K3S/scripts/02-sync-env.sh
    label_data_node
    if [ "$stage" = 2 ]; then
      check_postgres
      migrate_vault_pvc
      check_models
    fi
    prepare_host_dirs
  fi

  # Kustomize output contains Secrets. Temporary files are private and removed on exit.
  umask 077
  local stage_dir
  stage_dir="$(mktemp -d)"
  # stage_dir local; EXIT trap fonksiyon dışında çalışır (set -u). Yolu şimdi göm.
  # shellcheck disable=SC2064
  trap "rm -rf '$stage_dir'" EXIT
  kubectl kustomize "$overlay" > "$stage_dir/rendered.yaml"
  python3 scripts/k8s-stage.py localize "$PWD/.env" "$PWD" < "$stage_dir/rendered.yaml" > "$stage_dir/localized.yaml"
  # dm.<domain> (yalnızca GET/HEAD) → host'taki RustFS; adres S3__ENDPOINT'ten.
  python3 scripts/k8s-stage.py storage-endpoint "$PWD/.env.vault.sync" < "$stage_dir/localized.yaml" > "$stage_dir/all.yaml"
  if [ "$(tls_mode)" = selfsigned ]; then
    python3 scripts/k8s-stage.py selfsigned-tls < "$stage_dir/all.yaml" > "$stage_dir/tls.yaml"
    mv "$stage_dir/tls.yaml" "$stage_dir/all.yaml"
  fi
  # Tek node'da yeniden başlatma sırasında her servisin ikinci kopyasına CPU yetmez:
  # önce eski pod kapanır, sonra yenisi açılır (maxSurge 0).
  if [ "$(kubectl get nodes --no-headers 2>/dev/null | wc -l | tr -d ' ')" = 1 ]; then
    python3 scripts/k8s-stage.py single-node < "$stage_dir/all.yaml" > "$stage_dir/single.yaml"
    mv "$stage_dir/single.yaml" "$stage_dir/all.yaml"
  fi
  # Ubuntu 25.04+ AppArmor, k3s container'larının kendine bile sinyal göndermesini engelliyor:
  # çöken .NET servisi SIGABRT ile kapanamıyor, abort() içinde CPU yakarak asılı kalıyor.
  if [ "$ENGINE" = k3s ] && [ "$(cat /proc/sys/kernel/apparmor_restrict_unprivileged_unconfined 2>/dev/null)" = 1 ]; then
    python3 scripts/k8s-stage.py apparmor-unconfined < "$stage_dir/all.yaml" > "$stage_dir/apparmor.yaml"
    mv "$stage_dir/apparmor.yaml" "$stage_dir/all.yaml"
  fi
  python3 scripts/k8s-stage.py "$stage" all < "$stage_dir/all.yaml" > "$stage_dir/stage.yaml"
  python3 scripts/k8s-stage.py "$stage" workloads < "$stage_dir/all.yaml" > "$stage_dir/workloads"
  local namespace workload
  case "$ACTION" in
    up)
      if [ "$stage" = 2 ]; then
        python3 scripts/k8s-stage.py 2 vault < "$stage_dir/all.yaml" > "$stage_dir/vault.yaml"
        kubectl apply -f "$stage_dir/vault.yaml"
        kubectl rollout restart deployment/vault -n taz-infra
        kubectl rollout status deployment/vault -n taz-infra --timeout=600s
        # Eski kurulumlar Vault/Seq/RabbitMQ arayüzlerini ingress ile dışarı açıyordu; kaldır.
        kubectl delete ingress internal-ingress -n taz-infra --ignore-not-found
        kubectl delete middlewares.traefik.io ip-whitelist -n taz-infra --ignore-not-found
      fi
      kubectl apply -f "$stage_dir/stage.yaml"
      while read -r namespace workload; do
        [ "$stage" = 2 ] && [ "$workload" = deployment/vault ] && continue
        restart_workload "$namespace" "$workload"
      done < "$stage_dir/workloads"
      local deferred=()
      while read -r namespace workload; do
        if is_model_workload "$workload"; then
          deferred+=("$namespace $workload")
          continue
        fi
        kubectl rollout status "$workload" -n "$namespace" --timeout="${ROLLOUT_TIMEOUT:-1800s}" \
          || rollout_failure_hint "$namespace" "$workload"
      done < "$stage_dir/workloads"
      report_model_workloads ${deferred[@]+"${deferred[@]}"}
      ;;
    down)
      python3 scripts/k8s-stage.py "$stage" delete < "$stage_dir/all.yaml" > "$stage_dir/delete.yaml"
      kubectl delete --ignore-not-found -f "$stage_dir/delete.yaml"
      ;;
    pull)
      echo "Kubernetes imajları pod başlarken çeker. Yeni tag'i overlay images listesine yazıp up çalıştırın." >&2
      exit 1
      ;;
    ps)
      while read -r namespace workload; do kubectl get "$workload" -n "$namespace" -o wide; done < "$stage_dir/workloads"
      ;;
    logs)
      while read -r namespace workload; do
        kubectl logs "$workload" -n "$namespace" --all-containers --tail=100
      done < "$stage_dir/workloads"
      ;;
  esac
  rm -rf "$stage_dir"
  trap - EXIT
}
