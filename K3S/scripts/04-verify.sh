#!/usr/bin/env bash
set -euo pipefail

kubectl get nodes -o wide
kubectl get pods -A
kubectl get svc -A
kubectl get pvc -A
kubectl get ingress -A

echo "--- failed or pending pods ---"
kubectl get pods -A --field-selector=status.phase!=Running,status.phase!=Succeeded || true

echo "--- deployment readiness ---"
kubectl get deployment -n taz-infra
kubectl get deployment -n taz-prod

echo "Verification tamamlandı. Dış domain, login, webhook ve Chrome/CDP akışları ayrıca gerçek trafikle test edilmelidir."
