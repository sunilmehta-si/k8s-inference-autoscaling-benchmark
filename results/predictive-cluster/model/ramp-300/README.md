## Does the forecast help on the cluster? The model, before the cluster (ramp-300)

Workload [ramp-300](../../../../workloads/ramp-300.json): 20 minutes, about 11,492 requests in a run. The objective is a first token within 2 s. A pool may grow to 32 pods.

Each cell is the median of 8 runs, with the lowest and highest in brackets. Every policy replays the same seeded trace in each run; the seeds differ between runs.

| Policy | Spec | Fewest pods | Pod startup | Decides every |
|---|---|---|---|---|
| `hpa-concurrency` | `hpa-concurrency=hpa-concurrency:route=pod,scrape=15` | 2 | 45 s | 15 s |
| `predict-concurrency` | `predict-concurrency=predict-concurrency:route=pod,scrape=15,hop=15` | 2 | 45 s | 15 s |
| `predict-no-hop` | `predict-no-hop=predict-concurrency:route=pod,scrape=15` | 2 | 45 s | 15 s |

| Metric | `hpa-concurrency` | `predict-concurrency` | `predict-no-hop` |
|---|---|---|---|
| TTFT p50 (ms) <sub>lower is better</sub> | 236 <sub>(225–253)</sub> | **227 <sub>(217–248)</sub>** | 230 <sub>(220–234)</sub> |
| TTFT p95 (ms) <sub>lower is better</sub> | 5,002 <sub>(3,253–12,690)</sub> | 3,915 <sub>(2,802–11,975)</sub> | **2,932 <sub>(2,272–6,338)</sub>** |
| TTFT p99 (ms) <sub>lower is better</sub> | 18,895 <sub>(6,313–28,471)</sub> | 14,877 <sub>(5,826–28,471)</sub> | **10,462 <sub>(6,431–26,231)</sub>** |
| Goodput (TTFT within the objective) <sub>higher is better</sub> | 90.9% <sub>(86.0%–92.4%)</sub> | 92.6% <sub>(90.0%–93.9%)</sub> | **93.5% <sub>(90.7%–94.4%)</sub>** |
| Seconds the service was unhealthy <sub>lower is better</sub> | 300 <sub>(260–320)</sub> | **240 <sub>(210–310)</sub>** | 265 <sub>(220–320)</sub> |
| Replica-seconds (cost) <sub>lower is better</sub> | 19,865 <sub>(16,860–23,129)</sub> | **19,252 <sub>(16,515–21,978)</sub>** | 19,301 <sub>(16,635–22,228)</sub> |
| Replica-seconds per good request <sub>lower is better</sub> | 1.90 <sub>(1.58–2.38)</sub> | 1.81 <sub>(1.53–2.13)</sub> | **1.80 <sub>(1.52–2.12)</sub>** |
| Mean replicas | 16.6 <sub>(14.1–19.3)</sub> | 16.0 <sub>(13.8–18.3)</sub> | 16.1 <sub>(13.9–18.5)</sub> |
| Peak replicas | 28 <sub>(20–32)</sub> | 28 <sub>(20–32)</sub> | 25 <sub>(20–32)</sub> |
| Longest queue (requests) <sub>lower is better</sub> | 130 <sub>(46–202)</sub> | 103 <sub>(44–202)</sub> | **82 <sub>(38–140)</sub>** |
| Scale-ups | 8 <sub>(6–11)</sub> | 8 <sub>(7–9)</sub> | 8 <sub>(7–9)</sub> |
| Scale-downs | 2 <sub>(1–3)</sub> | 2 <sub>(1–5)</sub> | 2 <sub>(1–4)</sub> |
| Flaps (a scale-up within 120 s of a scale-down) | 1 <sub>(0–3)</sub> | 0 <sub>(0–1)</sub> | 0 <sub>(0–8)</sub> |

**Differences that held in every one of the 8 runs**

| Metric | Policy | Better than, in every run |
|---|---|---|
| Goodput (TTFT within the objective) | `predict-concurrency` | `hpa-concurrency` |
| Goodput (TTFT within the objective) | `predict-no-hop` | `hpa-concurrency` |
