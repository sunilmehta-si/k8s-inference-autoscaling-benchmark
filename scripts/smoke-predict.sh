#!/usr/bin/env bash
# Check the predictive path end to end with no load: the forecaster runs and Prometheus scrapes it, the adapter serves
# its forecast through the external metrics API, and the HPA reads the signal and the forecast. Run after
# scripts/smoke.sh, on a cluster without KEDA and with the load client's image loaded (scripts/build-client.sh); it
# replaces the smoke test's HPA with the predictive one.
set -euo pipefail
. "$(dirname "$0")/lib.sh"
require_context
cd "$ROOT"

wait_for() {  # wait_for DESCRIPTION SECONDS COMMAND...
  local what="$1" limit="$2"; shift 2
  local deadline=$((SECONDS + limit))
  until "$@"; do
    if [ "$SECONDS" -ge "$deadline" ]; then echo "timed out waiting for $what" >&2; return 1; fi
    sleep 5
  done
  echo "ok: $what"
}
prometheus_has_looks() {
  local path="/api/v1/namespaces/$MONITORING_NS/services/prometheus:9090/proxy/api/v1/query?query=iab_forecast_looks_total"
  kubectl get --raw "$path" 2>/dev/null \
    | python3 -c 'import sys,json; r=json.load(sys.stdin)["data"]["result"]; assert r and float(r[0]["value"][1]) > 0' 2>/dev/null
}
api_serves_the_forecast() {
  kubectl get --raw "/apis/external.metrics.k8s.io/v1beta1/namespaces/$NS/forecast_concurrency" 2>/dev/null \
    | python3 -c 'import sys,json; assert json.load(sys.stdin)["items"]' 2>/dev/null
}
hpa_reads_both() {
  [ -n "$(kubectl -n "$NS" get hpa sim -o jsonpath='{.status.currentMetrics[?(@.type=="Pods")].pods.current.averageValue}' 2>/dev/null)" ] &&
    [ -n "$(kubectl -n "$NS" get hpa sim -o jsonpath='{.status.currentMetrics[?(@.type=="External")].external.current.averageValue}' 2>/dev/null)" ]
}

fail() {
  echo "--- diagnostics" >&2
  kubectl -n "$NS" logs deployment/forecaster --tail=40 >&2 || true
  kubectl get apiservice v1beta1.external.metrics.k8s.io -o yaml >&2 || true
  kubectl -n "$MONITORING_NS" logs deployment/prometheus-adapter --tail=40 >&2 || true
  kubectl -n "$NS" describe hpa sim >&2 || true
  exit 1
}
trap fail ERR

scripts/apply-predict.sh concurrency
wait_for "Prometheus scrapes the forecaster's looks" 120 prometheus_has_looks
wait_for "the external metrics API serves forecast_concurrency" 180 api_serves_the_forecast
wait_for "the HPA reads the signal and the forecast" 120 hpa_reads_both
kubectl -n "$NS" get hpa sim
kubectl -n "$NS" logs deployment/forecaster --tail=3
echo "predictive path OK: pods -> Prometheus -> forecaster -> Prometheus -> adapter -> external metrics API -> autoscaler, beside the signal"
