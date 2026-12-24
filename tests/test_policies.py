import math
import unittest

from inference_autoscaling_bench.policies import Bounds, Hpa, Observation, Predictive, Static, scaled

BOUNDS = Bounds(min_replicas=2, max_replicas=32)


def obs(now=0.0, ready=4, pending=0, running=0, queued=0, slots=8, arrival_rate=0.0, reporting=0, missing=0,
        ready_missing=0):
    return Observation(now, ready, pending, running, queued, slots, arrival_rate, reporting, missing, ready_missing)


class RatioTests(unittest.TestCase):
    def test_a_metric_at_its_target_changes_nothing(self):
        self.assertEqual(Hpa("concurrency").decide(obs(running=24), BOUNDS), 4)

    def test_a_metric_inside_the_tolerance_changes_nothing(self):
        self.assertEqual(Hpa("concurrency").decide(obs(running=25), BOUNDS), 4)   # ratio 1.04

    def test_a_ratio_exactly_at_the_edge_of_the_tolerance_changes_nothing(self):
        # 11 waiting on 10 pods is a ratio of 1.1, which the controller's `ratio <= 1.0 + tolerance` holds. Measured as
        # abs(1.1 - 1), which is 0.10000000000000009 in floating point, it was outside, and the model added an eleventh pod.
        self.assertEqual(Hpa("queue").recommend(obs(ready=10, queued=11)), 10)
        self.assertEqual(Hpa("queue").recommend(obs(ready=30, queued=33)), 30)
        self.assertEqual(Hpa("utilization").recommend(obs(ready=25, running=132)), 25)   # 16.5 pods' slots / 25 / 0.6
        self.assertEqual(Hpa("queue", external=True).recommend(obs(ready=8, pending=2, queued=11)), 10)
        self.assertEqual(Hpa("queue").recommend(obs(ready=10, queued=9)), 10)            # the lower edge, 0.9
        self.assertEqual(Hpa("queue").recommend(obs(ready=10, queued=12)), 12)           # and past the edge it still moves
        ahead = Predictive("queue")
        ahead.forecaster.update(0.0, 5.0)   # a flat forecast: the metric ahead is the metric now
        self.assertEqual(ahead.predict(obs(ready=10, queued=11, arrival_rate=5.0)), 10)

    def test_a_metric_above_its_target_scales_up_by_the_ratio(self):
        self.assertEqual(Hpa("concurrency").decide(obs(running=32, queued=4), BOUNDS), 6)  # 36/4/6 = 1.5, ceil(1.5*4)

    def test_a_metric_below_its_target_scales_down_by_the_ratio(self):
        self.assertEqual(Hpa("concurrency").decide(obs(ready=10, running=30), BOUNDS), 5)  # 30/10/6 = 0.5

    def test_each_signal_reads_its_own_metric(self):
        self.assertEqual(Hpa("utilization").decide(obs(running=24), BOUNDS), 5)    # 24/8 = 3 slots' worth, 3/4/0.6 = 1.25
        self.assertEqual(Hpa("queue").decide(obs(queued=8), BOUNDS), 8)             # 8/4/1 = 2
        self.assertEqual(Hpa("rps").decide(obs(arrival_rate=7.0), BOUNDS), 5)       # 7/4/1.4 = 1.25

    def test_an_idle_queue_asks_for_the_minimum(self):
        self.assertEqual(Hpa("queue").decide(obs(ready=4, queued=0), BOUNDS), 2)

    def test_a_custom_target_is_used(self):
        self.assertEqual(Hpa("concurrency", target=3.0).decide(obs(running=24), BOUNDS), 8)   # ratio 2, limited to +4

    def test_no_ready_pod_means_no_metric_and_no_change(self):
        self.assertIsNone(Hpa("concurrency").decide(obs(ready=0, pending=3, queued=50), BOUNDS))


class RecommendTests(unittest.TestCase):
    """recommend is steps 1 to 3 alone, so another policy can build on the HPA's own recommendation."""

    def test_it_is_the_count_decide_moves_to_before_bounds_windows_and_limits(self):
        for o in (obs(running=24), obs(running=32, queued=4), obs(ready=10, running=30), obs(ready=4, pending=2, running=60)):
            with self.subTest(obs=o):
                self.assertEqual(Hpa("concurrency").recommend(o), Hpa("concurrency").decide(o, BOUNDS))

    def test_it_is_unbounded_and_remembers_nothing(self):
        hpa = Hpa("concurrency")
        self.assertEqual(hpa.recommend(obs(running=600)), 100)
        self.assertEqual(hpa.recommend(obs(ready=10, running=0)), 0)
        self.assertEqual(len(hpa.history), 0)

    def test_no_metric_is_none(self):
        self.assertIsNone(Hpa("concurrency").recommend(obs(ready=0, pending=3, queued=50)))
        self.assertIsNone(Hpa("concurrency", external=True).recommend(obs(ready=0, pending=0)))


class StartingPodsTests(unittest.TestCase):
    def test_pods_still_starting_count_as_using_nothing_so_the_surge_is_not_ordered_twice(self):
        # 4 ready pods carry 48 requests (ratio 2) and 4 more are starting: with those counted the ratio is exactly 1.
        self.assertEqual(Hpa("concurrency").decide(obs(ready=4, pending=4, running=48), BOUNDS), 8)

    def test_a_surge_bigger_than_the_pods_on_the_way_asks_for_the_rest(self):
        # ratio 2.5 on the ready pods, 60/6/6 = 1.67 once the 2 starting pods are counted: ceil(1.67 * 6) = 10
        self.assertEqual(Hpa("concurrency").decide(obs(ready=4, pending=2, running=60), BOUNDS), 10)

    def test_pending_pods_do_not_stop_a_scale_down(self):
        self.assertEqual(Hpa("concurrency").decide(obs(ready=10, pending=2, running=30), BOUNDS), 5)



class GroupPodsTests(unittest.TestCase):
    """calcPlainMetricReplicas with groupPods (pkg/controller/podautoscaler/replica_calculator.go): for a Pods metric a
    running pod with a sample counts in the average whether or not it is Ready; one with no sample is missing."""

    def test_a_running_starting_pod_with_a_sample_counts_in_the_average(self):
        # 40 requests over 4 ready and 4 starting pods is 0.83 of the target: the controller asks for ceil(40/6) = 7,
        # a scale-down the window holds off, where 4 Pending pods would have held at 8.
        self.assertEqual(Hpa("concurrency").recommend(obs(ready=4, pending=4, reporting=4, running=40)), 7)
        self.assertEqual(Hpa("concurrency").recommend(obs(ready=4, pending=4, running=40)), 8)

    def test_starting_pods_with_samples_are_enough_for_a_decision(self):
        self.assertEqual(Hpa("concurrency").recommend(obs(ready=0, pending=3, reporting=3, queued=50)), 9)
        self.assertIsNone(Hpa("concurrency").recommend(obs(ready=0, pending=3, missing=3, queued=50)))

    def test_a_missing_pod_counts_as_using_the_target_on_a_scale_down(self):
        # 12 requests on 4 ready pods is 0.5; with the 2 missing pods at the target, (12 + 12) / 6 / 6 = 0.67: ceil(4).
        self.assertEqual(Hpa("concurrency").recommend(obs(ready=4, pending=2, missing=2, running=12)), 4)
        self.assertEqual(Hpa("concurrency").recommend(obs(ready=4, pending=2, running=12)), 2)

    def test_a_missing_pod_counts_as_using_nothing_on_a_scale_up(self):
        self.assertEqual(Hpa("concurrency").recommend(obs(ready=4, pending=2, missing=2, running=48)), 8)

    def test_a_missing_pod_that_turns_a_scale_down_around_holds(self):
        # 20 on 4 ready pods is 0.83; the 4 missing pods at the target make it (20 + 24) / 8 / 6 = 0.92, inside the
        # tolerance: hold at 8.
        self.assertEqual(Hpa("concurrency").recommend(obs(ready=4, pending=4, missing=4, running=20)), 8)

    def test_a_ready_pod_with_no_sample_is_missing_too(self):
        # groupPods looks for the metric before readiness: 12 requests on the 4 ready pods that report is 0.5; the 2
        # ready pods not scraped yet count at the target on a scale-down, (12 + 12) / 6 / 6 = 0.67: ceil(4).
        self.assertEqual(Hpa("concurrency").recommend(obs(ready=6, ready_missing=2, running=12)), 4)
        self.assertEqual(Hpa("concurrency").recommend(obs(ready=6, running=12)), 2)
        self.assertIsNone(Hpa("concurrency").recommend(obs(ready=2, ready_missing=2, running=12)))
        with self.assertRaises(ValueError):
            obs(ready=2, ready_missing=3)

    def test_starting_pods_cannot_be_more_than_pending(self):
        with self.assertRaises(ValueError):
            obs(ready=4, pending=2, reporting=2, missing=1)
        with self.assertRaises(ValueError):
            obs(ready=4, pending=2, reporting=-1)


class ExternalMetricTests(unittest.TestCase):
    """KEDA's autoscaler reads the sum over the pods as an external metric with a target per pod."""

    def test_away_from_starting_pods_it_decides_as_the_pods_metric_does(self):
        for o in (obs(running=24), obs(running=25), obs(running=32, queued=4), obs(ready=10, running=30), obs(queued=8)):
            with self.subTest(obs=o):
                self.assertEqual(Hpa("concurrency", external=True).decide(o, BOUNDS), Hpa("concurrency").decide(o, BOUNDS))

    def test_starting_pods_count_in_the_average_before_the_tolerance(self):
        # 27 requests on 4 ready pods is 1.125 of the target, outside the tolerance; with the 2 starting pods counted the
        # pods' metric crosses 1 and holds at 6. The external metric averages over all 6 from the start (0.75) and
        # recommends ceil(27 / 6) = 5, which the scale-down window then holds off.
        self.assertEqual(Hpa("concurrency").decide(obs(ready=4, pending=2, running=27), BOUNDS), 6)
        self.assertEqual(Hpa("concurrency", external=True).decide(obs(ready=4, pending=2, running=27), BOUNDS), 5)

    def test_a_surge_asks_for_the_sum_over_the_target(self):
        self.assertEqual(Hpa("concurrency", external=True).decide(obs(ready=4, pending=2, running=60), BOUNDS), 10)

    def test_no_ready_pod_is_needed_for_a_decision(self):
        # The pods' metric has no value without a ready pod; the sum KEDA reads is there regardless.
        self.assertIsNone(Hpa("concurrency").decide(obs(ready=0, pending=3, queued=50), BOUNDS))
        self.assertEqual(Hpa("concurrency", external=True).decide(obs(ready=0, pending=3, queued=50), BOUNDS), 7)

    def test_it_is_named_for_keda(self):
        self.assertEqual(Hpa("queue", external=True).name, "keda-queue")

class LimitTests(unittest.TestCase):
    def test_scaling_up_is_limited_to_four_pods_or_doubling(self):
        self.assertEqual(Hpa("concurrency").decide(obs(ready=2, running=200), BOUNDS), 6)      # max(2 + 4, 2 * 2)
        self.assertEqual(Hpa("concurrency").decide(obs(ready=10, running=2000), BOUNDS), 20)   # max(10 + 4, 10 * 2)

    def test_the_bounds_clamp_the_count(self):
        self.assertEqual(Hpa("concurrency").decide(obs(ready=30, running=2000), BOUNDS), 32)
        self.assertEqual(Hpa("concurrency").decide(obs(ready=3, running=0), BOUNDS), 2)

    def test_the_limit_can_be_changed(self):
        self.assertEqual(Hpa("concurrency", up_pods=1, up_percent=0).decide(obs(ready=4, running=200), BOUNDS), 5)


class StabilizationTests(unittest.TestCase):
    def test_scaling_down_waits_for_the_highest_recommendation_of_the_window_to_age_out(self):
        policy = Hpa("concurrency", down_window_s=300)
        self.assertEqual(policy.decide(obs(now=0, ready=10, running=60), BOUNDS), 10)   # at target: recommends 10
        for now in range(15, 300, 15):
            self.assertEqual(policy.decide(obs(now=now, ready=10, running=6), BOUNDS), 10, now)
        self.assertEqual(policy.decide(obs(now=300, ready=10, running=6), BOUNDS), 10)  # the 10 of t=0 is still in the window
        self.assertEqual(policy.decide(obs(now=315, ready=10, running=6), BOUNDS), 2)   # and now it is not

    def test_a_shorter_window_releases_pods_sooner(self):
        policy = Hpa("concurrency", down_window_s=60)
        policy.decide(obs(now=0, ready=10, running=60), BOUNDS)
        results = {now: policy.decide(obs(now=now, ready=10, running=6), BOUNDS) for now in range(15, 90, 15)}
        self.assertEqual(results[60], 10)
        self.assertEqual(results[75], 2)

    def test_scaling_up_is_not_delayed_by_default(self):
        policy = Hpa("concurrency")
        policy.decide(obs(now=0, ready=4, running=0), BOUNDS)
        self.assertEqual(policy.decide(obs(now=15, ready=4, running=36), BOUNDS), 6)

    def test_an_up_window_makes_scaling_up_wait_for_a_steady_recommendation(self):
        policy = Hpa("concurrency", up_window_s=60)
        policy.decide(obs(now=0, ready=4, running=24), BOUNDS)           # recommends 4
        self.assertEqual(policy.decide(obs(now=15, ready=4, running=36), BOUNDS), 4)   # 6 wanted, 4 in the window
        results = [policy.decide(obs(now=now, ready=4, running=36), BOUNDS) for now in (30, 45, 60, 75)]
        self.assertEqual(results, [4, 4, 4, 6])


class ConstructionTests(unittest.TestCase):
    def test_static_policies_hold_their_size(self):
        policy = Static(12)
        self.assertEqual(policy.initial(BOUNDS), 12)
        self.assertEqual(policy.name, "static-12")
        self.assertIsNone(policy.decide(obs(running=999), BOUNDS))

    def test_hpa_starts_at_the_minimum(self):
        self.assertEqual(Hpa("queue").initial(BOUNDS), 2)

    def test_bad_arguments_are_refused(self):
        with self.assertRaises(ValueError):
            Hpa("gpu-temperature")
        with self.assertRaises(ValueError):
            Hpa("queue", target=0)

    def test_behavior_the_api_server_refuses_is_refused(self):
        # Negative limits used to cap a scale-up below the current count: up_pods=-3,up_percent=-100 took 4 pods that
        # asked for 32 down to 1.
        self.assertRaises(ValueError, Hpa, "concurrency", up_pods=-3, up_percent=-100)
        for options in ({"up_pods": -3}, {"up_pods": 0, "up_percent": 0}, {"up_percent": -50}, {"down_window_s": -1},
                        {"down_window_s": 3601}, {"up_window_s": -15}, {"tolerance": -0.1}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                Hpa("queue", **options)
            with self.subTest(predictive=options), self.assertRaises(ValueError):
                Predictive("queue", **options)
        Hpa("queue", down_window_s=3600, up_window_s=0, tolerance=0)   # the limits themselves are allowed
        Hpa("queue", up_pods=0)                                          # a limit of 0: that policy left out


if __name__ == "__main__":
    unittest.main()


def ramp(policy, rates, ready=4, step=15.0):
    """Feed a predictive policy one sync per rate, with the pods fixed, and return its last decision."""
    decision = None
    for i, rate in enumerate(rates, start=1):
        decision = policy.decide(obs(now=i * step, ready=ready, arrival_rate=rate), BOUNDS)
    return decision


class PredictiveTests(unittest.TestCase):
    def test_a_steady_rate_is_scaled_for_as_the_hpa_does(self):
        self.assertEqual(ramp(Predictive("rps"), [5.6] * 10), ramp(Hpa("rps"), [5.6] * 10))

    def test_a_rising_rate_is_scaled_for_one_horizon_ahead(self):
        # 1 request per second more every 15 s on 10 pods: at 13 per second the HPA sees 0.93 of its target and holds,
        # while the forecast 45 s ahead is about 16 per second, ceil(16.1 / 1.4) = 12 pods.
        rates = [2.0 + i for i in range(12)]
        self.assertEqual(ramp(Hpa("rps"), rates, ready=10), 10)
        self.assertEqual(ramp(Predictive("rps"), rates, ready=10), 12)

    def test_it_never_asks_for_less_than_the_hpa_would(self):
        falling = [20.0 - i for i in range(15)]
        p, h = Predictive("rps"), Hpa("rps")
        for i, rate in enumerate(falling, start=1):
            o = obs(now=i * 15.0, ready=12, arrival_rate=rate)
            self.assertGreaterEqual(p.decide(o, BOUNDS), h.decide(o, BOUNDS))

    def test_it_is_named_after_its_signal(self):
        self.assertEqual(Predictive("rps").name, "predict-rps")
        self.assertEqual(Predictive("rps", name="ahead").name, "ahead")

    def test_the_horizon_cannot_be_negative(self):
        with self.assertRaisesRegex(ValueError, "horizon"):
            Predictive("rps", horizon_s=-1)


class PredictiveSignalTests(unittest.TestCase):
    """On a signal other than the rate, the metric is scaled by the rate's forecast growth (Little's law)."""

    def primed(self, signal, rates):
        p = Predictive(signal)
        for i, rate in enumerate(rates, start=1):
            p.forecaster.update(i * 15.0, rate)
        return p

    def test_a_flat_forecast_leaves_the_metric_as_it_is(self):
        p = self.primed("concurrency", [10.0] * 10)
        self.assertEqual(p.predict(obs(ready=4, running=36, arrival_rate=10.0)), 6)    # 36 / 6
        self.assertEqual(p.predict(obs(ready=4, running=36, arrival_rate=10.0)), Hpa("concurrency").recommend(obs(ready=4, running=36)))

    def test_forecast_growth_scales_requests_in_the_system(self):
        p = self.primed("concurrency", [10.0] * 10)
        p.forecaster.level, p.forecaster.trend = 10.0, 10.0 / 45   # the rate is forecast to double by the horizon
        self.assertEqual(p.predict(obs(ready=4, running=24, arrival_rate=10.0)), 8)   # 24 * 2 / 6

    def test_each_signal_scales_its_own_metric(self):
        for signal, o, expected in (("utilization", obs(ready=4, running=24, arrival_rate=5.0), 10),   # 3 * 2 / 0.6
                                    ("queue", obs(ready=4, queued=8, arrival_rate=5.0), 16),             # 8 * 2 / 1
                                    ("rps", obs(ready=4, arrival_rate=5.0), 8)):                          # 10 / 1.4
            with self.subTest(signal=signal):
                p = self.primed(signal, [5.0] * 10)
                p.forecaster.level, p.forecaster.trend = 5.0, 5.0 / 45
                self.assertEqual(p.predict(o), expected)

    def test_nothing_arriving_means_no_forecast_and_the_hpa_alone_decides(self):
        p = self.primed("concurrency", [0.0] * 5)
        self.assertIsNone(p.predict(obs(ready=4, running=8, arrival_rate=0.0)))
        self.assertEqual(p.decide(obs(now=90.0, ready=4, running=8, arrival_rate=0.0), BOUNDS), 2)

    def test_on_the_rate_signal_it_is_the_forecast_itself(self):
        p = self.primed("rps", [2.0 + i for i in range(12)])
        self.assertEqual(p.predict(obs(ready=10, arrival_rate=13.0)), math.ceil(p.forecaster.forecast(45) / 1.4))


class FloorTests(unittest.TestCase):
    def test_without_the_floor_a_forecast_fall_asks_for_fewer_pods_than_the_hpa(self):
        falling = [20.0 - i for i in range(12)]
        with_floor, without = Predictive("rps"), Predictive("rps", floor=False, down_window_s=0.0)
        hpa = Hpa("rps", down_window_s=0.0)
        for i, rate in enumerate(falling, start=1):
            o = obs(now=i * 15.0, ready=12, arrival_rate=rate)
            a, b, c = with_floor.decide(o, BOUNDS), without.decide(o, BOUNDS), hpa.decide(o, BOUNDS)
        self.assertLess(b, c)
        self.assertGreaterEqual(a, c)

    def test_without_the_floor_and_without_a_forecast_the_hpa_still_decides(self):
        p = Predictive("concurrency", floor=False)
        self.assertEqual(p.decide(obs(now=15.0, ready=4, running=48, arrival_rate=0.0), BOUNDS), 8)

    def test_the_floor_is_on_by_default(self):
        self.assertTrue(Predictive("rps").floor)


class PredictiveControllerTests(unittest.TestCase):
    """The forecast's recommendation goes through the HPA's own bounds, windows and limit."""

    def rising(self, **kwargs):
        p = Predictive("rps", **kwargs)
        for i in range(1, 12):
            p.forecaster.update(i * 15.0, 2.0 + 4 * i)   # a steep ramp: 4 more requests per second every 15 s
        return p

    def test_the_scale_up_limit_holds_however_far_ahead_it_looks(self):
        p = self.rising(horizon_s=600.0)
        self.assertGreater(p.predict(obs(ready=4, arrival_rate=46.0)), 8)
        self.assertEqual(p.decide(obs(now=180.0, ready=4, arrival_rate=46.0), BOUNDS), 8)   # +4 or doubling

    def test_the_most_pods_bound_holds(self):
        p = self.rising(horizon_s=600.0, up_pods=100)
        self.assertEqual(p.decide(obs(now=180.0, ready=20, arrival_rate=46.0), BOUNDS), 32)

    def test_the_scale_down_window_holds_the_forecasts_peak(self):
        p = Predictive("rps", floor=False)
        for i, rate in enumerate([2.0 + 3 * i for i in range(8)] + [0.5] * 6, start=1):
            last = p.decide(obs(now=i * 15.0, ready=16, arrival_rate=rate), BOUNDS)
        self.assertEqual(last, 16)   # the high recommendations are inside the 300 s window

    def test_a_policy_remembers_its_own_history(self):
        p = self.rising()
        p.decide(obs(now=180.0, ready=10, arrival_rate=46.0), BOUNDS)
        self.assertEqual(len(p.history), 1)
        self.assertEqual(len(Predictive("rps").history), 0)


class NoReadyPodTests(unittest.TestCase):
    def test_with_no_ready_pod_it_leaves_the_count_alone_as_the_hpa_does(self):
        self.assertIsNone(Predictive("concurrency").decide(obs(now=15.0, ready=0, pending=3, queued=50, arrival_rate=9.0), BOUNDS))

    def test_the_forecaster_still_learns_from_a_sync_it_cannot_act_on(self):
        p = Predictive("rps")
        p.decide(obs(now=15.0, ready=0, pending=2, arrival_rate=3.0), BOUNDS)
        p.decide(obs(now=30.0, ready=0, pending=2, arrival_rate=6.0), BOUNDS)
        self.assertEqual(p.forecaster.at, 30.0)
        self.assertGreater(p.forecaster.trend, 0)


class ScaledTests(unittest.TestCase):
    def test_the_metric_grows_with_the_rate(self):
        self.assertAlmostEqual(scaled(30.0, 10.0, 15.0), 45.0)

    def test_a_falling_rate_shrinks_it(self):
        self.assertAlmostEqual(scaled(30.0, 10.0, 5.0), 15.0)

    def test_nothing_arriving_gives_nothing_to_scale_by(self):
        self.assertIsNone(scaled(30.0, 0.0, 5.0))

    def test_the_policy_asks_for_what_the_scaled_metric_needs(self):
        policy = Predictive("concurrency", horizon_s=45)
        obs = Observation(now=15, ready=4, pending=0, running=24, queued=12, slots=8, arrival_rate=10.0)
        policy.forecaster.update(0, 5.0)
        policy.forecaster.update(15, 10.0)
        ahead = scaled(36.0, 10.0, policy.forecaster.forecast(45))
        self.assertEqual(policy.predict(obs), math.ceil(ahead / 6.0))


class HopTests(unittest.TestCase):
    @staticmethod
    def rising(policy, syncs=6):
        asked = []
        for i in range(syncs):
            t = 15.0 * (i + 1)
            rate = 4.0 + 2.0 * i
            obs = Observation(now=t, ready=4, pending=0, running=24, queued=int(rate), slots=8, arrival_rate=rate)
            policy.forecaster.update(t, rate)
            asked.append(policy.predict(obs))
        return asked

    def test_no_hop_is_the_policy_as_it_was(self):
        self.assertEqual(self.rising(Predictive("concurrency", hop_s=0)), self.rising(Predictive("concurrency")))

    def test_with_a_hop_of_one_sync_it_acts_on_the_previous_syncs_forecast(self):
        now = self.rising(Predictive("concurrency"))
        hopped = self.rising(Predictive("concurrency", hop_s=15))
        self.assertIsNone(hopped[0])   # nothing has reached it yet
        # the scaled metric is a sync late; the pod count it is compared with is not, so compare the values
        plain = Predictive("concurrency")
        late = Predictive("concurrency", hop_s=15)
        values_now, values_late = [], []
        for i in range(4):
            t, rate = 15.0 * (i + 1), 4.0 + 2.0 * i
            obs = Observation(now=t, ready=4, pending=0, running=24, queued=int(rate), slots=8, arrival_rate=rate)
            for policy, values in ((plain, values_now), (late, values_late)):
                policy.forecaster.update(t, rate)
                values.append(policy._delivered(t, scaled(policy.metric(obs), rate, policy.forecaster.forecast(45))))
        self.assertEqual(values_late[1:], values_now[:-1])
        self.assertNotEqual(now, hopped)

    def test_a_hop_between_syncs_waits_for_the_next(self):
        policy = Predictive("concurrency", hop_s=20)
        self.assertIsNone(policy._delivered(15, 1.0))
        self.assertIsNone(policy._delivered(30, 2.0))    # 1.0 is 15 s old, not yet 20
        self.assertEqual(policy._delivered(45, 3.0), 1.0)
        self.assertEqual(policy._delivered(60, 4.0), 2.0)

    def test_a_negative_hop_is_refused(self):
        with self.assertRaises(ValueError):
            Predictive("concurrency", hop_s=-1)

    def test_the_spec_takes_hop(self):
        from inference_autoscaling_bench.spec import parse
        self.assertEqual(parse("predict-concurrency:hop=15").make().hop_s, 15.0)
        with self.assertRaises(ValueError):
            parse("hpa-concurrency:hop=15")
