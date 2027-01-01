"""Set the cluster's runs beside the simulation's, seed by seed.

The simulation is run here, not read from a file: for each cluster run it gets the same workload, the same seed (so the
same trace), the same policy and the same pod startup, minimum, maximum, scale-down window and, for a `predict-` run,
forecast horizon the cluster was given. Any difference is then the model's, not the setup's. It is run four times: with
one shared queue, the default; with a queue per pod (`route=pod`), which is closer to a Kubernetes Service; with a
queue per pod and the cluster's metrics lag (`lag=METRICS_LAG_S`): Prometheus scrapes every 15 s and the recording
rules the adapter serves are evaluated every 15 s, so the autoscaler acts on a signal up to 30 s old
(deploy/monitoring.yaml; a test holds the two together); and with a queue per pod and that pipeline modelled piece by
piece (`scrape=SCRAPE_S`): each pod scraped every 15 s at its own offset, a rule evaluated every 15 s at its own
offset, and the autoscaler reading the latest evaluation."""
from __future__ import annotations

import json
import statistics
from pathlib import Path

from . import report
from .experiment import run_matrix
from .policies import Bounds
from .spec import parse
from .workload import Workload, generate

METRICS_LAG_S = 30.0   # scrape interval + rule evaluation interval in deploy/monitoring.yaml
SCRAPE_S = 15.0        # the scrape interval, which is also the rule evaluation interval, in deploy/monitoring.yaml
MODELS = ("simulation", "simulation_pods", "simulation_lag", "simulation_scrape")

COMPARED = [
    ("goodput", "Goodput (TTFT within the objective)", lambda v: f"{v * 100:.1f}%"),
    ("ttft_p50_ms", "TTFT p50 (ms)", lambda v: f"{v:,.0f}"),
    ("ttft_p95_ms", "TTFT p95 (ms)", lambda v: f"{v:,.0f}"),
    ("ttft_p99_ms", "TTFT p99 (ms)", lambda v: f"{v:,.0f}"),
    ("unhealthy_s", "Seconds the service was unhealthy", lambda v: f"{v:,.0f}"),
    ("replica_seconds", "Replica-seconds (cost)", lambda v: f"{v:,.0f}"),
    ("peak_replicas", "Peak pods", lambda v: f"{v:,.0f}"),
    ("scale_ups", "Scale-ups", lambda v: f"{v:,.0f}"),
    ("scale_downs", "Scale-downs", lambda v: f"{v:,.0f}"),
    ("flaps", "Flaps", lambda v: f"{v:,.0f}"),
]


def autoscaled(policy: str) -> bool:
    """Whether a policy has an autoscaler, and so a scale-down window: the HPA's on a pods or an external metric, the
    one KEDA creates, or the predictive HPA with the forecast beside the signal."""
    return policy.startswith(("hpa-", "keda-", "external-", "predict-"))


# Which way is better for the metrics that have one: +1 higher, -1 lower. The others (pods, scaling events) are reported
# as higher or lower without a verdict.
BETTER = {"goodput": 1, "ttft_p50_ms": -1, "ttft_p95_ms": -1, "ttft_p99_ms": -1, "unhealthy_s": -1, "replica_seconds": -1}


# The ways a signal can reach the autoscaler, as policy prefixes, with the names the report gives them.
PATHS = {"hpa": "HPA", "keda": "KEDA", "external": "External HPA", "predict": "Predictive HPA"}
# Which paths a report sets against which: KEDA and the external HPA each against the HPA, then KEDA against the
# external HPA, which share the controller's arithmetic and differ only in who serves the sum.
# The predictive HPA is set against the HPA on the same signal: the same controller, with the forecast beside it.
MATCHUPS = (("keda", "hpa"), ("external", "hpa"), ("keda", "external"), ("predict", "hpa"))
MATCHUP_TITLE = {("keda", "hpa"): "KEDA against the HPA", ("external", "hpa"): "The external HPA against the HPA",
                 ("keda", "external"): "KEDA against the external HPA",
                 ("predict", "hpa"): "The predictive HPA against the HPA"}
MATCHUP_SETUP = {
    ("keda", "hpa"): "the HPA reading a pods metric through prometheus-adapter, and the HPA KEDA creates reading the sum "
                     "over the pods as an external metric",
    ("external", "hpa"): "the HPA reading a pods metric through prometheus-adapter, and the HPA reading the sum over the "
                         "pods as an external metric from the same adapter",
    ("keda", "external"): "the HPA reading the sum over the pods as an external metric from prometheus-adapter, and the "
                          "HPA KEDA creates reading the same sum from KEDA",
    ("predict", "hpa"): "the HPA reading a pods metric through prometheus-adapter, and the same HPA reading the "
                        "forecaster's scaled signal beside it and asking for the larger",
}


def pairs(doc: dict, challenger: str = "keda", baseline: str = "hpa") -> list[tuple[str, list[dict], list[dict]]]:
    """(signal, baseline rows, challenger rows) for every signal run both ways, on the seeds both ran, in seed order."""
    out = []
    for policy in sorted({r["policy"] for r in doc["rows"] if r["policy"].startswith(f"{challenger}-")}):
        signal = policy[len(challenger) + 1:]
        theirs = {r["seed"]: r for r in doc["rows"] if r["policy"] == policy}
        ours = {r["seed"]: r for r in doc["rows"] if r["policy"] == f"{baseline}-{signal}"}
        seeds = sorted(theirs.keys() & ours.keys())
        if seeds:
            out.append((signal, [ours[s] for s in seeds], [theirs[s] for s in seeds]))
    return out


def _seed_by_seed(base: list[float], other: list[float], key: str, name: str = "KEDA") -> str:
    n = len(base)
    if key in BETTER:
        better = sum((k - h) * BETTER[key] > 0 for h, k in zip(base, other))
        worse = sum((k - h) * BETTER[key] < 0 for h, k in zip(base, other))
        return f"{name} better in {better}, worse in {worse} of {n}"
    higher = sum(k > h for h, k in zip(base, other))
    lower = sum(k < h for h, k in zip(base, other))
    return f"{name} higher in {higher}, lower in {lower} of {n}"


def matchup_section(doc: dict, challenger: str, baseline: str) -> list[str]:
    """One path against another on the cluster, signal by signal and seed by seed: the same signal, target, bounds and
    window, so a difference is the path the signal takes. Empty when no signal was run both ways."""
    found = pairs(doc, challenger, baseline)
    if not found:
        return []
    a, b = PATHS[challenger], PATHS[baseline]
    lines = [f"### {MATCHUP_TITLE[(challenger, baseline)]}, on the cluster", "",
             f"Each signal run both ways on the same seeds: {MATCHUP_SETUP[(challenger, baseline)]}. A seed counts as better "
             "or worse when its two runs differ at all.", ""]
    for signal, base, other in found:
        lines += [f"#### {signal}", "", f"Seeds {', '.join(str(r['seed']) for r in base)}.", "",
                  f"| Metric | {b} | {a} | {a} minus {b} | Seed by seed |", "|---|---|---|---|---|"]
        for key, name, fmt in COMPARED:
            h = [r["cluster"][key] for r in base]
            k = [r["cluster"][key] for r in other]
            lines.append(f"| {name} | {_cell(h, fmt)} | {_cell(k, fmt)} | {_diff(k, h, key, fmt)} | {_seed_by_seed(h, k, key, a)} |")
        lines.append("")
    return lines


def keda_section(doc: dict) -> list[str]:
    """Every matchup the comparison holds, KEDA against the HPA first."""
    return [line for challenger, baseline in MATCHUPS for line in matchup_section(doc, challenger, baseline)]


def true_rate(arrivals: list[float], t: float, window_s: float = 30.0, since: float = 0.0) -> float:
    """Requests per second that arrived in the window before second `t`, from the trace: what the forecaster's measured
    rate would be with no metrics path at all. Looks that began at second `since` have no more than `t - since` seconds
    to measure over."""
    span = min(t - since, window_s)
    if span <= 0:
        return 0.0
    return sum(1 for a in arrivals if t - span < a <= t) / span


def rate_delay(rows: list[list], arrivals: list[float], duration_s: float, max_delay_s: int = 60,
               window_s: float = 30.0) -> tuple[int, float] | None:
    """How far the forecaster's measured rate trails the trace: the delay in whole seconds (0 to max_delay_s) at which
    the trace's own trailing rate best matches it (least mean absolute difference), and that difference. Only the
    forecaster's looks within the workload, with a rate, count. None when there are fewer than three.

    The forecaster's first look, the one with no rate, is before the first request, so its window is whole from the
    start of the workload: seen `delay` late, its looks began `delay` before that first one."""
    looks = [(t, rate) for t, rate, *_ in rows if rate is not None and 0 <= t <= duration_s]
    if len(looks) < 3:
        return None
    best = None
    for delay in range(max_delay_s + 1):
        since = rows[0][0] - delay if rows[0][1] is None else 0.0
        error = statistics.mean(abs(rate - true_rate(arrivals, t - delay, window_s, since)) for t, rate in looks)
        if best is None or error < best[1] - 1e-12:
            best = (delay, error)
    return best


def forecast_led(hpa_rows: list[list], columns: list[str], signal: str, duration_s: float) -> float | None:
    """The share of the HPA's reads, within the workload, in which the forecast was above the signal it scales: the
    reads in which the forecast, not the signal, could have set the count. None when there are none."""
    if signal not in columns or f"forecast_{signal}" not in columns:
        return None
    i, j = columns.index(signal), columns.index(f"forecast_{signal}")
    reads = [r for r in hpa_rows if 0 <= r[0] <= duration_s and r[i] is not None and r[j] is not None]
    if not reads:
        return None
    return sum(1 for r in reads if r[j] > r[i]) / len(reads)


def forecast_check(run: dict, workload: Workload) -> dict | None:
    """What a predict- run's forecaster did: how late it saw the rate (against the run's own trace), how many looks
    failed, and how often the HPA read a forecast above the signal. None for any other run."""
    if "forecasts" not in run:
        return None
    signal = run["summary"]["policy"].removeprefix("predict-")
    arrivals = [r.arrival for r in generate(workload, run["summary"]["seed"])]
    found = rate_delay(run["forecasts"]["rows"], arrivals, workload.duration_s)
    hpa = run.get("hpa_metrics", {"columns": [], "rows": []})
    return {"rate_delay_s": found[0] if found else None, "rate_error": round(found[1], 4) if found else None,
            "failed_looks": run["forecasts"]["failures"], "looks": len(run["forecasts"]["rows"]),
            "forecast_led": forecast_led(hpa["rows"], hpa["columns"], signal, workload.duration_s)}


def forecaster_section(doc: dict) -> list[str]:
    """The forecaster of every predict- run: empty when there is none."""
    rows = [r for r in doc["rows"] if r.get("forecast")]
    if not rows:
        return []
    lines = ["### The forecaster on the cluster", "",
             "How late the forecaster saw the arrival rate (the delay at which the run's own trace, over the same 30 s "
             "window, best matches the rate it measured through Prometheus, and the mean difference there), its looks, "
             "and the share of the HPA's reads within the workload in which the forecast was above the signal: the reads "
             "in which the forecast, not the signal, could have set the count.", "",
             "| Policy | Seed | Rate seen late by | Mean difference (requests/s) | Looks (failed) | Forecast above the signal |",
             "|---|---|---|---|---|---|"]
    for r in rows:
        f = r["forecast"]
        delay = "n/a" if f["rate_delay_s"] is None else f"{f['rate_delay_s']} s"
        error = "n/a" if f["rate_error"] is None else f"{f['rate_error']:.2f}"
        led = "n/a" if f["forecast_led"] is None else f"{f['forecast_led'] * 100:.0f}% of reads"
        lines.append(f"| `{r['policy']}` | {r['seed']} | {delay} | {error} | {f['looks']} ({f['failed_looks']}) | {led} |")
    return lines + [""]


def verdict(docs: list[dict], challenger: str, baseline: str, key: str = "goodput") -> dict:
    """The methodology's rule for a claim on the cluster, over several dispatches of the same seeds: the challenger is
    better (or worse) only when it is so on every seed of every dispatch; anything else is not separable from the
    run-to-run spread. Returns the verdict with the count of seeds each way, per dispatch. Only a metric with a better
    direction has a verdict: more pods or more scaling events is neither better nor worse."""
    if key not in BETTER:
        raise ValueError(f"{key!r} has no better direction to judge; choose from {', '.join(BETTER)}")
    if challenger == baseline:   # every seed ties with itself, which read as "not separable from the run-to-run spread"
        raise ValueError(f"{challenger} against itself is no comparison: give a challenger and another baseline")
    direction = BETTER[key]
    seen = []
    for doc in docs:
        # The same runs given twice (one directory named twice, or a copy) would pass the rule with one dispatch's luck.
        # Only the two policies judged count: the same runs beside a third policy are still the same runs.
        runs = sorted((r["policy"], r["seed"], json.dumps(r["cluster"], sort_keys=True)) for r in doc["rows"]
                      if r["policy"] in (challenger, baseline))
        if runs in seen:
            raise ValueError("the same dispatch is given twice: a claim needs separate dispatches of the same seeds")
        seen.append(runs)
    # Dispatches of the same comparison: one workload, and below, the same seeds. One dispatch of each of two ramps is
    # not two dispatches of either, and "every seed of every dispatch" cannot be said of a seed one dispatch never ran.
    workloads = sorted({str(doc["workload"]["name"]) for doc in docs if isinstance(doc.get("workload"), dict)})
    if len(workloads) > 1:
        raise ValueError(f"the dispatches are of different workloads ({', '.join(workloads)}): a claim needs separate "
                         "dispatches of the same comparison")
    measured = [doc["workload"] for doc in docs if isinstance(doc.get("workload"), dict)]
    for other in measured[1:]:   # the same name, edited in between: each side was judged by its own objective
        found = _different_setting(measured[0], other, ("duration_s", "slo_ttft_s"))
        if found:
            raise ValueError(f"the dispatches' {workloads[0]} workloads differ: {found}. A claim needs separate dispatches "
                             "of the same comparison")
    for policy in (baseline, challenger):   # nor is a dispatch with another startup, bounds, window or horizon
        rows = [r for doc in docs for r in doc["rows"] if r["policy"] == policy]
        for row in rows[1:]:
            found = _different_setting(rows[0].get("config", {}), row.get("config", {}), SETTINGS + ("horizon_s",))
            if found:
                raise ValueError(f"the dispatches ran {policy} with different settings: {found}. A claim needs separate "
                                 "dispatches of the same comparison")
    per_dispatch, judged = [], []
    for doc in docs:
        theirs = {r["seed"]: r["cluster"][key] for r in doc["rows"] if r["policy"] == challenger}
        ours = {r["seed"]: r["cluster"][key] for r in doc["rows"] if r["policy"] == baseline}
        seeds = sorted(theirs.keys() & ours.keys())
        if not seeds:
            raise ValueError(f"a dispatch has no seed with both {challenger} and {baseline}")
        better = sum((theirs[s] - ours[s]) * direction > 0 for s in seeds)
        worse = sum((theirs[s] - ours[s]) * direction < 0 for s in seeds)
        per_dispatch.append({"seeds": len(seeds), "better": better, "worse": worse})
        judged.append(seeds)
    if any(seeds != judged[0] for seeds in judged):
        raise ValueError("not the same seeds in every dispatch ("
                         + "; ".join(", ".join(map(str, seeds)) for seeds in judged)
                         + f"): a claim needs {challenger} and {baseline} on the same seeds each time")
    if len(docs) < 2:
        result = "one dispatch: no claim"
    elif all(d["better"] == d["seeds"] for d in per_dispatch):
        result = "better on every seed of every dispatch"
    elif all(d["worse"] == d["seeds"] for d in per_dispatch):
        result = "worse on every seed of every dispatch"
    else:
        result = "not separable from the run-to-run spread"
    return {"verdict": result, "dispatches": per_dispatch}


def load_cluster_runs(directory: str | Path) -> list[dict]:
    found: dict[tuple, Path] = {}
    runs = []
    for path in sorted(Path(directory).glob("**/*.json")):
        run = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(run, dict) or not isinstance(run.get("summary"), dict) or run["summary"].get("source") != "cluster":
            continue
        # Two dispatches downloaded into one directory give each seed twice: the medians would be over both, and a
        # policy run on 3 seeds would read as 6.
        key = (run["summary"].get("policy"), run["summary"].get("seed"))
        if key in found:
            raise ValueError(f"{key[0]} seed {key[1]} is in both {found[key]} and {path}: compare one dispatch at a time")
        found[key] = path
        runs.append(run)
    if not runs:
        raise ValueError(f"no cluster runs in {directory}")
    return runs


def simulate_like(run: dict, workload: Workload, pod_queues: bool = False, lag_s: float = 0.0, scrape_s: float = 0.0) -> dict:
    """The simulation's summary for the cluster run's policy, seed and settings."""
    cfg = run["config"]
    policy = run["summary"]["policy"]
    options = (f"startup={cfg['startup_s']:g}" + (f",down={cfg['down_window_s']:g}" if autoscaled(policy) else "")
               + (",route=pod" if pod_queues else "") + (f",lag={lag_s:g}" if lag_s else "") + (f",scrape={scrape_s:g}" if scrape_s else "")
               # The scraped model is the cluster's pipeline piece by piece, and a predict- run's forecast takes one more
               # piece: Prometheus scrapes the forecaster before the adapter can serve what it published.
               + (f",hop={scrape_s:g}" if scrape_s and policy.startswith("predict-") else "")
               # The forecaster's horizon is HORIZON_S, one pod startup unless the run set another: the model looks as far.
               + (f",horizon={cfg['horizon_s']:g}" if policy.startswith("predict-") and "horizon_s" in cfg else ""))
    spec = parse(f"{policy}:{options}")
    rows, _ = run_matrix(workload, [spec], [run["summary"]["seed"]], Bounds(cfg["min_replicas"], cfg["max_replicas"]))
    return {k: v for k, v in rows[0].items() if k not in ("policy", "seed")}


def models(run: dict, workload: Workload) -> dict[str, dict]:
    """The four models' summaries for one cluster run."""
    return {"simulation": simulate_like(run, workload),
            "simulation_pods": simulate_like(run, workload, pod_queues=True),
            "simulation_lag": simulate_like(run, workload, pod_queues=True, lag_s=METRICS_LAG_S),
            "simulation_scrape": simulate_like(run, workload, pod_queues=True, scrape_s=SCRAPE_S)}


SETTINGS = ("startup_s", "min_replicas", "max_replicas", "down_window_s")   # what a run's scripts were told, in its config


def _different_setting(a: dict, b: dict, keys: tuple[str, ...] = SETTINGS) -> str | None:
    """The first setting two runs' configs differ in, as "startup_s 20 and 60", or None. One a run does not record is
    not a difference."""
    for key in keys:
        if key in a and key in b and a[key] != b[key]:
            return f"{key} {a[key]:g} and {b[key]:g}"
    return None


def _refuse_mixed_settings(cluster_runs: list[dict]) -> None:
    """The report gives a policy one startup and window for all of its seeds, and sets the paths of one signal against
    each other as the same setup but for the path: runs that break either are not one comparison."""
    first: dict[str, dict] = {}
    for run in cluster_runs:
        policy = run["summary"]["policy"]
        for group in (policy, policy.partition("-")[2] if autoscaled(policy) else policy):
            other = first.setdefault(group, run)
            # A forecast's horizon is a setting of a predict- run alone, so only seeds of the same policy can differ in it.
            found = _different_setting(other["config"], run["config"], SETTINGS + ("horizon_s",))
            if found:
                raise ValueError(f"{other['summary']['policy']} seed {other['summary']['seed']} and {policy} seed "
                                 f"{run['summary']['seed']} had different settings: {found}. Compare them apart")


def build(title: str, workload: Workload, cluster_runs: list[dict]) -> dict:
    # Each run records the workload it replayed. Set beside another workload's trace it is compared with a simulation of
    # requests it never sent, and every number in the report says so without a word.
    other = sorted({r["config"].get("workload") for r in cluster_runs} - {workload.name}, key=str)
    if other:
        raise ValueError(f"cluster runs of {', '.join(map(str, other))} cannot be compared on {workload.name}: "
                         "give the workload they replayed")
    cluster_runs = sorted(cluster_runs, key=lambda r: (r["summary"]["policy"], r["summary"]["seed"]))
    _refuse_mixed_settings(cluster_runs)
    rows = []
    for run in cluster_runs:
        summary = {k: v for k, v in run["summary"].items() if k not in ("policy", "seed", "source")}
        row = {"policy": run["summary"]["policy"], "seed": run["summary"]["seed"], "config": run["config"],
               "cluster": summary, **models(run, workload), "client": run["client"], "events": run["events"]}
        checked = forecast_check(run, workload)
        if checked is not None:
            row["forecast"] = checked
        rows.append(row)
    return {"title": title, "workload": {"name": workload.name, "duration_s": workload.duration_s, "slo_ttft_s": workload.slo_ttft_s},
            "rows": rows}


def rebuild(doc: dict, workload: Workload) -> dict:
    """The comparison with its models run again: the cluster's side is kept, the simulation's side is recomputed, so a
    change to the model (or a new one) reaches a committed comparison without the cluster's raw runs. Each model goes
    back where the row had it and a new one goes last, so an unchanged model writes the same file, byte for byte."""
    if doc["workload"]["name"] != workload.name:
        raise ValueError(f"the comparison is of {doc['workload']['name']}, not {workload.name}")
    for key in ("duration_s", "slo_ttft_s"):   # the cluster's side was measured over, and judged by, the recorded ones
        if key in doc["workload"] and doc["workload"][key] != getattr(workload, key):
            raise ValueError(f"the comparison's {workload.name} has {key} {doc['workload'][key]:g}, and the workload given "
                             f"has {getattr(workload, key):g}: the cluster's runs were measured with the first")
    rows = []
    for row in doc["rows"]:
        run = {"config": row["config"], "summary": {"policy": row["policy"], "seed": row["seed"]}}
        fresh = models(run, workload)
        rows.append({**{k: fresh.get(k, v) for k, v in row.items()}, **fresh})
    return {**doc, "rows": rows}


def _cell(values: list[float], fmt) -> str:
    median = statistics.median(values)
    lo, hi = min(values), max(values)
    return fmt(median) if lo == hi else f"{fmt(median)} <sub>({fmt(lo)}–{fmt(hi)})</sub>"


def _diff(cluster: list[float], model: list[float], key: str, fmt) -> str:
    diff = statistics.median(cluster) - statistics.median(model)
    text = fmt(diff) if key != "goodput" else f"{diff * 100:.1f} points"
    # A difference that rounds to nothing is written as nothing, not "-0" or "+0.0 points": the sign is the rounded one.
    if not any(c in "123456789" for c in text):
        return text.lstrip("-")
    return ("+" if diff > 0 else "") + text


def _own_horizon(row: dict) -> float | None:
    """How far ahead a predict- run forecast, when HORIZON_S set something other than one pod startup; None otherwise."""
    config = row["config"]
    horizon = config.get("horizon_s", config["startup_s"])
    return horizon if row["policy"].startswith("predict-") and horizon != config["startup_s"] else None


def markdown(doc: dict, workloads: str = "../../workloads") -> str:
    w = doc["workload"]
    policies = sorted({r["policy"] for r in doc["rows"]})
    lines = [f"## {doc['title']}", "",
             f"Workload [{w['name']}]({workloads}/{w['name']}.json), {report.minutes(w['duration_s'])} minutes, objective a first token within "
             f"{w['slo_ttft_s']:g} s. Each seed is one run on a kind cluster (the real Horizontal Pod Autoscaler, Prometheus and "
             "prometheus-adapter, simulated vLLM pods) and four runs of the simulation on the same trace with the same settings: "
             "one with a single shared queue; one with a queue per pod, each request sent to a random ready pod when it "
             "arrives, as behind a Kubernetes Service; one with a queue per pod and the autoscaler acting on the signal "
             f"as it was {METRICS_LAG_S:g} s earlier, as the cluster's Prometheus scrape and rule intervals make it; and one with a "
             f"queue per pod and that pipeline piece by piece: each pod scraped every {SCRAPE_S:g} s at its own offset, a rule "
             f"evaluated every {SCRAPE_S:g} s at its own offset, and the autoscaler reading the latest evaluation. Each cell is the "
             "median over the seeds, with the lowest and highest in brackets."
             + (" A `keda-` run has KEDA in place of prometheus-adapter: KEDA's operator sums the recorded series in "
                "Prometheus, and the autoscaler it creates reads that sum as an external metric, averaged over every pod "
                "the Deployment has; its simulation is the same controller reading that metric."
                if any(r["policy"].startswith("keda-") for r in doc["rows"]) else "")
             + (" An `external-` run is the HPA reading that same sum from prometheus-adapter as an external metric: "
                "KEDA's arithmetic on the adapter's path, with the same simulation as a `keda-` run."
                if any(r["policy"].startswith("external-") for r in doc["rows"]) else "")
             + (" A `predict-` run is the HPA on the signal with a second, external metric beside it: the forecaster's "
                "pod forecasts the arrival rate "
                + ("one pod startup ahead" if all(_own_horizon(r) is None for r in doc["rows"])
                   else "ahead, one pod startup unless its section below says otherwise,")
                + " from what Prometheus holds and publishes the "
                "signal's sum scaled by the forecast growth, Prometheus scrapes it and prometheus-adapter serves it; the "
                "HPA asks for the larger of the two. Its simulation is the model's predictive policy with the same "
                "horizon; in the scraped model the forecast also reaches the controller one scrape after it is made "
                f"(`hop={SCRAPE_S:g}`), as the forecaster's own scrape delays it."
                if any(r["policy"].startswith("predict-") for r in doc["rows"]) else ""), ""]
    for policy in policies:
        rows = [r for r in doc["rows"] if r["policy"] == policy]
        cfg = rows[0]["config"]
        lines += [f"### `{policy}`", "",
                  f"{len(rows)} {'seed' if len(rows) == 1 else 'seeds'} ({', '.join(str(r['seed']) for r in rows)}). Pods start in {cfg['startup_s']:g} s"
                  + (f", scale-down window {cfg['down_window_s']:g} s" if autoscaled(policy) else "")
                  + (f", forecast {ahead:g} s ahead" if (ahead := _own_horizon(rows[0])) is not None else "") + ".", "",
                  "| Metric | Cluster | One shared queue | Queue per pod | Queue per pod, lag | Queue per pod, scraped "
                  "| Cluster minus one queue | Cluster minus queue per pod | Cluster minus queue per pod, lag "
                  "| Cluster minus queue per pod, scraped |",
                  "|---|---|---|---|---|---|---|---|---|---|"]
        for key, name, fmt in COMPARED:
            c = [r["cluster"][key] for r in rows]
            sides = [[r[m][key] for r in rows] for m in MODELS]
            lines.append(f"| {name} | {_cell(c, fmt)} | " + " | ".join(_cell(v, fmt) for v in sides) + " | "
                         + " | ".join(_diff(c, v, key, fmt) for v in sides) + " |")
        failed = sum(r["client"]["failed"] for r in rows)
        lines += ["", f"Requests the cluster did not answer: {failed:,} of {sum(r['client']['requests'] for r in rows):,}.", ""]
    lines += keda_section(doc)
    lines += forecaster_section(doc)
    lines += ["### Run by run", "", "| Policy | Seed | Goodput, cluster | Goodput, one queue | Goodput, queue per pod | Goodput, queue per pod, lag "
              "| Goodput, queue per pod, scraped | TTFT p95 (ms), cluster | TTFT p95 (ms), one queue | TTFT p95 (ms), queue per pod "
              "| TTFT p95 (ms), queue per pod, lag | TTFT p95 (ms), queue per pod, scraped | Pods at peak, cluster | Pods at peak, simulation |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in doc["rows"]:
        sides = [r["cluster"]] + [r[m] for m in MODELS]
        lines.append(f"| `{r['policy']}` | {r['seed']} | " + " | ".join(f"{x['goodput'] * 100:.1f}%" for x in sides) + " | "
                     + " | ".join(f"{x['ttft_p95_ms']:,.0f}" for x in sides)
                     + f" | {r['cluster']['peak_replicas']:,.0f} | {r['simulation']['peak_replicas']:,.0f} |")
    lines.append("")
    return "\n".join(lines)


def write(directory: str | Path, doc: dict) -> None:
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "runs.json").write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    (directory / "README.md").write_text(markdown(doc, report.workloads_link(directory)), encoding="utf-8")


def read(directory: str | Path) -> dict:
    return json.loads((Path(directory) / "runs.json").read_text(encoding="utf-8"))
