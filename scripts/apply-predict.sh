#!/usr/bin/env bash
# Put the predictive autoscaler in front of the model servers: the forecasting controller, the adapter as the external
# metrics API, and an HPA that reads the signal and the forecaster's scaled signal and asks for the larger. Never on a
# cluster with KEDA, which serves the same API.
# Usage: scripts/apply-predict.sh SIGNAL   (concurrency; MIN_REPLICAS 2, MAX_REPLICAS 32, DOWN_WINDOW_S 300 by default)
set -euo pipefail
. "$(dirname "$0")/lib.sh"
require_context
cd "$ROOT"

signal="${1:?usage: apply-predict.sh SIGNAL}"
[ -f "deploy/hpa-predict/$signal.yaml" ] || { echo "no deploy/hpa-predict/$signal.yaml" >&2; exit 1; }
if kubectl get namespace keda >/dev/null 2>&1; then
  echo "KEDA is installed and serves the external metrics API; run a predict- policy on a cluster without it" >&2
  exit 1
fi
scripts/deploy-forecaster.sh
kubectl apply -f deploy/adapter-external.yaml >/dev/null
if ! kubectl wait apiservice/v1beta1.external.metrics.k8s.io --for=condition=Available --timeout=180s >/dev/null; then
  echo "the adapter's external metrics API is not available:" >&2
  kubectl get apiservice v1beta1.external.metrics.k8s.io -o yaml >&2 || true
  exit 1
fi
export MIN_REPLICAS="${MIN_REPLICAS:-2}" MAX_REPLICAS="${MAX_REPLICAS:-32}" DOWN_WINDOW_S="${DOWN_WINDOW_S:-300}"
envsubst '${MIN_REPLICAS} ${MAX_REPLICAS} ${DOWN_WINDOW_S}' < "deploy/hpa-predict/$signal.yaml" | kubectl apply -f - >/dev/null
echo "autoscaler applied: $signal and forecast_$signal, the larger wins, ${MIN_REPLICAS} to ${MAX_REPLICAS} pods, scale-down window ${DOWN_WINDOW_S}s"
