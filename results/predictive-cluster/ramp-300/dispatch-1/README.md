## The predictive HPA against the HPA on the cluster: ramp-300, first dispatch (run 50235889823)

Workload [ramp-300](../../../../workloads/ramp-300.json), 20 minutes, objective a first token within 2 s. Each seed is one run on a kind cluster (the real Horizontal Pod Autoscaler, Prometheus and prometheus-adapter, simulated vLLM pods) and four runs of the simulation on the same trace with the same settings: one with a single shared queue; one with a queue per pod, each request sent to a random ready pod when it arrives, as behind a Kubernetes Service; one with a queue per pod and the autoscaler acting on the signal as it was 30 s earlier, as the cluster's Prometheus scrape and rule intervals make it; and one with a queue per pod and that pipeline piece by piece: each pod scraped every 15 s at its own offset, a rule evaluated every 15 s at its own offset, and the autoscaler reading the latest evaluation. Each cell is the median over the seeds, with the lowest and highest in brackets. A `predict-` run is the HPA on the signal with a second, external metric beside it: the forecaster's pod forecasts the arrival rate one pod startup ahead from what Prometheus holds and publishes the signal's sum scaled by the forecast growth, Prometheus scrapes it and prometheus-adapter serves it; the HPA asks for the larger of the two. Its simulation is the model's predictive policy with the same horizon; in the scraped model the forecast also reaches the controller one scrape after it is made (`hop=15`), as the forecaster's own scrape delays it.

### `hpa-concurrency`

3 seeds (1, 2, 3). Pods start in 45 s, scale-down window 300 s.

| Metric | Cluster | One shared queue | Queue per pod | Queue per pod, lag | Queue per pod, scraped | Cluster minus one queue | Cluster minus queue per pod | Cluster minus queue per pod, lag | Cluster minus queue per pod, scraped |
|---|---|---|---|---|---|---|---|---|---|
| Goodput (TTFT within the objective) | 89.5% <sub>(89.1%–89.6%)</sub> | 94.7% <sub>(93.9%–97.5%)</sub> | 91.0% <sub>(91.0%–93.2%)</sub> | 89.8% <sub>(88.7%–89.8%)</sub> | 91.1% <sub>(88.4%–92.3%)</sub> | -5.2 points | -1.5 points | -0.3 points | -1.7 points |
| TTFT p50 (ms) | 230 <sub>(217–251)</sub> | 222 <sub>(212–226)</sub> | 254 <sub>(234–265)</sub> | 231 <sub>(225–257)</sub> | 238 <sub>(231–253)</sub> | +8 | -24 | -1 | -8 |
| TTFT p95 (ms) | 4,291 <sub>(3,538–11,357)</sub> | 2,057 <sub>(1,276–2,987)</sub> | 3,493 <sub>(3,235–3,512)</sub> | 7,356 <sub>(5,128–14,067)</sub> | 4,190 <sub>(3,415–7,690)</sub> | +2,234 | +797 | -3,066 | +101 |
| TTFT p99 (ms) | 10,638 <sub>(6,844–28,657)</sub> | 3,852 <sub>(2,534–6,678)</sub> | 7,158 <sub>(5,859–11,778)</sub> | 20,340 <sub>(11,137–40,375)</sub> | 18,942 <sub>(6,313–22,375)</sub> | +6,786 | +3,480 | -9,702 | -8,304 |
| Seconds the service was unhealthy | 310 <sub>(270–380)</sub> | 100 <sub>(70–120)</sub> | 320 <sub>(260–400)</sub> | 300 <sub>(270–320)</sub> | 290 <sub>(260–310)</sub> | +210 | -10 | +10 | +20 |
| Replica-seconds (cost) | 18,708 <sub>(17,142–23,105)</sub> | 16,499 <sub>(15,240–17,443)</sub> | 16,395 <sub>(15,765–17,370)</sub> | 20,580 <sub>(15,834–20,590)</sub> | 18,797 <sub>(16,860–22,964)</sub> | +2,209 | +2,313 | -1,872 | -89 |
| Peak pods | 26 <sub>(22–32)</sub> | 23 <sub>(18–25)</sub> | 19 <sub>(19–20)</sub> | 31 <sub>(20–32)</sub> | 26 <sub>(23–30)</sub> | +3 | +7 | -5 | 0 |
| Scale-ups | 7 <sub>(7–10)</sub> | 7 <sub>(7–8)</sub> | 7 <sub>(6–8)</sub> | 8 <sub>(7–8)</sub> | 8 <sub>(8–9)</sub> | 0 | 0 | -1 | -1 |
| Scale-downs | 4 <sub>(2–6)</sub> | 2 <sub>(1–2)</sub> | 3 <sub>(1–3)</sub> | 3 <sub>(3–4)</sub> | 1 <sub>(1–2)</sub> | +2 | +1 | +1 | +3 |
| Flaps | 0 <sub>(0–7)</sub> | 0 <sub>(0–1)</sub> | 0 | 0 <sub>(0–1)</sub> | 1 <sub>(0–2)</sub> | 0 | 0 | 0 | -1 |

Requests the cluster did not answer: 14 of 34,610.

### `predict-concurrency`

3 seeds (1, 2, 3). Pods start in 45 s, scale-down window 300 s.

| Metric | Cluster | One shared queue | Queue per pod | Queue per pod, lag | Queue per pod, scraped | Cluster minus one queue | Cluster minus queue per pod | Cluster minus queue per pod, lag | Cluster minus queue per pod, scraped |
|---|---|---|---|---|---|---|---|---|---|
| Goodput (TTFT within the objective) | 91.9% <sub>(91.8%–92.2%)</sub> | 99.0% <sub>(97.7%–99.7%)</sub> | 94.4% <sub>(93.3%–94.8%)</sub> | 92.7% <sub>(92.7%–92.9%)</sub> | 92.6% <sub>(90.5%–92.6%)</sub> | -7.1 points | -2.5 points | -0.8 points | -0.7 points |
| TTFT p50 (ms) | 220 <sub>(217–240)</sub> | 217 <sub>(215–217)</sub> | 237 <sub>(236–240)</sub> | 244 <sub>(223–248)</sub> | 226 <sub>(225–248)</sub> | +4 | -16 | -23 | -5 |
| TTFT p95 (ms) | 3,499 <sub>(2,813–3,994)</sub> | 855 <sub>(781–1,058)</sub> | 2,227 <sub>(2,083–2,779)</sub> | 2,954 <sub>(2,629–3,580)</sub> | 4,195 <sub>(2,925–6,777)</sub> | +2,644 | +1,272 | +545 | -696 |
| TTFT p99 (ms) | 8,157 <sub>(6,428–11,220)</sub> | 1,928 <sub>(1,340–3,319)</sub> | 5,684 <sub>(5,490–8,060)</sub> | 8,061 <sub>(5,419–19,238)</sub> | 18,942 <sub>(5,826–22,375)</sub> | +6,229 | +2,473 | +96 | -10,785 |
| Seconds the service was unhealthy | 300 <sub>(250–370)</sub> | 50 <sub>(30–90)</sub> | 260 <sub>(250–310)</sub> | 250 <sub>(250–350)</sub> | 240 <sub>(220–310)</sub> | +250 | +40 | +50 | +60 |
| Replica-seconds (cost) | 19,728 <sub>(17,958–20,914)</sub> | 15,045 <sub>(14,925–15,525)</sub> | 17,025 <sub>(16,725–17,799)</sub> | 16,875 <sub>(16,545–19,533)</sub> | 20,284 <sub>(16,515–21,978)</sub> | +4,683 | +2,703 | +2,853 | -556 |
| Peak pods | 27 <sub>(20–28)</sub> | 17 <sub>(17–18)</sub> | 22 <sub>(21–22)</sub> | 21 <sub>(20–28)</sub> | 32 <sub>(20–32)</sub> | +10 | +5 | +6 | -5 |
| Scale-ups | 9 <sub>(7–11)</sub> | 7 <sub>(6–7)</sub> | 7 <sub>(6–7)</sub> | 6 <sub>(6–8)</sub> | 8 <sub>(7–9)</sub> | +2 | +2 | +3 | +1 |
| Scale-downs | 3 <sub>(1–6)</sub> | 2 <sub>(1–2)</sub> | 3 | 4 <sub>(2–4)</sub> | 2 <sub>(2–4)</sub> | +1 | 0 | -1 | +1 |
| Flaps | 0 <sub>(0–1)</sub> | 0 | 0 <sub>(0–1)</sub> | 0 | 0 <sub>(0–1)</sub> | 0 | 0 | 0 | 0 |

Requests the cluster did not answer: 12 of 34,610.

### The predictive HPA against the HPA, on the cluster

Each signal run both ways on the same seeds: the HPA reading a pods metric through prometheus-adapter, and the same HPA reading the forecaster's scaled signal beside it and asking for the larger. A seed counts as better or worse when its two runs differ at all.

#### concurrency

Seeds 1, 2, 3.

| Metric | HPA | Predictive HPA | Predictive HPA minus HPA | Seed by seed |
|---|---|---|---|---|
| Goodput (TTFT within the objective) | 89.5% <sub>(89.1%–89.6%)</sub> | 91.9% <sub>(91.8%–92.2%)</sub> | +2.4 points | Predictive HPA better in 3, worse in 0 of 3 |
| TTFT p50 (ms) | 230 <sub>(217–251)</sub> | 220 <sub>(217–240)</sub> | -10 | Predictive HPA better in 3, worse in 0 of 3 |
| TTFT p95 (ms) | 4,291 <sub>(3,538–11,357)</sub> | 3,499 <sub>(2,813–3,994)</sub> | -792 | Predictive HPA better in 3, worse in 0 of 3 |
| TTFT p99 (ms) | 10,638 <sub>(6,844–28,657)</sub> | 8,157 <sub>(6,428–11,220)</sub> | -2,481 | Predictive HPA better in 3, worse in 0 of 3 |
| Seconds the service was unhealthy | 310 <sub>(270–380)</sub> | 300 <sub>(250–370)</sub> | -10 | Predictive HPA better in 3, worse in 0 of 3 |
| Replica-seconds (cost) | 18,708 <sub>(17,142–23,105)</sub> | 19,728 <sub>(17,958–20,914)</sub> | +1,020 | Predictive HPA better in 1, worse in 2 of 3 |
| Peak pods | 26 <sub>(22–32)</sub> | 27 <sub>(20–28)</sub> | +1 | Predictive HPA higher in 1, lower in 2 of 3 |
| Scale-ups | 7 <sub>(7–10)</sub> | 9 <sub>(7–11)</sub> | +2 | Predictive HPA higher in 2, lower in 0 of 3 |
| Scale-downs | 4 <sub>(2–6)</sub> | 3 <sub>(1–6)</sub> | -1 | Predictive HPA higher in 0, lower in 2 of 3 |
| Flaps | 0 <sub>(0–7)</sub> | 0 <sub>(0–1)</sub> | 0 | Predictive HPA higher in 0, lower in 1 of 3 |

### The forecaster on the cluster

How late the forecaster saw the arrival rate (the delay at which the run's own trace, over the same 30 s window, best matches the rate it measured through Prometheus, and the mean difference there), its looks, and the share of the HPA's reads within the workload in which the forecast was above the signal: the reads in which the forecast, not the signal, could have set the count.

| Policy | Seed | Rate seen late by | Mean difference (requests/s) | Looks (failed) | Forecast above the signal |
|---|---|---|---|---|---|
| `predict-concurrency` | 1 | 10 s | 0.36 | 86 (0) | 45% of reads |
| `predict-concurrency` | 2 | 12 s | 0.28 | 86 (0) | 55% of reads |
| `predict-concurrency` | 3 | 12 s | 0.33 | 86 (0) | 48% of reads |

### Run by run

| Policy | Seed | Goodput, cluster | Goodput, one queue | Goodput, queue per pod | Goodput, queue per pod, lag | Goodput, queue per pod, scraped | TTFT p95 (ms), cluster | TTFT p95 (ms), one queue | TTFT p95 (ms), queue per pod | TTFT p95 (ms), queue per pod, lag | TTFT p95 (ms), queue per pod, scraped | Pods at peak, cluster | Pods at peak, simulation |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `hpa-concurrency` | 1 | 89.1% | 93.9% | 93.2% | 88.7% | 88.4% | 11,357 | 2,987 | 3,493 | 14,067 | 7,690 | 32 | 23 |
| `hpa-concurrency` | 2 | 89.6% | 94.7% | 91.0% | 89.8% | 92.3% | 4,291 | 2,057 | 3,235 | 5,128 | 4,190 | 26 | 25 |
| `hpa-concurrency` | 3 | 89.5% | 97.5% | 91.0% | 89.8% | 91.1% | 3,538 | 1,276 | 3,512 | 7,356 | 3,415 | 22 | 18 |
| `predict-concurrency` | 1 | 91.9% | 97.7% | 93.3% | 92.7% | 90.5% | 3,994 | 1,058 | 2,779 | 3,580 | 6,777 | 28 | 18 |
| `predict-concurrency` | 2 | 91.8% | 99.0% | 94.4% | 92.7% | 92.6% | 3,499 | 855 | 2,227 | 2,629 | 4,195 | 27 | 17 |
| `predict-concurrency` | 3 | 92.2% | 99.7% | 94.8% | 92.9% | 92.6% | 2,813 | 781 | 2,083 | 2,954 | 2,925 | 20 | 17 |
