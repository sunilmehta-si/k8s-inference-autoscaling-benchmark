import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from inference_autoscaling_bench import cli, results

ROOT = Path(__file__).resolve().parent.parent
SMOKE = str(ROOT / "workloads/smoke.json")


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main(list(argv))
        except SystemExit as exit_:
            code = exit_.code
    return code, out.getvalue(), err.getvalue()


class CommandTests(unittest.TestCase):
    def test_policies_lists_keda_on_every_signal(self):
        code, out, _ = run_cli("policies")
        self.assertEqual(code, 0)
        for signal in ("concurrency", "queue", "utilization", "rps"):
            self.assertIn(f"keda-{signal}", out)
            self.assertIn(f"external-{signal}", out)

    def test_a_workload_too_thin_for_one_request_is_explained(self):
        with tempfile.TemporaryDirectory() as tmp:
            thin = Path(tmp, "thin.json")
            data = json.loads(Path(SMOKE).read_text())
            data.update(duration_s=10, schedule=[[0, 0.01], [10, 0.01]])
            thin.write_text(json.dumps(data))
            code, out, _ = run_cli("trace", str(thin))
            self.assertEqual(code, 0)
            self.assertIn("0 requests in 10 s", out)
            code, _, err = run_cli("run", str(thin), "-p", "static-2")
            self.assertEqual(code, 1)
            self.assertIn("has no requests to measure", err)

    def test_a_matrix_of_no_runs_is_refused_before_anything_is_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, _, _ = run_cli("matrix", SMOKE, "-p", "static-2", "--runs", "0", "--out", f"{tmp}/out")
            self.assertIn("--runs must be at least 1", str(code))
            self.assertFalse(Path(tmp, "out").exists())

    def test_the_help_names_the_files_a_matrix_writes(self):
        # The help said results.json; the file is runs.json, as the README and iab report's own help say.
        code, out, _ = run_cli("--help")
        self.assertEqual(code, 0)
        line = re.search(r"matrix\s+(every policy .*?chart\.svg)", " ".join(out.split())).group(1)
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(run_cli("matrix", SMOKE, "-p", "static-2", "--runs", "1", "--out", tmp)[0], 0)
            written = sorted(path.name for path in Path(tmp).iterdir())
        self.assertEqual(sorted(re.findall(r"[\w.]+\.(?:json|md|svg)", line)), written)

    def test_bounds_the_hpa_would_refuse_are_refused(self):
        for argv in (("--min-replicas", "5", "--max-replicas", "3"), ("--min-replicas", "0")):
            with self.subTest(argv=argv):
                code, out, err = run_cli("run", SMOKE, "-p", "hpa-queue", *argv)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("fewest pods", err)
        code, _, err = run_cli("run", SMOKE, "-p", "hpa-queue:min=40")
        self.assertEqual(code, 1)
        self.assertIn("cannot be more than the most (32)", err)

    def test_cluster_run_refuses_a_predictive_policy_the_cluster_does_not_run_before_it_touches_a_cluster(self):
        from unittest import mock
        for text in ("ahead=predict-concurrency", "predict-rps", "predict-queue:horizon=90", "predict-concurrency:floor=none"):
            with self.subTest(policy=text), mock.patch("inference_autoscaling_bench.cluster.run_on_cluster") as run:
                code, _, err = run_cli("cluster-run", "--policy", text, "--workload", SMOKE, "--out", "/nonexistent")
                self.assertIn("the cluster runs predict-{concurrency,queue,utilization} with the model's defaults", str(code))
                run.assert_not_called()

    def test_cluster_run_refuses_options_a_label_or_a_signal_the_cluster_has_not(self):
        from unittest import mock
        for text in ("hpa-queue:target=3", "fast=hpa-concurrency", "keda-rps", "external-concurrency:down=60",
                     "static-24:startup=10", "hpa-rps"):
            with self.subTest(policy=text), mock.patch("inference_autoscaling_bench.cluster.run_on_cluster") as run:
                code, _, _ = run_cli("cluster-run", "--policy", text, "--workload", SMOKE, "--out", "/nonexistent")
                self.assertIn("the cluster runs static-N, and hpa-, keda- or external-", str(code))
                run.assert_not_called()

    def test_cluster_run_takes_what_the_cluster_runs(self):
        from unittest import mock
        document = {"summary": {"goodput": 0.9, "ttft_p95_ms": 900.0, "replica_seconds": 100.0, "peak_replicas": 4}}
        for text in ("static-24", "hpa-queue", "keda-utilization", "external-concurrency"):
            with self.subTest(policy=text), tempfile.TemporaryDirectory() as tmp, \
                    mock.patch("inference_autoscaling_bench.cluster.run_on_cluster", return_value=document) as run:
                code, _, _ = run_cli("cluster-run", "--policy", text, "--workload", SMOKE, "--out", str(Path(tmp) / "r.json"))
                self.assertEqual(code, 0)
                run.assert_called_once()

    def test_cluster_run_takes_a_predictive_policy_on_a_cluster_signal(self):
        from unittest import mock
        document = {"summary": {"goodput": 0.9, "ttft_p95_ms": 900.0, "replica_seconds": 100.0, "peak_replicas": 4}}
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch("inference_autoscaling_bench.cluster.run_on_cluster", return_value=document) as run:
            code, out, _ = run_cli("cluster-run", "--policy", "predict-concurrency", "--workload", SMOKE, "--out",
                                   str(Path(tmp) / "run.json"))
        self.assertEqual(code, 0)
        self.assertEqual(run.call_args.args[0].label, "predict-concurrency")
        self.assertIn("predict-concurrency seed 1: goodput 90.0%", out)

    def test_the_readmes_predictive_quick_start_runs(self):
        code, out, _ = run_cli("run", str(ROOT / "workloads/ramp-300.json"), "-p", "hpa-concurrency", "-p", "predict-concurrency")
        self.assertEqual(code, 0)
        self.assertIn("predict-concurrency: ", out)
        self.assertIn("iab run workloads/ramp-300.json -p hpa-concurrency -p predict-concurrency", (ROOT / "README.md").read_text())

    def test_the_cluster_docs_say_which_predictive_policies_the_cluster_runs(self):
        docs = " ".join((ROOT / "docs" / "cluster.md").read_text().split())
        self.assertIn("`predict-concurrency`, `predict-queue` and `predict-utilization`, with the model's defaults", docs)
        self.assertIn("`iab cluster-run` refuses any other before it touches a cluster", docs)

    def test_policies_lists_predict_on_every_signal_and_its_options(self):
        code, out, _ = run_cli("policies")
        self.assertEqual(code, 0)
        for signal in ("concurrency", "queue", "utilization", "rps"):
            self.assertIn(f"predict-{signal}", out)
        for key in ("horizon", "alpha", "beta", "floor"):
            self.assertIn(key, out)

    def test_policies_lists_every_option_a_spec_takes(self):
        from inference_autoscaling_bench import spec
        code, out, _ = run_cli("policies")
        listed = set(re.findall(r"\b[a-z_]+\b", out.split("Keys:", 1)[1]))
        for key in [*spec.HPA_KEYS, *spec.PREDICT_KEYS, "floor", "startup", "min", "sync", "route", "lag", "scrape", "starting"]:
            self.assertIn(key, listed)

    def test_policies_lists_every_signal_with_its_default_target(self):
        code, out, _ = run_cli("policies")
        self.assertEqual(code, 0)
        for text in ("static-N", "hpa-utilization", "hpa-concurrency", "hpa-queue", "hpa-rps", "0.6", "key=value"):
            self.assertIn(text, out)

    def test_trace_summarises_a_workload(self):
        code, out, _ = run_cli("trace", SMOKE, "--seed", "1")
        self.assertEqual(code, 0)
        self.assertIn("smoke: 183 requests in 60 s", out)
        self.assertIn("prompt tokens: median", out)

    def test_run_prints_a_line_per_policy(self):
        code, out, _ = run_cli("run", SMOKE, "-p", "static-4", "-p", "hpa-concurrency")
        self.assertEqual(code, 0)
        lines = out.strip().splitlines()
        self.assertEqual([l.split(":")[0] for l in lines], ["static-4", "hpa-concurrency"])
        self.assertIn("goodput 100.0%", lines[0])

    def test_a_bad_spec_is_reported_not_a_traceback(self):
        code, _, err = run_cli("run", SMOKE, "-p", "hpa-gpu")
        self.assertNotEqual(code, 0)
        self.assertIn("unknown policy", str(code) + err)

    def test_a_missing_workload_is_reported(self):
        code, _, err = run_cli("trace", "/nonexistent/w.json")
        self.assertEqual(code, 1)
        self.assertIn("iab:", err)


class MatrixTests(unittest.TestCase):
    def test_matrix_writes_the_results_the_readme_and_the_chart(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "smoke-set"
            code, stdout, _ = run_cli("matrix", SMOKE, "-p", "static-2", "-p", "hpa-queue", "--runs", "3", "--out", str(out),
                                      "--title", "A small set")
            self.assertEqual(code, 0)
            self.assertIn("6 runs written", stdout)
            doc = json.loads((out / "runs.json").read_text())
            self.assertEqual([p["label"] for p in doc["policies"]], ["static-2", "hpa-queue"])
            self.assertEqual(len(doc["runs"]), 6)
            self.assertEqual(sorted(doc["timelines"]), ["hpa-queue", "static-2"])
            self.assertIn("## A small set", (out / "README.md").read_text())
            self.assertTrue((out / "chart.svg").read_text().startswith("<svg"))

    def test_report_renders_the_same_files_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            run_cli("matrix", SMOKE, "-p", "static-2", "-p", "hpa-queue", "--runs", "2", "--out", str(out))
            first = ((out / "README.md").read_text(), (out / "chart.svg").read_text())
            (out / "README.md").write_text("stale")
            (out / "chart.svg").write_text("stale")
            code, _, _ = run_cli("report", str(out))
            self.assertEqual(code, 0)
            self.assertEqual(((out / "README.md").read_text(), (out / "chart.svg").read_text()), first)
            self.assertEqual(results.read(out)["title"], "smoke")

    def test_the_files_are_utf_8_whatever_the_locale(self):
        # The report has an en dash in every range: where the locale's encoding is not UTF-8 (a C locale, Windows before
        # Python 3.15) the command stopped at the README, with runs.json written and no chart, or wrote another encoding.
        env = {**os.environ, "LC_ALL": "C", "PYTHONCOERCECLOCALE": "0", "PYTHONPATH": str(ROOT)}
        env.pop("PYTHONUTF8", None)
        with tempfile.TemporaryDirectory() as tmp:
            named = {**json.loads(Path(SMOKE).read_text()), "name": "smoke-\u00e9t\u00e9"}
            (Path(tmp) / "w.json").write_text(json.dumps(named, ensure_ascii=False), encoding="utf-8")
            for command in (["matrix", f"{tmp}/w.json", "-p", "hpa-queue", "--runs", "2", "--out", f"{tmp}/out"], ["report", f"{tmp}/out"]):
                done = subprocess.run([sys.executable, "-X", "utf8=0", "-m", "inference_autoscaling_bench", *command],
                                      env=env, capture_output=True, text=True, timeout=120)
                self.assertEqual((done.returncode, done.stderr), (0, ""), command[0])
                self.assertIn("Workload [smoke-\u00e9t\u00e9]", (Path(tmp) / "out/README.md").read_text(encoding="utf-8"))
                self.assertIn("smoke-\u00e9t\u00e9", (Path(tmp) / "out/chart.svg").read_text(encoding="utf-8"))

    def test_a_last_period_shorter_than_the_others_has_its_own_rate(self):
        from inference_autoscaling_bench.workload import Request
        arrivals = [Request(i, 0.5 + i, 1, 1) for i in range(40)]   # one a second for 40 s: 15 s, 15 s, then 10 s
        self.assertEqual(results.demand_series(arrivals, 40), [[7.5, 1.0], [22.5, 1.0], [35.0, 1.0]])
        self.assertEqual(results.demand_series(arrivals[:10], 10), [[5.0, 1.0]])   # shorter than one period

    def test_demand_series_counts_arrivals_per_second_in_each_sync_period(self):
        from inference_autoscaling_bench.workload import Request
        series = results.demand_series([Request(0, 1.0, 1, 1), Request(1, 14.9, 1, 1), Request(2, 16.0, 1, 1)], 45)
        self.assertEqual(series, [[7.5, 2 / 15], [22.5, 1 / 15], [37.5, 0.0]])


if __name__ == "__main__":
    unittest.main()


class ForecasterCommandTests(unittest.TestCase):
    def test_the_defaults_are_the_models(self):
        from unittest import mock
        from inference_autoscaling_bench import forecaster
        from inference_autoscaling_bench.policies import Predictive
        built = {}

        def capture(controller, port, host="0.0.0.0"):
            built.update(controller=controller, port=port)
            raise OSError("stop here")

        with mock.patch.object(forecaster, "serve", capture), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(cli.main(["forecaster"]), 1)
        self.assertIn("stop here", err.getvalue())
        controller = built["controller"]
        policy = Predictive("concurrency")
        self.assertEqual(controller.forecaster.horizon_s, policy.horizon_s)
        self.assertEqual((controller.forecaster.holt.alpha, controller.forecaster.holt.beta),
                         (policy.forecaster.alpha, policy.forecaster.beta))
        self.assertEqual(controller.period_s, 15.0)
        self.assertEqual(controller.prometheus, "http://prometheus.monitoring.svc:9090")
        self.assertEqual(built["port"], 9100)

    def test_a_bad_horizon_is_reported(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(cli.main(["forecaster", "--horizon", "-5"]), 1)
        self.assertIn("horizon", err.getvalue())


class PoliciesWhereTests(unittest.TestCase):
    def test_policies_says_which_predictive_policies_run_on_the_cluster(self):
        code, out, _ = run_cli("policies")
        self.assertEqual(code, 0)
        for signal in ("concurrency", "queue", "utilization"):
            line = next(l for l in out.splitlines() if l.startswith(f"predict-{signal} "))
            self.assertIn("(model and cluster)", line)
        self.assertIn("(model only)", next(l for l in out.splitlines() if l.startswith("predict-rps ")))


class PredictDocsTests(unittest.TestCase):
    def test_the_cluster_docs_link_every_file_of_the_predictive_path(self):
        docs = (ROOT / "docs" / "cluster.md").read_text()
        self.assertIn("## The forecast beside the HPA", docs)
        for target in ("../deploy/forecaster.yaml", "../scripts/apply-predict.sh", "../deploy/hpa-predict"):
            self.assertIn(f"]({target})", docs)
            self.assertTrue((ROOT / "docs" / target).resolve().exists(), target)


class VerdictCommandTests(unittest.TestCase):
    def test_one_committed_dispatch_is_no_claim(self):
        code, out, _ = run_cli("verdict", str(ROOT / "results/predictive-cluster/ramp-300/dispatch-1"))
        self.assertEqual(code, 0)
        self.assertIn("predict-concurrency against hpa-concurrency, goodput: one dispatch: no claim "
                      "(better on 3, worse on 0 of 3 seeds)", out)
        self.assertIn("ttft_p95_ms:", out)
        self.assertIn("replica_seconds:", out)

    def test_a_dispatch_twice_is_refused_not_read_as_two(self):
        # Naming one dispatch twice used to pass the rule's "every seed of every dispatch" on one dispatch's seeds.
        d = str(ROOT / "results/predictive-cluster/ramp-300/dispatch-1")
        code, out, err = run_cli("verdict", d, d, "--metric", "goodput")
        self.assertEqual(code, 1)
        self.assertNotIn("better on every seed", out)
        self.assertIn("the same dispatch is given twice", err)


    def test_a_metric_without_a_direction_is_refused_not_judged(self):
        d = str(ROOT / "results/predictive-cluster/ramp-300/dispatch-1")
        code, _, err = run_cli("verdict", d, "--metric", "peak_replicas")
        self.assertEqual(code, 1)
        self.assertIn("'peak_replicas' has no better direction to judge", err)


class ClusterDocResultsTests(unittest.TestCase):
    def test_the_cluster_docs_quote_the_dispatches_and_the_verdict_command_runs(self):
        docs = " ".join((ROOT / "docs" / "cluster.md").read_text().split())
        self.assertIn("(91.9% against 89.5%, then 93.2% against 90.6%, at the median)", docs)
        self.assertIn("failed no look in any of the 12 runs", docs)
        command = re.search(r"`(iab verdict [^`]+)`", docs).group(1).split()[1:]
        code, out, _ = run_cli(*[str(ROOT / a) if a.startswith("results/") else a for a in command])
        self.assertEqual(code, 0)
        self.assertIn("goodput: better on every seed of every dispatch", out)


class PolicyDocsTests(unittest.TestCase):
    def test_the_security_page_names_the_commands_that_reach_the_network(self):
        # It said the package makes no network calls; the client, the forecaster and the cluster runner all do.
        text = " ".join((ROOT / "SECURITY.md").read_text().split())
        self.assertNotIn("makes no network calls", text)
        for command in ("`iab client`", "`iab forecaster`", "`iab cluster-run`"):
            self.assertIn(command, text)
        self.assertIn("refuses any kubectl context but `kind-iab`", text)


class MakeTargetDocsTests(unittest.TestCase):
    def test_a_change_to_the_model_is_told_every_target_that_holds_its_numbers(self):
        # `make results` was documented as every dataset. It is the seven with one shared queue: a change to a policy that
        # followed the page left the pod queue, ramp, KEDA and predictive datasets as the old model gave them.
        makefile = (ROOT / "Makefile").read_text()
        targets = re.findall(r"^(results[\w-]*):", makefile, re.M)
        self.assertEqual(len(targets), 6)
        contributing = (ROOT / "CONTRIBUTING.md").read_text()
        [command] = re.findall(r"^make (results results-.*)$", contributing, re.M)
        self.assertEqual(sorted(command.split()), sorted(targets))
        self.assertIn("iab recompare", contributing)
        for text in (makefile, contributing, (ROOT / "README.md").read_text()):
            self.assertNotRegex(text, r"regenerate every (committed )?dataset")


class QuickStartVerdictTests(unittest.TestCase):
    def test_the_quick_starts_verdict_line_runs_as_the_shell_expands_it(self):
        readme = (ROOT / "README.md").read_text()
        self.assertIn("iab verdict results/predictive-cluster/ramp-300/dispatch-*", readme)
        self.assertIn("make results-predictive-cluster-model", readme)
        dirs = sorted(str(p) for p in (ROOT / "results/predictive-cluster/ramp-300").glob("dispatch-*"))
        self.assertEqual(len(dirs), 2)
        code, out, _ = run_cli("verdict", *dirs)
        self.assertEqual(code, 0)
        self.assertIn("goodput: better on every seed of every dispatch", out)


class WrongDirectoryTests(unittest.TestCase):
    """A dataset (iab matrix) and a comparison (iab compare) are both a runs.json and a README.md, side by side under
    results/: each command given the other kind used to end in a KeyError traceback."""

    def test_report_refuses_a_comparison_and_says_what_renders_it(self):
        import shutil
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(shutil.copytree(ROOT / "results/predictive-cluster/ramp-300/dispatch-1", Path(tmp) / "cmp"))
            before = (copy / "README.md").read_text()
            code, out, err = run_cli("report", str(copy))
            self.assertEqual((code, out), (1, ""))
            self.assertIn("is not a dataset iab matrix wrote", err)
            self.assertIn("iab recompare", err)
            self.assertEqual((copy / "README.md").read_text(), before)
            self.assertFalse((copy / "chart.svg").exists())

    def test_recompare_and_verdict_refuse_a_dataset_and_say_what_renders_it(self):
        import shutil
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(shutil.copytree(ROOT / "results/predictive-cluster/model/ramp-300", Path(tmp) / "dataset"))
            before = (copy / "runs.json").read_text()
            for argv in (("recompare", str(copy), "--workload", str(ROOT / "workloads/ramp-300.json")),
                         ("verdict", str(ROOT / "results/predictive-cluster/ramp-300/dispatch-1"), str(copy))):
                with self.subTest(command=argv[0]):
                    code, out, err = run_cli(*argv)
                    self.assertEqual((code, out), (1, ""))
                    self.assertIn("is not a comparison iab compare wrote", err)
                    self.assertIn("iab report", err)
            self.assertEqual((copy / "runs.json").read_text(), before)

    def test_a_runs_json_that_is_neither_is_refused_too(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "runs.json").write_text("[]\n")
            for argv in (("report", tmp), ("verdict", tmp), ("recompare", tmp, "--workload", SMOKE)):
                with self.subTest(command=argv[0]):
                    code, out, err = run_cli(*argv)
                    self.assertEqual((code, out), (1, ""))
                    self.assertRegex(err, r"^iab: .* is not a (dataset iab matrix|comparison iab compare) wrote\n$")
