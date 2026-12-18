#!/usr/bin/env bash
# One policy and seed, start to finish, on the cluster scripts/cluster-up.sh made: servers, monitoring, the autoscaler,
# then the load client, with the cluster sampled throughout.
# Usage: scripts/run.sh POLICY SEED WORKLOAD_JSON OUT_JSON
#   POLICY is static-N, hpa-SIGNAL, keda-SIGNAL or external-SIGNAL (concurrency, queue, utilization).
#   Environment: STARTUP_S (45), MIN_REPLICAS (2), MAX_REPLICAS (32), DOWN_WINDOW_S (300).
set -euo pipefail
. "$(dirname "$0")/lib.sh"
require_context
cd "$ROOT"

policy="${1:?usage: run.sh POLICY SEED WORKLOAD_JSON OUT_JSON}" seed="${2:?seed}" workload="${3:?workload}" out="${4:?out}"
case "$policy" in
  static-[0-9]*) replicas="${policy#static-}"; signal="" ;;
  hpa-*)         replicas="${MIN_REPLICAS:-2}"; signal="${policy#hpa-}"; scaler=hpa ;;
  keda-*)        replicas="${MIN_REPLICAS:-2}"; signal="${policy#keda-}"; scaler=keda ;;
  external-*)    replicas="${MIN_REPLICAS:-2}"; signal="${policy#external-}"; scaler=external ;;
  *) echo "unknown policy '$policy': use static-N, hpa-SIGNAL, keda-SIGNAL or external-SIGNAL" >&2; exit 1 ;;
esac
# Refuse what the cluster cannot run before anything is deployed: a signal with no manifest (the cluster has no rps
# rule), options or a label (the scripts read none, so the run would carry a label it did not run), a pool that is not a
# number.
if [ -n "$signal" ]; then
  manifests=deploy/$scaler; [ "$scaler" = external ] && manifests=deploy/hpa-external
  if [[ "$signal" == *[:=,]* ]] || [ ! -f "$manifests/$signal.yaml" ]; then
    echo "the cluster cannot run '$policy': it runs ${scaler}-SIGNAL with no options, for a SIGNAL in $manifests/" >&2
    exit 1
  fi
elif [[ ! "$replicas" =~ ^[1-9][0-9]*$ ]]; then
  echo "the cluster cannot run '$policy': a static pool is static-N with N a number of pods" >&2
  exit 1
fi
export STARTUP_S="${STARTUP_S:-45}"

scripts/deploy-servers.sh "$replicas"
scripts/deploy-monitoring.sh
if [ -n "$signal" ]; then
  # Every autoscaler is a Horizontal Pod Autoscaler: the HPA reads a pods metric named for the signal from the
  # adapter, the one KEDA creates reads an external metric from KEDA, and an external- HPA reads the same sum from the
  # adapter.
  if [ "$scaler" = keda ]; then
    scripts/deploy-keda.sh
    scripts/apply-keda.sh "$signal"
    hpa=keda-hpa-sim value='{.status.currentMetrics[0].external.current.averageValue}'
  elif [ "$scaler" = external ]; then
    scripts/apply-external.sh "$signal"
    hpa=sim value='{.status.currentMetrics[0].external.current.averageValue}'
  else
    scripts/apply-hpa.sh "$signal"
    hpa=sim value='{.status.currentMetrics[0].pods.current.averageValue}'
  fi
  # The autoscaler acts on nothing until it can read the signal: wait for that before the first request, so the
  # run measures the autoscaler and not how long the metrics path took to warm up.
  deadline=$((SECONDS + 420))
  until [ -n "$(kubectl -n "$NS" get hpa "$hpa" -o jsonpath="$value" 2>/dev/null)" ]; do
    if [ "$SECONDS" -ge "$deadline" ]; then
      echo "the autoscaler never read the $signal metric:" >&2
      kubectl -n "$NS" describe hpa "$hpa" >&2 || true
      exit 1
    fi
    sleep 5
  done
  echo "the autoscaler ($scaler) reads the $signal metric"
fi
python3 -m inference_autoscaling_bench cluster-run --policy "$policy" --seed "$seed" --workload "$workload" --out "$out"
