"""A policy spec is one line: `[label=]policy[:key=value,...]`.

    static-24                          a fixed pool of 24 pods
    hpa-concurrency                    the HPA on requests in the system per pod, every default
    hpa-queue:target=2,down=60         the HPA on waiting requests per pod, target 2, a 60 s scale-down window
    keda-concurrency                   the HPA KEDA creates, reading the same signal as an external metric
    external-concurrency               the HPA reading the same sum from prometheus-adapter (KEDA's arithmetic)
    predict-concurrency                the HPA with a forecast of the rate one pod startup ahead beside it
    ahead=predict-rps:horizon=90       the same on the rate, looking 90 s ahead
    slow=hpa-rps:startup=120           a label, and pods that take 120 s to start

Keys: target, down (scale-down window, s), up_window (s), tolerance, up_pods, up_percent for an HPA, KEDA or a
predictive policy; horizon (s ahead, the pod startup by default), alpha, beta (the forecaster's weights), floor (hpa,
the default: never fewer pods than the HPA asks for; none: the forecast alone) and hop (seconds before a forecast reaches
the controller, as when Prometheus scrapes the forecaster on the cluster; 0 by default) for a predictive policy only; startup
(seconds before a new pod is ready) and sync (seconds between the autoscaler's decisions) for any policy, min (the fewest
pods, the standing headroom) for any but a static pool, whose size is its N; route (`central`, the default: one shared queue; `pod`: each request is
sent to a random ready pod when it arrives and waits in that pod's own queue, as behind a Kubernetes Service), lag
(seconds: the autoscaler acts on the signal as it was that long ago, as when it reads it through Prometheus) and scrape
(seconds: each pod is scraped at that interval at its own offset, a rule evaluated at that interval at its own offset
sums the latest samples, and the autoscaler reads the latest evaluation; not combined with lag) and starting (`pending`,
the default: a pod still starting is in phase Pending and the HPA averages over ready pods; `running`: it is running
but not Ready, as on the cluster, and once it has a sample the HPA averages it in, as its groupPods does).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Callable

from .policies import SIGNALS, Hpa, Policy, Predictive, Static
from .sim import SYNC_PERIOD_S, Replica

HPA_KEYS = {"target": float, "down": float, "up_window": float, "tolerance": float, "up_pods": int, "up_percent": float}
HPA_ARGUMENT = {"down": "down_window_s", "up_window": "up_window_s"}
PREDICT_KEYS = {"horizon": float, "alpha": float, "beta": float, "hop": float}   # predict- only; horizon and hop in seconds
PREDICT_ARGUMENT = {"horizon": "horizon_s", "hop": "hop_s"}


@dataclass(frozen=True)
class Spec:
    label: str
    text: str
    make: Callable[[], Policy]   # a fresh policy: an HPA remembers its recommendations
    replica: Replica
    min_replicas: int | None = None   # overrides the matrix's minimum for this policy
    sync_s: float = SYNC_PERIOD_S
    pod_queues: bool = False
    metrics_lag_s: float = 0.0
    scrape_s: float = 0.0
    starting_running: bool = False


def parse(text: str, base: Replica = Replica()) -> Spec:
    label, _, body = text.partition("=") if "=" in text.split(":", 1)[0] else ("", "", text)
    kind, _, options = body.partition(":")
    params: dict[str, str] = {}
    for item in filter(None, options.split(",")):
        key, eq, value = item.partition("=")
        if not eq or not value:
            raise ValueError(f"{item!r} in {text!r} is not key=value")
        if key.strip() in params:   # the later one would win silently, and the label would still show both
            raise ValueError(f"{key.strip()!r} is set twice in {text!r}")
        params[key.strip()] = value.strip()
    replica = base
    minimum = None
    if "min" in params:
        minimum = _number(int, "min", params.pop("min"))
        if minimum < 1:
            raise ValueError("min must be at least 1")
    sync = SYNC_PERIOD_S
    if "sync" in params:
        sync = _number(float, "sync", params.pop("sync"))
        if sync <= 0:
            raise ValueError("sync must be positive")
    pod_queues = False
    if "route" in params:
        route = params.pop("route")
        if route not in ("central", "pod"):
            raise ValueError(f"route must be central or pod, not {route!r}")
        pod_queues = route == "pod"
    lag = 0.0
    if "lag" in params:
        lag = _number(float, "lag", params.pop("lag"))
        if lag < 0:
            raise ValueError("lag cannot be negative")
    scrape = 0.0
    if "scrape" in params:
        scrape = _number(float, "scrape", params.pop("scrape"))
        if scrape <= 0:
            raise ValueError("scrape must be positive")
        if lag:
            raise ValueError("set lag or scrape, not both")
    starting_running = False
    if "starting" in params:
        starting = params.pop("starting")
        if starting not in ("pending", "running"):
            raise ValueError(f"starting must be pending or running, not {starting!r}")
        starting_running = starting == "running"
    if "startup" in params:
        replica = replace(base, startup_s=_number(float, "startup", params.pop("startup")))
    label = label or (body if options else kind)
    if kind.startswith("static-"):
        if params:
            raise ValueError(f"a static pool takes no options besides startup, sync, route, lag, scrape and starting, not {', '.join(params)}")
        size = _number(int, "pool size", kind[len("static-"):])
        if size < 1:
            raise ValueError("a static pool needs at least one pod")
        if minimum is not None:   # it was read and did nothing: the pool kept N pods under a report that said min
            raise ValueError(f"a static pool is always {size} pods, so min does nothing: use static-{minimum} for {minimum}")
        return Spec(label, text, lambda: Static(size), replica, minimum, sync, pod_queues, lag, scrape,
                    starting_running)
    external = kind.startswith(("keda-", "external-"))
    predictive = kind.startswith("predict-")
    signal = kind.partition("-")[2] if kind.startswith(("hpa-", "keda-", "external-", "predict-")) else ""
    if signal not in SIGNALS:
        signals = "|".join(SIGNALS)
        raise ValueError(f"unknown policy {kind!r}: use static-N, hpa-<{signals}>, keda-<{signals}>, external-<{signals}> "
                         f"or predict-<{signals}>")
    keys = {**HPA_KEYS, **PREDICT_KEYS} if predictive else HPA_KEYS
    arguments = {}
    if predictive and "floor" in params:
        floor = params.pop("floor")
        if floor not in ("hpa", "none"):
            raise ValueError(f"floor must be hpa (never fewer pods than the HPA asks for) or none, not {floor!r}")
        arguments["floor"] = floor == "hpa"
    for key, value in params.items():
        if key not in keys:
            extra = ", floor" if predictive else ""
            raise ValueError(f"unknown option {key!r}; choose from {', '.join(sorted(keys))}{extra}, startup, min, sync, route, lag, scrape, starting")
        arguments[PREDICT_ARGUMENT.get(key, HPA_ARGUMENT.get(key, key))] = _number(keys[key], key, value)
    if predictive:
        # One pod startup ahead unless the spec says otherwise: pods ordered now are ready when the load arrives.
        arguments.setdefault("horizon_s", replica.startup_s)
        Predictive(signal, **arguments)   # refuse a bad horizon, alpha or beta when the spec is read, not mid-run
        return Spec(label, text, lambda: Predictive(signal, name=label, **arguments), replica, minimum, sync, pod_queues,
                    lag, scrape, starting_running)
    Hpa(signal, external=external, **arguments)   # the same for a target, window, tolerance or limit the controller refuses
    return Spec(label, text, lambda: Hpa(signal, name=label, external=external, **arguments), replica, minimum, sync,
                pod_queues, lag, scrape, starting_running)


def with_route(text: str, route: str) -> str:
    """The spec `text` with `route=<route>` added and its label unchanged, so a dataset re-run with another route is
    labelled exactly as the original is."""
    label, eq, body = text.partition("=") if "=" in text.split(":", 1)[0] else ("", "", text)
    kind, colon, options = body.partition(":")
    if "route=" in options:
        raise ValueError(f"{text!r} already sets a route")
    joined = f"{kind}:{options + ',' if options else ''}route={route}"
    if label:
        return f"{label}={joined}"
    # An unlabelled spec's label is its own text, which a label cannot hold (it has a colon): it gets the route in it.
    return joined if options else f"{kind}={joined}"


def _number(kind, what, value):
    try:
        number = kind(value)
    except ValueError:
        raise ValueError(f"{what} must be a number, not {value!r}") from None
    # float() reads "nan" and "inf": a NaN passes every "must be positive" check (every comparison with it is false) and
    # then silently does nothing, so sync=nan ran with no autoscaler and lag=nan acted on the first sample all run.
    if not math.isfinite(number):
        raise ValueError(f"{what} must be a finite number, not {value!r}")
    return number
