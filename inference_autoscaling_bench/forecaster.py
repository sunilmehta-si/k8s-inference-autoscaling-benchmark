"""The forecasting controller the cluster runs beside the Horizontal Pod Autoscaler, for the `predict-` policies.

The model's predictive policy (`policies.Predictive`) forecasts the arrival rate one pod startup ahead and asks for the
pods the signal, scaled by that forecast's growth, needs; never fewer than the HPA asks for. The cluster gets the same
decision without a controller of its own: this process publishes the scaled signal as a metric, and the HPA reads it
beside the signal itself. An HPA with two metrics asks for the larger of the two recommendations, then applies its
bounds, windows and scale-up limit, which is the model's `max(reactive, predicted)` step by step.

A vLLM server has no counter of requests that arrived, so the rate is counted from the two series it has: requests it
finished (`vllm:request_success_total`) and requests in the system (running plus waiting). Between two looks at a pod,
arrivals = finished since + in the system now - in the system then. A pod seen for the first time brings all of its
own; a pod that is gone is left out, since what it finished after the last look is not known.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from .sim import RATE_WINDOW_S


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
        self.previous = dict(pods)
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
        # Keep the latest look at or before the window's start: the count over the window starts there.
        while len(self.history) > 1 and self.history[1][0] <= t - self.window_s:
            self.history.popleft()
        start, counted = self.history[0]
        if t == start:
            return None
        return (self.total - counted) / (t - start)
