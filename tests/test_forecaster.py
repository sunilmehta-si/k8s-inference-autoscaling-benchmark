import contextlib
import unittest

from inference_autoscaling_bench.forecaster import Arrivals, PodCount


class ArrivalsTests(unittest.TestCase):
    def test_the_first_look_counts_nothing(self):
        arrivals = Arrivals()
        self.assertEqual(arrivals.observe({"a": PodCount(100, 5)}), 0.0)
        self.assertEqual(arrivals.total, 0.0)

    def test_arrivals_are_finished_requests_plus_the_change_in_the_system(self):
        arrivals = Arrivals()
        arrivals.observe({"a": PodCount(100, 5)})
        # 12 finished, and the system grew from 5 to 8: 15 arrived
        self.assertEqual(arrivals.observe({"a": PodCount(112, 8)}), 15.0)
        # 10 finished, and it shrank from 8 to 2: 4 arrived
        self.assertEqual(arrivals.observe({"a": PodCount(122, 2)}), 4.0)
        self.assertEqual(arrivals.total, 19.0)

    def test_a_new_pod_brings_all_of_its_own(self):
        arrivals = Arrivals()
        arrivals.observe({"a": PodCount(10, 1)})
        self.assertEqual(arrivals.observe({"a": PodCount(10, 1), "b": PodCount(3, 2)}), 5.0)

    def test_a_pod_that_is_gone_is_left_out(self):
        arrivals = Arrivals()
        arrivals.observe({"a": PodCount(10, 1), "b": PodCount(20, 6)})
        # b's six requests in the system are not counted as leaving: what b finished after the last look is not known
        self.assertEqual(arrivals.observe({"a": PodCount(14, 1)}), 4.0)

    def test_a_pod_missing_from_one_look_is_not_new_when_it_comes_back(self):
        # A scrape that fails marks a pod's series stale, so one instant query can leave a live pod out. When it was back
        # it counted as new and brought every request it had ever had: 105 arrivals in a look where 5 arrived.
        arrivals = Arrivals()
        arrivals.observe({"a": PodCount(10, 1), "b": PodCount(100, 2)})
        self.assertEqual(arrivals.observe({"a": PodCount(12, 1)}), 2.0)
        self.assertEqual(arrivals.observe({"a": PodCount(12, 1), "b": PodCount(105, 2)}), 5.0)

    def test_a_counter_that_resets_counts_from_zero(self):
        arrivals = Arrivals()
        arrivals.observe({"a": PodCount(500, 3)})
        self.assertEqual(arrivals.observe({"a": PodCount(4, 2)}), 6.0)

    def test_arrivals_never_go_negative(self):
        arrivals = Arrivals()
        arrivals.observe({"a": PodCount(10, 8)})
        # in the system fell by more than finished rose: a sample from two different moments; nothing arrived
        self.assertEqual(arrivals.observe({"a": PodCount(11, 2)}), 0.0)


class RateTests(unittest.TestCase):
    def test_no_rate_from_one_look(self):
        self.assertIsNone(Arrivals().rate(0, {"a": PodCount(0, 0)}))

    def test_the_rate_is_over_the_trailing_window(self):
        arrivals = Arrivals(window_s=30)
        arrivals.rate(0, {"a": PodCount(0, 0)})
        self.assertEqual(arrivals.rate(15, {"a": PodCount(150, 0)}), 10.0)    # 150 in 15 s, all the time there is
        self.assertEqual(arrivals.rate(30, {"a": PodCount(450, 0)}), 15.0)    # 450 in 30 s
        self.assertEqual(arrivals.rate(45, {"a": PodCount(750, 0)}), 20.0)    # 600 since 15 s
        self.assertEqual(arrivals.rate(60, {"a": PodCount(750, 0)}), 10.0)    # 300 since 30 s

    def test_looks_that_do_not_land_on_the_window_use_the_one_just_before_it(self):
        arrivals = Arrivals(window_s=30)
        arrivals.rate(0, {"a": PodCount(0, 0)})
        arrivals.rate(14, {"a": PodCount(140, 0)})
        arrivals.rate(29, {"a": PodCount(290, 0)})
        # at 44 s the window starts at 14 s
        self.assertEqual(arrivals.rate(44, {"a": PodCount(440, 0)}), 10.0)
        self.assertEqual(arrivals.history[0][0], 14)

    def test_a_look_a_moment_after_the_windows_start_is_at_it(self):
        # Looks 15 s apart by the clock land a few ms to either side of their slots. A look 2 ms inside the window was
        # passed over for the one before it, and the rate was over 45 s, not 30, on about half the looks of a run.
        arrivals = Arrivals(window_s=30)
        arrivals.rate(0, {"a": PodCount(0, 0)})
        arrivals.rate(15.002, {"a": PodCount(15, 0)})
        arrivals.rate(30, {"a": PodCount(30, 0)})
        self.assertAlmostEqual(arrivals.rate(45, {"a": PodCount(315, 0)}), 300 / 29.998)   # the last 30 s, not 315 in 45
        self.assertEqual(arrivals.history[0][0], 15.002)

    def test_a_look_well_inside_the_window_is_not_its_start(self):
        arrivals = Arrivals(window_s=30)
        arrivals.rate(0, {"a": PodCount(0, 0)})
        arrivals.rate(20, {"a": PodCount(20, 0)})   # the look at 15 s came late, or failed
        self.assertEqual(arrivals.rate(45, {"a": PodCount(90, 0)}), 2.0)
        self.assertEqual(arrivals.history[0][0], 0)

    def test_requests_already_there_at_the_first_look_are_not_arrivals(self):
        arrivals = Arrivals(window_s=30)
        arrivals.rate(0, {"a": PodCount(1000, 8)})
        self.assertEqual(arrivals.rate(10, {"a": PodCount(1050, 8)}), 5.0)

    def test_a_first_look_at_no_pods_is_still_the_first(self):
        arrivals = Arrivals()
        arrivals.rate(0, {})
        self.assertEqual(arrivals.rate(10, {"a": PodCount(20, 0)}), 2.0)   # a pod that came up after the first look

    def test_time_moves_forward(self):
        arrivals = Arrivals()
        arrivals.rate(10, {})
        with self.assertRaises(ValueError):
            arrivals.rate(10, {})

    def test_the_window_is_the_models(self):
        from inference_autoscaling_bench.sim import RATE_WINDOW_S
        self.assertEqual(Arrivals().window_s, RATE_WINDOW_S)


def vector(*series, status="success"):
    import json as _json
    return _json.dumps({"status": status, "data": {"resultType": "vector", "result": [
        {"metric": labels, "value": [1700000000.0, str(value)]} for labels, value in series]}}).encode()


class QueryTests(unittest.TestCase):
    def test_values_are_keyed_by_pod(self):
        from inference_autoscaling_bench.forecaster import query
        asked = []

        def fetch(url):
            asked.append(url)
            return vector(({"pod": "sim-a"}, 3), ({"pod": "sim-b"}, 4.5))

        self.assertEqual(query("http://prometheus:9090/", "iab_concurrency", fetch=fetch), {"sim-a": 3.0, "sim-b": 4.5})
        self.assertEqual(asked, ["http://prometheus:9090/api/v1/query?query=iab_concurrency"])

    def test_the_query_is_encoded(self):
        from inference_autoscaling_bench.forecaster import query
        asked = []
        query("http://p:9090", 'sum by (pod) (vllm:request_success_total{namespace="iab"})',
              fetch=lambda url: asked.append(url) or vector())
        self.assertIn("query=sum+by+%28pod%29+%28vllm%3Arequest_success_total%7Bnamespace%3D%22iab%22%7D%29", asked[0])

    def test_an_error_is_a_runtime_error(self):
        from inference_autoscaling_bench.forecaster import query

        def refuse(url):
            raise OSError("connection refused")

        with self.assertRaisesRegex(RuntimeError, "did not answer"):
            query("http://p:9090", "up", fetch=refuse)
        with self.assertRaisesRegex(RuntimeError, "did not return a vector"):
            query("http://p:9090", "up", fetch=lambda url: vector(status="error"))
        with self.assertRaisesRegex(RuntimeError, "did not answer"):
            query("http://p:9090", "up", fetch=lambda url: b"<html>")


    def test_an_answer_of_the_wrong_shape_is_a_runtime_error_not_a_crash(self):
        # The controller's loop skips a look on RuntimeError and nothing else: anything else ended the loop for good,
        # and the HPA kept reading the last forecast published.
        import http.client
        import json
        from inference_autoscaling_bench.forecaster import query

        def cut_short(url):
            raise http.client.IncompleteRead(b'{"status":')

        shapes = [b"[]", b"null", json.dumps({"status": "success", "data": None}).encode(),
                  json.dumps({"status": "success", "data": {"resultType": "vector", "result": None}}).encode(),
                  json.dumps({"status": "success", "data": {"resultType": "vector", "result": [{"metric": {}}]}}).encode(),
                  json.dumps({"status": "success", "data": {"resultType": "vector",
                                                            "result": [{"metric": {}, "value": [1, "x"]}]}}).encode(),
                  json.dumps({"status": "success", "data": {"resultType": "vector", "result": ["sim-a"]}}).encode()]
        for answer in shapes:
            with self.subTest(answer=answer), self.assertRaises(RuntimeError):
                query("http://p:9090", "up", fetch=lambda url, answer=answer: answer)
        with self.assertRaisesRegex(RuntimeError, "did not answer"):
            query("http://p:9090", "up", fetch=cut_short)


class FakePrometheus:
    """Answers the controller's queries from a table of query -> series."""

    def __init__(self, answers):
        self.answers = answers
        self.asked = []

    def __call__(self, url):
        import urllib.parse as parse
        promql = parse.parse_qs(parse.urlparse(url).query)["query"][0]
        self.asked.append(promql)
        return vector(*self.answers.get(promql, []))


def cluster_answers(finished, in_system, concurrency=(), queue=(), utilization=()):
    from inference_autoscaling_bench import forecaster as f
    ns = f.NAMESPACE
    return {
        f.FINISHED % ns: [({"pod": p}, v) for p, v in finished.items()],
        f.IN_SYSTEM % (ns, ns): [({"pod": p}, v) for p, v in in_system.items()],
        f.SIGNAL % ("concurrency", ns): [({"pod": f"p{i}"}, v) for i, v in enumerate(concurrency)],
        f.SIGNAL % ("queue", ns): [({"pod": f"p{i}"}, v) for i, v in enumerate(queue)],
        f.SIGNAL % ("utilization", ns): [({"pod": f"p{i}"}, v) for i, v in enumerate(utilization)],
    }


class LookTests(unittest.TestCase):
    def test_a_look_has_each_pods_counts_and_each_signals_sum(self):
        from inference_autoscaling_bench.forecaster import look
        prometheus = FakePrometheus(cluster_answers({"a": 10, "b": 4}, {"a": 3, "b": 9}, concurrency=(3, 9), queue=(0, 1),
                                                    utilization=(0.375, 1.0)))
        seen = look("http://p:9090", fetch=prometheus)
        self.assertEqual(seen.pods, {"a": PodCount(10, 3), "b": PodCount(4, 9)})
        self.assertEqual(seen.signals, {"concurrency": 12.0, "queue": 1.0, "utilization": 1.375})

    def test_a_pod_with_one_series_counts_zero_for_the_other(self):
        from inference_autoscaling_bench.forecaster import look
        seen = look("http://p:9090", fetch=FakePrometheus(cluster_answers({"a": 10}, {"b": 2})))
        self.assertEqual(seen.pods, {"a": PodCount(10, 0), "b": PodCount(0, 2)})

    def test_it_asks_about_the_benchmarks_namespace_only(self):
        from inference_autoscaling_bench.forecaster import look
        prometheus = FakePrometheus({})
        look("http://p:9090", fetch=prometheus)
        self.assertEqual(len(prometheus.asked), 5)
        self.assertTrue(all('namespace="iab"' in q for q in prometheus.asked))

    def test_the_signals_are_the_recording_rules(self):
        import re
        from pathlib import Path
        from inference_autoscaling_bench.forecaster import CLUSTER_SIGNALS
        rules = Path(__file__).resolve().parent.parent.joinpath("deploy", "monitoring.yaml").read_text()
        self.assertEqual(tuple(re.findall(r"record: iab_(\w+)", rules)), CLUSTER_SIGNALS)


def a_look(finished, in_system=0.0, concurrency=0.0, queue=0.0, utilization=0.0):
    from inference_autoscaling_bench.forecaster import Look
    return Look({"a": PodCount(finished, in_system)},
                {"concurrency": concurrency, "queue": queue, "utilization": utilization})


class ForecasterTests(unittest.TestCase):
    def test_no_values_until_there_is_a_rate(self):
        from inference_autoscaling_bench.forecaster import Forecaster
        step = Forecaster().step(0, a_look(0, concurrency=12))
        self.assertIsNone(step.rate)
        self.assertEqual(step.values, {"concurrency": 0.0, "queue": 0.0, "utilization": 0.0})

    def test_each_signal_is_scaled_by_the_forecast_growth(self):
        from inference_autoscaling_bench.forecast import Holt
        from inference_autoscaling_bench.forecaster import Forecaster
        forecaster = Forecaster(horizon_s=45)
        forecaster.step(0, a_look(0))
        forecaster.step(15, a_look(75))                      # 5 a second
        step = forecaster.step(30, a_look(75 + 150, concurrency=30, queue=6, utilization=3))   # 7.5 a second over 30 s
        holt = Holt()
        holt.update(15, 5.0)
        holt.update(30, 7.5)
        growth = holt.forecast(45) / 7.5
        self.assertEqual(step.rate, 7.5)
        self.assertAlmostEqual(step.rate_ahead, holt.forecast(45))
        self.assertAlmostEqual(step.values["concurrency"], 30 * growth)
        self.assertAlmostEqual(step.values["queue"], 6 * growth)
        self.assertAlmostEqual(step.values["utilization"], 3 * growth)

    def test_it_matches_the_models_policy_sync_for_sync(self):
        from inference_autoscaling_bench.forecaster import Forecaster
        from inference_autoscaling_bench.policies import Observation, Predictive
        policy = Predictive("concurrency", horizon_s=45)
        forecaster = Forecaster(horizon_s=45, window_s=15)
        finished = 0.0
        forecaster.step(0, a_look(finished))
        for t, rate, in_system in [(15, 4.0, 10), (30, 6.0, 20), (45, 9.0, 33), (60, 12.0, 50), (75, 12.0, 52)]:
            finished += rate * 15
            step = forecaster.step(t, a_look(finished - in_system + in_system, concurrency=in_system))
            obs = Observation(now=t, ready=4, pending=0, running=min(in_system, 32), queued=max(0, in_system - 32),
                              slots=8, arrival_rate=rate)
            policy.forecaster.update(t, rate)
            self.assertAlmostEqual(step.rate, rate)
            expected = policy.metric(obs) * policy.forecaster.forecast(45) / rate
            self.assertAlmostEqual(step.values["concurrency"], expected)

    def test_nothing_arriving_publishes_zero(self):
        from inference_autoscaling_bench.forecaster import Forecaster
        forecaster = Forecaster()
        forecaster.step(0, a_look(10))
        self.assertEqual(forecaster.step(15, a_look(10, concurrency=3)).values["concurrency"], 0.0)

    def test_a_negative_horizon_is_refused(self):
        from inference_autoscaling_bench.forecaster import Forecaster
        with self.assertRaises(ValueError):
            Forecaster(horizon_s=-1)

    def test_a_step_is_a_json_line(self):
        import json
        from inference_autoscaling_bench.forecaster import Step
        line = json.dumps(Step(15.0, 5.0, 6.25, {"concurrency": 12.123456}).to_dict())
        self.assertEqual(json.loads(line)["values"]["concurrency"], 12.1235)


class ExpositionTests(unittest.TestCase):
    def test_before_any_step_only_the_counters(self):
        from inference_autoscaling_bench.forecaster import exposition
        text = exposition(None, 0, 0)
        self.assertIn("iab_forecast_looks_total 0\n", text)
        self.assertIn("iab_forecast_failures_total 0\n", text)
        self.assertNotIn("iab_forecast_concurrency", text)

    def test_each_signal_is_a_gauge(self):
        from inference_autoscaling_bench.forecaster import Step, exposition
        text = exposition(Step(30, 7.5, 9.0, {"concurrency": 36.0, "queue": 1.2, "utilization": 3.6}), 3, 1)
        self.assertIn("# TYPE iab_forecast_concurrency gauge\niab_forecast_concurrency 36\n", text)
        self.assertIn("iab_forecast_queue 1.2\n", text)
        self.assertIn("iab_forecast_rate 7.5\n", text)
        self.assertIn("iab_forecast_rate_ahead 9\n", text)
        self.assertIn("iab_forecast_failures_total 1\n", text)

    def test_no_rate_means_no_rate_gauges(self):
        from inference_autoscaling_bench.forecaster import Step, exposition
        text = exposition(Step(0, None, None, {"concurrency": 0.0}), 1, 0)
        self.assertIn("iab_forecast_concurrency 0\n", text)
        self.assertNotIn("iab_forecast_rate", text)

    def test_every_sample_line_parses(self):
        import re
        from inference_autoscaling_bench.forecaster import Step, exposition
        text = exposition(Step(30, 7.5, 9.0, {"concurrency": 1234567.891}), 3, 0)
        for line in text.splitlines():
            if not line.startswith("#"):
                self.assertRegex(line, r"^[a-z_]+ -?[0-9.e+]+$")
        self.assertTrue(text.endswith("\n"))


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


class ControllerTests(unittest.TestCase):
    def controller(self, prometheus, clock):
        import io
        from inference_autoscaling_bench.forecaster import Controller, Forecaster
        log = io.StringIO()
        return Controller("http://p:9090", Forecaster(horizon_s=45), fetch=prometheus, clock=clock, log=log,
                          wall=lambda: 1_800_000_000.0 + clock.t), log

    def test_a_tick_looks_steps_and_logs_a_json_line(self):
        import json
        clock = Clock()
        prometheus = FakePrometheus(cluster_answers({"a": 0}, {"a": 0}))
        controller, log = self.controller(prometheus, clock)
        controller.tick()
        clock.t += 15
        prometheus.answers = cluster_answers({"a": 90}, {"a": 6}, concurrency=(6,))
        step = controller.tick()
        self.assertEqual(step.t, 15)
        self.assertAlmostEqual(step.rate, 96 / 15)
        lines = [json.loads(line) for line in log.getvalue().splitlines()]
        self.assertEqual([line["t"] for line in lines], [0, 15])
        self.assertEqual([line["epoch"] for line in lines], [1_800_001_000.0, 1_800_001_015.0])
        self.assertIn("iab_forecast_concurrency", controller.metrics())
        self.assertIn("iab_forecast_looks_total 2", controller.metrics())

    def test_a_failed_look_is_counted_and_the_last_values_stay(self):
        clock = Clock()
        prometheus = FakePrometheus(cluster_answers({"a": 0}, {"a": 0}, concurrency=(1,)))
        controller, log = self.controller(prometheus, clock)
        controller.tick()
        before = controller.latest

        def refuse(url):
            raise OSError("down")

        controller.fetch = refuse
        clock.t += 15
        self.assertIsNone(controller.tick())
        self.assertIs(controller.latest, before)
        self.assertIn("iab_forecast_failures_total 1", controller.metrics())
        self.assertIn('"error"', log.getvalue().splitlines()[-1])

    def test_the_period_must_be_positive(self):
        from inference_autoscaling_bench.forecaster import Controller, Forecaster
        with self.assertRaises(ValueError):
            Controller("http://p:9090", Forecaster(), period_s=0)

    def test_nan_and_infinity_are_refused_for_the_period_and_the_horizon(self):
        from inference_autoscaling_bench.forecaster import Controller, Forecaster
        from inference_autoscaling_bench.policies import Predictive
        for value in (float("nan"), float("inf")):
            with self.subTest(period=value), self.assertRaises(ValueError):
                Controller("http://p:9090", Forecaster(), period_s=value)
            with self.subTest(horizon=value), self.assertRaises(ValueError):
                Forecaster(horizon_s=value)
            with self.subTest(model_horizon=value), self.assertRaises(ValueError):
                Predictive("concurrency", horizon_s=value)
            with self.subTest(hop=value), self.assertRaises(ValueError):
                Predictive("concurrency", hop_s=value)

    def test_run_ticks_on_its_own_schedule_until_stopped(self):
        import io
        import threading
        from inference_autoscaling_bench.forecaster import Controller, Forecaster
        ticks = []

        class Counting(Controller):
            def tick(self):
                ticks.append(1)
                if len(ticks) == 3:
                    self.stop()

        controller = Counting("http://p:9090", Forecaster(), period_s=0.01, log=io.StringIO())
        thread = threading.Thread(target=controller.run)
        thread.start()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(ticks), 3)

    def test_a_look_longer_than_a_period_skips_the_slots_it_overran(self):
        # A look that takes 40 s of a 15 s period (five slow queries to Prometheus at their timeout) left the loop two
        # slots behind, and it caught up by looking back to back: three looks within 5 s, Holt's trend divided by the
        # sliver of time between them. It now waits for the next slot that is still ahead.
        import io
        from inference_autoscaling_bench.forecaster import Controller, Forecaster
        clock = Clock()
        at = []

        class Slow(Controller):
            def tick(self):
                at.append(clock.t)
                if len(at) == 1:
                    clock.t += 40
                if len(at) == 4:
                    self.stop()

        class Waiting:
            stopped = False

            def is_set(self):
                return self.stopped

            def set(self):
                self.stopped = True

            def wait(self, seconds):
                clock.t += seconds

        controller = Slow("http://p:9090", Forecaster(), period_s=15, clock=clock, log=io.StringIO())
        controller._stop = Waiting()
        controller.run()
        self.assertEqual(at, [1000.0, 1045.0, 1060.0, 1075.0])


    def test_the_loop_outlives_a_tick_that_fails_unexpectedly(self):
        import io
        import json
        import threading
        from inference_autoscaling_bench.forecaster import Controller, Forecaster
        prometheus = FakePrometheus(cluster_answers({"a": 0}, {"a": 0}, concurrency=(1,)))
        calls = []

        def flaky(url):
            calls.append(url)
            if len(calls) == 1:
                raise LookupError("a bug in a look")
            return prometheus(url)

        log = io.StringIO()
        controller = Controller("http://p:9090", Forecaster(), period_s=0.01, fetch=flaky, log=log)
        original = controller.tick

        def tick():
            step = original()
            if controller.looks >= 2:
                controller.stop()
            return step

        controller.tick = tick
        thread = threading.Thread(target=controller.run)
        thread.start()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual((controller.failures, controller.looks), (1, 2))
        self.assertIn("LookupError: a bug in a look", json.loads(log.getvalue().splitlines()[0])["error"])


class ServeTests(unittest.TestCase):
    def test_metrics_and_healthz_over_http(self):
        import io
        import threading
        import urllib.error
        import urllib.request
        from inference_autoscaling_bench.forecaster import Controller, Forecaster, serve
        controller = Controller("http://p:9090", Forecaster(), fetch=FakePrometheus({}), log=io.StringIO())
        server = serve(controller, 0, host="127.0.0.1")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_address[1]}"
            with urllib.request.urlopen(base + "/metrics", timeout=5) as response:
                self.assertIn("text/plain", response.headers["Content-Type"])
                self.assertIn(b"iab_forecast_looks_total 0", response.read())
            with urllib.request.urlopen(base + "/healthz", timeout=5) as response:
                self.assertEqual(response.read(), b"ok\n")
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(base + "/nothing", timeout=5)
            self.assertEqual(caught.exception.code, 404)
            caught.exception.close()
        finally:
            server.shutdown()
            server.server_close()


    def test_a_port_no_socket_has_is_refused_with_a_reason(self):
        # bind() raises OverflowError for these, which iab does not catch: --port 99999 was a traceback.
        import io
        from inference_autoscaling_bench import cli
        from inference_autoscaling_bench.forecaster import Controller, Forecaster, serve
        controller = Controller("http://p:9090", Forecaster(), fetch=FakePrometheus({}), log=io.StringIO())
        for port in (65536, 99999, -1):
            with self.subTest(port=port), self.assertRaisesRegex(ValueError, f"port must be between 0 and 65535, not {port}"):
                serve(controller, port, host="127.0.0.1")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(cli.main(["forecaster", "--port", "99999"]), 1)
        self.assertIn("iab: the port must be between 0 and 65535, not 99999", err.getvalue())


class NonFiniteTests(unittest.TestCase):
    def test_nan_and_inf_series_are_left_out(self):
        import json as _json
        from inference_autoscaling_bench.forecaster import query
        body = _json.dumps({"status": "success", "data": {"resultType": "vector", "result": [
            {"metric": {"pod": "a"}, "value": [0, "NaN"]}, {"metric": {"pod": "b"}, "value": [0, "+Inf"]},
            {"metric": {"pod": "c"}, "value": [0, "4"]}]}}).encode()
        self.assertEqual(query("http://p:9090", "x", fetch=lambda url: body), {"c": 4.0})

    def test_a_signal_with_a_nan_pod_still_sums_the_rest(self):
        from inference_autoscaling_bench.forecaster import look
        from inference_autoscaling_bench import forecaster as f
        answers = cluster_answers({"a": 1}, {"a": 1}, concurrency=(3,))
        answers[f.SIGNAL % ("concurrency", f.NAMESPACE)].append(({"pod": "nan-pod"}, "NaN"))
        self.assertEqual(look("http://p:9090", fetch=FakePrometheus(answers)).signals["concurrency"], 3.0)


class ProcessTests(unittest.TestCase):
    """The command as the pod runs it: a real process against a fake Prometheus on a local port, stopped by SIGTERM."""

    def test_it_serves_forecasts_and_stops_on_sigterm(self):
        import os
        import re
        import signal
        import subprocess
        import sys
        import threading
        import time as _time
        import urllib.request
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        prometheus_answers = FakePrometheus(cluster_answers({"a": 0}, {"a": 2}, concurrency=(2,)))

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = prometheus_answers(f"http://x{self.path}")
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        prometheus = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=prometheus.serve_forever, daemon=True).start()
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        process = subprocess.Popen(
            [sys.executable, "-m", "inference_autoscaling_bench", "forecaster", "--prometheus",
             f"http://127.0.0.1:{prometheus.server_address[1]}", "--period", "0.2", "--port", "0"],
            cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            banner = process.stderr.readline()
            port = int(re.search(r"port (\d+)", banner).group(1))
            deadline = _time.monotonic() + 10
            page = ""
            while _time.monotonic() < deadline and "iab_forecast_concurrency" not in page:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=5) as response:
                    page = response.read().decode()
                _time.sleep(0.1)
            self.assertIn("iab_forecast_concurrency", page)
            process.send_signal(signal.SIGTERM)
            out, err = process.communicate(timeout=10)
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
            prometheus.shutdown()
            prometheus.server_close()
        self.assertEqual(process.returncode, 0, err)
        steps = [line for line in out.splitlines() if line.startswith("{")]
        self.assertGreaterEqual(len(steps), 2)
