import json
import subprocess
import time
import unittest

from inference_autoscaling_bench import cluster
from inference_autoscaling_bench.client import Result
from inference_autoscaling_bench.metrics import summarize
from inference_autoscaling_bench.workload import Request
from tests.helpers import tiny_workload


def pod(ready=True, terminating=False, phase="Running"):
    meta = {"deletionTimestamp": "2026-11-04T00:00:00Z"} if terminating else {}
    return {"metadata": meta, "status": {"phase": phase, "conditions": [{"type": "Ready", "status": "True" if ready else "False"}]}}


class FakeKubectl:
    """Answers the few kubectl calls the cluster module makes, from a mutable state."""

    def __init__(self, context="kind-iab", pods=(), replicas=2, running=3.0, waiting=1.0, prometheus_down=False):
        self.context, self.pods, self.replicas = context, list(pods), replicas
        self.running, self.waiting, self.prometheus_down = running, waiting, prometheus_down
        self.calls = []

    def __call__(self, args, input=None):
        self.calls.append((list(args), input))
        if args[:2] == ["config", "current-context"]:
            return self.context + "\n"
        if "pods" in args and "-o" in args:
            return json.dumps({"items": self.pods})
        if "deployment" in args:
            return str(self.replicas)
        if args[0] == "get" and args[1] == "--raw":
            if self.prometheus_down:
                raise RuntimeError("kubectl get --raw failed: unavailable")
            value = self.running if "running" in args[2] else self.waiting
            return json.dumps({"data": {"result": [{"value": [0, str(value)]}]}})
        return ""


class GuardTests(unittest.TestCase):
    def test_only_the_benchmarks_context_is_accepted(self):
        cluster.require_context(FakeKubectl("kind-iab"))
        for context in ("gke_proj_zone_prod", "kind-irb", "docker-desktop", ""):
            with self.subTest(context=context), self.assertRaisesRegex(RuntimeError, "refusing to run"):
                cluster.require_context(FakeKubectl(context))

    def test_a_kubectl_that_fails_is_a_refusal(self):
        def broken(args, input=None):
            raise RuntimeError("no kubeconfig")
        with self.assertRaisesRegex(RuntimeError, "refusing to run"):
            cluster.require_context(broken)


class KubectlTests(unittest.TestCase):
    def test_a_kubectl_that_hangs_is_a_failed_call_like_any_other(self):
        # subprocess's TimeoutExpired is neither a RuntimeError nor an OSError: it went past everything that handles a
        # kubectl that failed.
        from unittest import mock
        hang = mock.Mock(side_effect=subprocess.TimeoutExpired(["kubectl"], 120))
        with mock.patch.object(cluster.subprocess, "run", hang):
            with self.assertRaisesRegex(RuntimeError, "kubectl -n iab get job did not answer within 120 s"):
                cluster.kubectl(["-n", "iab", "get", "job", "client"])
            self.assertIsNone(cluster.prometheus_value(cluster.kubectl, "sum(x)"))   # unknown, with the pods still counted
            with self.assertRaisesRegex(RuntimeError, "refusing to run"):
                cluster.require_context(cluster.kubectl)


class CountTests(unittest.TestCase):
    def test_pods_are_ready_pending_or_terminating(self):
        pods = {"items": [pod(), pod(), pod(ready=False), pod(terminating=True), pod(ready=False, terminating=True)]}
        self.assertEqual(cluster.count_pods(pods), (2, 1, 2))

    def test_finished_pods_are_not_counted(self):
        self.assertEqual(cluster.count_pods({"items": [pod(phase="Succeeded"), pod(phase="Failed"), pod()]}), (1, 0, 0))

    def test_no_pods_is_zeros(self):
        self.assertEqual(cluster.count_pods({}), (0, 0, 0))


class SampleTests(unittest.TestCase):
    def test_a_sample_reads_pods_the_deployment_and_prometheus(self):
        fake = FakeKubectl(pods=[pod(), pod(ready=False)], replicas=3, running=5.0, waiting=2.0)
        s = cluster.take_sample(fake, now=lambda: 100.0)
        self.assertEqual((s.t, s.ready, s.pending, s.terminating, s.desired, s.running, s.waiting), (100.0, 1, 1, 0, 3, 5.0, 2.0))

    def test_prometheus_being_down_leaves_the_queue_unknown_but_the_pods_known(self):
        s = cluster.take_sample(FakeKubectl(pods=[pod()], prometheus_down=True))
        self.assertEqual((s.ready, s.running, s.waiting), (1, None, None))

    def test_a_value_that_is_no_count_is_unknown(self):
        # Prometheus writes NaN and Inf as values. NaN went into the samples and ended the run where its timeline is
        # built, after the last request: "cannot convert float NaN to integer".
        for value in (float("nan"), float("inf")):
            with self.subTest(value=value):
                s = cluster.take_sample(FakeKubectl(pods=[pod()], running=value, waiting=2.0))
                self.assertEqual((s.ready, s.running, s.waiting), (1, None, 2.0))

    def test_an_empty_prometheus_result_is_zero(self):
        fake = FakeKubectl()
        fake.__class__ = type("Empty", (FakeKubectl,), {"__call__": lambda self, args, input=None:
                              json.dumps({"data": {"result": []}}) if args[:2] == ["get", "--raw"] else FakeKubectl.__call__(self, args, input)})
        self.assertEqual(cluster.prometheus_value(fake, "sum(x)"), 0.0)


class CollectorTests(unittest.TestCase):
    def test_it_samples_until_stopped(self):
        collector = cluster.Collector(FakeKubectl(pods=[pod()]), period_s=0.05).start()
        time.sleep(0.4)
        samples = collector.stop()
        self.assertGreaterEqual(len(samples), 3)
        self.assertEqual(collector.failures, 0)

    def test_a_failing_sample_is_counted_and_the_loop_goes_on(self):
        fake = FakeKubectl(pods=[pod()])
        original = fake.__call__
        state = {"n": 0}

        def flaky(args, input=None):
            state["n"] += 1
            if state["n"] == 1:
                raise RuntimeError("kubectl get failed")
            return original(args, input)
        collector = cluster.Collector(flaky, period_s=0.05).start()
        time.sleep(0.4)
        samples = collector.stop()
        self.assertEqual(collector.failures, 1)
        self.assertGreaterEqual(len(samples), 2)


    def test_the_loop_outlives_a_sample_that_fails_in_a_way_nobody_listed(self):
        # kubectl that cannot be started is an OSError, and a Prometheus answer of another shape a TypeError: neither was
        # in the list, so the thread ended there and the last count it had was held to the end of the run as its cost.
        fake = FakeKubectl(pods=[pod()])
        original = fake.__call__
        state = {"n": 0}

        def flaky(args, input=None):
            state["n"] += 1
            if state["n"] == 1:
                raise BlockingIOError(11, "Resource temporarily unavailable")
            if state["n"] < 6 and args[:2] == ["get", "--raw"]:
                return "null"
            return original(args, input)
        collector = cluster.Collector(flaky, period_s=0.05).start()
        time.sleep(0.5)
        samples = collector.stop()
        self.assertEqual(collector.failures, 1)
        self.assertGreaterEqual(len(samples), 3)
        # the answer of another shape leaves the queue unknown and the pods known, as Prometheus being down does
        self.assertEqual((samples[0].ready, samples[0].running, samples[0].waiting), (1, None, None))
        self.assertEqual(samples[-1].running, 3.0)

    def test_reading_the_hpa_outlives_an_answer_of_another_shape(self):
        fake = FakeKubectl(pods=[pod()])
        original = fake.__call__

        def odd(args, input=None):
            return json.dumps({"status": {"currentMetrics": [None]}}) if "hpa" in args else original(args, input)
        collector = cluster.Collector(odd, period_s=0.05, hpa=True).start()
        time.sleep(0.3)
        samples = collector.stop()
        self.assertGreaterEqual(len(samples), 3)
        self.assertEqual((collector.failures, collector.hpa_samples), (0, []))


def ok(index, ttft, e2e=None, arrival=0.0):
    return Result(index, arrival, 0.0, 100, 10, 200, ttft, e2e if e2e is not None else ttft + 1, 10, 100, 10)


def failed(index, arrival=0.0):
    return Result(index, arrival, 0.0, 100, 10, 0, None, 3.0, 0, error="timeout")


def sample(t, ready, pending=0, terminating=0, desired=None, waiting=0.0):
    return cluster.Sample(t, ready, pending, terminating, ready + pending if desired is None else desired, 0.0, waiting)


class BuildRunTests(unittest.TestCase):
    def setUp(self):
        self.w = tiny_workload(duration=60, slo=2.0)
        self.trace = [Request(0, 5.0, 100, 10), Request(1, 6.0, 100, 10), Request(2, 7.0, 100, 10)]

    def build(self, results, samples, start=1000.0):
        return cluster.build_run("p", self.w, self.trace, results, samples, start)

    def test_results_from_another_trace_are_refused(self):
        samples = [sample(1000, 2), sample(1060, 2)]
        for results, reason in (([ok(0, 0.1), ok(1, 0.1)], "2 results for a trace of 3"),
                                ([ok(0, 0.1), ok(2, 0.1), ok(1, 0.1)], "result 1 is for request 2"),
                                ([ok(0, 0.1), ok(1, 0.1), Result(2, 7.0, 0.0, 999, 10, 200, 0.1, 1.0, 10)],
                                 "request 2 asked for 999 prompt and 10 output tokens, the trace has 100 and 10")):
            with self.subTest(reason=reason), self.assertRaisesRegex(RuntimeError, reason):
                self.build(results, samples)

    def test_a_failed_request_misses_the_objective_and_stays_in_the_totals(self):
        run = self.build([ok(0, 0.5), ok(1, 1.5), failed(2)], [sample(1000, 2), sample(1030, 2), sample(1060, 2)])
        s = summarize(run, self.w)
        self.assertEqual(s["requests"], 3)
        self.assertAlmostEqual(s["goodput"], 2 / 3)
        self.assertEqual(run.ttft[2], cluster.FAILED_LATENCY_S)

    def test_cost_is_pods_that_exist_integrated_over_the_workloads_duration(self):
        # 2 pods for 30 s, then 5 (3 of them starting) for 30 s, sampled at the start, the middle and the end.
        run = self.build([ok(0, 0.1), ok(1, 0.1), ok(2, 0.1)],
                         [sample(1000, 2), sample(1030, 2, pending=3), sample(1060, 5)])
        self.assertAlmostEqual(run.replica_seconds, 2 * 30 + 5 * 30)

    def test_terminating_pods_still_cost_until_they_are_gone(self):
        run = self.build([ok(i, 0.1) for i in range(3)], [sample(1000, 4), sample(1030, 2, terminating=2), sample(1060, 2)])
        self.assertAlmostEqual(run.replica_seconds, 4 * 30 + 4 * 30)

    def test_the_last_sample_holds_to_the_end_of_the_workload(self):
        run = self.build([ok(i, 0.1) for i in range(3)], [sample(1000, 3), sample(1020, 3)])
        self.assertAlmostEqual(run.replica_seconds, 3 * 60)

    def test_the_first_sample_holds_back_to_the_start_of_the_workload(self):
        # The samples before it failed: 3 pods seen first at 20 s cost nothing for the 20 s before.
        run = self.build([ok(i, 0.1) for i in range(3)], [sample(1020, 3), sample(1060, 3)])
        self.assertAlmostEqual(run.replica_seconds, 3 * 60)

    def test_a_run_nobody_sampled_is_refused_not_free(self):
        # Every sample failed, or the first that worked was after the end: the run cost 0 replica-seconds with a peak of
        # 0 pods, and beat every other run on cost.
        for samples in ([], [sample(1075, 4)]):
            with self.subTest(samples=len(samples)), self.assertRaisesRegex(RuntimeError, "no sample of the pods"):
                self.build([ok(i, 0.1) for i in range(3)], samples)

    def test_samples_after_the_workload_ends_do_not_add_cost(self):
        run = self.build([ok(i, 0.1) for i in range(3)], [sample(1000, 3), sample(1060, 3), sample(1090, 20)])
        self.assertAlmostEqual(run.replica_seconds, 3 * 60)

    def test_events_are_the_changes_in_the_desired_count_and_peak_counts_every_pod(self):
        run = self.build([ok(i, 0.1) for i in range(3)], [sample(1000, 2), sample(1015, 2, desired=6), sample(1045, 6), sample(1050, 6, desired=4)])
        self.assertEqual(run.events, [(15.0, 4), (50.0, -2)])
        self.assertEqual(run.peak_replicas, 6)

    def test_the_peak_and_the_queue_are_over_the_workload_like_the_cost(self):
        # An earlier run's pods still terminating before the start, and pods the HPA adds while the last requests drain
        # after the end, are outside the span the simulation scales in.
        run = self.build([ok(i, 0.1) for i in range(3)],
                         [sample(990, 2, terminating=9, waiting=40), sample(995, 3, waiting=5), sample(1030, 4, waiting=7),
                          sample(1059, 5), sample(1075, 12, waiting=60)])
        self.assertEqual((run.peak_replicas, run.max_queue), (5, 7))
        self.assertAlmostEqual(run.replica_seconds, 3 * 30 + 4 * 29 + 5 * 1)

    def test_the_count_in_force_at_the_start_counts(self):
        run = self.build([ok(i, 0.1) for i in range(3)], [sample(995, 6, waiting=9), sample(1030, 2), sample(1060, 2)])
        self.assertEqual((run.peak_replicas, run.max_queue), (6, 9))

    def test_the_queue_comes_from_the_waiting_samples(self):
        run = self.build([ok(i, 0.1) for i in range(3)], [sample(1000, 2, waiting=10), sample(1020, 2, waiting=250), sample(1040, 2, waiting=3)])
        self.assertEqual(run.max_queue, 250)
        self.assertEqual([row[4] for row in run.timeline], [10, 250, 3])

    def test_a_queue_nobody_could_read_is_not_an_empty_one(self):
        # Prometheus did not answer for one sample in the middle of a burst: the timeline had the queue at 0 there.
        unread = cluster.Sample(1020, 2, 0, 0, 2, None, None)
        run = self.build([ok(i, 0.1) for i in range(3)], [sample(1000, 2, waiting=250), unread, sample(1040, 2, waiting=260)])
        self.assertEqual([row[3:] for row in run.timeline], [(0, 250), (None, None), (0, 260)])
        self.assertEqual(run.max_queue, 260)

    def test_it_summarises_with_the_same_function_as_the_simulation(self):
        run = self.build([ok(0, 0.2), ok(1, 3.0), ok(2, 0.4)], [sample(1000, 2), sample(1060, 2)])
        s = summarize(run, self.w)
        self.assertEqual(set(s), {"requests", "ttft_p50_ms", "ttft_p95_ms", "ttft_p99_ms", "latency_p95_s", "goodput",
                                  "unhealthy_s", "replica_seconds", "mean_replicas", "peak_replicas", "max_queue",
                                  "scale_ups", "scale_downs", "flaps", "replica_seconds_per_good_request"})
        self.assertAlmostEqual(s["ttft_p50_ms"], 400)
        self.assertEqual(s["mean_replicas"], 2.0)


class JobTests(unittest.TestCase):
    def runner_for(self, states):
        states = list(states)

        def runner(args, input=None):
            return json.dumps({"status": states.pop(0) if len(states) > 1 else states[0]})
        return runner

    def test_the_job_state_is_read_from_its_status(self):
        self.assertEqual(cluster.job_state(self.runner_for([{"succeeded": 1}])), "succeeded")
        self.assertEqual(cluster.job_state(self.runner_for([{"failed": 1}])), "failed")
        self.assertEqual(cluster.job_state(self.runner_for([{"active": 1}])), "running")

    def test_waiting_returns_when_the_job_finishes(self):
        runner = self.runner_for([{"active": 1}, {"active": 1}, {"succeeded": 1}])
        self.assertEqual(cluster.wait_for_job(runner, 100, sleep=lambda s: None), "succeeded")

    def test_waiting_gives_up_at_the_deadline(self):
        clock = iter([0.0, 5.0, 11.0, 20.0, 30.0])
        with self.assertRaisesRegex(RuntimeError, "did not finish"):
            cluster.wait_for_job(self.runner_for([{"active": 1}]), 10, sleep=lambda s: None, clock=lambda: next(clock))


    def test_waiting_outlives_a_call_that_fails(self):
        # One kubectl call in the two hundred of a half-hour run that failed, or got no answer, ended the run.
        answers = [RuntimeError("kubectl get failed: etcdserver: request timed out"), {"active": 1},
                   BlockingIOError(11, "Resource temporarily unavailable"), "", {"succeeded": 1}]

        def runner(args, input=None):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer if isinstance(answer, str) else json.dumps({"status": answer})
        self.assertEqual(cluster.wait_for_job(runner, 1000, sleep=lambda s: None), "succeeded")
        self.assertEqual(answers, [])

    def test_waiting_gives_up_on_a_cluster_that_does_not_come_back(self):
        calls = []

        def gone(args, input=None):
            calls.append(args)
            raise RuntimeError("kubectl get failed: connection refused")
        with self.assertRaisesRegex(RuntimeError, "connection refused"):
            cluster.wait_for_job(gone, 10_000, sleep=lambda s: None)
        self.assertEqual(len(calls), cluster.FAILED_POLLS)


class ClientOutputTests(unittest.TestCase):
    def test_the_last_json_line_is_the_result(self):
        r = ok(0, 0.5).to_dict()
        log = "replaying 1 requests\n" + json.dumps({"start_epoch": 1234.5, "results": [r]}) + "\n"
        start, results = cluster.parse_client_output(log)
        self.assertEqual(start, 1234.5)
        self.assertEqual(results[0].ttft_s, 0.5)

    def test_no_result_is_an_error(self):
        with self.assertRaisesRegex(RuntimeError, "no results"):
            cluster.parse_client_output("replaying\nboom\n")


class ForecasterLogTests(unittest.TestCase):
    def test_steps_are_placed_on_the_runs_clock_and_failures_counted(self):
        log = "\n".join([
            "forecasting the arrival rate 45 s ahead every 15 s",
            json.dumps({"t": 0.0, "rate": None, "rate_ahead": None, "values": {"concurrency": 0.0}, "epoch": 990.0}),
            json.dumps({"t": 15.0, "epoch": 1005.0, "error": "Prometheus did not answer"}),
            json.dumps({"t": 30.0, "rate": 5.0, "rate_ahead": 6.5, "values": {"concurrency": 13.0, "queue": 1.3},
                        "epoch": 1020.04}),
            "{not json",
        ])
        rows, failures = cluster.parse_forecaster_log(log, 1000.0, "concurrency")
        self.assertEqual(rows, [[-10.0, None, None, 0.0], [20.0, 5.0, 6.5, 13.0]])
        self.assertEqual(failures, 1)

    def test_the_value_is_the_runs_signal(self):
        log = json.dumps({"t": 30.0, "rate": 5.0, "rate_ahead": 6.5, "values": {"concurrency": 13.0, "queue": 1.3},
                          "epoch": 1000.0})
        self.assertEqual(cluster.parse_forecaster_log(log, 1000.0, "queue")[0], [[0.0, 5.0, 6.5, 1.3]])


class ScriptedCluster(FakeKubectl):
    """A whole run's kubectl: the client job succeeds at once and prints a result for every request of the trace."""

    def __init__(self, trace, start_epoch, forecaster_log=""):
        super().__init__(pods=[pod(), pod()])
        self.trace, self.start_epoch, self.forecaster_log = trace, start_epoch, forecaster_log

    def __call__(self, args, input=None):
        if args[:3] == ["-n", "iab", "get"] and args[3] == "job":
            self.calls.append((list(args), input))
            return json.dumps({"status": {"succeeded": 1}})
        if "logs" in args and "job/client" in args:
            self.calls.append((list(args), input))
            results = [Result(r.index, r.arrival, 0.0, r.prompt_tokens, r.output_tokens, 200, 0.5, 1.5,
                              r.output_tokens, r.prompt_tokens, r.output_tokens).to_dict() for r in self.trace]
            return "replaying\n" + json.dumps({"start_epoch": self.start_epoch, "results": results}) + "\n"
        if args[:4] == ["-n", "iab", "get", "hpa"]:
            self.calls.append((list(args), input))
            return json.dumps({"status": {"currentMetrics": [
                {"type": "Pods", "pods": {"metric": {"name": "concurrency"}, "current": {"averageValue": "5"}}},
                {"type": "External", "external": {"metric": {"name": "forecast_concurrency"},
                                                  "current": {"averageValue": "6500m"}}}]}})
        if "logs" in args and "deployment/forecaster" in args:
            self.calls.append((list(args), input))
            return self.forecaster_log
        if "create" in args and "configmap" in args:
            self.calls.append((list(args), input))
            return "apiVersion: v1\nkind: ConfigMap\n"
        return super().__call__(args, input)


class RunOnClusterTests(unittest.TestCase):
    def run_policy(self, text, forecaster_log=""):
        import tempfile
        from pathlib import Path
        from inference_autoscaling_bench.spec import parse
        from inference_autoscaling_bench.workload import generate
        w = tiny_workload(duration=20)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "w.json"
            path.write_text("{}")
            runner = ScriptedCluster(generate(w, 1), time.time(), forecaster_log)
            document = cluster.run_on_cluster(parse(text), w, 1, path, runner=runner, period_s=0.05)
        return document, runner

    def test_a_predict_run_records_what_the_forecaster_published(self):
        start = time.time()
        log = json.dumps({"t": 15.0, "rate": 1.0, "rate_ahead": 1.2, "values": {"concurrency": 3.6}, "epoch": start + 5})
        document, runner = self.run_policy("predict-concurrency", log)
        self.assertEqual(document["forecasts"]["columns"], ["t", "rate", "rate_ahead", "value"])
        self.assertEqual(len(document["forecasts"]["rows"]), 1)
        self.assertEqual(document["forecasts"]["rows"][0][1:], [1.0, 1.2, 3.6])
        self.assertEqual(document["forecasts"]["failures"], 0)
        self.assertEqual(document["config"]["horizon_s"], document["config"]["startup_s"])
        self.assertIn(["-n", "iab", "logs", "deployment/forecaster", "--tail=-1"], [c[0] for c in runner.calls])
        hpa = document["hpa_metrics"]
        self.assertEqual(hpa["columns"], ["t", "concurrency", "forecast_concurrency"])
        self.assertGreaterEqual(len(hpa["rows"]), 1)
        self.assertEqual(hpa["rows"][0][1:], [5.0, 6.5])

    def test_a_setting_exported_empty_is_the_default_as_in_the_scripts(self):
        # The scripts read ${STARTUP_S:-45}: set but empty is 45. The runner read float("") after the client had replayed
        # the whole trace, and the run was lost to "could not convert string to float".
        from unittest import mock
        empty = {"STARTUP_S": "", "MIN_REPLICAS": "", "MAX_REPLICAS": "", "DOWN_WINDOW_S": "", "HORIZON_S": ""}
        with mock.patch.dict("os.environ", empty):
            document, _ = self.run_policy("predict-concurrency")
        self.assertEqual(document["config"], {"startup_s": 45.0, "min_replicas": 2, "max_replicas": 32, "down_window_s": 300.0,
                                              "workload": document["config"]["workload"], "horizon_s": 45.0})
        with mock.patch.dict("os.environ", {"STARTUP_S": "20", "HORIZON_S": ""}):
            self.assertEqual(self.run_policy("predict-concurrency")[0]["config"]["horizon_s"], 20.0)

    def test_a_setting_that_is_not_a_number_is_refused_before_the_client_starts(self):
        from unittest import mock
        from inference_autoscaling_bench.spec import parse
        runner = ScriptedCluster([], time.time())
        with mock.patch.dict("os.environ", {"DOWN_WINDOW_S": "5m"}), \
                self.assertRaisesRegex(ValueError, "DOWN_WINDOW_S must be a number, not '5m'"):
            cluster.run_on_cluster(parse("hpa-concurrency"), tiny_workload(duration=20), 1, "w.json", runner=runner)
        self.assertFalse(any("apply" in call[0] or "delete" in call[0] for call in runner.calls))   # nothing was started

    def test_a_client_that_failed_is_reported_even_when_its_log_is_gone(self):
        # A job past its deadline has its pod deleted, and the log with it: the run ended on kubectl's "timed out waiting
        # for the condition", with nothing to say that the client had failed.
        from inference_autoscaling_bench.spec import parse

        class PastItsDeadline(ScriptedCluster):
            log = None

            def __call__(self, args, input=None):
                if args[:4] == ["-n", "iab", "get", "job"]:
                    return json.dumps({"status": {"failed": 1}})
                if "logs" in args:
                    if self.log is None:
                        raise RuntimeError("kubectl -n iab logs job/client failed: timed out waiting for the condition")
                    return self.log
                return super().__call__(args, input)
        runner = PastItsDeadline([], time.time())
        with self.assertRaisesRegex(RuntimeError, "the load client failed:\n.*timed out waiting for the condition"):
            cluster.run_on_cluster(parse("hpa-concurrency"), tiny_workload(duration=20), 1, "w.json", runner=runner, period_s=0.05)
        runner.log = "replaying\nMemoryError\n"
        with self.assertRaisesRegex(RuntimeError, "the load client failed:\nreplaying\nMemoryError"):
            cluster.run_on_cluster(parse("hpa-concurrency"), tiny_workload(duration=20), 1, "w.json", runner=runner, period_s=0.05)

    def test_any_other_run_does_not_ask_for_a_forecaster(self):
        document, runner = self.run_policy("hpa-concurrency")
        self.assertNotIn("forecasts", document)
        self.assertNotIn("horizon_s", document["config"])
        self.assertFalse(any("deployment/forecaster" in c[0] for c in runner.calls))
        self.assertNotIn("hpa_metrics", document)
        self.assertFalse(any(c[0][:4] == ["-n", "iab", "get", "hpa"] for c in runner.calls))
        self.assertEqual(document["summary"]["policy"], "hpa-concurrency")


class ClientSummaryTests(unittest.TestCase):
    def test_the_lateness_p95_is_the_interpolated_percentile_not_the_slowest_request(self):
        results = [Result(i, float(i), float(i), 100, 10, 200, 0.1, 1.0, 10, 100, 10) for i in range(20)]
        self.assertAlmostEqual(cluster.client_summary(results)["lateness_p95_s"], 18.05)   # 19 was the slowest of 20

    def test_tokens_requested_and_counted_are_both_over_the_answered_requests(self):
        results = [Result(0, 0.0, 0.0, 100, 10, 200, 0.1, 1.0, 10, 104, 10), failed(1)]
        summary = cluster.client_summary(results)
        self.assertEqual((summary["prompt_tokens_requested"], summary["prompt_tokens_counted"]), (100, 104))
        self.assertEqual((summary["output_tokens_requested"], summary["output_tokens_counted"]), (10, 10))

    def test_no_results_have_no_lateness(self):
        self.assertEqual(cluster.client_summary([])["lateness_p95_s"], 0.0)


if __name__ == "__main__":
    unittest.main()


class HpaMetricsTests(unittest.TestCase):
    def test_quantities(self):
        self.assertEqual(cluster.quantity("6"), 6.0)
        self.assertAlmostEqual(cluster.quantity("600m"), 0.6)
        self.assertAlmostEqual(cluster.quantity("1500u"), 0.0015)
        self.assertEqual(cluster.quantity("2k"), 2000.0)
        self.assertAlmostEqual(cluster.quantity("7.25"), 7.25)

    def test_each_metric_by_name(self):
        status = {"status": {"currentMetrics": [
            {"type": "Pods", "pods": {"metric": {"name": "concurrency"}, "current": {"averageValue": "5200m"}}},
            {"type": "External", "external": {"metric": {"name": "forecast_concurrency"},
                                              "current": {"averageValue": "7100m"}}},
        ]}}
        read = cluster.hpa_metrics(lambda args, input=None: json.dumps(status))
        self.assertAlmostEqual(read["concurrency"], 5.2)
        self.assertAlmostEqual(read["forecast_concurrency"], 7.1)

    def test_nothing_read_yet_is_empty(self):
        self.assertEqual(cluster.hpa_metrics(lambda args, input=None: json.dumps({"status": {}})), {})
        self.assertEqual(cluster.hpa_metrics(lambda args, input=None: json.dumps(
            {"status": {"currentMetrics": [{"type": "External", "external": {"metric": {"name": "x"}, "current": {}}}]}})), {})
