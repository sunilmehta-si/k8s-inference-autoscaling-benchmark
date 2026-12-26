import hashlib
import statistics
import unittest
from pathlib import Path

from inference_autoscaling_bench import workload

ROOT = Path(__file__).resolve().parent.parent


def spec(**changes):
    data = {
        "name": "t", "description": "d", "duration_s": 100, "schedule": [[0, 1], [100, 1]],
        "prompt_tokens": {"median": 100, "sigma": 0.5, "max": 1000},
        "output_tokens": {"median": 50, "sigma": 0.5, "max": 500}, "slo_ttft_s": 2,
    }
    data.update(changes)
    return data


class RateTests(unittest.TestCase):
    def test_the_rate_is_linear_between_points(self):
        w = workload.from_dict(spec(schedule=[[0, 2], [50, 10], [100, 10]]))
        self.assertEqual(w.rate_at(0), 2)
        self.assertEqual(w.rate_at(25), 6)
        self.assertEqual(w.rate_at(50), 10)
        self.assertEqual(w.rate_at(75), 10)
        self.assertEqual(w.rate_at(100), 10)

    def test_the_expected_requests_are_the_area_under_the_schedule(self):
        w = workload.from_dict(spec(schedule=[[0, 2], [50, 10], [100, 10]]))
        self.assertEqual(w.expected_requests, 50 * 6 + 50 * 10)
        self.assertEqual(w.peak_rate, 10)

    def test_bad_schedules_are_refused(self):
        for bad in ([[0, 1]], [[5, 1], [100, 1]], [[0, 1], [60, 1], [50, 1], [100, 1]], [[0, 1], [90, 1]],
                    [[0, -1], [100, 1]], [[0, 0], [100, 0]]):
            with self.subTest(schedule=bad), self.assertRaises(ValueError):
                workload.from_dict(spec(schedule=bad))


class ValidationTests(unittest.TestCase):
    def test_a_missing_field_is_named(self):
        data = spec()
        del data["slo_ttft_s"], data["description"]
        with self.assertRaisesRegex(ValueError, "needs description, slo_ttft_s"):
            workload.from_dict(data)
        with self.assertRaisesRegex(ValueError, "prompt_tokens needs sigma"):
            workload.from_dict(spec(prompt_tokens={"median": 100, "max": 1000}))

    def test_sizes_a_log_normal_cannot_draw_are_refused(self):
        for size in ({"median": 0, "sigma": 0.5, "max": 100}, {"median": 100, "sigma": -1, "max": 100},
                     {"median": 100, "sigma": 0.5, "max": 0}):
            with self.subTest(size=size), self.assertRaisesRegex(ValueError, "output_tokens needs a positive median"):
                workload.from_dict(spec(output_tokens=size))

    def test_an_objective_of_zero_is_refused(self):
        for slo in (0, -2):
            with self.subTest(slo=slo), self.assertRaisesRegex(ValueError, "must be positive"):
                workload.from_dict(spec(slo_ttft_s=slo))

    def test_nan_and_infinity_are_refused(self):
        nan, inf = float("nan"), float("inf")
        for changes in ({"schedule": [[0, nan], [100, 1]]}, {"schedule": [[0, 1], [100, inf]]}, {"slo_ttft_s": inf},
                        {"duration_s": inf, "schedule": [[0, 1], [inf, 1]]}, {"slo_ttft_s": nan},
                        {"prompt_tokens": {"median": inf, "sigma": 0.5, "max": 1000}},
                        {"output_tokens": {"median": 50, "sigma": nan, "max": 500}}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "must be finite"):
                workload.from_dict(spec(**changes))

    def test_a_field_of_the_wrong_type_is_refused_by_name_not_a_traceback(self):
        # Each of these raised TypeError or OverflowError, which iab does not catch: a traceback instead of a message.
        sizes = {"median": 100, "sigma": 0.5, "max": 1000}
        for changes, message in (
                ({"schedule": [0, 100]}, r"schedule is a list of \[second, requests per second\] pairs"),
                ({"schedule": None}, "schedule is a list of"),
                ({"schedule": [[0, 1, 2], [100, 1, 2]]}, "schedule is a list of"),
                ({"schedule": [[0, None], [100, 1]]}, "a schedule rate must be a number, not None"),
                ({"schedule": [[0, "fast"], [100, 1]]}, "a schedule rate must be a number, not 'fast'"),
                ({"duration_s": None}, "duration_s must be a number, not None"),
                ({"duration_s": [100]}, r"duration_s must be a number, not \[100\]"),
                ({"slo_ttft_s": None}, "slo_ttft_s must be a number, not None"),
                ({"slo_ttft_s": True}, "slo_ttft_s must be a number, not True"),
                ({"prompt_tokens": 300}, "prompt_tokens is an object with median, sigma and max, not 300"),
                ({"output_tokens": None}, "output_tokens is an object with median, sigma and max, not None"),
                ({"prompt_tokens": {**sizes, "max": None}}, "prompt_tokens max must be a number, not None"),
                ({"output_tokens": {**sizes, "median": [50]}}, r"output_tokens median must be a number, not \[50\]"),
                ({"prompt_tokens": {**sizes, "max": float("inf")}}, "must be finite"),
                ({"prompt_tokens": {**sizes, "max": float("nan")}}, "must be finite"),
                ({"duration_s": 10 ** 400, "schedule": [[0, 1], [10 ** 400, 1]]}, "must be finite")):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, message):
                workload.from_dict(spec(**changes))
        for whole in (3, None, "burst", [spec()]):
            with self.subTest(whole=whole), self.assertRaisesRegex(ValueError, "a workload is a JSON object"):
                workload.from_dict(whole)

    def test_a_name_that_is_not_text_is_refused(self):
        # The name goes into every report and into the chart, which escapes it as text: a list reached html.escape and
        # iab matrix ended in an AttributeError after it had written runs.json and README.md.
        for name in (["burst"], 7, None, True, {"en": "burst"}, "", "  "):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "name must be a string that is not empty"):
                workload.from_dict(spec(name=name))
        self.assertEqual(workload.from_dict(spec(name="ramp 30")).name, "ramp 30")

    def test_whole_numbers_and_decimals_are_both_numbers(self):
        w = workload.from_dict(spec(duration_s=100.0, schedule=[[0, 1], [100.0, 2.5]], slo_ttft_s=2))
        self.assertEqual((w.duration_s, w.peak_rate, w.slo_ttft_s, w.prompt_max), (100.0, 2.5, 2.0, 1000))

    def test_every_committed_workload_loads(self):
        for path in sorted((ROOT / "workloads").glob("*.json")):
            with self.subTest(path=path.name):
                workload.load(path)


class TraceTests(unittest.TestCase):
    def setUp(self):
        self.burst = workload.load(ROOT / "workloads/burst.json")

    def test_a_seed_gives_one_trace_and_another_seed_another(self):
        a = workload.generate(self.burst, 1)
        self.assertEqual(a, workload.generate(self.burst, 1))
        self.assertNotEqual(a, workload.generate(self.burst, 2))

    def test_the_smoke_trace_is_the_same_on_every_python_and_machine(self):
        # If this fails on one Python version only, the random stream changed there and every committed result with it.
        trace = workload.generate(workload.load(ROOT / "workloads/smoke.json"), 1)
        text = "\n".join(f"{r.index},{r.arrival!r},{r.prompt_tokens},{r.output_tokens}" for r in trace)
        self.assertEqual(len(trace), 183)
        self.assertEqual(hashlib.sha256(text.encode()).hexdigest(),
                         "5cf981d4c5b03f92ea29137fa6114fb99ec8a545c2ee11ea86dec9db4471f366")

    def test_arrivals_are_ordered_inside_the_duration_and_indexed_from_zero(self):
        trace = workload.generate(self.burst, 3)
        self.assertEqual([r.index for r in trace], list(range(len(trace))))
        arrivals = [r.arrival for r in trace]
        self.assertEqual(arrivals, sorted(arrivals))
        self.assertTrue(0 < arrivals[0] and arrivals[-1] < self.burst.duration_s)

    def test_sizes_respect_their_caps_and_floor(self):
        for r in workload.generate(self.burst, 4):
            self.assertTrue(1 <= r.prompt_tokens <= self.burst.prompt_max)
            self.assertTrue(1 <= r.output_tokens <= self.burst.output_max)

    def test_a_spread_too_wide_for_a_float_still_draws_sizes_inside_the_cap(self):
        # exp() of a draw far out in a wide log-normal is past the largest float: an OverflowError, which iab does not
        # catch, from a file the checks accept. A size past any float is past the cap, so it is the cap.
        wide = workload.from_dict(spec(prompt_tokens={"median": 100, "sigma": 400, "max": 1000},
                                       output_tokens={"median": 1e300, "sigma": 30, "max": 500}))
        trace = workload.generate(wide, 1)
        self.assertGreater(len(trace), 50)
        self.assertTrue(all(1 <= r.prompt_tokens <= 1000 for r in trace))
        self.assertGreater(sum(r.prompt_tokens == 1000 for r in trace), 40)   # so wide that half the draws are past the cap
        self.assertEqual({r.output_tokens for r in trace}, {500})

    def test_the_count_follows_the_schedule_and_the_load_follows_the_spike(self):
        counts = [len(workload.generate(self.burst, s)) for s in range(1, 9)]
        self.assertAlmostEqual(statistics.mean(counts), self.burst.expected_requests, delta=self.burst.expected_requests * 0.03)
        trace = workload.generate(self.burst, 1)
        quiet = sum(1 for r in trace if 700 <= r.arrival < 1100) / 400
        spike = sum(1 for r in trace if 1208 <= r.arrival < 1222) / 14
        self.assertGreater(spike, quiet * 8)


if __name__ == "__main__":
    unittest.main()
