# Methodology

This benchmark is a model, so the first job of this page is to say what the model is, what it leaves out, and what
that means for how far the results can be trusted.

## The model

**Pods.** A pod serves up to 8 requests at once, the way a vLLM server batches. A request's time depends on its size
and on how many requests share the pod when it starts:

```
prefill  = prompt_tokens / 4000 per second        x (1 + 0.5 x (others on the pod) / 8)
per token = 0.020 s                                x (1 + 0.6 x (others on the pod) / 8)
first token (TTFT) = wait + prefill + one token
last token         = wait + prefill + output_tokens x per token
```

**One queue.** Requests wait in one shared queue and start on the ready pod with the most free slots. This stands in
for a perfect router, so a difference between two runs is the autoscaler's and not the router's. The sibling
[routing benchmark](https://github.com/sunilmehta-si/k8s-inference-routing-benchmark) measures routing.

**Pod lifecycle.** A new pod costs from the moment it is created and serves nothing until `startup` has passed (45 s
unless a spec says otherwise: scheduling, pulling the image, loading the model). Scaling down removes pods that are
still starting first, then the ready pods holding the fewest requests. A removed pod takes no new requests, finishes
the ones it has, and stops costing when it is empty. Nothing is dropped.

**The controller.** Every 15 s, the HPA default, the autoscaler sees the pods and the queue and may change the
count, between 2 and 32 pods unless a spec sets its own fewest. `hpa-*` policies follow the Kubernetes
HorizontalPodAutoscaler's algorithm for a per-pod metric, step by step (see `inference_autoscaling_bench/policies.py`):

1. ratio = (metric summed over the ready pods / ready pods) / target. Within 10% of 1, change nothing.
2. If the ratio is above 1 and some pods are still starting, recompute it counting those pods as using none of the
   metric. If that lands within 10% of 1 or on the other side of 1, change nothing; otherwise it sets the count.
   This is what the controller does with pods in phase Pending. A pod that is running but not yet Ready and has a
   sample of the metric is averaged in from step 1, because the controller checks readiness for CPU only
   (`groupPods` in `pkg/controller/podautoscaler/replica_calculator.go`); one with no sample yet counts as using the
   target on a scale-down and nothing on a scale-up. The model treats starting pods as Pending unless a spec says
   `starting=running`.
3. desired = ceil(ratio x pods counted), kept between the fewest and the most pods.
4. Scaling down follows the highest recommendation of the last 300 s; scaling up follows the latest.
5. Scaling up is limited to the larger of +4 pods and doubling per sync.

The four signals are the metric in step 1: busy slots over slots (`utilization`, what GPU utilization stands in for),
requests in the system (`concurrency`), requests waiting (`queue`) and requests arriving per second over the last
30 s (`rps`).

**Workload.** [burst](../workloads/burst.json) is 30 minutes of arrivals drawn as a non-homogeneous Poisson process
from a rate schedule, with log-normal prompt and output lengths: a baseline of 3 requests per second, a ramp to 20
that lasts 4 minutes, a 10-minute quiet spell, a spike to 40 for 20 seconds that arrives after the autoscaler has
relaxed, and a second ramp. Each run uses its own seed; every policy in a run replays the same trace.

**Metrics.** Goodput is the share of requests whose first token arrives within 2 s. A 10-second window is unhealthy
when the p95 of the requests that arrived in it misses that objective. Cost is replica-seconds. A flap is a
scale-up within 120 s of a scale-down.

## What was decided before the results, and what changed after

Chosen before any run was compared, and not tuned afterwards: the pod model above, the 2 s objective, the targets of
the four signals (utilization 0.6, concurrency 6, queue 1, requests per second 1.4), the 24-pod static pool (the peak of
40 requests per second at about 1.9 requests per second per pod, plus headroom), and the 2 to 32 bounds.

Changed after a first look: the workload was first 10 minutes long. A 10-minute trace cannot show scale-down against
a 300 s window, because the pods the burst created are still there when it ends, so every policy cost almost the same
as the static pool. It is 30 minutes now, with the spike placed after the autoscaler has relaxed. That is a change to
the workload, not to any policy, and the first trace's numbers are not reported.

The signals were each run at one pre-chosen target, so [the signals dataset](../results/signals/README.md) ranks
those four settings, not the four signals in general. [The targets dataset](../results/targets/README.md) shows how
far one signal moves when its target does.

The KEDA comparison was predicted before it ran: [results/keda/model](../results/keda/model/README.md) was committed
while the first cluster dispatch was running. Changed after a first look: that dispatch put KEDA ahead on utilization on
every seed, and the README briefly said the metrics path made the difference. A second dispatch of the same seeds
reversed it, and the claim was withdrawn. Since then a difference on the cluster is claimed only when it holds over
more than one dispatch: three seeds on one dispatch share the same runners and hour, and utilization's goodput moved by
up to 7.9 points between two dispatches of the same seed.

The predictive policy was specified before any run of it was compared. `predict-SIGNAL` is the HPA on that signal with a
forecast beside it: Holt's linear trend method on the arrival rate the autoscaler is shown at each sync (`alpha` 0.5,
`beta` 0.3), looking one pod startup ahead (45 s), the signal's metric scaled by the rate's forecast growth, and never
fewer pods than the HPA asks for (`floor=hpa`), through the HPA's bounds, windows and scale-up limit. Those defaults
were not tuned. Its dataset, [results/predictive](../results/predictive), was fixed at the same time: the burst
workload and the four ramps, eight runs each, with `static-24`, `hpa-concurrency`, `predict-concurrency`, `hpa-rps`,
`predict-rps`, `warm-12` (`hpa-concurrency` keeping at least 12 pods, the warm pool that was the cheapest lever),
`cluster-like` (`hpa-concurrency` with a queue per pod and the sampled pipeline, `scrape=15`) and
`predict-cluster-like` (the same for `predict-concurrency`). A difference is claimed only when it held in all eight
runs, and win counts are given where it did not.

The predictive HPA's cluster check was fixed before its first cluster run. On the cluster `predict-SIGNAL` is a
forecasting controller beside the real HPA: the controller publishes the signal's sum scaled by the forecast growth,
and the HPA reads it as a second metric and asks for the larger, with the model's defaults (no option was tried on the
cluster first). The model's prediction with the cluster's settings, including the forecast's own scrape (`hop=15`), was
committed as [results/predictive-cluster/model](../results/predictive-cluster/model) before any dispatch. The runs:
`hpa-concurrency` and `predict-concurrency` on the 300 s ramp, where the model says the forecast helps in every run,
and on the 120 s ramp, where it says the hop takes the gain away, seeds 1 to 3, two dispatches of each. The forecast is
said to help on the cluster only if `predict-concurrency` serves more requests in time than `hpa-concurrency` on every
seed of both dispatches; otherwise the result is reported as not separable from the run-to-run spread, with the
numbers.

It ran as fixed, with nothing changed after a first look: four dispatches, all twelve runs on each ramp completed, no
run repeated or dropped. The rule (`compare.verdict`, `iab verdict`) said the forecast helps on the 300 s ramp and does
not separate on the 120 s ramp, as the model with the hop had predicted for both. Two things came out that were not
asked in advance and are reported as found, not claimed as tested: the 95th-percentile TTFT was lower on every seed
of both dispatches on both ramps, and the forecaster saw the rate 7 to 15 s late through Prometheus.

Found afterwards, on 1 January 2027: the forecaster those runs used often measured the rate over 45 s instead of 30
([why](cluster.md#the-forecast-beside-the-hpa)). It is fixed; the committed runs are kept as they were measured.
The same four dispatches were run again with the fixed forecaster, under the same rule. It does not say that the
forecast helps: on the 300 s ramp `predict-concurrency` was ahead on 2 of 3 seeds and then on 3 of 3, on the 120 s ramp on
2 and then on none. The 95th-percentile TTFT was again lower on every seed of every dispatch
([numbers](../README.md#the-forecast-on-the-cluster)).

## What it cannot tell you

- **Absolute numbers belong to the model.** A p95 of 47 s is what this pod model, this trace and this controller give;
  your pods, models and traffic will differ. The comparisons, and the way each one moves when a setting changes, are
  the result.
- **Slowdowns are measured at the start of a request.** A real batch changes as requests arrive and leave. The error
  is the same for every policy.
- **There is no router, prefix cache or network, and by default no metrics delay.** The autoscaler sees the exact
  state at each sync unless a spec sets `lag` (one fixed age) or `scrape` (each pod scraped at its own offset, a rule
  evaluated at its own offset, the autoscaler reading the latest evaluation). A real metrics pipeline adds a scrape
  interval and usually more, which makes every policy in the seven datasets look better than it would be; on the
  cluster, `lag=30` with a queue per pod brings the HPA policies' goodput within 3.2 points of the real thing, and
  `scrape=15` places the ramps' utilization flip where the cluster does (the README's cluster stage).
- **There is no Knative, and the predictive policy is one simple forecaster in the model.** Knative is a different
  controller around the same signals. KEDA is modelled as the HPA it creates, reading the sum over the pods as an
  external metric (`keda-SIGNAL`), and run on the cluster beside the HPA; KEDA's own polling and activation are not
  modelled, since with at least two pods it never scales from zero. `predict-SIGNAL` forecasts with Holt's linear trend
  method at its pre-chosen weights; a seasonal or learned forecaster, or a schedule known in advance, could do better
  on traffic that repeats. On the cluster it runs as a controller beside the HPA for requests in the system only;
  its horizon is the pod startup, as in the model, and does not add the forecaster's own delay in seeing the rate.
- **One workload.** A different trace changes the numbers, and a gentler ramp changes the conclusions.

The cluster stage ([docs/cluster.md](cluster.md)) runs the same policies with the real Kubernetes controller, Prometheus
and KEDA in front of simulated pods; the comparisons there are measured, the datasets above are the model.
