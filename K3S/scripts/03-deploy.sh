#!/usr/bin/env bash
set -euo pipefail
SETUP_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
MODE="${INSTALL_MODE:-k3s}"
case "$MODE" in k3s|k8s|3|4) ;; *) echo "Bu script K3S/K8S içindir." >&2; exit 1 ;; esac
bash "$SETUP_ROOT/01-infra.sh" up "$MODE"
bash "$SETUP_ROOT/02-services.sh" up "$MODE"
bash "$SETUP_ROOT/03-webapps.sh" up "$MODE"
