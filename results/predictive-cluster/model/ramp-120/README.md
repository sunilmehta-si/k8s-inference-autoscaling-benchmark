## Does the forecast help on the cluster? The model, before the cluster (ramp-120)

Workload [ramp-120](../../../../workloads/ramp-120.json): 17 minutes, about 9,429 requests in a run. The objective is a first token within 2 s. A pool may grow to 32 pods.

Each cell is the median of 8 runs, with the lowest and highest in brackets. Every policy replays the same seeded trace in each run; the seeds differ between runs.

| Policy | Spec | Fewest pods | Pod startup | Decides every |
|---|---|---|---|---|
| `hpa-concurrency` | `hpa-concurrency=hpa-concurrency:route=pod,scrape=15` | 2 | 45 s | 15 s |
| `predict-concurrency` | `predict-concurrency=predict-concurrency:route=pod,scrape=15,hop=15` | 2 | 45 s | 15 s |
| `predict-no-hop` | `predict-no-hop=predict-concurrency:route=pod,scrape=15` | 2 | 45 s | 15 s |

| Metric | `hpa-concurrency` | `predict-concurrency` | `predict-no-hop` |
|---|---|---|---|
| TTFT p50 (ms) <sub>lower is better</sub> | 235 <sub>(224–239)</sub> | 236 <sub>(224–239)</sub> | **231 <sub>(222–239)</sub>** |
| TTFT p95 (ms) <sub>lower is better</sub> | 29,006 <sub>(20,637–50,286)</sub> | 26,130 <sub>(20,637–50,286)</sub> | **18,660 <sub>(15,674–49,671)</sub>** |
| TTFT p99 (ms) <sub>lower is better</sub> | 50,412 <sub>(35,661–73,975)</sub> | 44,493 <sub>(35,661–73,975)</sub> | **38,045 <sub>(31,144–70,781)</sub>** |
| Goodput (TTFT within the objective) <sub>higher is better</sub> | 84.8% <sub>(83.2%–87.0%)</sub> | 84.8% <sub>(83.2%–87.0%)</sub> | **86.4% <sub>(83.4%–88.1%)</sub>** |
| Seconds the service was unhealthy <sub>lower is better</sub> | 250 <sub>(210–310)</sub> | 250 <sub>(210–310)</sub> | **225 <sub>(210–310)</sub>** |
| Replica-seconds (cost) <sub>lower is better</sub> | 18,862 <sub>(18,270–19,290)</sub> | 19,155 <sub>(18,630–19,590)</sub> | **18,818 <sub>(18,510–19,155)</sub>** |
| Replica-seconds per good request <sub>lower is better</sub> | 2.35 <sub>(2.23–2.49)</sub> | 2.39 <sub>(2.28–2.55)</sub> | **2.30 <sub>(2.22–2.49)</sub>** |
| Mean replicas | 18.5 <sub>(17.9–18.9)</sub> | 18.8 <sub>(18.3–19.2)</sub> | 18.4 <sub>(18.1–18.8)</sub> |
| Peak replicas | 32 | 32 | 32 |
| Longest queue (requests) <sub>lower is better</sub> | 376 <sub>(282–512)</sub> | 372 <sub>(282–512)</sub> | **297 <sub>(274–512)</sub>** |
| Scale-ups | 6 <sub>(5–6)</sub> | 6 <sub>(5–7)</sub> | 6 <sub>(5–7)</sub> |
| Scale-downs | 4 <sub>(3–6)</sub> | 4 <sub>(2–6)</sub> | 4 <sub>(2–5)</sub> |
| Flaps (a scale-up within 120 s of a scale-down) | 0 | 0 | 0 |

**Differences that held in every one of the 8 runs**

| Metric | Policy | Better than, in every run |
|---|---|---|
| TTFT p95 (ms) | `predict-no-hop` | `hpa-concurrency`, `predict-concurrency` |
| Goodput (TTFT within the objective) | `predict-no-hop` | `hpa-concurrency`, `predict-concurrency` |
| Replica-seconds (cost) | `hpa-concurrency` | `predict-concurrency` |
| Replica-seconds (cost) | `predict-no-hop` | `predict-concurrency` |
| Replica-seconds per good request | `hpa-concurrency` | `predict-concurrency` |
| Replica-seconds per good request | `predict-no-hop` | `predict-concurrency` |
