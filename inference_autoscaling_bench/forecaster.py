"""The forecasting controller the cluster runs beside the Horizontal Pod Autoscaler, for the `predict-` policies.

The model's predictive policy (`policies.Predictive`) forecasts the arrival rate one pod startup ahead and asks for the
pods the signal, scaled by that forecast's growth, needs; never fewer than the HPA asks for. The cluster gets the same
decision without a controller of its own: this process publishes the scaled signal as a metric, and the HPA reads it
beside the signal itself. An HPA with two metrics asks for the larger of the two recommendations, then applies its
bounds, windows and scale-up limit, which is the model's `max(reactive, predicted)` step by step.

A vLLM server has no counter of requests that arrived, so the rate is counted from the two series it has: requests it
finished (`vllm:request_success_total`) and requests in the system (running plus waiting). Between two looks at a pod,
arrivals = finished since + in the system now - in the system then. A pod seen for the first time brings all of its
own; a pod that is gone is left out, since what it finished after the last look is not known, and a pod a look missed
picks up from its last count when it is back.
"""
from __future__ import annotations

import http.client
import json
import math
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections import deque
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, TextIO

from .forecast import Holt
from .policies import scaled
from .sim import RATE_WINDOW_S


# A look this share of the window after the window's start counts as at it: looks a period apart land a few milliseconds
# to either side of their slots, and the one before would make the window a whole period longer.
WINDOW_SLACK = 0.05


@dataclass(frozen=True)
class PodCount:
    finished: float     # requests the pod has finished since it started (a counter)
    in_system: float    # requests running or waiting on it now


class Arrivals:
    """A running count of the requests that arrived at the pods, from successive looks at their two series."""

    def __init__(self, window_s: float = RATE_WINDOW_S):
        if window_s <= 0:
            raise ValueError("the rate window must be positive")
        self.window_s = window_s
        self.total = 0.0
        self.previous: dict[str, PodCount] = {}
        self.seen = False
        self.history: deque[tuple[float, float]] = deque()   # (second, total arrivals by then)

    def observe(self, pods: dict[str, PodCount]) -> float:
        """Take a look at every pod; returns the arrivals since the previous look (0 for the first)."""
        first, self.seen = not self.seen, True
        arrived = 0.0
        for name, now in pods.items():
            before = self.previous.get(name)
            if before is None:
                arrived += now.finished + now.in_system
            elif now.finished < before.finished:   # the counter reset: the server restarted under the same name
                arrived += now.finished + now.in_system
            else:
                arrived += (now.finished - before.finished) + (now.in_system - before.in_system)
        # A pod left out of this look keeps its last count: a failed scrape marks its series stale, so one look can miss
        # a live pod, and when it is back it is not new.
        self.previous.update(pods)
        if first:
            # Requests that arrived before the controller started are not this look's arrivals.
            return 0.0
        arrived = max(0.0, arrived)
        self.total += arrived
        return arrived

    def rate(self, t: float, pods: dict[str, PodCount]) -> float | None:
        """Look at the pods at second `t`, and return the arrival rate over the trailing window, as the model measures it
        (requests per second over the last `window_s` seconds), or None until two looks span some time. With fewer
        than `window_s` seconds of looks, the rate is over the time they span."""
        if self.history and t <= self.history[-1][0]:
            raise ValueError(f"looks must move forward in time: {t:g} s after {self.history[-1][0]:g} s")
        self.observe(pods)
        self.history.append((t, self.total))
        # Keep the latest look at the window's start (within the slack) or before it: the count over the window starts there.
        while len(self.history) > 1 and self.history[1][0] <= t - self.window_s * (1 - WINDOW_SLACK):
            self.history.popleft()
        start, counted = self.history[0]
        if t == start:
            return None
        return (self.total - counted) / (t - start)


Fetch = Callable[[str], bytes]   # fetch(url) -> the response body


def http_get(url: str, timeout_s: float = 5.0) -> bytes:
    with urllib.request.urlopen(url, timeout=timeout_s) as response:   # noqa: S310 - a fixed in-cluster http URL
        return response.read()


def query(prometheus: str, promql: str, by: str = "pod", fetch: Fetch = http_get) -> dict[str, float]:
    """An instant query: each series' value, keyed by its `by` label. Raises RuntimeError when Prometheus does not answer
    with a vector, so a loop can skip a look rather than act on half of one."""
    url = f"{prometheus.rstrip('/')}/api/v1/query?{urllib.parse.urlencode({'query': promql})}"
    try:
        body = json.loads(fetch(url))
    # A response cut short raises http.client.IncompleteRead, which is not an OSError: it would end the controller's loop.
    except (OSError, ValueError, http.client.HTTPException) as err:
        raise RuntimeError(f"Prometheus did not answer {promql!r}: {err}") from None
    data = body.get("data") if isinstance(body, dict) else None
    if (not isinstance(data, dict) or body.get("status") != "success" or data.get("resultType") != "vector"
            or not isinstance(data.get("result"), list)):
        raise RuntimeError(f"Prometheus did not return a vector for {promql!r}: {str(body)[:200]}")
    values = {}
    for series in data["result"]:
        try:
            key = (series.get("metric") or {}).get(by, "")
            value = float(series["value"][1])
        except (AttributeError, KeyError, IndexError, TypeError, ValueError):
            raise RuntimeError(f"Prometheus returned a series without a value for {promql!r}: {str(series)[:200]}") from None
        if math.isfinite(value):   # Prometheus writes NaN for 0/0 and Inf for x/0; neither is a count
            values[key] = value
    return values


NAMESPACE = "iab"
CLUSTER_SIGNALS = ("concurrency", "queue", "utilization")   # the signals the recording rules publish; no request rate
FINISHED = 'sum by (pod) (vllm:request_success_total{namespace="%s"})'
IN_SYSTEM = 'sum by (pod) (vllm:num_requests_running{namespace="%s"} + vllm:num_requests_waiting{namespace="%s"})'
SIGNAL = 'iab_%s{namespace="%s"}'


@dataclass(frozen=True)
class Look:
    pods: dict[str, PodCount]    # each pod's two series, for the arrival count
    signals: dict[str, float]    # each signal summed over the pods, as the HPA's metric is the sum over the pods


def look(prometheus: str, namespace: str = NAMESPACE, fetch: Fetch = http_get) -> Look:
    """One look at the pods through Prometheus: the latest sample of each, as the HPA's own metrics are. A pod that has
    one series and not the other is counted with 0 for the missing one."""
    finished = query(prometheus, FINISHED % namespace, fetch=fetch)
    in_system = query(prometheus, IN_SYSTEM % (namespace, namespace), fetch=fetch)
    pods = {name: PodCount(finished.get(name, 0.0), in_system.get(name, 0.0))
            for name in sorted(set(finished) | set(in_system))}
    signals = {signal: sum(query(prometheus, SIGNAL % (signal, namespace), fetch=fetch).values())
               for signal in CLUSTER_SIGNALS}
    return Look(pods, signals)


@dataclass(frozen=True)
class Step:
    t: float                     # seconds since the controller started
    rate: float | None           # requests per second over the trailing window, None until there is one
    rate_ahead: float | None     # the rate forecast `horizon_s` ahead
    values: dict[str, float]     # each signal's sum scaled by the forecast growth: what the HPA reads beside the signal

    def to_dict(self) -> dict:
        return {"t": round(self.t, 3), "rate": self.rate, "rate_ahead": self.rate_ahead,
                "values": {k: round(v, 4) for k, v in self.values.items()}}


class Forecaster:
    """The model's predictive arithmetic, one look at a time: the arrival rate into Holt's forecaster, and each signal
    scaled by the rate's forecast growth `horizon_s` ahead (`policies.scaled`, the function the model uses). With no
    rate yet, or nothing arriving, every value is 0: the HPA then follows the signal alone, as the model does when it
    has no forecast to act on."""

    def __init__(self, horizon_s: float = 45.0, alpha: float = 0.5, beta: float = 0.3, window_s: float = RATE_WINDOW_S):
        # A NaN passes every comparison: --horizon nan published a forecast of 0 for the whole run without a word.
        if not math.isfinite(horizon_s) or horizon_s < 0:
            raise ValueError(f"the horizon must be a finite number of seconds, at least 0, not {horizon_s:g}")
        self.horizon_s = horizon_s
        self.holt = Holt(alpha, beta)
        self.arrivals = Arrivals(window_s)

    def step(self, t: float, seen: Look) -> Step:
        rate = self.arrivals.rate(t, seen.pods)
        if rate is None:
            return Step(t, None, None, {signal: 0.0 for signal in seen.signals})
        self.holt.update(t, rate)
        ahead = self.holt.forecast(self.horizon_s)
        values = {}
        for signal, total in seen.signals.items():
            value = scaled(total, rate, ahead)
            values[signal] = 0.0 if value is None else value
        return Step(t, rate, ahead, values)


def exposition(step: Step | None, looks: int, failures: int) -> str:
    """The controller's /metrics page, in Prometheus's text format. `iab_forecast_SIGNAL` is what the HPA reads beside
    the signal; the rest is for reading a run afterwards."""
    lines = []

    def metric(name: str, kind: str, help_text: str, value: float) -> None:
        lines.extend([f"# HELP {name} {help_text}", f"# TYPE {name} {kind}", f"{name} {value:.6g}"])

    if step is not None:
        for signal, value in sorted(step.values.items()):
            metric(f"iab_forecast_{signal}", "gauge",
                   f"{signal} summed over the pods, scaled by the arrival rate's forecast growth", value)
        if step.rate is not None:
            metric("iab_forecast_rate", "gauge", "requests per second over the trailing window", step.rate)
            metric("iab_forecast_rate_ahead", "gauge", "the arrival rate forecast one horizon ahead", step.rate_ahead)
    metric("iab_forecast_looks_total", "counter", "looks at the pods taken", looks)
    metric("iab_forecast_failures_total", "counter", "looks that failed and were skipped", failures)
    return "\n".join(lines) + "\n"


class Controller:
    """Looks at the pods every `period_s` seconds, steps the forecaster, keeps the latest step for /metrics and logs
    every step as one JSON line with the wall-clock time, so a run's forecasts can be read back afterwards. A look that fails is counted and
    skipped; the previous step's values stay published until the next look succeeds."""

    def __init__(self, prometheus: str, forecaster: Forecaster, period_s: float = 15.0, namespace: str = NAMESPACE,
                 fetch: Fetch = http_get, clock: Callable[[], float] = time.monotonic, log: TextIO = sys.stdout,
                 wall: Callable[[], float] = time.time):
        # --period nan or inf made the loop's wait max(0, nan) = 0: it looked at Prometheus as fast as it could.
        if not math.isfinite(period_s) or period_s <= 0:
            raise ValueError(f"the period must be a positive, finite number of seconds, not {period_s:g}")
        self.prometheus, self.forecaster, self.period_s, self.namespace = prometheus, forecaster, period_s, namespace
        self.fetch, self.clock, self.log, self.wall = fetch, clock, log, wall
        self.started = clock()
        self.latest: Step | None = None
        self.looks = self.failures = 0
        self.lock = threading.Lock()
        self._stop = threading.Event()

    def tick(self) -> Step | None:
        t = self.clock() - self.started
        try:
            seen = look(self.prometheus, self.namespace, self.fetch)
        except RuntimeError as err:
            with self.lock:
                self.failures += 1
            print(json.dumps({"t": round(t, 3), "epoch": round(self.wall(), 3), "error": str(err)[:300]}), file=self.log,
                  flush=True)
            return None
        step = self.forecaster.step(t, seen)
        with self.lock:
            self.latest, self.looks = step, self.looks + 1
        # The wall-clock time beside the controller's own, so a run can line the forecasts up with its requests.
        print(json.dumps({**step.to_dict(), "epoch": round(self.wall(), 3)}), file=self.log, flush=True)
        return step

    def metrics(self) -> str:
        with self.lock:
            return exposition(self.latest, self.looks, self.failures)

    def run(self) -> None:
        """Tick every period until stopped, on the period's own schedule rather than period after each tick; a tick that
        overruns its slot skips the slots it overran. A tick that fails in a way no look anticipated is counted and logged like a failed look: the loop must outlive it, or the
        HPA reads the last published forecast for the rest of the run while /healthz still answers."""
        next_at = self.clock()
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as err:   # noqa: BLE001 - whatever it was, the next look may succeed
                with self.lock:
                    self.failures += 1
                print(json.dumps({"t": round(self.clock() - self.started, 3), "epoch": round(self.wall(), 3),
                                  "error": f"{type(err).__name__}: {err}"[:300]}), file=self.log, flush=True)
            next_at += self.period_s
            now = self.clock()
            if next_at < now:
                # A look took longer than a period: wait for the next slot still ahead rather than look back to back
                # until caught up, which would divide Holt's trend by the sliver of time between those looks.
                next_at += (math.floor((now - next_at) / self.period_s) + 1) * self.period_s
            self._stop.wait(max(0.0, next_at - now))

    def stop(self) -> None:
        self._stop.set()


def serve(controller: Controller, port: int, host: str = "0.0.0.0") -> ThreadingHTTPServer:   # noqa: S104 - a pod
    """The /metrics page Prometheus scrapes and a /healthz for the probes, on a server the caller runs."""
    if not 0 <= port <= 65535:   # bind() raises OverflowError for these, which no caller expects from a wrong setting
        raise ValueError(f"the port must be between 0 and 65535, not {port}")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - the standard library's name
            if self.path == "/metrics":
                body, kind = controller.metrics().encode(), "text/plain; version=0.0.4"
            elif self.path == "/healthz":
                body, kind = b"ok\n", "text/plain"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):   # the step log is the controller's output; requests are not
            pass

    return ThreadingHTTPServer((host, port), Handler)
