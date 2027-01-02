# Changelog

## [Unreleased]

No committed result changes: every dataset regenerates as it was, and the committed cluster comparisons keep the
summaries their runs recorded. Eight charts are drawn again with every policy in the legend, and one comparison's
README writes a cost difference that rounds to nothing as 0, not +0.

### Added
- `starting=running` in a spec: a pod still starting is running but not Ready, as the simulated pods on the cluster
  are, and the HPA averages it in once Prometheus has a sample of it, as its `groupPods` does for a Pods metric
  (readiness is checked for CPU only). A running pod with no sample yet, Ready or not, is missing: counted at the
  target on a scale-down and at nothing on a scale-up. Pending, the model's assumption so far, stays the default;
  docs/cluster.md gives what the option moves on burst's eight seeds.

### Fixed
- The HPA's tolerance is tested as the controller tests it, against its two edges. `abs(ratio - 1) <= 0.1` put a
  ratio of exactly 1.1 outside (`abs(1.1 - 1)` is just above 0.1), so 11 waiting on 10 pods added a pod where the
  real controller holds. No committed dataset has a step on that edge; all regenerate as they were.
- `iab verdict` refuses dispatches of different workloads, and dispatches whose paired seeds differ. One dispatch
  of each of two ramps printed "better on every seed of every dispatch".
- `iab recompare` with an unchanged model writes the same file. It moved each row's model blocks to the end, and
  rewrote `runs.json` for 7 of the 12 committed comparisons with no number changed.
- `iab report` on a comparison, and `iab recompare` or `iab verdict` on a dataset, say the directory is the other
  kind and name the command that renders it. Each was a KeyError.
- A workload file with a field of the wrong type (a null duration, a schedule that is no list of pairs, a size
  given as a number) is refused by the field's name, not with a traceback. `"2"` and `true` are no numbers now.
- A cluster run reads `STARTUP_S`, `MIN_REPLICAS`, `MAX_REPLICAS`, `DOWN_WINDOW_S` and `HORIZON_S` before the
  replay, and an empty one is the default, as in the scripts. An empty or wrong one lost the run at its end.
- README: the model's section said no controller on the cluster forecasts, one heading above the one that does.
- `iab compare` simulated every cluster run on the workload it was given, whatever the run had replayed, and took
  medians over both dispatches when two were downloaded into one directory. Both are refused.
- A difference in `iab compare`'s report that rounds to nothing printed as `-0`, `+0` or `-0.0 points`.
- `iab cluster-run` checked only `predict-` specs: `hpa-queue:target=3` ran the manifest's target under a label that
  said 3. Anything with options, a label or a signal the cluster does not publish is refused.
- The chart's legend stopped at the right edge, leaving one or two policies of eight committed charts without a name.
  It wraps now, and labels are escaped.
- The load client counted a request as answered when a chunk's delta was not an object (its thread died mid-result).
- The forecasting controller looked back to back after a look that took longer than its period, dividing Holt's trend
  by the milliseconds between those looks, and counted a pod one look had missed (a failed scrape marks its series
  stale) as new when it came back, with every request it had ever had.
- `iab verdict` judged a metric with no better direction (peak pods, scaling events) as if higher were better, and a
  misspelt metric was a traceback. Only goodput, the TTFT percentiles, unhealthy seconds and replica-seconds have a
  verdict now.
- `iab verdict D D` read one dispatch as two and printed the claim the methodology keeps for two separate dispatches.
  The same dispatch given twice is refused.
- The comparison modelled a `predict-` run one pod startup ahead even when the run's forecaster had another horizon
  (`HORIZON_S`); it now uses the horizon the run recorded.
- The forecasting controller's loop ended for good on a Prometheus answer cut short or of the wrong shape, or on any
  other unexpected error, while `/healthz` still answered and the HPA read the last forecast. Such a look is now counted
  in `iab_forecast_failures_total` and the loop goes on. A NaN or infinite `--period` (a busy loop) or `--horizon` (a
  forecast of 0 all run) is refused.
- A spec or a workload with NaN or Infinity in a number ran without a word: `sync=nan` made no decision all run,
  `lag=nan` acted on the first sample all run, and a NaN rate in a schedule never let the trace end. Both refuse them.
- HPA behavior the API server refuses (a window outside 0 to 3600 s, a negative tolerance, a negative scale-up limit) is
  refused by the model too; negative limits turned a scale-up into a scale-down.
- The load client counted a request as answered when the server reported an error as a stream event after some
  content (vLLM does), or sent an event that is not a chunk (the request's thread died mid-result).
- A cluster run's peak pods and longest queue were taken over every sample, before the start and after the end
  included; they are now taken over the workload, as its cost and scaling events are.
- The unhealthy seconds of a run counted 10 s for its last window when the window was shorter: a 37 s run that
  missed its target throughout was unhealthy for 40 s. No committed workload ends in a part window, so no result
  changes.
- A cluster run's sampling thread ended without a word on a failure outside a list of four (kubectl that could not
  start, a Prometheus answer of another shape), and the last pod count was held to the end as the run's cost and
  peak. Any failed sample is counted and the next is taken.
- An HPA spec the controller refuses (`hpa-queue:target=0`, a bad window, tolerance or limit) is refused when it is
  read. It was refused by its first run, after `iab run` had printed the policies before it.
- A workload whose `name` is a list, a number or null is refused on load; `iab matrix` ended in an AttributeError in
  the chart after writing `runs.json` and `README.md`. A size drawn past the largest float is the cap, not an
  OverflowError.
- `iab verdict` with one policy as challenger and baseline is refused; it printed "not separable from the run-to-run
  spread".
- A label with a pipe or a backtick keeps its cell in the report's tables.
- `iab forecaster --port 99999` is refused in one line, and `iab --help` names the file a matrix writes,
  `runs.json`.
- The simulation's longest queue counted a request that started at once, so a pool where nobody waited showed 1.
  Every dataset and every model beside a cluster run is regenerated: `max_queue` is the only field that changes,
  always by one, and no number in the README or the docs does.
- A stream cut short before `[DONE]` is a failed request. A server killed in the middle of an answer counted as
  having answered.
- `iab cluster-run` refuses a run in which no sample of the pods was taken before the workload ended; it was written
  as a run that cost nothing. The first sample's count holds back to the start. A kubectl that hangs is a failed
  call, not a traceback.
- `iab compare` refuses seeds of one policy, or paths of one signal, that ran with different settings, and `iab
  verdict` dispatches that did. The same runs beside another policy no longer pass as a second dispatch.
- `iab recompare` refuses a workload whose objective or duration is not the one the cluster's runs were measured
  with.
- `scripts/run.sh` refuses `hpa-` and `predict-` with no signal before anything is deployed.
- Files are UTF-8 whatever the locale. A 930 s workload is 15.5 minutes in its reports, not 16.
- Docs: `make results` regenerates seven datasets, and CONTRIBUTING names the commands for the rest. SECURITY.md
  names the three commands that use the network.
- **The forecaster's rate is over 30 s, as documented.** Its looks land a few milliseconds either side of their 15 s
  slots, and one just inside the window was passed over for the one before it, so about half the rates were over 45 s.
  The committed predictive cluster runs are of the older forecaster; the docs say so, and their numbers are unchanged.
  Run again with the fix, two dispatches of each ramp: on the 300 s ramp the predictive HPA served more in time on 5 of 6
  seeds, so "better on every seed" does not hold for it; on the 120 s ramp on 2 of 6. Its tail was shorter on all 12.
- `iab compare` measured the trace's rate in the first seconds of a run over a shorter window than the forecaster had,
  and reported an exact forecaster as off.
- A cluster run was lost to one `kubectl get job` that failed or hung, and to one NaN from Prometheus. The poll is
  asked again, up to six failures in a row; requests Prometheus gave no count of are `null` in the timeline, not 0.
- A cluster run whose load client passed its deadline says the client failed, not that its log could not be read.
- `iab verdict` refuses dispatches of one workload name with another duration or objective. The comparison report gives
  the horizon of a run whose `HORIZON_S` was not one pod startup.
- `static-2:min=6` is refused: the pool kept 2 pods under a report that said 6. A JSON file cut short is refused by its
  path.
- Client: a stream that sends only keep-alives ends after the timeout. The request, and the run with it, waited for ever.
- Client: a token count that is not a whole number fails its own request. It was a `TypeError` after the whole replay, and
  the measurements were lost.
- Client: a timeout of 0, NaN or infinity is refused before the replay.
- Reports give a static pool its size as the fewest pods: `static-24` said 2. The cell and `min_replicas` in the 21
  datasets that have one are regenerated; no measurement changed.

## [0.9.0] - 2026-12-19

The predictive policy on the real controller. A forecasting controller runs beside the HPA on the kind cluster and
publishes the signal scaled by the forecast as a second metric; the HPA asks for the larger, which is the model's
policy step by step. As the model predicted before the first run, the forecast served more requests in time than the
HPA on every seed of two dispatches of the 300 s ramp, and did not separate on the 120 s ramp, where the forecast's own
trip through Prometheus takes the gain away.

### Added
- The predictive policy on the cluster. `iab forecaster` is a forecasting controller that runs as one pod beside the
  model servers (`deploy/forecaster.yaml`, from the load client's image, no service account token). Every 15 s it asks
  Prometheus for each pod's finished requests and requests in the system, counts the arrivals from them (vLLM has no
  counter of arrivals), measures the rate over the model's 30 s window, forecasts it one pod startup ahead with the
  model's Holt forecaster and publishes each signal's sum scaled by the forecast growth on `/metrics`, with the same
  function the model's policy calls. Prometheus scrapes it, prometheus-adapter serves `forecast_SIGNAL` as an external
  metric, and `deploy/hpa-predict/SIGNAL.yaml` is an HPA that reads the signal and the forecast and asks for the larger:
  the model's policy, step by step, on the real controller.
- `iab cluster-run`, `scripts/run.sh` and the cluster-run dispatch take `predict-concurrency`, `predict-queue` and
  `predict-utilization` with the model's defaults (`scripts/apply-predict.sh`, `scripts/deploy-forecaster.sh`). A run
  records what the forecaster published and what the HPA read for both metrics. The cluster workflow's smoke job checks
  every hop of the path (`scripts/smoke-predict.sh`), and a pull request's smoke run replays `predict-concurrency` too.
- `hop` for a predictive spec: the forecast reaches the controller that many seconds after it is made, as when
  Prometheus scrapes the forecaster. The scraped model of a `predict-` cluster run uses `hop=15`.
- `results/predictive-cluster/model` (`make results-predictive-cluster-model`, regenerated by the CI reproduce job): the
  model's prediction with the cluster's settings on the 120 s and 300 s ramps, committed before the first cluster run.
- `iab compare` sets the predictive HPA against the HPA on the same signal, and reports each predict- run's forecaster:
  how late it saw the rate against the run's own trace, its looks, and how often the HPA read a forecast above the signal.
- `results/predictive-cluster/ramp-300` and `ramp-120`: `hpa-concurrency` against `predict-concurrency` on the kind
  cluster, seeds 1 to 3, two dispatches each, as the methodology fixed before the first run. On the 300 s ramp the
  predictive HPA served more requests in time on every seed of both dispatches (91.9% against 89.5%, then 93.2% against
  90.6%) with a shorter tail; on the 120 s ramp goodput did not separate, as the model with the hop predicted, and the
  tail was shorter on every seed. The forecaster saw the rate 7 to 15 s late and failed no look. The README's new
  section and docs/cluster.md say so, and tests hold every number.
- `compare.verdict` and `iab verdict`: the methodology's rule for a claim on the cluster (better, or worse, on every
  seed of every dispatch; one dispatch is never a claim) as code, which the README's claims are tested against.

### Changed
- The forecast's scaling arithmetic is one function, `policies.scaled`, which the model's policy and the forecaster
  share; every committed dataset regenerates byte for byte.
- The cluster workflow's smoke job also runs when the package or the Dockerfile changes, since the forecaster is built
  from them.
- The README's status and the methodology's limits say the predictive policy runs on the cluster, for requests in the
  system, and what is not built yet.

- CI tests on Python 3.14 and 3.15 as well, and a test holds the README's badge to the versions CI tests.

### Fixed
- The workload link in every results README two folders down (26 of them) pointed one folder too high; both report
  generators now write it relative to the folder, and a test follows every link.
- A minimum of 0 pods, or one above the maximum (`--min-replicas`, `--max-replicas` or a policy's `min`), is refused, as
  the HPA refuses it. It used to run a pool the bounds did not allow.
- `iab matrix --runs 0` is refused instead of failing with an `IndexError`, and a policy option given twice
  (`target=2,target=3`) is refused instead of keeping the last.
- A workload with a missing field names it instead of failing with a `KeyError`. A non-positive size median or objective,
  a negative sigma and a size cap below one token are refused.
- A trace with no requests is explained instead of failing with "no values".
- A workload whose duration is not a whole number of 15 s periods gives its last, shorter period its own demand rate.
  Every committed workload is a whole number of periods, so no dataset changes.
- `scripts/run.sh` refuses a policy the cluster cannot run (the rate signal, options, a label, a pool that is not a
  number) before it deploys anything. It used to fail after the servers and the monitoring were up.
- Cluster results that are not for the trace they are measured against (another seed or workload) are refused.
- The load client's lateness p95 is the interpolated percentile every other p95 is. It took the rank above, which for
  20 requests is the slowest. Prompt tokens requested are summed over the answered requests, as the counted ones are.
  The recorded cluster runs keep the values they were written with.

## [0.8.1] - 2026-12-03

Newer pins: the simulator at llm-d-inference-sim v1.2.0 and Prometheus v3.16.0. From v1.1.0 on, a simulated pod
decodes a little slower, so the datasets under `results/` stay as measured on v1.0.0.

### Changed
- The simulator is llm-d-inference-sim v1.2.0, was v1.1.0 (published 10 November, adoptable from 24 November), by the
  OCI index digest the registry returns for the tag, resolved the same way as the one it replaces, which it reproduced
  exactly. It picks KV-cache blocks to evict without scanning every unused one and fixes streamed tool calls; nothing
  here turns the simulator's KV cache on or streams tool calls, so the latencies the policies scale on should not move.
  The datasets under `results/` stay as measured.
- Prometheus is v3.16.0, was v3.15.0 (published 5 November, adoptable from 19 November), by the OCI index digest
  quay.io returns for the tag, resolved the same way as the one it replaces, which it reproduced. Its changes are to
  TLS external URLs, remote write, exemplars and query statistics; prometheus-adapter's queries and the scrapes here
  use none of them. The committed results stay as measured with v3.15.0.
- The simulator is llm-d-inference-sim v1.1.0, was v1.0.0 (published 3 November, adopted the day it turned 14 days old).
  The digest is the OCI index the registry returns for the `v1.1.0` tag, resolved the same way as the one it replaces,
  which it reproduced exactly. v1.1.0 samples latencies in nanoseconds where v1.0.0 cut each sample to whole
  milliseconds ([llm-d-inference-sim#836](https://github.com/llm-d/llm-d-inference-sim/pull/836)), so a simulated pod
  decodes a little slower. On the burst with `static-24`, seeds 1 to 3, v1.1.0 on the branch
  ([run 44056555267](https://github.com/sunilmehta-si/k8s-inference-autoscaling-benchmark/actions/runs/44056555267))
  served fewer requests in time than v1.0.0 the same morning
  ([run 44062261531](https://github.com/sunilmehta-si/k8s-inference-autoscaling-benchmark/actions/runs/44062261531)) on
  every seed: goodput 97.3%, 97.1% and 97.6% against 97.4%, 97.2% and 98.2%, and TTFT p95 1,113, 1,096 and 1,078 ms
  against 1,081, 1,082 and 994 ms. `hpa-concurrency` in the branch run served 77.7% to 78.2%, inside the committed
  74.7% to 79.4%. The datasets under `results/` stay as measured on v1.0.0; a cluster run from now on has slightly
  slower pods than they had.

## [0.8.0] - 2026-11-11

A predictive policy, and where scaling ahead of the load helps. `predict-SIGNAL` is the HPA with a forecast of the
arrival rate one pod startup ahead beside it, never asking for fewer pods than the HPA. In the model it serves more
requests in time than the HPA in every run of the 300 s ramp, and changes almost nothing on the burst and the 30 s ramp,
where the HPA already asks past its scale-up limit and a warm pool of 12 pods wins every run. It runs in the model only.

### Added
- `predict-SIGNAL`, a policy that scales ahead of the load: the HPA on that signal with a forecast beside it
  (`forecast.Holt`, Holt's linear trend method on the arrival rate the autoscaler is shown), asking for the pods the
  rate forecast one pod startup ahead needs, the signal's metric scaled by the rate's forecast growth, and never fewer
  pods than the HPA asks for, through the HPA's bounds, windows and scale-up limit. Spec options `horizon`, `alpha`,
  `beta` and `floor` (`hpa` or `none`), validated when the spec is read; `iab policies` lists the family. A model only:
  `iab cluster-run` refuses it.
- `results/predictive` (`make results-predictive`, regenerated by the CI reproduce job): the burst and the four ramps,
  eight runs each, with `hpa-concurrency`, `predict-concurrency`, `hpa-rps`, `predict-rps`, `warm-12`, the cluster-like
  pair and `static-24`, as fixed in the methodology before the runs. On the 300 s ramp `predict-concurrency` serves
  98.4% in time against 94.6%, with a shorter tail, in every run and costs less in 6 of 8; on the burst and the 30 s ramp
  the HPA already asks past its scale-up limit, so the forecast changes almost nothing and `warm-12` wins every run.
  `predict-rps` beats `hpa-rps` in every run of every workload and never reaches `hpa-concurrency`. The README's new
  section says so, and tests hold every number.

### Changed
- `Hpa.recommend` is the controller's recommendation before its bounds, windows and limit, which `decide` and the
  predictive policy share; every committed dataset regenerates byte for byte.
- The README's status and the methodology's limits no longer say there is no predictive policy.

## [0.7.0] - 2026-11-10

KEDA beside the HPA on the cluster, and a third path that tells them apart. KEDA reads the same signals by its own
path, and the model predicted it would decide almost exactly as the HPA does. On the cluster no difference between the
paths held over two dispatches of the same seeds: KEDA led on utilization on every seed once and trailed on every seed
once. The first dispatch's reading, that the path made the difference, was withdrawn.

### Added
- KEDA as the other path to the same signals. `keda-concurrency`, `keda-queue` and `keda-utilization` run KEDA v2.21.0
  (release manifest by checksum, images by digest) in place of prometheus-adapter: a ScaledObject per signal in
  `deploy/keda/` sums the series Prometheus records and targets the HPA's value per pod, with the same bounds and
  scale-down window, which tests hold together. `scripts/deploy-keda.sh`, `scripts/apply-keda.sh`, `scripts/run.sh` and
  the cluster-run dispatch take them, and a `keda-smoke` job proves the path on a kind cluster.
- The simulation models the autoscaler KEDA creates: an external metric, the sum over the pods, averaged over every pod
  the Deployment has, ready or not, then the sum over the target (`Hpa(external=True)`, `keda-SIGNAL` specs).
- `iab compare` sets KEDA beside the HPA on the cluster, signal by signal and seed by seed, when a comparison holds both.
- `results/keda/model` (`make results-keda`): the model's prediction, committed before the cluster ran KEDA. The two
  controllers make the same decisions on concurrency in all eight seeds and differ in one seed on queue and three on
  utilization.
- `results/keda/cluster-burst`: the burst under the HPA and under KEDA on each signal on the cluster, three seeds each,
  in one dispatch. On utilization KEDA served more requests in time on every seed (48.2% against 40.6% at the median,
  first token 2.7 s against 12.7 s) for 7% more replica-seconds, where the model's arithmetic predicted 1.5 points. On
  concurrency and queue no difference held. The second dispatch below did not repeat the utilization lead.
- `results/keda/cluster-ramp-30`: the 30 s ramp under the HPA and under KEDA on concurrency and utilization, three seeds
  each. The burst's gain on utilization did not repeat: KEDA was worse on every seed, by 0.3, 7.5 and 1.3 points. On
  concurrency KEDA was better on two seeds and used fewer replica-seconds on all three.
- `external-concurrency`, `external-queue` and `external-utilization`: the HPA reading the signal's sum over the pods as
  an external metric from prometheus-adapter (`externalRules`, registered for the external metrics API only on clusters
  without KEDA): KEDA's arithmetic on the adapter's path. The cluster workflow's smoke job checks the path.
- `results/keda/cluster-burst-utilization`: the burst on utilization again, same seeds and settings, under the HPA, the
  external HPA and KEDA. It reversed the first dispatch: KEDA was below the HPA on every seed (41.3% against 43.4%), the
  external HPA at 44.0%, and KEDA's own runs moved 3.0 to 7.9 points between dispatches. The README withdraws the
  reading that the path made the difference; over both dispatches no difference between the paths holds.

### Changed
- A difference on the cluster is claimed only when it holds over more than one dispatch: three seeds on one dispatch
  share the same runners and hour, and utilization's goodput moved by up to 7.9 points between two dispatches of the
  same seed ([docs/methodology.md](docs/methodology.md)).
- The methodology no longer says there is no KEDA or that the cluster stage is still to come.

## [0.6.0] - 2026-11-08

The metrics pipeline modelled piece by piece, and all four ramps on the cluster. With each pod's sample given its own
age, the model places the utilization flip, and utilization's lead on the ten-minute ramp, where the cluster does;
the fixed 30 s lag, the pipeline's worst case, still fits requests in the system better.

### Added
- `scrape=S`, a model of the metrics pipeline piece by piece: each pod is scraped every S seconds at its own offset, a
  rule evaluated every S seconds at its own offset sums the latest sample of every pod, and the autoscaler reads the
  latest evaluation, so each pod's sample has its own age (0 to 2S) and a new pod's first sample arrives within S. It
  is not combined with `lag`. `iab compare` runs it as a fourth model (`scrape=15`, with a queue per pod) and the five
  committed comparisons carry its column; `iab recompare DIR --workload W` runs the models again for a committed
  comparison without the cluster's raw runs. On the ramps the sampled pipeline places the utilization flip and
  utilization's lead at 600 s where the cluster does, on every seed, and is within 11.9 points of the cluster for
  `hpa-utilization` on every seed (the fixed lag: 21.9); for `hpa-concurrency` it sits above the cluster on every ramp,
  where the fixed lag is closer. The README's ramp and cluster sections say so, and tests hold every number.
- `results/cluster-ramps` now holds all four ramps on the cluster (30 s and 300 s added), three seeds each. On the
  cluster no ramp is slow enough: `hpa-concurrency` serves 73.5%, 82.9%, 89.9% and 89.8%, below the one-queue model in
  every run, and its gain from a longer ramp stops at 300 s. The lagged model is within 5.6 points on every seed of
  every ramp and places the utilization flip where the cluster does (between 300 s and 600 s), where the one-queue
  model puts it at 300 s; it is below the cluster for `hpa-utilization` on every seed of every ramp. The README's ramp
  section and status say so, and tests hold every number.

## [0.5.0] - 2026-11-08

The ramps on the real cluster, and what is left of the utilization tail. On the cluster a ten-minute ramp is not slow
enough, as the lagged model said; the signal that wins depends on the ramp there too; and most of `hpa-utilization`'s
tail is the lag paid at every capped step.

### Added
- `results/cluster-ramps`: the 120 s and 600 s ramps on the kind cluster, three seeds each, with `static-24`,
  `hpa-concurrency` and `hpa-utilization`, compared with the three models. On the cluster a ten-minute ramp is not slow
  enough for `hpa-concurrency` (89.8% against 99.1% in the one-queue model), and the model with a queue per pod and the
  30 s lag is within 1.3 points on every seed. `hpa-utilization` beats `hpa-concurrency` on the 600 s ramp (94.2%
  against 89.8%) and loses on the 120 s ramp (50.5% against 82.9%), on every seed; the lagged model misses that lead by
  2.4–4.1 points. The README's ramp section and status say so, and tests hold every number.
- The README explains most of what is left of `hpa-utilization`'s tail on the cluster: utilization's ceiling of 1 caps
  each scale-up step, so the lag is paid at every step, and the model is four times as sensitive to 15 s more lag on
  utilization (+36 s at the 95th percentile) as on concurrency (+9 s). The cluster's tail sits at a 45 s lag and its
  goodput at 30 s, and most of the gap is one seed. Tests hold each number.

## [0.4.0] - 2026-11-07

Where reactive scaling is enough: the same deployment on ramps of 30 s to 10 minutes. In the model a ten-minute ramp is
slow enough; with the cluster's queue per pod and metrics lag, none is.

### Added
- `results/ramps` and `make results-ramps`: four workloads that differ only in how long one ramp from 3 to 20 requests
  per second takes (30, 120, 300 and 600 s), with `static-24`, `hpa-concurrency`, `hpa-utilization` and
  `cluster-like` (`hpa-concurrency` with a queue per pod and `lag=30`), eight runs each. In the model a ten-minute ramp
  is slow enough (99.2% in time at about half the static pool's cost); with a queue per pod and the lag no run gets
  above 91.8%, mostly because of random routing to pods kept near the target. The better signal flips from requests
  in the system to slot utilization at the 300 s ramp.

## [0.3.0] - 2026-11-07

Most of what was left of the gap between the cluster and the model is metrics lag: the real autoscaler acts on a signal
up to 30 s old, read through a Prometheus scrape and a recording rule.

### Added
- `lag` for any policy spec: the autoscaler acts on the signal (requests running and waiting, and the arrival rate) as
  it was at the latest sync at least that many seconds earlier, as when it reads it through Prometheus; pod counts
  stay current.
- `iab compare` runs a third model, a queue per pod with the cluster's 30 s metrics lag (Prometheus scrape interval
  plus recording-rule interval, held together by a test), and `results/cluster` shows it. With it the median goodput
  of every HPA policy is within 3.2 points of the cluster, and `hpa-concurrency`'s median p95 first token is 121 s on
  both. The README says what is still not explained.

## [0.2.0] - 2026-11-05

The model is checked against the real thing. Twelve 30-minute runs of the real Horizontal Pod Autoscaler, Prometheus and
prometheus-adapter on a kind cluster, in front of simulated vLLM pods, each set beside the simulation on the same seed.

### Added
- `results/cluster`: the `burst` workload, four policies, three seeds. Medians and the scaling decisions of
  `hpa-concurrency` and `hpa-queue` agree with the simulation; the 95th-percentile first token is higher on the cluster
  in all 12 runs; `hpa-utilization` does much worse on the cluster than with one shared queue (40.9% against 72.3%).
- `route=pod` for any policy spec: each request goes to a random ready pod when it arrives and waits in that pod's own
  queue, as behind a Kubernetes Service, instead of in one shared queue. It moves every policy toward the cluster (the
  p95 first token of `hpa-concurrency` goes from 45 s to 85 s against 121 s on the cluster, and `static-24` from 642 ms
  to 914 ms against 1,038 ms) and ranks the signals as the cluster does. What is left of the tail is not explained.
- `iab matrix --route pod` and `make results-pod-queues`: the seven datasets again with a queue per pod, in
  `results/pod-queues`. Pod startup stays the biggest lever; requests in the system beat queue depth in five of eight runs
  instead of eight; standing headroom lifts goodput by 6.1 points instead of 13.2; and with pods and decisions in one
  second 95.8% of requests are served in time, not every one.
- The cluster stage: `deploy/` (pinned kind, Prometheus and prometheus-adapter), `scripts/`, the `cluster` and
  `cluster-run` workflows, an open-loop load client and `iab cluster-run`. It runs in CI only; the scripts refuse any
  kubectl context but `kind-iab`.

### Changed
- `iab compare` runs the simulation twice, with one shared queue and with a queue per pod, and `results/cluster` shows
  both beside the cluster.
- The README no longer says the cluster's medians agree for every policy, because `hpa-utilization`'s do not (7.7 s
  against 0.28 s).

## [0.1.0] - 2026-11-04

The first release: a simulation of an LLM inference deployment behind the Kubernetes HorizontalPodAutoscaler, and what
it shows.

### Added
- `workload.py`: a rate schedule and log-normal size distributions, drawn as a non-homogeneous Poisson process into one
  exact trace per seed, with a test that the trace is the same on every Python version.
- `sim.py`: a discrete-event model of pods with slots, one queue, a pod startup delay, draining on scale-down and
  replica-second cost.
- `policies.py`: the HPA algorithm step by step (tolerance, the starting-pods correction, stabilization windows, the
  scale-up limit) behind four signals (slot utilization, requests in the system, queue depth, request rate), and static
  pools.
- `iab` with `policies`, `trace`, `run`, `matrix` and `report`, and a spec grammar with `target`, `down`, `up_window`,
  `tolerance`, `up_pods`, `up_percent`, `startup`, `min` and `sync`.
- Seven datasets of eight runs each (`make results`): which signal, which target, how long to wait before scaling
  down, how fast pods start, the scale-up limit, standing headroom and the decision period. Each has a table with the
  range over the runs, the differences that held in every run, and a chart.
- A README whose headline table and prose numbers are checked against the saved results, and a methodology that says
  what the model leaves out and what was decided before the results.
- CI on Python 3.10, 3.12 and 3.13, a job that regenerates every dataset and fails on any difference, Dependabot with
  a 14-day cooldown, and pull request review by agentic-code-review-tool.

### Changed
- The workload was lengthened from 10 to 30 minutes after a first look: a 10-minute trace cannot show scale-down against
  the HPA's 300 s window. No policy changed.
