"""Autoscaling policies: what a policy sees every sync period, and the replica count it asks for.

`Hpa` follows the Kubernetes HorizontalPodAutoscaler's algorithm for a per-pod metric, step by step, because the
differences between signals are only meaningful if the controller around them is the real one:

  1. ratio = average metric over the ready pods / target. Within `tolerance` (0.1) of 1, change nothing.
  2. When the ratio is above 1 and some pods are not ready yet, recompute it as if each of those pods used none of
     the metric (the controller does this so that pods still starting are not ignored). If that moves the ratio
     inside the tolerance, or across 1, change nothing; otherwise it sets the count.
  3. desired = ceil(ratio * pods counted), bounded by the minimum and maximum.

Steps 1 and 2 are `calcPlainMetricReplicas` in pkg/controller/podautoscaler/replica_calculator.go, whose `groupPods`
sorts pods three ways for a Pods metric: a pod in phase Pending is unready (step 2); a running pod with no sample yet
is missing (counted as using the target on a scale-down and nothing on a scale-up); and a running pod with a sample
counts in the average whether or not it is Ready, because readiness is checked for CPU only. By default the model
treats every pod still starting as Pending, so only ready pods are averaged. An `Observation` that says how many of
the pods still starting are running with a sample (`reporting`) or without one (`missing`) gets the controller's
arithmetic for those, as on the cluster, where a simulated pod runs at once and is scraped before it is Ready.
  4. Stabilization: scaling up follows the lowest recommendation in the up window (0 s by default, so the latest);
     scaling down follows the highest recommendation in the down window (300 s by default).
  5. Scale-up rate limit: at most the larger of +4 pods and doubling per sync period (the default policies).

With `external=True` it follows the same controller reading the signal as KEDA serves it: an external metric, the sum
over the pods, with a target per pod. The controller averages that over every pod the Deployment has, ready or still
starting, and within the tolerance changes nothing; otherwise it asks for ceil(sum / target). Step 2 does not apply, so
pods still starting count in the average whatever the direction, and no ready pod is needed for a decision. Steps 4 and
5 are the same.

`Predictive` is the same controller with a forecast beside it: at every sync it feeds the arrival rate to a forecaster
(`forecast.Holt`) and asks for the pods the rate forecast `horizon_s` seconds ahead needs, by default one pod startup
ahead, so pods ordered now are ready when the load arrives. On the rate signal the forecast is the metric; on the
others the metric is scaled by how much the rate is forecast to grow (by Little's law, requests in the system, and
the busy slots and the queue that hold them, grow with the arrival rate while the time a request spends there holds).
It moves to the larger of that and the HPA's own recommendation, then through the same bounds, windows and limit.
With `floor=False` the forecast alone decides whenever there is one, so a forecast fall can ask for fewer pods than the
HPA would (the scale-down window still holds them for its 300 s).

Request concurrency, queue depth, slot utilization and request rate are the four signals compared. They are
inputs to the same controller, so a difference between them is a difference in the signal.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass

from .forecast import Holt


@dataclass(frozen=True)
class Bounds:
    min_replicas: int = 2
    max_replicas: int = 32

    def __post_init__(self):
        # An HPA refuses a minReplicas of 0 unless the HPAScaleToZero feature gate is on, and a minimum above the
        # maximum: so does the model, instead of running a pool the bounds do not allow.
        if self.min_replicas < 1:
            raise ValueError(f"the fewest pods must be at least 1, not {self.min_replicas}")
        if self.min_replicas > self.max_replicas:
            raise ValueError(f"the fewest pods ({self.min_replicas}) cannot be more than the most ({self.max_replicas})")


@dataclass(frozen=True)
class Observation:
    now: float
    ready: int          # pods serving traffic
    pending: int        # pods created and still starting
    running: int        # requests being served, over all pods
    queued: int         # requests waiting for a free slot
    slots: int          # concurrent requests one pod can serve
    arrival_rate: float  # requests per second over the trailing rate window
    reporting: int = 0  # of the pods still starting, those running with a sample of the metric (it reads nothing)
    missing: int = 0    # of the pods still starting, those running with no sample yet; the rest are in phase Pending
    ready_missing: int = 0   # of the ready pods, those with no sample yet (a pod that started faster than it was scraped)

    def __post_init__(self):
        if self.reporting < 0 or self.missing < 0 or self.reporting + self.missing > self.pending:
            raise ValueError(f"of {self.pending} pods still starting, {self.reporting} reporting and {self.missing} missing "
                             "is not possible")
        if not 0 <= self.ready_missing <= self.ready:
            raise ValueError(f"of {self.ready} ready pods, {self.ready_missing} missing is not possible")


class Policy:
    name = "policy"

    def initial(self, bounds: Bounds) -> int:
        return bounds.min_replicas

    def decide(self, obs: Observation, bounds: Bounds) -> int | None:
        """The replica count to move to, or None to leave it."""
        return None


class Static(Policy):
    def __init__(self, replicas: int):
        self.replicas = replicas
        self.name = f"static-{replicas}"

    def initial(self, bounds: Bounds) -> int:
        return self.replicas


# signal name -> (metric summed over the ready pods, default target per pod)
SIGNALS = {
    "utilization": (lambda o: o.running / o.slots, 0.6),       # busy slots over slots, what GPU utilization stands in for
    "concurrency": (lambda o: o.running + o.queued, 6.0),      # requests in the system per pod
    "queue": (lambda o: float(o.queued), 1.0),                 # requests waiting per pod
    "rps": (lambda o: o.arrival_rate, 1.4),                    # requests per second per pod
}


class Hpa(Policy):
    def __init__(self, signal: str, target: float | None = None, down_window_s: float = 300.0, up_window_s: float = 0.0,
                 tolerance: float = 0.1, up_pods: int = 4, up_percent: float = 100.0, name: str | None = None,
                 external: bool = False):
        if signal not in SIGNALS:
            raise ValueError(f"unknown signal {signal!r}; choose from {', '.join(SIGNALS)}")
        self.signal = signal
        self.metric, default_target = SIGNALS[signal]
        self.target = default_target if target is None else target
        if self.target <= 0:
            raise ValueError("the target must be positive")
        # What the API server refuses in an HPA's behavior (pkg/apis/autoscaling/validation): a stabilization window
        # outside 0 to 3600 s, a negative tolerance, a scaling policy whose value is not above zero. Here a limit of 0
        # stands for that policy left out, so only a negative one, or both at 0 (no scale-up at all), is refused. A
        # negative pod limit would turn a scale-up into a scale-down.
        for what, window in (("scale-down window", down_window_s), ("scale-up window", up_window_s)):
            if not 0 <= window <= 3600:
                raise ValueError(f"the {what} must be between 0 and 3600 s, not {window:g}")
        if tolerance < 0:
            raise ValueError(f"the tolerance cannot be negative, not {tolerance:g}")
        if up_pods < 0 or up_percent < 0 or up_pods == up_percent == 0:
            raise ValueError(f"the scale-up limit needs pods or percent above zero and neither negative, not {up_pods:g} "
                             f"pods and {up_percent:g}%")
        self.down_window_s, self.up_window_s = down_window_s, up_window_s
        self.tolerance, self.up_pods, self.up_percent = tolerance, up_pods, up_percent
        self.external = external
        self.name = name or f"{'keda' if external else 'hpa'}-{signal}"
        self.history: deque[tuple[float, int]] = deque()

    def decide(self, obs: Observation, bounds: Bounds) -> int | None:
        desired = self.recommend(obs)
        if desired is None:
            return None
        return self._remember(obs.now, desired, obs.ready + obs.pending, bounds)

    def recommend(self, obs: Observation) -> int | None:
        """Steps 1 to 3 before the bounds: the replica count this sync's metric asks for (the current count when it
        changes nothing), or None when there is no metric to act on."""
        current = obs.ready + obs.pending
        if self.external:
            if current == 0:
                return None
            total = self.metric(obs)
            ratio = total / current / self.target
            return current if self._within(ratio) else math.ceil(total / self.target)
        # calcPlainMetricReplicas: the pods with a sample are averaged; a pod still starting reports no load, since
        # traffic reaches only ready pods.
        counted = obs.ready - obs.ready_missing + obs.reporting
        unready = obs.pending - obs.reporting - obs.missing
        missing = obs.missing + obs.ready_missing
        if counted == 0:
            return None  # no metric from any pod: the controller leaves the count alone
        total = self.metric(obs)
        ratio = total / counted / self.target
        up_with_unready = unready > 0 and ratio > 1
        if not up_with_unready and missing == 0:
            return current if self._within(ratio) else math.ceil(ratio * counted)
        if missing and ratio < 1:   # on a scale-down a pod with no sample counts as using the target
            total += missing * self.target
            counted += missing
        elif missing and ratio > 1:  # on a scale-up, as using nothing
            counted += missing
        if up_with_unready:
            counted += unready
        new_ratio = total / counted / self.target
        if self._within(new_ratio) or new_ratio < 1 < ratio or ratio < 1 < new_ratio:
            return current
        desired = math.ceil(new_ratio * counted)
        if (new_ratio < 1 and desired > current) or (new_ratio > 1 and desired < current):
            return current   # the pods added to the average would turn the change around
        return desired

    def _within(self, ratio: float) -> bool:
        """Whether a ratio is inside the tolerance, as the controller's `Tolerances.isWithin` asks it: against the two
        edges, 1 - tolerance and 1 + tolerance. The distance from 1 is not the same test in floating point: abs(1.1 - 1)
        is just above 0.1, so a ratio exactly on the upper edge (11 waiting on 10 pods) read as outside."""
        return 1.0 - self.tolerance <= ratio <= 1.0 + self.tolerance

    def _remember(self, now: float, desired: int, current: int, bounds: Bounds) -> int:
        desired = max(bounds.min_replicas, min(bounds.max_replicas, desired))
        self.history.append((now, desired))
        horizon = max(self.up_window_s, self.down_window_s)
        while self.history and now - self.history[0][0] > horizon:
            self.history.popleft()
        up, down = desired, desired
        for t, rec in self.history:
            if now - t <= self.up_window_s:
                up = min(up, rec)
            if now - t <= self.down_window_s:
                down = max(down, rec)
        result = current
        if result < up:
            result = up
        if result > down:
            result = down
        if result > current:
            result = min(result, max(current + self.up_pods, math.ceil(current * (1 + self.up_percent / 100))))
        return max(bounds.min_replicas, min(bounds.max_replicas, result))


def scaled(metric: float, rate: float, rate_ahead: float) -> float | None:
    """The metric as it will be when the arrival rate is `rate_ahead` instead of `rate`: by Little's law requests in the
    system, and the busy slots and the queue that hold them, grow with the arrival rate while the time a request spends
    there holds. None when nothing is arriving, so there is no growth to scale by. The forecasting controller on the
    cluster publishes the same number, so the model and the cluster share this arithmetic."""
    if rate <= 0:
        return None
    return metric * rate_ahead / rate


class Predictive(Hpa):
    def __init__(self, signal: str, horizon_s: float = 45.0, alpha: float = 0.5, beta: float = 0.3,
                 floor: bool = True, name: str | None = None, hop_s: float = 0.0, **hpa):
        if not math.isfinite(horizon_s) or horizon_s < 0:
            raise ValueError(f"the horizon must be finite and not negative, not {horizon_s:g}")
        if not math.isfinite(hop_s) or hop_s < 0:
            raise ValueError(f"the hop must be finite and not negative, not {hop_s:g}")
        super().__init__(signal, name=name or f"predict-{signal}", **hpa)
        self.horizon_s = horizon_s
        self.forecaster = Holt(alpha, beta)
        self.floor = floor   # never ask for fewer pods than the HPA would
        # The forecast reaches the controller this long after it is made, as on the cluster, where Prometheus scrapes the
        # forecaster's published value: the controller acts on the latest forecast at least hop_s old.
        self.hop_s = hop_s
        self.published: deque[tuple[float, float | None]] = deque()

    def decide(self, obs: Observation, bounds: Bounds) -> int | None:
        self.forecaster.update(obs.now, obs.arrival_rate)
        reactive = self.recommend(obs)
        if reactive is None:
            return None
        current = obs.ready + obs.pending
        predicted = self.predict(obs)
        if predicted is None:
            desired = reactive
        else:
            desired = max(reactive, predicted) if self.floor else predicted
        return self._remember(obs.now, desired, current, bounds)

    def predict(self, obs: Observation) -> int | None:
        """The pods the metric forecast `horizon_s` ahead needs at the target (the current count when that is within the
        tolerance), or None when nothing is arriving, so there is no growth to scale by."""
        ahead = self._delivered(obs.now, scaled(self.metric(obs), obs.arrival_rate,
                                                self.forecaster.forecast(self.horizon_s)))
        if ahead is None:
            return None
        needed = ahead / self.target
        current = obs.ready + obs.pending
        if current and self._within(needed / current):
            return current
        return math.ceil(needed)

    def _delivered(self, now: float, ahead: float | None) -> float | None:
        """The scaled metric the controller sees at `now`: the one made now, or with a hop, the latest made at least
        hop_s earlier (None before there is one)."""
        if not self.hop_s:
            return ahead
        self.published.append((now, ahead))
        delivered = None
        while self.published and now - self.published[0][0] >= self.hop_s:
            delivered = self.published.popleft()
        if delivered is not None:
            self.published.appendleft(delivered)   # keep it: it stays the latest delivered until a newer one is old enough
            return delivered[1]
        return None
