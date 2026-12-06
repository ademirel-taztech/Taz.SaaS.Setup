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
  if [ "${ACTION:-}" = up ]; then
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

run_kubernetes_stage() {
  local stage="$1"
  local environment="${DEPLOY_ENV:-prod}"
  local overlay="$PWD/K8S/overlays/$environment"
  case "$environment" in dev|prod) ;; *) echo "DEPLOY_ENV dev veya prod olmalı" >&2; exit 1 ;; esac
  case "$ACTION" in up|down|pull|ps|logs) ;; *) echo "Bilinmeyen aksiyon: $ACTION" >&2; exit 1 ;; esac
  if [ "$ACTION" = up ]; then
    DEPLOY_ENV="$environment" bash K3S/scripts/02-sync-env.sh
    label_data_node
    if [ "$stage" = 2 ]; then
      migrate_vault_pvc
      check_models
    fi
    prepare_host_dirs
  fi

  # Kustomize output contains Secrets. Temporary files are private and removed on exit.
  umask 077
  local stage_dir
  stage_dir="$(mktemp -d)"
  trap 'rm -rf "$stage_dir"' EXIT
  kubectl kustomize "$overlay" > "$stage_dir/rendered.yaml"
  python3 scripts/k8s-stage.py localize "$PWD/.env" "$PWD" < "$stage_dir/rendered.yaml" > "$stage_dir/all.yaml"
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
      fi
      kubectl apply -f "$stage_dir/stage.yaml"
      while read -r namespace workload; do
        [ "$stage" = 2 ] && [ "$workload" = deployment/vault ] && continue
        kubectl rollout restart "$workload" -n "$namespace"
      done < "$stage_dir/workloads"
      while read -r namespace workload; do
        kubectl rollout status "$workload" -n "$namespace" --timeout="${ROLLOUT_TIMEOUT:-1200s}"
      done < "$stage_dir/workloads"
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
