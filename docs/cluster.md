# The cluster stage

The simulation compares autoscaling settings on a model. The cluster stage runs the same policies, on the same seeded
traces, on a real Kubernetes control plane, so the model can be checked against something that is not the model.
It runs `static-N`, `hpa-`, `keda-`, `external-` and `predict-` policies, on concurrency, queue or utilization, with no
options or label: the scripts take the target, windows and limits from the manifests and read no option. Of the predictive ones it runs
`predict-concurrency`, `predict-queue` and `predict-utilization`, with the model's defaults (a forecast one pod startup
ahead, alpha 0.5, beta 0.3, never fewer pods than the HPA): the cluster has no request-rate metric to scale on, and
`iab cluster-run` refuses any other before it touches a cluster.

## What runs

```
trace (seed) ──> load client (Job, in the cluster) ──> Service `sim` ──> simulated vLLM pods (Deployment `sim`)
                                                                              │ /metrics
                                  Horizontal Pod Autoscaler <── custom metrics API <── prometheus-adapter <── Prometheus
                                          │ sets replicas                                                  (recording rules)
                                          └──────────────────────────────────────────────> Deployment `sim`
```

**Real:** the API server, the Horizontal Pod Autoscaler controller and its algorithm, kube-proxy balancing connections,
Prometheus scraping every 15 s and evaluating its rules every 15 s, and prometheus-adapter serving the signals through the
custom metrics API. This is the metrics path a production cluster builds, with every hop's delay.

**Simulated:** the model servers. They are the [llm-d inference simulator](https://github.com/llm-d/llm-d-inference-sim)
configured to the simulation's shape (8 requests at once, 4,000 prompt tokens a second, 20 ms a token, slower as a pod
fills) and publishing vLLM's own metrics. A pod is not ready until `STARTUP_S` seconds after it starts, which stands in
for scheduling, pulling an image and loading a model.

Everything is pinned in [`deploy/versions.env`](../deploy/versions.env): images by digest, kind by checksum.

## KEDA, the other path

[KEDA](https://keda.sh) is the other common way to scale on these signals, and a `keda-` policy runs it in the adapter's
place:

```
Prometheus (recording rules) <── KEDA operator: sum(iab_SIGNAL{namespace="iab"})
                                       │ external metrics API
                Horizontal Pod Autoscaler keda-hpa-sim ──> Deployment `sim`
```

Each signal has a ScaledObject in [`deploy/keda/`](../deploy/keda) beside its HPA in [`deploy/hpa/`](../deploy/hpa): the
same recorded series, target, bounds and scale-down window, which a test holds together. KEDA is installed from its
release manifest, checked by checksum, with its images swapped for pinned digests
([`scripts/deploy-keda.sh`](../scripts/deploy-keda.sh)). KEDA 2.21 is tested upstream on Kubernetes 1.34 to 1.36; the node
image is 1.37, and the cluster workflow's `keda-smoke` job is the check that it works there.

Two things differ, and only two:

- **The path.** No adapter: KEDA's metrics server asks KEDA's operator, which queries Prometheus when the autoscaler asks.
- **The controller's arithmetic.** The HPA reads a pods metric, one value per pod, and averages it over the pods that
  report; a pod still starting that has been scraped reports nothing, Ready or not, and one not scraped yet counts as
  using nothing on a scale-up and the target on a scale-down.
  KEDA's autoscaler reads one external value, the sum, averages it over every pod the Deployment has, ready or not, and
  otherwise asks for the sum over the target. The simulation models both: `keda-SIGNAL` is `hpa-SIGNAL` with that
  arithmetic.

The simulated pods on the cluster run at once and are scraped before they are Ready, so the HPA averages them in
early. The model treats a pod still starting as Pending unless a spec says `starting=running`. On burst's eight seeds,
with a queue per pod and the scraped pipeline (`route=pod,scrape=15`), `starting=running` changes no decision of
`hpa-concurrency`, moves `hpa-queue`'s goodput on three seeds by at most 1.2 points, and moves `hpa-utilization`'s
on three, by 7.3 points on one (seed 4) and under 1 point on the other two. The committed models of the cluster keep the
Pending default, so they say what they said when they were committed.

Before the cluster ran KEDA, [`results/keda/model`](../results/keda/model/README.md) put the prediction on record: with a
queue per pod and the scraped pipeline, the two controllers make the same decisions on concurrency in all eight seeds,
and differ in one seed on queue and three on utilization, by little. A difference on the cluster beyond that is the path.

[`results/keda/cluster-burst`](../results/keda/cluster-burst/README.md) is what the cluster said first. On concurrency and
queue no difference held. On utilization KEDA served more in time on every seed, by 7.5 points of goodput at the median,
five times the model's prediction.

It did not hold. An `external-` policy is the HPA reading the signal's sum from prometheus-adapter as an external metric
(`deploy/hpa-external/`, with the adapter's `externalRules` and [`deploy/adapter-external.yaml`](../deploy/adapter-external.yaml)
registering it for the external metrics API): KEDA's arithmetic on the adapter's path, meant to tell the path from the
arithmetic. Its model is the same controller as `keda-`, so only the cluster can tell them apart. KEDA registers the same
API, so `scripts/apply-external.sh` refuses a cluster with KEDA on it. A second dispatch of the same seeds with all three
([`results/keda/cluster-burst-utilization`](../results/keda/cluster-burst-utilization/README.md)) put KEDA below the HPA
on every seed and the external HPA between them, and moved KEDA's own runs by 3.0 to 7.9 points; the 30 s ramp
([`results/keda/cluster-ramp-30`](../results/keda/cluster-ramp-30/README.md)) put KEDA behind as well. Utilization's
goodput moves this much from one dispatch to the next, so a difference between paths needs more seeds and more than one
dispatch before it is claimed.

## The forecast beside the HPA

A `predict-` policy runs the model's predictive policy on the real controller, without a controller of its own. A
forecasting controller publishes the forecast as a metric, and the HPA reads it as a second metric beside the signal:

```
Prometheus <── forecaster (Deployment `forecaster`): every 15 s, each pod's finished requests and requests in the system
    │               → arrivals → the rate over 30 s → Holt's forecast one pod startup ahead
    │               → iab_forecast_SIGNAL = the signal's sum × (rate ahead / rate now), on /metrics
    └── scrape ──> prometheus-adapter: forecast_SIGNAL (external) ──┐
                   prometheus-adapter: SIGNAL (pods) ───────────────┴──> HPA `sim`: the larger of the two ──> Deployment `sim`
```

- **The arrival rate is counted, not read.** vLLM exports no counter of requests that arrived, so the forecaster counts
  them from the two series it does export: between two looks at a pod, arrivals are the requests it finished
  (`vllm:request_success_total`) plus the change in requests running or waiting. A new pod brings all of its own, and a
  pod that is gone is left out.
- **The arithmetic is the model's.** The forecaster calls the same function the model's policy does
  (`policies.scaled`), with the same forecaster, horizon (the pod startup), `alpha` and `beta`; a unit test runs the
  two side by side and gets the same values at every sync.
- **The HPA does the rest.** With two metrics it works out a count for each and asks for the larger, then applies its
  bounds, windows and scale-up limit: the model's `max(reactive, predicted)` through `_remember`, step by step. The
  forecast is an external metric with the signal's own target per pod, so the HPA asks for ceil(forecast / target), as
  the model does. Before the first look, or with nothing arriving, the forecast is 0 and the signal alone decides.
- **The forecast is older than the signal.** It is computed from what Prometheus holds, then waits for Prometheus to
  scrape the forecaster before the adapter can serve it. The scraped model of a `predict-` run includes that extra scrape
  (`hop=15`); `iab compare` reports how late each run's forecaster saw the rate against the run's own trace.

The forecaster needs no Kubernetes API access ([`deploy/forecaster.yaml`](../deploy/forecaster.yaml) mounts no service
account token): it asks Prometheus and serves `/metrics`. [`scripts/apply-predict.sh`](../scripts/apply-predict.sh)
deploys a fresh one for each run, registers the adapter for external metrics (refusing a cluster with KEDA), and applies
[`deploy/hpa-predict/SIGNAL.yaml`](../deploy/hpa-predict). The cluster workflow's smoke job checks every hop with no
load, and each pull request replays the smoke workload through `predict-concurrency`. A `predict-` run records what the
forecaster published (`forecasts`) and what the HPA read for both metrics (`hpa_metrics`), every 5 s.

What it showed, against `hpa-concurrency` on seeds 1 to 3, two dispatches of each ramp
([results/predictive-cluster](../results/predictive-cluster)):

- **The 300 s ramp:** more requests in time on every seed of both dispatches (91.9% against 89.5%, then 93.2% against
  90.6%, at the median) and a shorter tail on every seed, as the model predicted; cost did not separate.
- **The 120 s ramp:** no goodput difference held (better on 1 seed, then on 2), as the model with the forecast's scrape
  predicted, and a shorter tail on every seed of both.
- **The forecaster:** it saw the arrival rate 7 to 15 s late through Prometheus, failed no look in any of the 12 runs,
  and the HPA read a forecast above the signal in 45% to 55% of its reads.
- **These runs had an older rate window.** The forecaster's looks land a few milliseconds either side of their 15 s
  slots, and until 1 January 2027 a look just inside the 30 s window was passed over for the one before it, so its rate
  was often over 45 s. The goodput and the tails are what was measured with that forecaster; the 7 to 15 s may
  partly come from the longer window.
- **The same runs with the fixed forecaster, on 1 January 2027:** on the 300 s ramp more requests in time on 2 of 3 seeds
  ([run 53102207428](https://github.com/sunilmehta-si/k8s-inference-autoscaling-benchmark/actions/runs/53102207428)), then on 3 of 3 ([run 53105529276](https://github.com/sunilmehta-si/k8s-inference-autoscaling-benchmark/actions/runs/53105529276)),
  so by the rule the gain is not confirmed for it; on the 120 s ramp on 2 of 3
  ([run 53102217423](https://github.com/sunilmehta-si/k8s-inference-autoscaling-benchmark/actions/runs/53102217423)), then on none ([run 53106939448](https://github.com/sunilmehta-si/k8s-inference-autoscaling-benchmark/actions/runs/53106939448)).
  The tail was shorter on every seed of all four. The medians are in the
  [README](../README.md#the-forecast-on-the-cluster), read from the runs' logs; their recordings are not committed.

`iab verdict results/predictive-cluster/ramp-300/dispatch-1 results/predictive-cluster/ramp-300/dispatch-2` applies the
methodology's rule (better on every seed of every dispatch) to the committed dispatches.

## What differs from the simulation

These are the differences a cluster run can show, and why a comparison is worth making:

- **Queues.** The simulation has one queue and a perfect router. On the cluster each pod queues its own requests and
  kube-proxy spreads connections without looking at load, so one pod can be idle while another has a queue.
- **Metrics delay.** The simulation's autoscaler sees the exact state at each sync unless a spec sets `lag`. On the
  cluster the signal is a scrape, a rule evaluation and a query behind the truth, and then the controller's own sync
  period. `iab compare` runs a third model with `lag=30`, the scrape interval plus the rule interval, and a fourth with
  `scrape=15`, in which each pod is scraped at its own offset, a rule evaluated at its own offset sums the latest
  samples, and the autoscaler reads the latest evaluation. `iab recompare DIR --workload W` runs the models again for a
  committed comparison after the model changes, without the cluster's raw runs.
- **One load factor.** The simulator slows every request by one factor as a pod fills, set to 1.55 at a full pod. The
  simulation slows prefill and decode separately, by about 1.44 and 1.53 at a full pod (0.5 and 0.6 times the share of
  the other slots that are busy).
- **Token counts.** The simulator's chat template adds a few tokens to each prompt, which the client records.
- **Pod removal.** The simulation drains a removed pod with nothing dropped; on the cluster a terminating pod is whatever
  the simulator does on `SIGTERM`, and any request it fails is counted as a miss.

## Running it

A run needs a kind cluster, so it runs in CI and only there: the scripts act only on the `kind-iab` context and refuse
any other, and a test holds that guard against a real cluster's context.

```bash
gh workflow run cluster-run.yml -f workload=burst -f 'policies=["hpa-concurrency","hpa-queue","static-24"]' -f 'seeds=[1,2,3]'
```

Each policy and seed gets its own cluster, so none inherits another's state, and uploads one JSON file as an artifact.
`scripts/run.sh POLICY SEED WORKLOAD OUT` is the whole run: servers, monitoring, the autoscaler, then the load client. For
an autoscaler it waits until the autoscaler can read the signal before the first request, so a run measures the
autoscaler and not how long the metrics path took to warm up.

The same command runs KEDA with `-f 'policies=["hpa-queue","keda-queue"]'`: each `keda-` run installs KEDA on its own
cluster first. The predictive HPA runs beside the HPA it extends with `-f 'policies=["hpa-concurrency","predict-concurrency"]'`;
each `predict-` run deploys its own forecaster.

A pull request that touches the runner replays the one-minute `smoke` workload through `hpa-concurrency` and
`predict-concurrency`, so the runner is proven by the change that could break it.

## What a run records

- `summary`: the same metrics as a simulated run (goodput, time to first token percentiles, replica-seconds, unhealthy
  seconds, scaling events, flaps), computed by the same function, so the two are directly comparable. A request that got
  no answer counts as a miss and stays in the totals.
- `config`: the startup time, bounds and scale-down window the run was given, which `iab compare` gives the simulation too.
- `client`: requests sent and answered, how late the client sent the latest requests, and the prompt and output tokens
  requested against the tokens the server counted.
- `timeline`, `events`, `sampling`: the pods that existed, were ready, were starting, and the running and waiting requests,
  sampled every 5 s, and every change in the autoscaler's replica count. Requests Prometheus gave no count of at a
  sample are `null`, not 0.
- `forecasts`, `hpa_metrics` (a `predict-` run only): each look the forecaster took (the rate it measured, the rate
  ahead and the value it published for the run's signal), its failed looks, and what the HPA read for the signal and the
  forecast at every sample, all on the timeline's clock. `config` also records the horizon.

`iab compare DIR --workload workloads/burst.json --out results/cluster` runs the simulation for each cluster run's policy,
seed and settings and writes the two side by side: median and range per metric, the difference, and a run-by-run table.

The ramps run the same way with `-f workload=ramp-30`, `ramp-120`, `ramp-300` or `ramp-600` and
`-f 'policies=["static-24","hpa-concurrency","hpa-utilization"]'`, and compare into `results/cluster-ramps/ramp-R` with the
matching workload file.

## Not reproducible to the digit

A simulation run is the same on every machine. A cluster run is not: a shared CI machine has its own timing. That is why
each policy runs on several seeds and the comparison shows ranges, and why a difference is claimed only when it holds in
every run.
