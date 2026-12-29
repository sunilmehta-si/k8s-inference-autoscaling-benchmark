"""A discrete-event model of an LLM inference deployment behind an autoscaler.

What is modelled, and where it is a simplification (docs/methodology.md says why each is acceptable):

* A pod serves up to `slots` requests at once, the way a vLLM server batches. A request's prefill and per-token decode
  times grow with how many requests share the pod when it starts (continuous batching slows everyone a little).
* Requests wait in one queue and start on the least-loaded ready pod with a free slot. One queue stands in for a
  perfect router, so the benchmark isolates autoscaling from routing (the sibling routing benchmark covers routing).
  With `pod_queues=True` the model is closer to a Kubernetes Service: each request is sent to a ready pod chosen at
  random the moment it arrives and waits in that pod's own queue, so a pod added later cannot take work already
  queued elsewhere. The cluster runs showed that gap; this option tests whether it explains the tail.
* A new pod is not ready until `startup_s` has passed (scheduling, image, model load), and costs from creation.
* Scaling down removes pods still starting first, then the ready pods holding the fewest requests. A removed pod
  takes no new requests, finishes the ones it has, and stops costing when it is empty. Nothing is dropped.
* The autoscaler runs every `sync_period_s` seconds (15, the HPA default, unless a spec says otherwise) and sees the
  exact state at that instant. The scale-up limit applies per sync, which equals per 15 s only at the default period.
  With `metrics_lag_s` it sees the signal (requests running and waiting, and the arrival rate) as it was at the latest
  sync at least that many seconds earlier, the way an HPA reads a value Prometheus scraped and a recording rule
  evaluated a while ago; the pod counts stay current, so pods that became ready since count as having no load yet.
  With `scrape_s` the pipeline is modelled piece by piece instead of as one fixed lag: each pod is scraped every
  `scrape_s` seconds at its own offset within the interval, as Prometheus spreads its targets; a recording rule is
  evaluated every `scrape_s` seconds at its own offset and sums the latest sample of every pod; and the autoscaler
  reads the latest evaluation at each sync. Each pod's sample then has its own age, from nothing to two intervals, and
  a pod's first sample after it is created arrives within one interval. The two options are not combined.
* A pod still starting is in phase Pending by default, so the autoscaler averages the metric over ready pods only.
  With `starting_running=True` it is running but not Ready, as a simulated pod on the cluster is, and has a sample of
  its own (no load, since traffic reaches only ready pods): at once, or with `scrape_s` from the first rule evaluation
  after its first scrape, before which it is missing, ready or not. The HPA's arithmetic for each case is in
  `policies.Hpa`.
"""
from __future__ import annotations

import heapq
import random
from collections import deque
from dataclasses import dataclass

from .policies import Bounds, Observation, Policy
from .workload import Request, Workload

SYNC_PERIOD_S = 15.0
RATE_WINDOW_S = 30.0

_DONE, _READY, _ARRIVAL, _SCRAPE, _RULE, _TICK = 0, 1, 2, 3, 4, 5  # the order events at the same instant are handled in


@dataclass(frozen=True)
class Replica:
    slots: int = 8
    prefill_tokens_per_s: float = 4000.0
    seconds_per_output_token: float = 0.020
    prefill_slowdown: float = 0.5   # extra prefill time at a full pod, as a fraction of the unloaded time
    decode_slowdown: float = 0.6    # the same for each output token
    startup_s: float = 45.0

    def __post_init__(self):
        if self.slots < 1 or self.startup_s < 0:
            raise ValueError("a replica needs at least one slot and a non-negative startup time")


class _Pod:
    __slots__ = ("id", "born", "ready_at", "state", "running", "died", "waiting", "sample", "scraped", "recorded")

    def __init__(self, ident: int, born: float, ready_at: float, state: str):
        self.id, self.born, self.ready_at, self.state = ident, born, ready_at, state
        self.running = 0
        self.waiting: deque[int] = deque()   # only used with pod_queues
        self.died: float | None = None
        self.sample = (0, 0)                 # (running, waiting) at the pod's latest scrape; only used with scrape_s
        self.scraped = False                 # scraped at least once; only used with scrape_s
        self.recorded = False                # in a rule evaluation since its first scrape; only used with scrape_s


@dataclass
class Run:
    policy: str
    workload: str
    duration_s: float
    arrival: list[float]
    wait: list[float]            # seconds from arrival to the start of service
    ttft: list[float]            # seconds to the first token
    latency: list[float]         # seconds to the last token
    timeline: list[tuple[float, int, int, int, int]]   # (second, ready, pending, running, queued) at every sync
    events: list[tuple[float, int]]                    # (second, change in replicas) for every scaling decision
    replica_seconds: float
    peak_replicas: int
    max_queue: int


def simulate(trace: list[Request], workload: Workload, policy: Policy, replica: Replica = Replica(),
             bounds: Bounds = Bounds(), sync_period_s: float = SYNC_PERIOD_S, pod_queues: bool = False,
             route_seed: int = 0, metrics_lag_s: float = 0.0, scrape_s: float = 0.0,
             starting_running: bool = False) -> Run:
    if metrics_lag_s < 0:
        raise ValueError("the metrics lag cannot be negative")
    if scrape_s < 0:
        raise ValueError("the scrape interval cannot be negative")
    if metrics_lag_s and scrape_s:
        raise ValueError("set a metrics lag or a scrape interval, not both")
    n = len(trace)
    duration = workload.duration_s
    wait, ttft, latency = [0.0] * n, [0.0] * n, [0.0] * n
    pods: list[_Pod] = []
    queue: deque[int] = deque()
    heap: list[tuple[float, int, int, object]] = []
    counter = 0
    state = {"running": 0, "live": 0, "peak": 0, "max_queue": 0, "waiting": 0}
    rng = random.Random(route_seed)
    offsets = random.Random(f"scrape-{route_seed}")   # its own stream, so the routing draws are the same with or without scraping
    rule_offset = offsets.uniform(0.0, scrape_s) if scrape_s else 0.0
    recorded = (0, 0, 0.0)                            # (running, waiting, arrival rate) at the latest rule evaluation

    def queued() -> int:
        return len(queue) + state["waiting"]
    arrivals: deque[float] = deque()
    timeline: list[tuple[float, int, int, int, int]] = []
    events: list[tuple[float, int]] = []
    seen: list[tuple[float, int, int, float]] = []   # (second, running, queued, arrival rate) at every sync

    def push(t: float, kind: int, payload: object) -> None:
        nonlocal counter
        heapq.heappush(heap, (t, kind, counter, payload))
        counter += 1

    def add_pod(now: float, ready_at: float, pod_state: str) -> None:
        pod = _Pod(len(pods), now, ready_at, pod_state)
        pods.append(pod)
        state["live"] += 1
        state["peak"] = max(state["peak"], state["live"])
        if pod_state == "pending":
            push(ready_at, _READY, pod)
        if scrape_s:
            offset = offsets.uniform(0.0, scrape_s)
            push(now + (offset - now) % scrape_s, _SCRAPE, pod)

    def retire(pod: _Pod, now: float) -> None:
        pod.state, pod.died = "gone", now
        state["live"] -= 1

    def start(pod: _Pod, i: int, now: float) -> None:
        req = trace[i]
        pod.running += 1
        state["running"] += 1
        share = (pod.running - 1) / replica.slots
        prefill = req.prompt_tokens / replica.prefill_tokens_per_s * (1 + replica.prefill_slowdown * share)
        step = replica.seconds_per_output_token * (1 + replica.decode_slowdown * share)
        wait[i] = now - req.arrival
        ttft[i] = wait[i] + prefill + step
        latency[i] = wait[i] + prefill + req.output_tokens * step
        push(now + prefill + req.output_tokens * step, _DONE, (pod, i))

    def dispatch(now: float) -> None:
        if pod_queues:
            ready = [p for p in pods if p.state == "ready"]
            while queue and ready:   # requests that arrived when no pod was ready are sent now
                pod = rng.choice(ready)
                pod.waiting.append(queue.popleft())
                state["waiting"] += 1
            for pod in (p for p in pods if p.state in ("ready", "draining")):   # a draining pod finishes its own queue
                while pod.waiting and pod.running < replica.slots:
                    state["waiting"] -= 1
                    start(pod, pod.waiting.popleft(), now)
            return
        while queue:
            best = None
            for pod in pods:
                if pod.state == "ready" and pod.running < replica.slots and (best is None or pod.running < best.running):
                    best = pod
            if best is None:
                return
            start(best, queue.popleft(), now)

    def idle(pod: _Pod) -> bool:
        return pod.running == 0 and not pod.waiting

    def arrival_rate(now: float) -> float:
        while arrivals and arrivals[0] <= now - RATE_WINDOW_S:
            arrivals.popleft()
        window = min(now, RATE_WINDOW_S)
        return len(arrivals) / window if window > 0 else 0.0

    for _ in range(policy.initial(bounds)):
        add_pod(0.0, 0.0, "ready")
    for req in trace:
        push(req.arrival, _ARRIVAL, req.index)
    tick = sync_period_s
    while tick <= duration:
        push(tick, _TICK, None)
        tick += sync_period_s
    push(0.0, _TICK, None)
    if scrape_s:
        rule = rule_offset
        while rule <= duration:
            push(rule, _RULE, None)
            rule += scrape_s

    while heap:
        now, kind, _, payload = heapq.heappop(heap)
        if kind == _DONE:
            pod, _i = payload
            pod.running -= 1
            state["running"] -= 1
            dispatch(now)
            if pod.state == "draining" and idle(pod):
                retire(pod, now)
        elif kind == _READY:
            if payload.state == "pending":
                payload.state = "ready"
                dispatch(now)
        elif kind == _ARRIVAL:
            queue.append(payload)
            arrivals.append(now)
            dispatch(now)
            state["max_queue"] = max(state["max_queue"], queued())   # after a free slot has taken it: only who waits
        elif kind == _SCRAPE:
            if payload.state != "gone" and now <= duration:   # a pod is scraped from creation, ready or not, until it is gone
                payload.sample = (payload.running, len(payload.waiting))
                payload.scraped = True
                push(now + scrape_s, _SCRAPE, payload)
        elif kind == _RULE:
            # The rule sums the latest sample of every pod that exists. Requests in a shared queue belong to no pod, so
            # with one shared queue they are read here, at the evaluation.
            live = [p for p in pods if p.state != "gone"]
            for p in live:
                p.recorded = p.recorded or p.scraped
            recorded = (sum(p.sample[0] for p in live), sum(p.sample[1] for p in live) + len(queue), arrival_rate(now))
        else:
            ready = [p for p in pods if p.state == "ready"]
            pending = [p for p in pods if p.state == "pending"]
            timeline.append((now, len(ready), len(pending), state["running"], queued()))
            seen.append((now, state["running"], queued(), arrival_rate(now)))
            if now == 0.0:
                continue  # the autoscaler's first sync is one period after the start
            if scrape_s:
                running, waiting, rate = recorded
            else:
                _, running, waiting, rate = _as_of(seen, now - metrics_lag_s)
            reporting = missing = ready_missing = 0
            if starting_running:
                reporting = sum(p.recorded for p in pending) if scrape_s else len(pending)
                missing = len(pending) - reporting
                # A pod that became ready before a rule evaluation had its first sample is missing too.
                ready_missing = sum(not p.recorded for p in ready) if scrape_s else 0
            obs = Observation(now, len(ready), len(pending), running, waiting, replica.slots, rate, reporting, missing,
                              ready_missing)
            desired = policy.decide(obs, bounds)
            if desired is None:
                continue
            current = len(ready) + len(pending)
            if desired > current:
                for _ in range(desired - current):
                    add_pod(now, now + replica.startup_s, "pending")
            elif desired < current:
                for pod in sorted(pending, key=lambda p: -p.id)[:current - desired]:
                    retire(pod, now)
                removed = current - desired - min(len(pending), current - desired)
                for pod in sorted(ready, key=lambda p: (p.running + len(p.waiting), -p.id))[:removed]:
                    if idle(pod):
                        retire(pod, now)
                    else:
                        pod.state = "draining"
            if desired != current:
                events.append((now, desired - current))
            dispatch(now)

    if queue:
        raise RuntimeError(f"{queued()} requests never started: no pod was ready and none was on the way")
    cost = sum(max(0.0, min(p.died if p.died is not None else duration, duration) - min(p.born, duration)) for p in pods)
    return Run(policy.name, workload.name, duration, [r.arrival for r in trace], wait, ttft, latency, timeline, events,
               cost, state["peak"], state["max_queue"])


def _as_of(seen: list[tuple[float, int, int, float]], t: float) -> tuple[float, int, int, float]:
    """The latest sample taken at or before `t`, or the one at the start if `t` is before it."""
    for sample in reversed(seen):
        if sample[0] <= t + 1e-9:
            return sample
    return seen[0]
