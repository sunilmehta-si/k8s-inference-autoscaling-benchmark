#!/usr/bin/env bash
# (Re)create the forecasting controller a `predict-` policy's HPA reads, from the load client's image (the same package).
# Usage: scripts/deploy-forecaster.sh   (HORIZON_S: seconds ahead, the pod startup STARTUP_S by default, 45)
set -euo pipefail
. "$(dirname "$0")/lib.sh"
require_context
cd "$ROOT"

export IMAGE="${IMAGE:-iab-client:dev}"
export HORIZON_S="${HORIZON_S:-${STARTUP_S:-45}}"
# A fresh controller each run: its forecaster must not carry the previous run's rate.
kubectl -n "$NS" delete deployment forecaster --ignore-not-found --wait=true >/dev/null 2>&1 || true
envsubst '${IMAGE} ${HORIZON_S}' < deploy/forecaster.yaml | kubectl apply -f - >/dev/null
if ! kubectl -n "$NS" rollout status deployment/forecaster --timeout=180s >/dev/null; then
  echo "the forecaster did not become ready:" >&2
  kubectl -n "$NS" describe deployment/forecaster | tail -20 >&2 || true
  kubectl -n "$NS" logs deployment/forecaster --tail=40 >&2 || true
  exit 1
fi
echo "forecaster ready: the arrival rate ${HORIZON_S}s ahead, published for the HPA"
