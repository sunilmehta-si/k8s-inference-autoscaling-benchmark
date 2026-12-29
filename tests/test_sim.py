import unittest
from pathlib import Path

from inference_autoscaling_bench import sim, workload
from inference_autoscaling_bench.policies import Bounds, Hpa, Predictive, Static
from tests.helpers import Scripted, tiny_workload, trace

ROOT = Path(__file__).resolve().parent.parent
ONE = Bounds(min_replicas=1, max_replicas=32)


def run(rows, policy, replica=sim.Replica(), duration=60):
    return sim.simulate(trace(*rows), tiny_workload(duration), policy, replica, ONE)


class ServiceTimeTests(unittest.TestCase):
    def test_a_request_that_starts_at_once_was_never_in_the_queue(self):
        # The queue was measured with the arriving request in it and before it was given its slot, so a pool on which
        # nobody waited reported a longest queue of 1.
        w = tiny_workload()
        for pod_queues in (False, True):
            with self.subTest(pod_queues=pod_queues):
                r = sim.simulate(trace((1.0, 100, 10), (2.0, 100, 10)), w, Static(1), sim.Replica(slots=2), pod_queues=pod_queues)
                self.assertEqual((r.wait, r.max_queue), ([0.0, 0.0], 0))
                r = sim.simulate(trace(*[(1.0, 100, 10)] * 5), w, Static(1), sim.Replica(slots=2), pod_queues=pod_queues)
                self.assertEqual((sum(x > 0 for x in r.wait), r.max_queue), (3, 3))

    def test_one_request_on_an_idle_pod_takes_its_prefill_and_decode_time(self):
        r = run([(1.0, 400, 10)], Static(1))
        self.assertAlmostEqual(r.wait[0], 0.0)
        self.assertAlmostEqual(r.ttft[0], 0.1 + 0.02)          # 400 / 4000 s of prefill, then the first token
        self.assertAlmostEqual(r.latency[0], 0.1 + 10 * 0.02)

    def test_a_request_waits_for_a_slot(self):
        r = run([(1.0, 400, 10), (1.0, 400, 10)], Static(1), sim.Replica(slots=1))
        self.assertAlmostEqual(r.wait[1], 0.3)                  # the first one's whole service time
        self.assertAlmostEqual(r.ttft[1], 0.3 + 0.1 + 0.02)

    def test_sharing_a_pod_slows_a_request_down(self):
        r = run([(1.0, 400, 10), (1.0, 400, 10)], Static(1), sim.Replica(slots=2))
        self.assertAlmostEqual(r.ttft[0], 0.12)
        self.assertAlmostEqual(r.ttft[1], 0.1 * (1 + 0.5 * 0.5) + 0.02 * (1 + 0.6 * 0.5))

    def test_a_request_goes_to_the_least_loaded_pod(self):
        r = run([(1.0, 400, 10), (1.0, 400, 10)], Static(2), sim.Replica(slots=2))
        self.assertAlmostEqual(r.ttft[1], 0.12)                 # its own pod, so no slowdown


class ScalingTests(unittest.TestCase):
    def test_a_new_pod_serves_nothing_until_its_startup_has_passed(self):
        # One slot, busy for 40 s. A pod ordered at the t=15 sync is ready at t=25, so a request at t=20 waits for it.
        r = run([(1.0, 400, 2000), (20.0, 400, 10)], Scripted(1, {15.0: 2}), sim.Replica(slots=1, startup_s=10))
        self.assertAlmostEqual(r.wait[1], 5.0)

    def test_without_a_new_pod_the_request_waits_for_the_busy_one(self):
        r = run([(1.0, 400, 2000), (20.0, 400, 10)], Static(1), sim.Replica(slots=1, startup_s=10))
        self.assertAlmostEqual(r.wait[1], 1.0 + 0.1 + 2000 * 0.02 - 20.0)

    def test_scaling_up_costs_from_creation_not_from_readiness(self):
        r = run([(1.0, 400, 10)], Scripted(1, {15.0: 3}), sim.Replica(startup_s=30))
        self.assertAlmostEqual(r.replica_seconds, 60 + 2 * 45)
        self.assertEqual(r.events, [(15.0, 2)])
        self.assertEqual(r.peak_replicas, 3)

    def test_a_static_deployment_costs_its_size_times_the_duration(self):
        self.assertAlmostEqual(run([(1.0, 400, 10)], Static(3), duration=60).replica_seconds, 180)

    def test_pods_still_starting_are_removed_first_and_cost_only_while_they_existed(self):
        r = run([(1.0, 400, 10)], Scripted(1, {15.0: 3, 30.0: 1}), sim.Replica(startup_s=100))
        self.assertAlmostEqual(r.replica_seconds, 60 + 2 * 15)
        self.assertEqual([change for _, change in r.events], [2, -2])

    def test_a_pod_asked_to_leave_finishes_its_requests_and_then_stops_costing(self):
        # Two one-slot pods, each busy for ~20 s. At t=15 one is removed: the newer one, holding the later request.
        r = run([(1.0, 400, 1000), (2.0, 400, 1000)], Scripted(2, {15.0: 1}), sim.Replica(slots=1), duration=60)
        self.assertAlmostEqual(r.latency[0], 0.1 + 20.0)
        self.assertAlmostEqual(r.latency[1], 0.1 + 20.0)        # not dropped, not slowed
        self.assertAlmostEqual(r.replica_seconds, 60 + (2.0 + 0.1 + 20.0))   # the removed pod lived until its request ended

    def test_an_idle_pod_is_removed_at_once(self):
        r = run([(1.0, 400, 10)], Scripted(3, {15.0: 1}), sim.Replica(slots=1), duration=60)
        self.assertAlmostEqual(r.replica_seconds, 60 + 2 * 15)

    def test_the_first_sync_is_one_period_after_the_start(self):
        r = run([(1.0, 400, 10)], Scripted(1, {0.0: 5}))
        self.assertEqual(r.events, [])

    def test_a_shorter_sync_period_lets_the_autoscaler_act_sooner(self):
        # Asked at t=5 for a second pod that starts in 10 s, a request at t=20 finds it ready; at a 15 s period it would
        # be asked at t=15 and ready at 25.
        rows = [(1.0, 400, 2000), (20.0, 400, 10)]
        fast = sim.simulate(trace(*rows), tiny_workload(60), Scripted(1, {5.0: 2}), sim.Replica(slots=1, startup_s=10), ONE, 5.0)
        slow = sim.simulate(trace(*rows), tiny_workload(60), Scripted(1, {15.0: 2}), sim.Replica(slots=1, startup_s=10), ONE, 15.0)
        self.assertAlmostEqual(fast.wait[1], 0.0)
        self.assertAlmostEqual(slow.wait[1], 5.0)
        self.assertEqual([row[0] for row in fast.timeline][:4], [0.0, 5.0, 10.0, 15.0])

    def test_the_timeline_has_one_row_per_sync_period(self):
        r = run([(1.0, 400, 10)], Static(1), duration=60)
        self.assertEqual([row[0] for row in r.timeline], [0.0, 15.0, 30.0, 45.0, 60.0])

    def test_requests_that_can_never_start_are_an_error_not_a_zero(self):
        with self.assertRaises(RuntimeError):
            run([(1.0, 400, 10)], Static(0))


class WholeRunTests(unittest.TestCase):
    def setUp(self):
        self.smoke = workload.load(ROOT / "workloads/smoke.json")
        self.trace = workload.generate(self.smoke, 1)

    def test_every_request_is_served_and_none_is_faster_than_physics(self):
        r = sim.simulate(self.trace, self.smoke, Hpa("concurrency"))
        self.assertEqual(len(r.ttft), len(self.trace))
        for req, ttft, latency, wait in zip(self.trace, r.ttft, r.latency, r.wait):
            self.assertGreater(ttft, req.prompt_tokens / 4000)
            self.assertGreaterEqual(latency, ttft - 1e-9)
            self.assertGreaterEqual(wait, 0)

    def test_the_same_inputs_give_the_same_run(self):
        a = sim.simulate(self.trace, self.smoke, Hpa("queue"))
        b = sim.simulate(self.trace, self.smoke, Hpa("queue"))
        self.assertEqual((a.ttft, a.events, a.timeline, a.replica_seconds), (b.ttft, b.events, b.timeline, b.replica_seconds))

    def test_the_peak_stays_inside_the_bounds(self):
        r = sim.simulate(self.trace, self.smoke, Hpa("concurrency"))
        self.assertGreaterEqual(r.peak_replicas, Bounds().min_replicas)
        self.assertLessEqual(r.peak_replicas, Bounds().max_replicas)

    def test_a_bigger_fixed_pool_is_never_slower_on_the_same_trace(self):
        small = sim.simulate(self.trace, self.smoke, Static(2))
        big = sim.simulate(self.trace, self.smoke, Static(8))
        self.assertLessEqual(sum(big.wait), sum(small.wait))

    def test_a_bad_replica_is_refused(self):
        with self.assertRaises(ValueError):
            sim.Replica(slots=0)


if __name__ == "__main__":
    unittest.main()


class PodQueueTests(unittest.TestCase):
    """With pod_queues each request is sent to a ready pod when it arrives and waits in that pod's own queue."""

    def run_pod(self, rows, policy, replica, seed=0):
        return sim.simulate(trace(*rows), tiny_workload(60), policy, replica, ONE, pod_queues=True, route_seed=seed)

    def test_a_request_alone_is_served_exactly_as_with_one_queue(self):
        a = run([(1.0, 400, 10)], Static(2))
        b = self.run_pod([(1.0, 400, 10)], Static(2), sim.Replica())
        self.assertEqual((a.wait, a.ttft, a.latency), (b.wait, b.ttft, b.latency))

    def test_work_queued_on_a_pod_does_not_move_to_a_pod_that_becomes_ready_later(self):
        # One busy slot, a long queue behind it, then a second pod ready at t=25. With one queue the new pod takes the
        # waiting requests at once; with per-pod queues they stay where they were sent.
        rows = [(1.0, 400, 2000)] + [(2.0 + i * 0.01, 400, 10) for i in range(4)]
        script, replica = {15.0: 2}, sim.Replica(slots=1, startup_s=10)
        central = sim.simulate(trace(*rows), tiny_workload(60), Scripted(1, script), replica, ONE)
        per_pod = self.run_pod(rows, Scripted(1, script), replica)
        self.assertLess(central.wait[1], 24.0)         # the new pod starts the first of them at t=25
        self.assertGreater(per_pod.wait[1], 38.0)      # it waits for the busy pod: 1 + 0.1 + 2000 * 0.02 - 2
        self.assertEqual(per_pod.max_queue, central.max_queue)

    def test_the_same_seed_gives_the_same_run_and_the_route_is_random_across_ready_pods(self):
        rows = [(1.0 + i * 0.001, 400, 100) for i in range(40)]
        waits = lambda seed: self.run_pod(rows, Static(4), sim.Replica(slots=2), seed).wait
        self.assertEqual(waits(3), waits(3))
        self.assertNotEqual(waits(3), waits(4))

    def test_every_request_is_served_and_cost_is_unchanged_by_the_queue_model(self):
        rows = [(1.0 + i * 0.5, 400, 40) for i in range(60)]
        a = run(rows, Static(3), sim.Replica(slots=2), duration=90)
        b = sim.simulate(trace(*rows), tiny_workload(90), Static(3), sim.Replica(slots=2), ONE, pod_queues=True)
        self.assertEqual(a.replica_seconds, b.replica_seconds)
        self.assertEqual(len(b.wait), 60)
        self.assertTrue(all(t > 0 for t in b.ttft))

    def test_a_draining_pod_finishes_the_requests_already_queued_on_it(self):
        rows = [(1.0, 400, 1000)] + [(2.0, 400, 10)] * 6
        scale = Scripted(4, {15.0: 1})
        r = self.run_pod(rows, scale, sim.Replica(slots=1, startup_s=5), seed=1)
        self.assertEqual(len(r.latency), 7)
        self.assertTrue(all(x > 0 for x in r.latency))


class Recorder(Static):
    """A fixed pool that writes down what the autoscaler saw at every sync."""

    def __init__(self, replicas):
        super().__init__(replicas)
        self.seen = []

    def decide(self, obs, bounds):
        self.seen.append((obs.now, obs.ready, obs.running + obs.queued))
        return None


class MetricsLagTests(unittest.TestCase):
    """With metrics_lag_s the autoscaler acts on the signal from the latest sync at least that long ago."""

    ROWS = [(20.0 + i * 0.01, 400, 2000) for i in range(6)]   # six long requests arrive between the syncs at 15 and 30

    def seen(self, lag):
        policy = Recorder(2)
        sim.simulate(trace(*self.ROWS), tiny_workload(90), policy, sim.Replica(), ONE, metrics_lag_s=lag)
        return {t: load for t, _, load in policy.seen}

    def test_without_lag_the_load_is_seen_at_the_first_sync_after_it_arrives(self):
        self.assertEqual((self.seen(0)[15.0], self.seen(0)[30.0]), (0, 6))

    def test_a_lag_of_one_period_shows_it_one_sync_later(self):
        seen = self.seen(15)
        self.assertEqual((seen[30.0], seen[45.0]), (0, 6))

    def test_a_lag_between_syncs_rounds_back_to_the_older_sample(self):
        seen = self.seen(20)
        self.assertEqual((seen[30.0], seen[45.0], seen[60.0]), (0, 0, 6))

    def test_before_the_start_the_autoscaler_sees_the_start(self):
        self.assertEqual(self.seen(60)[15.0], 0)

    def test_pod_counts_are_not_lagged(self):
        policy = Recorder(3)
        sim.simulate(trace(*self.ROWS), tiny_workload(90), policy, sim.Replica(), ONE, metrics_lag_s=45)
        self.assertTrue(all(ready == 3 for _, ready, _ in policy.seen))

    def test_no_lag_is_the_default(self):
        burst = workload.load(ROOT / "workloads/burst.json")
        reqs = workload.generate(burst, 1)
        a = sim.simulate(reqs, burst, Hpa("concurrency"), sim.Replica(), Bounds())
        b = sim.simulate(reqs, burst, Hpa("concurrency"), sim.Replica(), Bounds(), metrics_lag_s=0)
        self.assertEqual((a.ttft, a.events), (b.ttft, b.events))

    def test_lag_delays_the_first_scale_up_on_a_burst(self):
        burst = workload.load(ROOT / "workloads/burst.json")
        reqs = workload.generate(burst, 1)
        first = lambda lag: sim.simulate(reqs, burst, Hpa("concurrency"), sim.Replica(), Bounds(),
                                         metrics_lag_s=lag).events[0][0]
        self.assertGreater(first(30), first(0))

    def test_a_negative_lag_is_refused(self):
        with self.assertRaisesRegex(ValueError, "negative"):
            sim.simulate(trace(*self.ROWS), tiny_workload(90), Static(1), sim.Replica(), ONE, metrics_lag_s=-1)


class ScrapeTests(unittest.TestCase):
    """With scrape_s each pod is scraped at its own offset, a rule at its own offset sums the samples, and the autoscaler
    reads the latest evaluation. The offsets come from a stream seeded by the route seed, so a run is deterministic."""

    ROWS = MetricsLagTests.ROWS   # six long requests arrive at 20 s

    def seen(self, scrape, pods=2):
        policy = Recorder(pods)
        sim.simulate(trace(*self.ROWS), tiny_workload(90), policy, sim.Replica(), ONE, scrape_s=scrape)
        return {t: load for t, _, load in policy.seen}

    def test_the_offsets_are_drawn_from_their_own_seeded_stream(self):
        import random
        draws = random.Random("scrape-0")
        rule, pod0, pod1 = (draws.uniform(0.0, 15.0) for _ in range(3))
        # route seed 0: the rule runs at 4.68 s past each 15 s, pod 0 is scraped at 1.73 s past and pod 1 at 10.64 s past.
        self.assertEqual([round(x, 2) for x in (rule, pod0, pod1)], [4.68, 1.73, 10.64])
        # The load arrives at 20 s. Pod 1 is scraped at 25.6 s and pod 0 at 31.7 s; the rule at 34.7 s is the first to
        # sum both, so the sync at 30 s still sees 0 and the one at 45 s sees all six.
        seen = self.seen(15)
        self.assertEqual((seen[15.0], seen[30.0], seen[45.0]), (0, 0, 6))

    def test_a_tiny_interval_is_as_good_as_no_lag(self):
        self.assertEqual((self.seen(0.001)[15.0], self.seen(0.001)[30.0]), (0, 6))

    def test_pod_counts_are_not_sampled(self):
        policy = Recorder(3)
        sim.simulate(trace(*self.ROWS), tiny_workload(90), policy, sim.Replica(), ONE, scrape_s=15)
        self.assertTrue(all(ready == 3 for _, ready, _ in policy.seen))

    def test_the_routing_draws_are_the_same_with_and_without_scraping(self):
        burst = workload.load(ROOT / "workloads/burst.json")
        reqs = workload.generate(burst, 1)
        a = sim.simulate(reqs, burst, Static(24), sim.Replica(), Bounds(), pod_queues=True, route_seed=1)
        b = sim.simulate(reqs, burst, Static(24), sim.Replica(), Bounds(), pod_queues=True, route_seed=1, scrape_s=15)
        self.assertEqual(a.ttft, b.ttft)   # a static pool reads no metric, so only the routing could differ, and it does not

    def test_the_first_scale_up_on_a_burst_is_between_no_lag_and_the_fixed_lag(self):
        burst = workload.load(ROOT / "workloads/burst.json")
        reqs = workload.generate(burst, 1)
        first = lambda **kw: sim.simulate(reqs, burst, Hpa("concurrency"), sim.Replica(), Bounds(), pod_queues=True,
                                          route_seed=1, **kw).events[0][0]
        self.assertLessEqual(first(), first(scrape_s=15))
        self.assertLess(first(scrape_s=15), first(metrics_lag_s=30))

    def test_a_negative_interval_or_both_options_are_refused(self):
        with self.assertRaisesRegex(ValueError, "negative"):
            sim.simulate(trace(*self.ROWS), tiny_workload(90), Static(1), sim.Replica(), ONE, scrape_s=-1)
        with self.assertRaisesRegex(ValueError, "not both"):
            sim.simulate(trace(*self.ROWS), tiny_workload(90), Static(1), sim.Replica(), ONE, metrics_lag_s=30, scrape_s=15)


class PredictiveRunTests(unittest.TestCase):
    """The predictive policy in a whole run: it orders pods for the ramp earlier than the HPA does."""

    ROOT = Path(__file__).resolve().parent.parent

    def ordered_by(self, run, t):
        return sum(change for second, change in run.events if second <= t and change > 0)

    def test_on_the_two_minute_ramp_it_has_ordered_more_pods_a_minute_in(self):
        w = workload.load(self.ROOT / "workloads/ramp-120.json")
        trace_ = workload.generate(w, 1)
        for signal in ("concurrency", "rps"):
            with self.subTest(signal=signal):
                hpa = sim.simulate(trace_, w, Hpa(signal))
                ahead = sim.simulate(trace_, w, Predictive(signal))
                self.assertGreater(self.ordered_by(ahead, 360.0), self.ordered_by(hpa, 360.0))
                self.assertGreaterEqual(ahead.replica_seconds, hpa.replica_seconds)

    def test_on_a_flat_rate_it_decides_as_the_hpa_does(self):
        w = tiny_workload(duration=600)
        trace_ = workload.generate(w, 3)
        hpa = sim.simulate(trace_, w, Hpa("concurrency"))
        ahead = sim.simulate(trace_, w, Predictive("concurrency"))
        self.assertEqual(ahead.events, hpa.events)

    def test_it_runs_with_a_queue_per_pod_and_either_metrics_pipeline(self):
        w = workload.load(self.ROOT / "workloads/smoke.json")
        trace_ = workload.generate(w, 1)
        for options in ({"pod_queues": True}, {"metrics_lag_s": 30.0}, {"pod_queues": True, "scrape_s": 15.0}):
            with self.subTest(options=options):
                run = sim.simulate(trace_, w, Predictive("concurrency"), route_seed=1, **options)
                self.assertEqual(len(run.ttft), len(trace_))


class Grower(Static):
    """Two pods, four from the first sync on; writes down how the pods still starting were reported at every sync."""

    def __init__(self):
        super().__init__(2)
        self.seen = []

    def decide(self, obs, bounds):
        self.seen.append((obs.now, obs.pending, obs.reporting, obs.missing, obs.ready_missing))
        return 4


class StartingPodsTests(unittest.TestCase):
    """A pod still starting is Pending by default; with starting_running it runs and is scraped before it is Ready."""

    def seen(self, startup=45, **options):
        policy = Grower()
        sim.simulate(trace((1.0, 400, 10)), tiny_workload(90), policy, sim.Replica(startup_s=startup), ONE, **options)
        return {t: rest for t, *rest in policy.seen}

    def test_by_default_every_starting_pod_is_pending(self):
        self.assertTrue(all(reporting == missing == ready_missing == 0
                            for _, reporting, missing, ready_missing in self.seen().values()))

    def test_without_scraping_a_running_pod_reports_at_once(self):
        self.assertEqual(self.seen(starting_running=True)[30.0], [2, 2, 0, 0])

    def test_with_scraping_it_is_missing_until_a_rule_evaluation_after_its_first_scrape(self):
        # Route seed 0: the rule runs at 4.68 s past each 15 s; the two pods created at 15 s are scraped 12.08 s and
        # 4.04 s past (the next two draws). The one scraped at 19.04 s is in the rule at 19.68 s; the one scraped at
        # 27.08 s is still missing at the sync at 30 s and in the rule at 34.68 s.
        seen = self.seen(starting_running=True, scrape_s=15)
        self.assertEqual((seen[30.0], seen[45.0]), ([2, 1, 1, 0], [2, 2, 0, 0]))
        self.assertEqual(seen[60.0], [0, 0, 0, 0])   # ready at 60 s

    def test_a_pod_ready_before_its_first_sample_is_missing(self):
        # Pods that start in 5 s: the two created at 15 s are ready at 20 s, and the one scraped at 27.08 s is in no
        # rule evaluation until 34.68 s, so the sync at 30 s finds it ready with no sample.
        seen = self.seen(startup=5, starting_running=True, scrape_s=15)
        self.assertEqual(seen[30.0], [0, 0, 0, 1])
