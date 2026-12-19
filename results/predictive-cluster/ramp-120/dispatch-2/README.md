## The predictive HPA against the HPA on the cluster: ramp-120, second dispatch (run 50235929219)

Workload [ramp-120](../../../../workloads/ramp-120.json), 17 minutes, objective a first token within 2 s. Each seed is one run on a kind cluster (the real Horizontal Pod Autoscaler, Prometheus and prometheus-adapter, simulated vLLM pods) and four runs of the simulation on the same trace with the same settings: one with a single shared queue; one with a queue per pod, each request sent to a random ready pod when it arrives, as behind a Kubernetes Service; one with a queue per pod and the autoscaler acting on the signal as it was 30 s earlier, as the cluster's Prometheus scrape and rule intervals make it; and one with a queue per pod and that pipeline piece by piece: each pod scraped every 15 s at its own offset, a rule evaluated every 15 s at its own offset, and the autoscaler reading the latest evaluation. Each cell is the median over the seeds, with the lowest and highest in brackets. A `predict-` run is the HPA on the signal with a second, external metric beside it: the forecaster's pod forecasts the arrival rate one pod startup ahead from what Prometheus holds and publishes the signal's sum scaled by the forecast growth, Prometheus scrapes it and prometheus-adapter serves it; the HPA asks for the larger of the two. Its simulation is the model's predictive policy with the same horizon; in the scraped model the forecast also reaches the controller one scrape after it is made (`hop=15`), as the forecaster's own scrape delays it.

### `hpa-concurrency`

3 seeds (1, 2, 3). Pods start in 45 s, scale-down window 300 s.

| Metric | Cluster | One shared queue | Queue per pod | Queue per pod, lag | Queue per pod, scraped | Cluster minus one queue | Cluster minus queue per pod | Cluster minus queue per pod, lag | Cluster minus queue per pod, scraped |
|---|---|---|---|---|---|---|---|---|---|
| Goodput (TTFT within the objective) | 84.4% <sub>(81.8%–85.0%)</sub> | 88.3% <sub>(88.1%–90.4%)</sub> | 89.3% <sub>(88.8%–90.2%)</sub> | 80.5% <sub>(79.3%–81.2%)</sub> | 86.7% <sub>(85.0%–87.0%)</sub> | -3.9 points | -4.9 points | +3.9 points | -2.3 points |
| TTFT p50 (ms) | 231 <sub>(220–235)</sub> | 213 <sub>(207–220)</sub> | 224 <sub>(216–227)</sub> | 252 <sub>(244–261)</sub> | 235 <sub>(225–236)</sub> | +18 | +7 | -21 | -4 |
| TTFT p95 (ms) | 24,083 <sub>(14,017–27,308)</sub> | 8,965 <sub>(8,328–10,948)</sub> | 11,821 <sub>(9,504–15,499)</sub> | 40,800 <sub>(29,922–44,913)</sub> | 29,985 <sub>(20,637–38,964)</sub> | +15,118 | +12,262 | -16,717 | -5,902 |
| TTFT p99 (ms) | 34,026 <sub>(29,271–48,274)</sub> | 11,891 <sub>(10,547–15,091)</sub> | 26,387 <sub>(24,480–31,286)</sub> | 55,566 <sub>(51,354–70,974)</sub> | 59,512 <sub>(35,661–73,975)</sub> | +22,135 | +7,639 | -21,539 | -25,485 |
| Seconds the service was unhealthy | 270 <sub>(240–270)</sub> | 120 <sub>(100–130)</sub> | 200 <sub>(160–210)</sub> | 320 <sub>(270–330)</sub> | 240 <sub>(210–260)</sub> | +150 | +70 | -50 | +30 |
| Replica-seconds (cost) | 18,855 <sub>(18,492–18,914)</sub> | 17,641 <sub>(17,107–17,678)</sub> | 18,118 <sub>(18,015–18,540)</sub> | 19,215 <sub>(19,170–19,215)</sub> | 18,855 <sub>(18,615–19,290)</sub> | +1,214 | +738 | -360 | +0 |
| Peak pods | 32 | 32 | 32 | 32 | 32 | 0 | 0 | 0 | 0 |
| Scale-ups | 7 <sub>(6–8)</sub> | 6 <sub>(6–7)</sub> | 6 | 7 | 6 <sub>(5–6)</sub> | +1 | +1 | 0 | +1 |
| Scale-downs | 3 <sub>(2–4)</sub> | 2 <sub>(2–4)</sub> | 4 <sub>(3–5)</sub> | 4 | 5 <sub>(5–6)</sub> | +1 | -1 | -1 | -2 |
| Flaps | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |

Requests the cluster did not answer: 2 of 28,436.

### `predict-concurrency`

3 seeds (1, 2, 3). Pods start in 45 s, scale-down window 300 s.

| Metric | Cluster | One shared queue | Queue per pod | Queue per pod, lag | Queue per pod, scraped | Cluster minus one queue | Cluster minus queue per pod | Cluster minus queue per pod, lag | Cluster minus queue per pod, scraped |
|---|---|---|---|---|---|---|---|---|---|
| Goodput (TTFT within the objective) | 86.2% <sub>(83.7%–86.2%)</sub> | 90.8% <sub>(88.6%–93.3%)</sub> | 90.1% <sub>(90.0%–91.1%)</sub> | 82.5% <sub>(81.0%–83.6%)</sub> | 86.7% <sub>(85.0%–87.0%)</sub> | -4.7 points | -3.9 points | +3.7 points | -0.5 points |
| TTFT p50 (ms) | 223 <sub>(218–235)</sub> | 211 <sub>(206–211)</sub> | 222 <sub>(212–223)</sub> | 250 <sub>(241–251)</sub> | 235 <sub>(225–236)</sub> | +12 | +2 | -27 | -12 |
| TTFT p95 (ms) | 12,464 <sub>(10,036–16,803)</sub> | 7,480 <sub>(2,407–8,741)</sub> | 8,679 <sub>(6,572–12,794)</sub> | 25,025 <sub>(19,740–29,345)</sub> | 29,985 <sub>(20,637–38,964)</sub> | +4,985 | +3,785 | -12,561 | -17,520 |
| TTFT p99 (ms) | 20,702 <sub>(18,516–30,583)</sub> | 10,547 <sub>(4,211–13,761)</sub> | 23,582 <sub>(14,553–27,671)</sub> | 41,192 <sub>(30,754–46,932)</sub> | 59,512 <sub>(35,661–73,975)</sub> | +10,156 | -2,880 | -20,489 | -38,810 |
| Seconds the service was unhealthy | 240 <sub>(180–240)</sub> | 100 <sub>(90–120)</sub> | 190 <sub>(160–200)</sub> | 260 <sub>(260–290)</sub> | 240 <sub>(210–260)</sub> | +140 | +50 | -20 | 0 |
| Replica-seconds (cost) | 19,040 <sub>(18,899–19,070)</sub> | 17,869 <sub>(17,587–17,893)</sub> | 18,455 <sub>(18,330–18,885)</sub> | 19,380 <sub>(19,155–19,410)</sub> | 19,230 <sub>(19,005–19,590)</sub> | +1,171 | +585 | -340 | -190 |
| Peak pods | 32 | 32 <sub>(31–32)</sub> | 32 | 32 | 32 | 0 | 0 | 0 | 0 |
| Scale-ups | 8 <sub>(7–8)</sub> | 6 <sub>(5–7)</sub> | 6 | 6 <sub>(5–7)</sub> | 6 <sub>(5–6)</sub> | +2 | +2 | +2 | +2 |
| Scale-downs | 4 <sub>(3–6)</sub> | 4 <sub>(3–5)</sub> | 5 <sub>(4–5)</sub> | 4 <sub>(3–5)</sub> | 5 <sub>(5–6)</sub> | 0 | -1 | 0 | -1 |
| Flaps | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | 0 |

Requests the cluster did not answer: 7 of 28,436.

### The predictive HPA against the HPA, on the cluster

Each signal run both ways on the same seeds: the HPA reading a pods metric through prometheus-adapter, and the same HPA reading the forecaster's scaled signal beside it and asking for the larger. A seed counts as better or worse when its two runs differ at all.

#### concurrency

Seeds 1, 2, 3.

| Metric | HPA | Predictive HPA | Predictive HPA minus HPA | Seed by seed |
|---|---|---|---|---|
| Goodput (TTFT within the objective) | 84.4% <sub>(81.8%–85.0%)</sub> | 86.2% <sub>(83.7%–86.2%)</sub> | +1.8 points | Predictive HPA better in 2, worse in 1 of 3 |
| TTFT p50 (ms) | 231 <sub>(220–235)</sub> | 223 <sub>(218–235)</sub> | -8 | Predictive HPA better in 2, worse in 1 of 3 |
| TTFT p95 (ms) | 24,083 <sub>(14,017–27,308)</sub> | 12,464 <sub>(10,036–16,803)</sub> | -11,618 | Predictive HPA better in 3, worse in 0 of 3 |
| TTFT p99 (ms) | 34,026 <sub>(29,271–48,274)</sub> | 20,702 <sub>(18,516–30,583)</sub> | -13,324 | Predictive HPA better in 3, worse in 0 of 3 |
| Seconds the service was unhealthy | 270 <sub>(240–270)</sub> | 240 <sub>(180–240)</sub> | -30 | Predictive HPA better in 2, worse in 0 of 3 |
| Replica-seconds (cost) | 18,855 <sub>(18,492–18,914)</sub> | 19,040 <sub>(18,899–19,070)</sub> | +185 | Predictive HPA better in 0, worse in 3 of 3 |
| Peak pods | 32 | 32 | 0 | Predictive HPA higher in 0, lower in 0 of 3 |
| Scale-ups | 7 <sub>(6–8)</sub> | 8 <sub>(7–8)</sub> | +1 | Predictive HPA higher in 2, lower in 0 of 3 |
| Scale-downs | 3 <sub>(2–4)</sub> | 4 <sub>(3–6)</sub> | +1 | Predictive HPA higher in 2, lower in 1 of 3 |
| Flaps | 0 | 0 | 0 | Predictive HPA higher in 0, lower in 0 of 3 |

### The forecaster on the cluster

How late the forecaster saw the arrival rate (the delay at which the run's own trace, over the same 30 s window, best matches the rate it measured through Prometheus, and the mean difference there), its looks, and the share of the HPA's reads within the workload in which the forecast was above the signal: the reads in which the forecast, not the signal, could have set the count.

| Policy | Seed | Rate seen late by | Mean difference (requests/s) | Looks (failed) | Forecast above the signal |
|---|---|---|---|---|---|
| `predict-concurrency` | 1 | 8 s | 0.35 | 74 (0) | 49% of reads |
| `predict-concurrency` | 2 | 12 s | 0.36 | 74 (0) | 46% of reads |
| `predict-concurrency` | 3 | 12 s | 0.33 | 74 (0) | 53% of reads |

### Run by run

| Policy | Seed | Goodput, cluster | Goodput, one queue | Goodput, queue per pod | Goodput, queue per pod, lag | Goodput, queue per pod, scraped | TTFT p95 (ms), cluster | TTFT p95 (ms), one queue | TTFT p95 (ms), queue per pod | TTFT p95 (ms), queue per pod, lag | TTFT p95 (ms), queue per pod, scraped | Pods at peak, cluster | Pods at peak, simulation |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `hpa-concurrency` | 1 | 81.8% | 88.1% | 89.3% | 80.5% | 85.0% | 24,083 | 10,948 | 15,499 | 44,913 | 29,985 | 32 | 32 |
| `hpa-concurrency` | 2 | 85.0% | 88.3% | 88.8% | 79.3% | 86.7% | 14,017 | 8,965 | 11,821 | 29,922 | 38,964 | 32 | 32 |
| `hpa-concurrency` | 3 | 84.4% | 90.4% | 90.2% | 81.2% | 87.0% | 27,308 | 8,328 | 9,504 | 40,800 | 20,637 | 32 | 32 |
| `predict-concurrency` | 1 | 86.2% | 88.6% | 90.0% | 81.0% | 85.0% | 10,036 | 8,741 | 12,794 | 29,345 | 29,985 | 32 | 32 |
| `predict-concurrency` | 2 | 83.7% | 93.3% | 90.1% | 82.5% | 86.7% | 12,464 | 2,407 | 6,572 | 19,740 | 38,964 | 32 | 31 |
| `predict-concurrency` | 3 | 86.2% | 90.8% | 91.1% | 83.6% | 87.0% | 16,803 | 7,480 | 8,679 | 25,025 | 20,637 | 32 | 32 |
