import json
import re
import tempfile
import unittest
from pathlib import Path

from inference_autoscaling_bench import cli, compare, experiment, report, results, spec, workload
from inference_autoscaling_bench.policies import Bounds

ROOT = Path(__file__).resolve().parent.parent
SMOKE = workload.load(ROOT / "workloads/smoke.json")


def cluster_run(policy="hpa-concurrency", seed=1, startup=20.0, **summary):
    base = {"requests": 183, "ttft_p50_ms": 120.0, "ttft_p95_ms": 1300.0, "ttft_p99_ms": 1800.0, "latency_p95_s": 4.0, "goodput": 0.99,
            "unhealthy_s": 0.0, "replica_seconds": 120.0, "mean_replicas": 2.0, "peak_replicas": 2, "max_queue": 1,
            "scale_ups": 0, "scale_downs": 0, "flaps": 0, "replica_seconds_per_good_request": 0.66,
            "policy": policy, "seed": seed, "source": "cluster"}
    base.update(summary)
    return {"summary": base, "config": {"startup_s": startup, "min_replicas": 2, "max_replicas": 32, "down_window_s": 300.0,
                                        "workload": "smoke"},
            "client": {"requests": 183, "answered": 183, "failed": 0}, "events": [], "timeline": [], "sampling": {}}


class SimulateLikeTests(unittest.TestCase):
    def test_the_simulation_gets_the_clusters_policy_seed_and_settings(self):
        run = cluster_run(startup=20.0, seed=2)
        got = compare.simulate_like(run, SMOKE)
        rows, _ = experiment.run_matrix(SMOKE, [spec.parse("hpa-concurrency:startup=20,down=300")], [2], Bounds(2, 32))
        self.assertEqual(got, {k: v for k, v in rows[0].items() if k not in ("policy", "seed")})

    def test_a_different_startup_changes_the_simulation(self):
        burst = workload.load(ROOT / "workloads/burst.json")   # the smoke workload is too short for startup to matter
        a = compare.simulate_like(cluster_run(startup=5.0), burst)
        b = compare.simulate_like(cluster_run(startup=120.0), burst)
        self.assertLess(a["ttft_p95_ms"], b["ttft_p95_ms"])

    def test_a_keda_run_is_simulated_with_its_window_and_the_external_metric(self):
        run = cluster_run(policy="keda-concurrency", seed=2)
        run["config"]["down_window_s"] = 60.0
        got = compare.simulate_like(run, SMOKE)
        rows, _ = experiment.run_matrix(SMOKE, [spec.parse("keda-concurrency:startup=20,down=60")], [2], Bounds(2, 32))
        self.assertEqual(got, {k: v for k, v in rows[0].items() if k not in ("policy", "seed")})

    def test_only_an_autoscaler_has_a_scale_down_window(self):
        self.assertEqual([compare.autoscaled(p) for p in ("hpa-queue", "keda-queue", "external-queue", "static-24")],
                         [True, True, True, False])

    def test_a_static_pool_is_simulated_without_a_scale_down_window(self):
        got = compare.simulate_like(cluster_run(policy="static-4"), SMOKE)
        self.assertEqual((got["peak_replicas"], got["scale_ups"]), (4, 0))


class BuildTests(unittest.TestCase):
    def test_rows_are_ordered_by_policy_then_seed_and_carry_both_sides(self):
        runs = [cluster_run(seed=2), cluster_run(policy="hpa-queue", seed=1), cluster_run(seed=1)]
        doc = compare.build("T", SMOKE, runs)
        self.assertEqual([(r["policy"], r["seed"]) for r in doc["rows"]], [("hpa-concurrency", 1), ("hpa-concurrency", 2), ("hpa-queue", 1)])
        for row in doc["rows"]:
            self.assertIn("goodput", row["cluster"])
            self.assertIn("goodput", row["simulation"])
            self.assertIn("goodput", row["simulation_pods"])
            self.assertIn("goodput", row["simulation_lag"])
            self.assertNotIn("source", row["cluster"])

    def test_the_markdown_states_the_setup_and_the_difference(self):
        text = compare.markdown(compare.build("Cluster vs model", SMOKE, [cluster_run(seed=1), cluster_run(seed=2, goodput=0.97)]))
        self.assertIn("## Cluster vs model", text)
        self.assertIn("### `hpa-concurrency`", text)
        self.assertIn("2 seeds (1, 2)", text)
        self.assertIn("Pods start in 20 s, scale-down window 300 s", text)
        self.assertIn("| Metric | Cluster | One shared queue | Queue per pod | Queue per pod, lag | Queue per pod, scraped "
                      "| Cluster minus one queue | Cluster minus queue per pod | Cluster minus queue per pod, lag "
                      "| Cluster minus queue per pod, scraped |", text)
        self.assertIn("Requests the cluster did not answer: 0 of 366.", text)
        self.assertIn("### Run by run", text)

    def test_one_seed_reads_as_singular(self):
        self.assertIn("1 seed (1)", compare.markdown(compare.build("T", SMOKE, [cluster_run()])))

    def test_goodput_differences_are_in_points_and_signed(self):
        text = compare.markdown(compare.build("T", SMOKE, [cluster_run(goodput=0.5)]))
        line = next(l for l in text.splitlines() if l.startswith("| Goodput"))
        self.assertRegex(line, r"\| -\d+\.\d points \|$")


    def test_a_difference_that_rounds_to_nothing_has_no_sign(self):
        count = lambda v: f"{v:,.0f}"
        self.assertEqual(compare._diff([0.5], [0.5004], "goodput", None), "0.0 points")
        self.assertEqual(compare._diff([0.5004], [0.5], "goodput", None), "0.0 points")
        self.assertEqual(compare._diff([1000.2], [1000.6], "ttft_p95_ms", count), "0")
        self.assertEqual(compare._diff([0.5006], [0.5], "goodput", None), "+0.1 points")
        self.assertEqual(compare._diff([998.0], [1000.0], "ttft_p95_ms", count), "-2")
        self.assertEqual(compare._diff([12001.0], [10000.0], "ttft_p95_ms", count), "+2,001")


    def test_runs_of_another_workload_are_refused(self):
        run = cluster_run()
        run["config"]["workload"] = "ramp-300"
        with self.assertRaisesRegex(ValueError, "cluster runs of ramp-300 cannot be compared on smoke"):
            compare.build("T", SMOKE, [cluster_run(seed=2), run])

    def test_runs_of_other_settings_are_refused_where_the_report_says_they_are_the_same(self):
        # The report wrote one startup, the first seed's, over the medians of runs with 20 s and 60 s of it, and put a
        # KEDA run with a 60 s scale-down window against an HPA run with 300 s as "a difference is the path".
        other = cluster_run("keda-concurrency")
        other["config"]["down_window_s"] = 60.0
        for runs, reason in (([cluster_run(seed=1), cluster_run(seed=2, startup=60.0)],
                              "hpa-concurrency seed 1 and hpa-concurrency seed 2 had different settings: startup_s 20 and 60"),
                             ([cluster_run(), other],
                              "hpa-concurrency seed 1 and keda-concurrency seed 1 had different settings: down_window_s 300 and 60")):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                compare.build("T", SMOKE, runs)

    def test_policies_nothing_sets_against_each_other_may_differ_in_settings(self):
        predict = cluster_run("predict-concurrency")
        predict["config"]["horizon_s"] = 20.0   # recorded for a predict- run only
        doc = compare.build("T", SMOKE, [cluster_run(), predict, cluster_run("static-4", startup=60.0)])
        self.assertEqual(len(doc["rows"]), 3)


class LoadTests(unittest.TestCase):
    def test_only_cluster_runs_are_loaded(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "a.json").write_text(json.dumps(cluster_run()))
            (Path(tmp) / "other.json").write_text(json.dumps({"summary": {"source": "simulation"}}))
            self.assertEqual(len(compare.load_cluster_runs(tmp)), 1)

    def test_the_same_policy_and_seed_twice_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            for dispatch in ("1", "2"):
                (Path(tmp) / dispatch).mkdir()
                (Path(tmp) / dispatch / "run.json").write_text(json.dumps(cluster_run()))
            with self.assertRaisesRegex(ValueError, "hpa-concurrency seed 1 is in both"):
                compare.load_cluster_runs(tmp)

    def test_a_run_cut_short_is_refused_by_its_name(self):
        # One of a dozen downloaded runs, cut short: "Unterminated string starting at: line 1 column 24" named none.
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "a.json").write_text(json.dumps(cluster_run(seed=1)))
            (Path(tmp) / "b.json").write_text('{"summary": {"source": "clus')
            with self.assertRaisesRegex(ValueError, r"b\.json is not JSON: Unterminated string"):
                compare.load_cluster_runs(tmp)
            (Path(tmp) / "b.json").write_bytes(b"\xff\xfe")
            with self.assertRaisesRegex(ValueError, r"b\.json is not JSON: .*utf-8"):
                compare.load_cluster_runs(tmp)
            (Path(tmp) / "runs.json").write_text("")
            for read in (compare.read, results.read):   # iab verdict reads several too
                with self.assertRaisesRegex(ValueError, r"runs\.json is not JSON"):
                    read(tmp)

    def test_json_that_is_not_a_run_is_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "a.json").write_text(json.dumps(cluster_run()))
            (Path(tmp) / "list.json").write_text("[1, 2]")
            (Path(tmp) / "odd.json").write_text(json.dumps({"summary": "x"}))
            self.assertEqual(len(compare.load_cluster_runs(tmp)), 1)

    def test_an_empty_directory_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(ValueError, "no cluster runs"):
            compare.load_cluster_runs(tmp)

    def test_the_compare_command_writes_the_results_and_the_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            runs, out = Path(tmp) / "runs", Path(tmp) / "out"
            runs.mkdir()
            (runs / "r.json").write_text(json.dumps(cluster_run()))
            self.assertEqual(cli.main(["compare", str(runs), "--workload", str(ROOT / "workloads/smoke.json"), "--out", str(out)]), 0)
            self.assertEqual(len(json.loads((out / "runs.json").read_text())["rows"]), 1)
            self.assertIn("hpa-concurrency", (out / "README.md").read_text())
            self.assertEqual(compare.read(out)["workload"]["name"], "smoke")


if __name__ == "__main__":
    unittest.main()


class PodQueueTests(unittest.TestCase):
    def test_the_queue_per_pod_simulation_differs_from_the_shared_queue_one_under_load(self):
        burst = workload.load(ROOT / "workloads/burst.json")
        run = cluster_run(startup=45.0)
        one = compare.simulate_like(run, burst)
        per_pod = compare.simulate_like(run, burst, pod_queues=True)
        self.assertGreater(per_pod["ttft_p95_ms"], one["ttft_p95_ms"])

    def test_build_carries_both_simulations(self):
        row = compare.build("T", SMOKE, [cluster_run()])["rows"][0]
        self.assertEqual(set(row["simulation"]), set(row["simulation_pods"]))


class MetricsLagTests(unittest.TestCase):
    def test_the_lag_is_the_scrape_interval_plus_the_rule_interval_on_the_cluster(self):
        text = (ROOT / "deploy/monitoring.yaml").read_text()
        scrape = re.search(r"scrape_interval: (\d+)s", text).group(1)
        rules = re.search(r"^ +interval: (\d+)s", text, re.M).group(1)   # the group that records the HPA signals
        self.assertEqual(compare.METRICS_LAG_S, float(scrape) + float(rules))

    def test_the_lagged_simulation_is_the_queue_per_pod_one_with_the_lag(self):
        burst = workload.load(ROOT / "workloads/burst.json")
        run = cluster_run(startup=45.0)
        lagged = compare.simulate_like(run, burst, pod_queues=True, lag_s=compare.METRICS_LAG_S)
        self.assertNotEqual(lagged, compare.simulate_like(run, burst, pod_queues=True))
        rows, _ = experiment.run_matrix(burst, [spec.parse("hpa-concurrency:startup=45,down=300,route=pod,lag=30")], [1], Bounds(2, 32))
        self.assertEqual(lagged, {k: v for k, v in rows[0].items() if k not in ("policy", "seed")})


class ScrapeModelTests(unittest.TestCase):
    def test_the_interval_is_the_scrape_and_rule_interval_on_the_cluster(self):
        text = (ROOT / "deploy/monitoring.yaml").read_text()
        scrape = re.search(r"scrape_interval: (\d+)s", text).group(1)
        rules = re.search(r"^ +interval: (\d+)s", text, re.M).group(1)
        self.assertEqual((compare.SCRAPE_S, compare.SCRAPE_S), (float(scrape), float(rules)))

    def test_the_scraped_simulation_is_the_queue_per_pod_one_with_the_interval(self):
        burst = workload.load(ROOT / "workloads/burst.json")
        run = cluster_run(startup=45.0)
        scraped = compare.simulate_like(run, burst, pod_queues=True, scrape_s=compare.SCRAPE_S)
        self.assertNotEqual(scraped, compare.simulate_like(run, burst, pod_queues=True))
        self.assertNotEqual(scraped, compare.simulate_like(run, burst, pod_queues=True, lag_s=compare.METRICS_LAG_S))
        rows, _ = experiment.run_matrix(burst, [spec.parse("hpa-concurrency:startup=45,down=300,route=pod,scrape=15")], [1], Bounds(2, 32))
        self.assertEqual(scraped, {k: v for k, v in rows[0].items() if k not in ("policy", "seed")})

    def test_build_carries_the_fourth_model_and_the_markdown_has_its_columns(self):
        doc = compare.build("T", SMOKE, [cluster_run()])
        self.assertIn("goodput", doc["rows"][0]["simulation_scrape"])
        text = compare.markdown(doc)
        self.assertIn("| Queue per pod, lag | Queue per pod, scraped | Cluster minus one queue ", text)
        self.assertIn("| Cluster minus queue per pod, lag | Cluster minus queue per pod, scraped |", text)
        self.assertIn("| Goodput, queue per pod, scraped | TTFT p95 (ms), cluster", text)
        self.assertIn("four runs of the simulation", text)


class RebuildTests(unittest.TestCase):
    def test_rebuild_keeps_the_clusters_side_and_recomputes_the_models(self):
        doc = compare.build("T", SMOKE, [cluster_run(seed=1), cluster_run(seed=2)])
        stale = json.loads(json.dumps(doc))
        for row in stale["rows"]:
            for model in compare.MODELS:
                row[model] = {"goodput": -1.0}
        self.assertEqual(compare.rebuild(stale, SMOKE), doc)

    def test_rebuild_with_an_unchanged_model_writes_the_same_file(self):
        # It put the four models after the client and the events, so recomparing a comparison iab compare wrote moved
        # every row's models: a diff of the whole file with no number changed.
        doc = compare.build("T", SMOKE, [cluster_run(seed=1), cluster_run("predict-concurrency", seed=1)])
        again = compare.rebuild(json.loads(json.dumps(doc)), SMOKE)
        self.assertEqual(json.dumps(again, indent=1), json.dumps(doc, indent=1))
        self.assertEqual([list(row) for row in again["rows"]], [list(row) for row in doc["rows"]])

    def test_rebuild_adds_a_model_the_comparison_did_not_have(self):
        doc = compare.build("T", SMOKE, [cluster_run()])
        old = json.loads(json.dumps(doc))
        del old["rows"][0]["simulation_scrape"]   # written before the fourth model existed
        again = compare.rebuild(old, SMOKE)
        self.assertEqual(again, doc)
        self.assertEqual(list(again["rows"][0])[-1], "simulation_scrape")

    def test_rebuild_refuses_another_workload(self):
        doc = compare.build("T", SMOKE, [cluster_run()])
        with self.assertRaisesRegex(ValueError, "is of smoke"):
            compare.rebuild(doc, workload.load(ROOT / "workloads/burst.json"))

    def test_rebuild_refuses_the_workload_with_another_objective_or_duration(self):
        # The models were judged by the file's new objective beside a cluster judged by the old one, under a header that
        # still gave the old one.
        from dataclasses import replace
        doc = compare.build("T", SMOKE, [cluster_run()])
        for changed, reason in ((replace(SMOKE, slo_ttft_s=0.5), "slo_ttft_s 2, and the workload given has 0.5"),
                                (replace(SMOKE, duration_s=90.0), "duration_s 60, and the workload given has 90")):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                compare.rebuild(doc, changed)

    def test_the_recompare_command_rewrites_the_results_and_the_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            compare.write(out, compare.build("T", SMOKE, [cluster_run()]))
            doc = compare.read(out)
            doc["rows"][0]["simulation_scrape"]["goodput"] = -1.0
            compare.write(out, doc)
            self.assertIn("-100.0%", (out / "README.md").read_text())
            self.assertEqual(cli.main(["recompare", str(out), "--workload", str(ROOT / "workloads/smoke.json")]), 0)
            self.assertNotIn("-100.0%", (out / "README.md").read_text())
            self.assertIn("goodput", compare.read(out)["rows"][0]["simulation_scrape"])


def keda_row(policy, seed, **cluster):
    base = {key: 1.0 for key, _, _ in compare.COMPARED}
    base.update(cluster)
    return {"policy": policy, "seed": seed, "cluster": base}


class KedaSectionTests(unittest.TestCase):
    def test_signals_are_paired_on_the_seeds_both_ran(self):
        doc = {"rows": [keda_row("hpa-queue", 1), keda_row("hpa-queue", 2), keda_row("keda-queue", 2), keda_row("keda-queue", 3),
                        keda_row("keda-utilization", 1), keda_row("static-24", 1)]}
        found = compare.pairs(doc)
        self.assertEqual([(s, [r["seed"] for r in h], [r["seed"] for r in k]) for s, h, k in found], [("queue", [2], [2])])

    def test_better_and_worse_follow_each_metrics_direction(self):
        doc = {"rows": [keda_row("hpa-concurrency", 1, goodput=0.80, ttft_p95_ms=900.0, flaps=1.0),
                        keda_row("keda-concurrency", 1, goodput=0.85, ttft_p95_ms=1000.0, flaps=2.0),
                        keda_row("hpa-concurrency", 2, goodput=0.80, ttft_p95_ms=900.0, flaps=1.0),
                        keda_row("keda-concurrency", 2, goodput=0.80, ttft_p95_ms=800.0, flaps=0.0)]}
        text = "\n".join(compare.keda_section(doc))
        self.assertIn("#### concurrency", text)
        self.assertRegex(text, r"\| Goodput \(TTFT within the objective\) \| 80\.0% \| 82\.5% <sub>.*</sub> \| \+2\.5 points \| KEDA better in 1, worse in 0 of 2 \|")
        self.assertRegex(text, r"\| TTFT p95 \(ms\) \| 900 \| .* \| KEDA better in 1, worse in 1 of 2 \|")
        self.assertRegex(text, r"\| Flaps \| 1 \| .* \| KEDA higher in 1, lower in 1 of 2 \|")

    def test_no_section_without_a_signal_run_both_ways(self):
        self.assertEqual(compare.keda_section({"rows": [keda_row("hpa-queue", 1), keda_row("static-24", 1)]}), [])

    def test_the_committed_comparisons_have_no_section_and_are_unchanged(self):
        for path in [ROOT / "results/cluster", *sorted((ROOT / "results/cluster-ramps").iterdir())]:
            with self.subTest(dataset=path.name):
                doc = compare.read(path)
                self.assertNotIn("KEDA", compare.markdown(doc))
                self.assertEqual(compare.markdown(doc, report.workloads_link(path)), (path / "README.md").read_text())


    def test_the_setup_says_what_a_keda_run_is_only_when_there_is_one(self):
        doc = compare.read(ROOT / "results/cluster")
        self.assertNotIn("A `keda-` run", compare.markdown(doc))
        row = dict(doc["rows"][0], policy="keda-concurrency")
        self.assertIn("A `keda-` run has KEDA in place of prometheus-adapter", compare.markdown({**doc, "rows": doc["rows"] + [row]}))


class MatchupTests(unittest.TestCase):
    ROWS = [keda_row(f"{path}-utilization", seed, goodput=g) for path, goodputs in
            (("hpa", (0.40, 0.39, 0.44)), ("keda", (0.49, 0.47, 0.48)), ("external", (0.48, 0.40, 0.47))) for seed, g in zip((1, 2, 3), goodputs)]

    def test_the_external_hpa_is_set_against_the_hpa_and_keda_against_it(self):
        text = "\n".join(compare.keda_section({"rows": self.ROWS}))
        titles = re.findall(r"^### (.+)$", text, re.M)
        self.assertEqual(titles, ["KEDA against the HPA, on the cluster", "The external HPA against the HPA, on the cluster",
                                  "KEDA against the external HPA, on the cluster"])
        self.assertIn("| Goodput (TTFT within the objective) | 40.0% <sub>(39.0%–44.0%)</sub> | 47.0% <sub>(40.0%–48.0%)</sub> "
                      "| +7.0 points | External HPA better in 3, worse in 0 of 3 |", text)
        self.assertIn("| Metric | External HPA | KEDA | KEDA minus External HPA | Seed by seed |", text)
        self.assertIn("KEDA better in 3, worse in 0 of 3 |", text)

    def test_pairs_take_any_two_paths(self):
        found = compare.pairs({"rows": self.ROWS}, "external", "hpa")
        self.assertEqual([(s, [r["policy"] for r in a], [r["policy"] for r in b]) for s, a, b in found],
                         [("utilization", ["hpa-utilization"] * 3, ["external-utilization"] * 3)])

    def test_without_external_runs_only_keda_against_the_hpa_appears(self):
        rows = [r for r in self.ROWS if not r["policy"].startswith("external-")]
        self.assertEqual(re.findall(r"^### (.+)$", "\n".join(compare.keda_section({"rows": rows})), re.M),
                         ["KEDA against the HPA, on the cluster"])


class ExternalSetupTests(unittest.TestCase):
    def test_the_setup_says_what_an_external_run_is_only_when_there_is_one(self):
        doc = compare.read(ROOT / "results/cluster")
        self.assertNotIn("An `external-` run", compare.markdown(doc))
        row = dict(doc["rows"][0], policy="external-concurrency")
        self.assertIn("An `external-` run is the HPA reading that same sum from prometheus-adapter",
                      compare.markdown({**doc, "rows": doc["rows"] + [row]}))


class PredictCompareTests(unittest.TestCase):
    def test_a_predict_run_is_simulated_with_its_window_and_a_horizon_of_one_startup(self):
        from unittest import mock
        seen = []
        original = compare.parse

        def spy(text):
            seen.append(text)
            return original(text)

        with mock.patch.object(compare, "parse", spy):
            compare.simulate_like(cluster_run("predict-concurrency", startup=20.0), SMOKE, pod_queues=True, scrape_s=15)
        self.assertEqual(seen, ["predict-concurrency:startup=20,down=300,route=pod,scrape=15,hop=15"])
        self.assertEqual(spec.parse(seen[0]).make().horizon_s, 20.0)

    def test_the_predictive_hpa_is_set_against_the_hpa_on_the_same_signal(self):
        rows = [keda_row(f"{path}-concurrency", seed, goodput=g) for path, goodputs in
                (("hpa", (0.90, 0.92, 0.94)), ("predict", (0.95, 0.96, 0.93))) for seed, g in zip((1, 2, 3), goodputs)]
        text = "\n".join(compare.keda_section({"rows": rows}))
        self.assertEqual(re.findall(r"^### (.+)$", text, re.M), ["The predictive HPA against the HPA, on the cluster"])
        self.assertIn("| Metric | HPA | Predictive HPA | Predictive HPA minus HPA | Seed by seed |", text)
        self.assertIn("Predictive HPA better in 2, worse in 1 of 3 |", text)

    def test_the_setup_says_what_a_predict_run_is_only_when_there_is_one(self):
        with_predict = compare.markdown(compare.build("t", SMOKE, [cluster_run("predict-concurrency")]))
        without = compare.markdown(compare.build("t", SMOKE, [cluster_run("hpa-concurrency")]))
        self.assertIn("A `predict-` run is the HPA on the signal with a second, external metric beside it", with_predict)
        self.assertIn("one scrape after it is made (`hop=15`)", with_predict)
        self.assertNotIn("A `predict-` run", without)
        self.assertIn("scale-down window 300 s", with_predict)


    def test_a_predict_run_is_simulated_with_the_horizon_its_forecaster_had(self):
        # HORIZON_S can differ from STARTUP_S; the run records it, and the model used to look one startup ahead anyway.
        run = cluster_run("predict-concurrency", startup=20.0)
        run["config"]["horizon_s"] = 60.0
        burst = workload.load(ROOT / "workloads/burst.json")
        got = compare.simulate_like(run, burst)
        rows, _ = experiment.run_matrix(burst, [spec.parse("predict-concurrency:startup=20,down=300,horizon=60")], [1],
                                        Bounds(2, 32))
        self.assertEqual(got, {k: v for k, v in rows[0].items() if k not in ("policy", "seed")})
        self.assertNotEqual(got, compare.simulate_like(cluster_run("predict-concurrency", startup=20.0), burst))


    def test_the_report_gives_a_horizon_that_is_not_the_pod_startup(self):
        # HORIZON_S sets it: a run that forecast 90 s ahead was reported as one pod startup, 20 s, ahead.
        run = cluster_run("predict-concurrency")
        run["config"]["horizon_s"] = 20.0
        default = compare.markdown(compare.build("t", SMOKE, [run]))
        self.assertIn("forecasts the arrival rate one pod startup ahead from", default)
        self.assertIn("Pods start in 20 s, scale-down window 300 s.\n", default)
        run["config"]["horizon_s"] = 90.0
        text = compare.markdown(compare.build("t", SMOKE, [run, cluster_run("hpa-concurrency")]))
        self.assertIn("forecasts the arrival rate ahead, one pod startup unless its section below says otherwise, from", text)
        self.assertIn("Pods start in 20 s, scale-down window 300 s, forecast 90 s ahead.\n", text)
        self.assertIn("Pods start in 20 s, scale-down window 300 s.\n", text)   # the HPA beside it forecasts nothing


class PredictHopTests(unittest.TestCase):
    def test_only_the_scraped_model_of_a_predict_run_has_the_hop(self):
        from unittest import mock
        seen = []
        original = compare.parse

        def spy(text):
            seen.append(text)
            return original(text)

        with mock.patch.object(compare, "parse", spy):
            compare.models(cluster_run("predict-concurrency"), SMOKE)
            compare.models(cluster_run("hpa-concurrency"), SMOKE)
        hopped = [t for t in seen if "hop=" in t]
        self.assertEqual(hopped, ["predict-concurrency:startup=20,down=300,route=pod,scrape=15,hop=15"])

    def test_the_hop_is_the_forecasters_scrape_interval(self):
        import re
        monitoring = (ROOT / "deploy" / "monitoring.yaml").read_text()
        job = monitoring[monitoring.index("job_name: forecaster"):].split("job_name", 2)
        self.assertNotIn("scrape_interval", job[0] + job[1])   # the global interval, which SCRAPE_S is
        self.assertEqual(float(re.search(r"scrape_interval: (\d+)s", monitoring).group(1)), compare.SCRAPE_S)


class ForecastCheckTests(unittest.TestCase):
    def test_the_true_rate_is_the_traces_trailing_window(self):
        arrivals = [1.0, 2.0, 3.0, 31.0, 32.0]
        self.assertEqual(compare.true_rate(arrivals, 10.0), 0.3)       # 3 in the first 10 s
        self.assertAlmostEqual(compare.true_rate(arrivals, 32.0), 3 / 30)   # 3.0, 31.0 and 32.0: 2.0 is not after 2.0
        self.assertEqual(compare.true_rate(arrivals, 0.0), 0.0)

    def test_a_rate_measured_late_is_found_late(self):
        # a ramp of arrivals; the "forecaster" reports the true rate as it was 20 s earlier
        arrivals, t = [], 0.0
        while t < 300:
            rate = 2.0 + t / 30.0
            t += 1.0 / rate
            arrivals.append(t)
        rows = [[float(x), compare.true_rate(arrivals, x - 20), None, None] for x in range(30, 300, 15)]
        delay, error = compare.rate_delay(rows, arrivals, 300)
        self.assertEqual(delay, 20)
        self.assertLess(error, 1e-9)

    def test_a_forecaster_that_was_looking_before_the_run_is_held_to_its_whole_window(self):
        # It is deployed, and read by the HPA, before the first request, so its first looks of the run are over 30 s too:
        # 5 s in, 15 requests are 0.5 a second to it. The trace's rate was taken over those 5 s, 3 a second, and a
        # forecaster that measured the rate exactly was reported as off by the difference.
        from inference_autoscaling_bench.forecaster import Arrivals, PodCount
        arrivals = [(i + 1) / 3 for i in range(360)]   # 3 a second for 120 s
        seen, rows = Arrivals(), []
        for t in range(-60, 121, 5):
            rate = seen.rate(t, {"a": PodCount(sum(a <= t - 10 for a in arrivals), 0)})   # Prometheus is 10 s behind
            rows.append([float(t), rate, None, None])
        delay, error = compare.rate_delay(rows, arrivals, 120)
        self.assertEqual(delay, 10)
        self.assertLess(error, 1e-9)

    def test_too_few_looks_is_none(self):
        self.assertIsNone(compare.rate_delay([[10.0, 1.0, None, None], [20.0, None, None, None]], [1.0], 60))

    def test_the_share_of_reads_where_the_forecast_led(self):
        columns = ["t", "concurrency", "forecast_concurrency"]
        rows = [[-5.0, 1.0, 9.0], [5.0, 3.0, 4.0], [10.0, 5.0, 4.0], [15.0, 6.0, None], [20.0, 2.0, 2.5], [999.0, 0.0, 9.0]]
        self.assertAlmostEqual(compare.forecast_led(rows, columns, "concurrency", 60), 2 / 3)
        self.assertIsNone(compare.forecast_led(rows, ["t", "queue"], "concurrency", 60))
        self.assertIsNone(compare.forecast_led([], columns, "concurrency", 60))


class ForecasterSectionTests(unittest.TestCase):
    def predict_run(self):
        run = cluster_run("predict-concurrency")
        arrivals = [r.arrival for r in workload.generate(SMOKE, 1)]
        run["forecasts"] = {"columns": ["t", "rate", "rate_ahead", "value"], "failures": 1,
                            "rows": [[float(t), compare.true_rate(arrivals, t - 10), 1.0, 2.0] for t in range(15, 60, 5)]}
        run["hpa_metrics"] = {"columns": ["t", "concurrency", "forecast_concurrency"],
                              "rows": [[5.0, 1.0, 2.0], [10.0, 2.0, 1.0], [15.0, 3.0, 4.0], [20.0, 1.0, 0.5]]}
        return run

    def test_a_predict_row_carries_the_forecasters_check(self):
        doc = compare.build("t", SMOKE, [self.predict_run(), cluster_run("hpa-concurrency")])
        checked = {r["policy"]: r.get("forecast") for r in doc["rows"]}
        self.assertIsNone(checked["hpa-concurrency"])
        f = checked["predict-concurrency"]
        self.assertEqual(f["rate_delay_s"], 10)
        self.assertEqual((f["looks"], f["failed_looks"]), (9, 1))
        self.assertEqual(f["forecast_led"], 0.5)

    def test_the_section_appears_only_with_a_predict_run(self):
        with_predict = compare.markdown(compare.build("t", SMOKE, [self.predict_run()]))
        self.assertIn("### The forecaster on the cluster", with_predict)
        self.assertIn("| `predict-concurrency` | 1 | 10 s | 0.00 | 9 (1) | 50% of reads |", with_predict)
        self.assertNotIn("The forecaster on the cluster", compare.markdown(compare.build("t", SMOKE, [cluster_run()])))

    def test_rebuild_keeps_the_check(self):
        doc = compare.build("t", SMOKE, [self.predict_run()])
        self.assertEqual(compare.rebuild(doc, SMOKE)["rows"][0]["forecast"], doc["rows"][0]["forecast"])


class VerdictTests(unittest.TestCase):
    @staticmethod
    def dispatch(pairs, key="goodput"):
        rows = []
        for seed, (base, other) in enumerate(pairs, start=1):
            rows.append({"policy": "hpa-concurrency", "seed": seed, "cluster": {key: base}})
            rows.append({"policy": "predict-concurrency", "seed": seed, "cluster": {key: other}})
        return {"rows": rows}

    def test_better_on_every_seed_of_both_dispatches_is_a_claim(self):
        found = compare.verdict([self.dispatch([(0.89, 0.91), (0.90, 0.92)]), self.dispatch([(0.88, 0.90), (0.9, 0.95)])],
                                "predict-concurrency", "hpa-concurrency")
        self.assertEqual(found["verdict"], "better on every seed of every dispatch")
        self.assertEqual(found["dispatches"], [{"seeds": 2, "better": 2, "worse": 0}] * 2)

    def test_one_seed_the_other_way_is_not_separable(self):
        found = compare.verdict([self.dispatch([(0.89, 0.91), (0.90, 0.92)]), self.dispatch([(0.88, 0.90), (0.95, 0.9)])],
                                "predict-concurrency", "hpa-concurrency")
        self.assertEqual(found["verdict"], "not separable from the run-to-run spread")

    def test_worse_everywhere_is_a_claim_too(self):
        found = compare.verdict([self.dispatch([(0.9, 0.8)]), self.dispatch([(0.9, 0.85)])], "predict-concurrency",
                                "hpa-concurrency")
        self.assertEqual(found["verdict"], "worse on every seed of every dispatch")

    def test_one_dispatch_is_never_a_claim(self):
        self.assertEqual(compare.verdict([self.dispatch([(0.8, 0.9)] * 3)], "predict-concurrency", "hpa-concurrency")["verdict"],
                         "one dispatch: no claim")

    def test_lower_is_better_for_the_tail(self):
        found = compare.verdict([self.dispatch([(4000, 3000)], "ttft_p95_ms"), self.dispatch([(4100, 3500)], "ttft_p95_ms")],
                                "predict-concurrency", "hpa-concurrency", "ttft_p95_ms")
        self.assertEqual(found["verdict"], "better on every seed of every dispatch")

    def test_the_same_dispatch_twice_is_not_two(self):
        one = self.dispatch([(0.89, 0.91), (0.90, 0.92)])
        copy = json.loads(json.dumps(one))
        with self.assertRaisesRegex(ValueError, "the same dispatch is given twice"):
            compare.verdict([one, copy], "predict-concurrency", "hpa-concurrency")

    def test_the_same_runs_beside_another_policy_are_not_a_second_dispatch(self):
        # The copy was looked for over every row, so the same runs compared once more with a static pool beside them
        # passed for a second dispatch, and one dispatch's luck for a claim.
        one = compare.read(ROOT / "results/predictive-cluster/ramp-300/dispatch-1")
        again = json.loads(json.dumps(one))
        again["rows"].append({**again["rows"][0], "policy": "static-24"})
        with self.assertRaisesRegex(ValueError, "the same dispatch is given twice"):
            compare.verdict([one, again], "predict-concurrency", "hpa-concurrency")

    def test_dispatches_of_different_workloads_are_not_one_comparison(self):
        # One dispatch of each ramp passed for two dispatches of one: on the committed runs the tail was "better on every
        # seed of every dispatch" from a single dispatch of the 300 s ramp and a single one of the 120 s ramp.
        docs = [compare.read(ROOT / "results/predictive-cluster" / ramp / "dispatch-1") for ramp in ("ramp-300", "ramp-120")]
        with self.assertRaisesRegex(ValueError, r"different workloads \(ramp-120, ramp-300\)"):
            compare.verdict(docs, "predict-concurrency", "hpa-concurrency", "ttft_p95_ms")
        same = [compare.read(ROOT / "results/predictive-cluster/ramp-300" / d) for d in ("dispatch-1", "dispatch-2")]
        self.assertEqual(compare.verdict(same, "predict-concurrency", "hpa-concurrency", "ttft_p95_ms")["verdict"],
                         "better on every seed of every dispatch")

    def test_dispatches_judged_by_another_objective_are_not_one_comparison(self):
        # The same workload by name, edited between the two: goodput within 2 s in one and within 4 s in the other.
        docs = [self.dispatch([(0.89, 0.92), (0.90, 0.91)]), self.dispatch([(0.88, 0.90), (0.89, 0.93)])]
        for doc, slo in zip(docs, (2.0, 4.0)):
            doc["workload"] = {"name": "ramp-300", "duration_s": 1200.0, "slo_ttft_s": slo}
        with self.assertRaisesRegex(ValueError, "slo_ttft_s 2 and 4"):
            compare.verdict(docs, "predict-concurrency", "hpa-concurrency")
        docs[1]["workload"]["slo_ttft_s"] = 2.0
        self.assertEqual(compare.verdict(docs, "predict-concurrency", "hpa-concurrency")["verdict"],
                         "better on every seed of every dispatch")

    def test_dispatches_with_other_settings_are_not_one_comparison(self):
        # Pods that start in 20 s in one dispatch and in 45 s in the other are two experiments, one dispatch each.
        first, second = (compare.read(ROOT / "results/predictive-cluster/ramp-300" / d) for d in ("dispatch-1", "dispatch-2"))
        for row in second["rows"]:
            row["config"]["startup_s"] = 20.0
        with self.assertRaisesRegex(ValueError, "different settings: startup_s 45 and 20"):
            compare.verdict([first, second], "predict-concurrency", "hpa-concurrency")
        # What another policy of the dispatch was run with is not judged.
        second = compare.read(ROOT / "results/predictive-cluster/ramp-300/dispatch-2")
        second["rows"].append({**second["rows"][0], "policy": "static-24", "config": {"startup_s": 20.0}})
        self.assertEqual(compare.verdict([first, second], "predict-concurrency", "hpa-concurrency")["verdict"],
                         "better on every seed of every dispatch")

    def test_dispatches_of_other_seeds_are_not_one_comparison(self):
        first = self.dispatch([(0.89, 0.91), (0.90, 0.92), (0.90, 0.93)])
        second = self.dispatch([(0.88, 0.90), (0.90, 0.95)])   # seed 3 has no run here: not "every seed of both"
        with self.assertRaisesRegex(ValueError, r"not the same seeds in every dispatch \(1, 2, 3; 1, 2\)"):
            compare.verdict([first, second], "predict-concurrency", "hpa-concurrency")

    def test_a_metric_with_no_better_direction_has_no_verdict(self):
        # More pods at the peak is not "better"; it used to be judged as if higher were better, and a misspelt metric
        # fell through to a KeyError.
        for key in ("peak_replicas", "scale_ups", "goodptu"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "no better direction"):
                compare.verdict([self.dispatch([(2, 3)], key), self.dispatch([(2, 4)], key)], "predict-concurrency",
                                "hpa-concurrency", key)

    def test_a_dispatch_without_the_pair_is_an_error(self):
        with self.assertRaises(ValueError):
            compare.verdict([{"rows": []}], "predict-concurrency", "hpa-concurrency")

    def test_a_policy_against_itself_is_refused(self):
        # --baseline left at its default with --challenger hpa-concurrency: every seed ties with itself, and the rule
        # printed "not separable from the run-to-run spread" for two policies nobody had set against each other.
        docs = [self.dispatch([(0.89, 0.91), (0.90, 0.92)]), self.dispatch([(0.88, 0.90), (0.9, 0.95)])]
        with self.assertRaisesRegex(ValueError, "hpa-concurrency against itself"):
            compare.verdict(docs, "hpa-concurrency", "hpa-concurrency")
