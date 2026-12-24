"""iab: compare autoscaling policies for LLM inference on the same traces."""
from __future__ import annotations

import argparse
import statistics
import sys
from pathlib import Path

import json
import time

from . import __version__, client as load_client, cluster, compare, experiment, forecaster, report, results, workload as workloads
from .metrics import summarize
from .policies import SIGNALS, Bounds, Predictive
from .sim import simulate
from .spec import parse, with_route


def _specs(texts: list[str]):
    try:
        return [parse(t) for t in texts]
    except ValueError as err:
        raise SystemExit(f"iab: {err}") from None


def _dataset(directory: str) -> dict:
    """A dataset's runs.json, as iab matrix wrote it. A comparison with the cluster is a runs.json and a README.md too,
    in the next directory: given to the wrong command it is refused by name, not by the first field the command misses."""
    doc = results.read(directory)
    if not isinstance(doc, dict) or not {"workload", "policies", "runs", "demand", "timelines"} <= doc.keys():
        other = isinstance(doc, dict) and "rows" in doc
        raise ValueError(f"{directory} is not a dataset iab matrix wrote"
                         + (": it is a comparison iab compare wrote, which iab recompare renders" if other else ""))
    return doc


def _comparison(directory: str) -> dict:
    """A comparison's runs.json, as iab compare wrote it; a dataset is refused the same way."""
    doc = compare.read(directory)
    if not isinstance(doc, dict) or not {"workload", "rows"} <= doc.keys():
        other = isinstance(doc, dict) and "runs" in doc
        raise ValueError(f"{directory} is not a comparison iab compare wrote"
                         + (": it is a dataset iab matrix wrote, which iab report renders" if other else ""))
    return doc


def cmd_policies(args) -> int:
    print("static-N                a fixed pool of N pods")
    for name, (_, target) in SIGNALS.items():
        print(f"{'hpa-' + name:<24}the HPA on {name}, default target {target:g} per pod")
    for name, (_, target) in SIGNALS.items():
        print(f"{'keda-' + name:<24}KEDA on {name}: the same target, read as an external metric over every pod")
    for name, (_, target) in SIGNALS.items():
        print(f"{'external-' + name:<24}the HPA on the sum of {name} from prometheus-adapter: KEDA's arithmetic, the adapter's path")
    for name in SIGNALS:
        where = "model and cluster" if name in forecaster.CLUSTER_SIGNALS else "model only"
        print(f"{'predict-' + name:<24}the HPA on {name}, scaling for the request rate forecast one pod startup ahead ({where})")
    print("\nA spec is [label=]policy[:key=value,...]. Keys: target, down, up_window, tolerance, up_pods, up_percent, startup, min, sync, route, lag, scrape, starting;"
          "\npredict- also takes horizon, alpha, beta, floor and hop.")
    return 0


def cmd_trace(args) -> int:
    w = workloads.load(args.workload)
    trace = workloads.generate(w, args.seed)
    prompts = [r.prompt_tokens for r in trace]
    outputs = [r.output_tokens for r in trace]
    print(f"{w.name}: {len(trace):,} requests in {w.duration_s:g} s (the schedule expects {w.expected_requests:,.0f}), "
          f"peak {w.peak_rate:g} requests/s")
    if not trace:
        return 0
    print(f"prompt tokens: median {statistics.median(prompts):,.0f}, mean {statistics.mean(prompts):,.0f}, max {max(prompts):,}")
    print(f"output tokens: median {statistics.median(outputs):,.0f}, mean {statistics.mean(outputs):,.0f}, max {max(outputs):,}")
    return 0


def cmd_run(args) -> int:
    w = workloads.load(args.workload)
    trace = workloads.generate(w, args.seed)
    bounds = Bounds(args.min_replicas, args.max_replicas)
    for spec in _specs(args.policy):
        own = bounds if spec.min_replicas is None else Bounds(spec.min_replicas, bounds.max_replicas)
        summary = summarize(simulate(trace, w, spec.make(), spec.replica, own, spec.sync_s, spec.pod_queues, args.seed,
                                      spec.metrics_lag_s, spec.scrape_s, spec.starting_running), w)
        print(f"{spec.label}: " + ", ".join(f"{key} {fmt(summary[key])}" for key, _, fmt, _ in report.METRICS))
    return 0


def cmd_matrix(args) -> int:
    if args.runs < 1:
        raise SystemExit(f"iab: --runs must be at least 1, not {args.runs}")
    w = workloads.load(args.workload)
    specs = _specs([with_route(t, args.route) for t in args.policy] if args.route else args.policy)
    bounds = Bounds(args.min_replicas, args.max_replicas)
    seeds = list(range(1, args.runs + 1))
    rows, kept = experiment.run_matrix(w, specs, seeds, bounds, keep_runs_for=seeds[0])
    doc = results.build(args.title or w.name, w, bounds, specs, rows, kept, workloads.generate(w, seeds[0]))
    results.write(args.out, doc)
    print(f"{len(rows)} runs written to {args.out}")
    return 0


def cmd_client(args) -> int:
    """Runs inside the cluster as a Job: prints one JSON document with every request's result as its last line."""
    w = workloads.load(args.workload)
    trace = workloads.generate(w, args.seed)
    print(f"replaying {len(trace):,} requests of {w.name} (seed {args.seed}) against {args.url}", file=sys.stderr, flush=True)
    start_epoch = time.time() + 1.0
    outcome = load_client.run(args.url, args.model, trace, timeout=args.timeout)
    failed = sum(1 for r in outcome if not r.ok)
    print(f"done: {len(outcome) - failed:,} answered, {failed:,} failed", file=sys.stderr, flush=True)
    print(json.dumps({"start_epoch": start_epoch, "results": [r.to_dict() for r in outcome]}, separators=(",", ":")))
    return 0


def cmd_forecaster(args) -> int:
    """Runs inside the cluster beside the HPA for a predict- policy: publishes each signal scaled by the forecast."""
    import signal
    import threading

    controller = forecaster.Controller(args.prometheus, forecaster.Forecaster(args.horizon, args.alpha, args.beta),
                                       period_s=args.period, namespace=args.namespace)
    server = forecaster.serve(controller, args.port)
    loop = threading.Thread(target=controller.run, daemon=True)

    def stop(*_):
        controller.stop()
        threading.Thread(target=server.shutdown, daemon=True).start()   # shutdown() waits for serve_forever's own thread

    signal.signal(signal.SIGTERM, stop)
    print(f"forecasting the arrival rate {args.horizon:g} s ahead every {args.period:g} s from {args.prometheus}; "
          f"/metrics on port {server.server_address[1]}", file=sys.stderr, flush=True)
    loop.start()
    try:
        server.serve_forever()
    finally:
        controller.stop()
        server.server_close()
    return 0


def cmd_cluster_run(args) -> int:
    spec = _specs([args.policy])[0]
    policy = spec.make()
    kind, _, signal = args.policy.partition("-")
    if not (kind == "static" and signal.isdigit()) and not (kind in ("hpa", "keda", "external")
                                                            and signal in forecaster.CLUSTER_SIGNALS) \
            and not isinstance(policy, Predictive):
        # The cluster's scripts set the HPA's target, windows and limits from the manifests and STARTUP_S, and read no
        # option: `hpa-queue:target=3` ran the target of 1 under the label of 3, and `hpa-rps` has no metric to read.
        raise SystemExit(f"iab: the cluster runs static-N, and hpa-, keda- or external- on "
                         f"{', '.join(forecaster.CLUSTER_SIGNALS)}, with no options or label, not {args.policy!r}")
    if isinstance(policy, Predictive) and (policy.signal not in forecaster.CLUSTER_SIGNALS
                                           or args.policy != f"predict-{policy.signal}"):
        # The cluster's forecaster has the model's defaults and the HPA's own targets; a label or an option would name a
        # policy the cluster does not run, and there is no request-rate metric to scale on.
        raise SystemExit(f"iab: the cluster runs predict-{{{','.join(forecaster.CLUSTER_SIGNALS)}}} with the model's "
                         f"defaults, not {args.policy!r}")
    w = workloads.load(args.workload)
    document = cluster.run_on_cluster(spec, w, args.seed, Path(args.workload), image=args.image)
    cluster.write(args.out, document)
    row = document["summary"]
    print(f"{spec.label} seed {args.seed}: goodput {row['goodput'] * 100:.1f}%, ttft p95 {row['ttft_p95_ms']:,.0f} ms, "
          f"{row['replica_seconds']:,.0f} replica-seconds, peak {row['peak_replicas']} pods -> {args.out}")
    return 0


def cmd_compare(args) -> int:
    w = workloads.load(args.workload)
    doc = compare.build(args.title or f"The cluster against the simulation: {w.name}", w, compare.load_cluster_runs(args.cluster))
    compare.write(args.out, doc)
    print(f"{len(doc['rows'])} cluster runs compared with the simulation -> {args.out}")
    return 0


def cmd_recompare(args) -> int:
    doc = _comparison(args.directory)
    w = workloads.load(args.workload)
    doc = compare.rebuild(doc, w)
    compare.write(args.directory, doc)
    print(f"{len(doc['rows'])} cluster runs compared with the simulation again -> {args.directory}")
    return 0


def cmd_verdict(args) -> int:
    docs = [_comparison(d) for d in args.directories]
    for key in args.metric:
        found = compare.verdict(docs, args.challenger, args.baseline, key)
        counts = "; ".join(f"better on {d['better']}, worse on {d['worse']} of {d['seeds']} seeds"
                           for d in found["dispatches"])
        print(f"{args.challenger} against {args.baseline}, {key}: {found['verdict']} ({counts})")
    return 0


def cmd_report(args) -> int:
    results.render(args.directory, _dataset(args.directory))
    print(f"rendered {Path(args.directory) / 'README.md'} and chart.svg")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="iab", description=__doc__)
    parser.add_argument("--version", action="version", version=f"iab {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("policies", help="list the policies and their options").set_defaults(func=cmd_policies)

    p = sub.add_parser("trace", help="summarise the trace a workload gives for a seed")
    p.add_argument("workload")
    p.add_argument("--seed", type=int, default=1)
    p.set_defaults(func=cmd_trace)

    def common(p):
        p.add_argument("workload")
        p.add_argument("-p", "--policy", action="append", required=True, metavar="SPEC", help="repeat for each policy")
        p.add_argument("--min-replicas", type=int, default=2)
        p.add_argument("--max-replicas", type=int, default=32)

    p = sub.add_parser("run", help="one seed, printed to the terminal")
    common(p)
    p.add_argument("--seed", type=int, default=1)
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("matrix", help="every policy on N seeded traces, written as results.json, README.md and chart.svg")
    common(p)
    p.add_argument("--runs", type=int, default=8)
    p.add_argument("--out", required=True)
    p.add_argument("--title")
    p.add_argument("--route", choices=["central", "pod"],
                   help="send every policy through one shared queue (the default) or a queue per pod")
    p.set_defaults(func=cmd_matrix)

    p = sub.add_parser("client", help="replay a workload's trace against an endpoint (runs inside the cluster)")
    p.add_argument("--workload", required=True)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--url", default="http://sim.iab.svc:8000")
    p.add_argument("--model", default="sim-model")
    p.add_argument("--timeout", type=float, default=600.0)
    p.set_defaults(func=cmd_client)

    p = sub.add_parser("forecaster", help="publish each signal scaled by the rate's forecast, for a predict- policy's HPA "
                                           "(runs inside the cluster)")
    p.add_argument("--prometheus", default="http://prometheus.monitoring.svc:9090")
    p.add_argument("--namespace", default=forecaster.NAMESPACE)
    p.add_argument("--horizon", type=float, default=45.0, help="seconds ahead: the pod startup, as in the model")
    p.add_argument("--alpha", type=float, default=0.5)
    p.add_argument("--beta", type=float, default=0.3)
    p.add_argument("--period", type=float, default=15.0, help="seconds between looks: the HPA's sync period")
    p.add_argument("--port", type=int, default=9100)
    p.set_defaults(func=cmd_forecaster)

    p = sub.add_parser("cluster-run", help="one policy and seed on the kind cluster (CI only: needs the kind-iab context)")
    p.add_argument("--policy", required=True, metavar="SPEC")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--workload", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--image", default="iab-client:dev")
    p.set_defaults(func=cmd_cluster_run)

    p = sub.add_parser("compare", help="set a directory of cluster runs beside the simulation on the same seeds and settings")
    p.add_argument("cluster", help="directory of cluster-run result files")
    p.add_argument("--workload", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--title")
    p.set_defaults(func=cmd_compare)

    p = sub.add_parser("recompare", help="run the models again for a comparison's cluster runs, after the model changed")
    p.add_argument("directory", help="a directory iab compare wrote")
    p.add_argument("--workload", required=True)
    p.set_defaults(func=cmd_recompare)

    p = sub.add_parser("verdict", help="apply the methodology's rule to several dispatches of the same cluster comparison")
    p.add_argument("directories", nargs="+", help="directories iab compare wrote, one per dispatch")
    p.add_argument("--challenger", default="predict-concurrency")
    p.add_argument("--baseline", default="hpa-concurrency")
    p.add_argument("--metric", action="append", default=None, help="repeat; goodput, ttft_p95_ms and replica_seconds by default")
    p.set_defaults(func=cmd_verdict)

    p = sub.add_parser("report", help="render README.md and chart.svg again from a dataset's runs.json")
    p.add_argument("directory")
    p.set_defaults(func=cmd_report)

    args = parser.parse_args(argv)
    if getattr(args, "func", None) is cmd_verdict and not args.metric:
        args.metric = ["goodput", "ttft_p95_ms", "replica_seconds"]
    try:
        return args.func(args)
    except (ValueError, OSError, RuntimeError) as err:
        print(f"iab: {err}", file=sys.stderr)
        return 1
