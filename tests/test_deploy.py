"""The cluster files cannot be run in a unit test, so these hold them to what can be checked: pins, the refusal to touch
any other cluster, and that the pieces of the metrics path agree on names."""
import os
import re
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEPLOY = ROOT / "deploy"
SCRIPTS = ROOT / "scripts"


def versions() -> dict:
    out = {}
    for line in (DEPLOY / "versions.env").read_text().splitlines():
        if line and not line.startswith("#"):
            key, _, value = line.partition("=")
            out[key] = value
    return out


class PinTests(unittest.TestCase):
    def test_every_image_is_pinned_by_digest(self):
        v = versions()
        for key in ("KIND_NODE_IMAGE", "SIM_IMAGE", "PROMETHEUS_IMAGE", "PROMETHEUS_ADAPTER_IMAGE", "PYTHON_IMAGE", "KEDA_IMAGE",
                    "KEDA_METRICS_APISERVER_IMAGE", "KEDA_ADMISSION_WEBHOOKS_IMAGE"):
            with self.subTest(image=key):
                self.assertRegex(v[key], r"@sha256:[0-9a-f]{64}$")

    def test_the_image_tags_agree_with_the_versions_beside_them(self):
        v = versions()
        self.assertIn(f":{v['PROMETHEUS_VERSION']}@", v["PROMETHEUS_IMAGE"])
        self.assertIn(f":{v['PROMETHEUS_ADAPTER_VERSION']}@", v["PROMETHEUS_ADAPTER_IMAGE"])
        for key in ("KEDA_IMAGE", "KEDA_METRICS_APISERVER_IMAGE", "KEDA_ADMISSION_WEBHOOKS_IMAGE"):
            with self.subTest(image=key):   # KEDA tags its images without the v its releases carry
                self.assertIn(f":{v['KEDA_VERSION'].removeprefix('v')}@", v[key])

    def test_every_download_has_a_checksum(self):
        for key in ("KIND_SHA256_LINUX_AMD64", "KEDA_MANIFEST_SHA256"):
            with self.subTest(download=key):
                self.assertRegex(versions()[key], r"^[0-9a-f]{64}$")

    def test_the_dockerfile_takes_its_base_from_the_pin(self):
        text = (ROOT / "Dockerfile").read_text()
        self.assertIn("ARG PYTHON_IMAGE", text)
        self.assertIn("FROM ${PYTHON_IMAGE}", text)
        self.assertIn("--build-arg \"PYTHON_IMAGE=${PYTHON_IMAGE}\"", (SCRIPTS / "build-client.sh").read_text())
        self.assertIn("USER 10001", text)

    def test_no_manifest_names_an_image_directly(self):
        for path in DEPLOY.rglob("*.yaml"):
            for line in path.read_text().splitlines():
                match = re.match(r"\s*image:\s*(\S+)", line)
                if match:
                    with self.subTest(file=path.name, image=match.group(1)):
                        self.assertRegex(match.group(1), r"^\$\{[A-Z_]+\}$")

    def test_every_variable_a_manifest_uses_is_one_its_script_substitutes(self):
        renders = {"servers.yaml": "deploy-servers.sh", "monitoring.yaml": "deploy-monitoring.sh"}
        for manifest, script in renders.items():
            used = set(re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", (DEPLOY / manifest).read_text()))
            listed = set(re.findall(r"\$\{([A-Z_]+)\}", re.search(r"envsubst '([^']*)'", (SCRIPTS / script).read_text()).group(1)))
            with self.subTest(manifest=manifest):
                self.assertEqual(used, listed)
        job = set(re.findall(r"\$\{([A-Z_]+)\}", (DEPLOY / "client.yaml").read_text()))
        filled = set(re.findall(r'replace\("\$\{([A-Z_]+)\}"', (ROOT / "inference_autoscaling_bench/cluster.py").read_text()))
        self.assertEqual(job, filled)
        hpa = set()
        for path in (DEPLOY / "hpa").glob("*.yaml"):
            hpa |= set(re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", path.read_text()))
        listed = set(re.findall(r"\$\{([A-Z_]+)\}", re.search(r"envsubst '([^']*)'", (SCRIPTS / "apply-hpa.sh").read_text()).group(1)))
        self.assertEqual(hpa, listed)
        keda = set()
        for path in (DEPLOY / "keda").glob("*.yaml"):
            keda |= set(re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", path.read_text()))
        listed = set(re.findall(r"\$\{([A-Z_]+)\}", re.search(r"envsubst '([^']*)'", (SCRIPTS / "apply-keda.sh").read_text()).group(1)))
        self.assertEqual(keda, listed)

    def test_keda_gets_the_same_defaults_as_the_hpa(self):
        def defaults(script):
            return re.search(r"export (MIN_REPLICAS=.*)", (SCRIPTS / script).read_text()).group(1)
        self.assertEqual(defaults("apply-keda.sh"), defaults("apply-hpa.sh"))

    def test_every_variable_substituted_is_defined_by_the_versions_or_the_script(self):
        v = versions()
        for script in ("deploy-servers.sh", "deploy-monitoring.sh"):
            text = (SCRIPTS / script).read_text()
            for name in re.findall(r"\$\{([A-Z_]+)\}", re.search(r"envsubst '([^']*)'", text).group(1)):
                with self.subTest(script=script, name=name):
                    self.assertTrue(name in v or re.search(rf"export {name}=", text), name)


class RunScriptTests(unittest.TestCase):
    def run_script(self, policy: str) -> tuple[subprocess.CompletedProcess, list[str]]:
        """run.sh against a fake kubectl on the benchmark's context, which records every call it gets."""
        with tempfile.TemporaryDirectory() as tmp:
            calls = Path(tmp) / "calls"
            fake = Path(tmp) / "kubectl"
            # Only the context and the deletes succeed: the first apply fails, so a run that gets past the check stops there.
            fake.write_text(f'#!/bin/sh\necho "$*" >> "{calls}"\n'
                            f'[ "$1 $2" = "config current-context" ] && echo kind-iab && exit 0\n'
                            f'[ "$3" = delete ] && exit 0\nexit 1\n')
            fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
            result = subprocess.run(["bash", str(SCRIPTS / "run.sh"), policy, "1", "workloads/smoke.json", f"{tmp}/out.json"],
                                    capture_output=True, text=True, timeout=60,
                                    env={**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}"})
            return result, calls.read_text().splitlines() if calls.exists() else []

    def test_a_policy_the_cluster_cannot_run_is_refused_before_anything_is_deployed(self):
        for policy in ("hpa-rps", "keda-rps", "external-gpu", "hpa-concurrency:target=3", "slow=hpa-queue", "static-2x",
                       "static-0", "static-x", "hpa-", "predict-"):
            with self.subTest(policy=policy):
                result, calls = self.run_script(policy)
                self.assertEqual(result.returncode, 1)
                self.assertRegex(result.stderr, "the cluster cannot run|unknown policy")
                self.assertEqual(calls, ["config current-context"])

    def test_a_policy_the_cluster_runs_goes_on_to_deploy(self):
        for policy in ("hpa-concurrency", "keda-queue", "external-utilization", "static-3"):
            with self.subTest(policy=policy):
                result, calls = self.run_script(policy)   # the fake cluster has no servers, so the run fails later
                self.assertNotIn("cannot run", result.stderr)
                self.assertIn("-n iab delete deployment sim --ignore-not-found --wait=true", calls)

    def test_every_signal_with_a_manifest_passes_the_check(self):
        run = (SCRIPTS / "run.sh").read_text()
        check = run.index("the cluster cannot run")
        self.assertLess(check, run.index("scripts/deploy-servers.sh"))
        for scaler, directory in (("hpa", "hpa"), ("keda", "keda"), ("external", "hpa-external")):
            signals = sorted(p.stem for p in (ROOT / "deploy" / directory).glob("*.yaml"))
            self.assertEqual(signals, ["concurrency", "queue", "utilization"], scaler)


class ContextGuardTests(unittest.TestCase):
    def run_guard(self, context: str) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "kubectl"
            fake.write_text(f'#!/bin/sh\n[ "$1 $2" = "config current-context" ] && echo "{context}"\n')
            fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
            return subprocess.run(["bash", "-c", f'. "{SCRIPTS}/lib.sh"; require_context; echo passed'],
                                  capture_output=True, text=True, env={**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}"})

    def test_a_real_clusters_context_is_refused(self):
        for context in ("gke_my-project_europe-west1_prod", "kind-irb", "docker-desktop", ""):
            with self.subTest(context=context):
                result = self.run_guard(context)
                self.assertEqual(result.returncode, 1)
                self.assertIn("refusing to run", result.stderr)
                self.assertNotIn("passed", result.stdout)

    def test_the_benchmarks_own_context_is_accepted(self):
        result = self.run_guard("kind-iab")
        self.assertEqual((result.returncode, result.stdout.strip()), (0, "passed"))

    def test_every_script_that_touches_the_cluster_checks_the_context(self):
        for script in SCRIPTS.glob("*.sh"):
            if script.name == "lib.sh":
                continue
            text = script.read_text()
            with self.subTest(script=script.name):
                self.assertIn('. "$(dirname "$0")/lib.sh"', text)
                self.assertIn("require_context", text)
                self.assertTrue(script.stat().st_mode & stat.S_IXUSR, "not executable")


class ManifestTests(unittest.TestCase):
    def test_namespaces_enforce_the_restricted_pod_security_standard(self):
        for name in ("servers.yaml", "monitoring.yaml"):
            self.assertIn("pod-security.kubernetes.io/enforce: restricted", (DEPLOY / name).read_text())
        # the load client runs in the iab namespace, so it must meet the same standard
        client = (DEPLOY / "client.yaml").read_text()
        for setting in ("runAsNonRoot: true", "allowPrivilegeEscalation: false", 'capabilities: {drop: ["ALL"]}',
                        "readOnlyRootFilesystem: true", "RuntimeDefault"):
            self.assertIn(setting, client)

    def test_every_container_drops_all_capabilities_and_blocks_escalation(self):
        for name in ("servers.yaml", "monitoring.yaml"):
            text = (DEPLOY / name).read_text()
            containers = len(re.findall(r"^\s+- name: [a-z-]+\n\s+image:", text, re.M))
            self.assertGreater(containers, 0)
            self.assertEqual(text.count("allowPrivilegeEscalation: false"), containers, name)
            self.assertEqual(text.count('capabilities: {drop: ["ALL"]}'), containers, name)

    def test_the_hpa_reads_a_metric_the_adapter_exposes_from_a_series_prometheus_records(self):
        monitoring = (DEPLOY / "monitoring.yaml").read_text()
        recorded = set(re.findall(r"record: iab_(\w+)", monitoring))
        exposed = set(re.search(r'iab_\(([a-z|]+)\)', monitoring).group(1).split("|"))
        self.assertEqual(recorded, exposed)
        for path in (DEPLOY / "hpa").glob("*.yaml"):
            metric = re.search(r"metric: \{name: (\w+)\}", path.read_text()).group(1)
            self.assertIn(metric, recorded)

    def test_no_role_grants_a_wildcard(self):
        text = (DEPLOY / "monitoring.yaml").read_text()
        self.assertNotRegex(text, r"(verbs|resources|apiGroups):\s*\[?\s*[\"']?\*")
        for signal in ("concurrency", "queue", "utilization"):
            self.assertIn(f"pods/{signal}", text)

    def test_the_slots_in_the_utilization_rule_are_the_simulators_slots(self):
        self.assertIn("vllm:num_requests_running / 8", (DEPLOY / "monitoring.yaml").read_text())
        self.assertIn("max-num-seqs: 8", (DEPLOY / "servers.yaml").read_text())

    def test_the_cluster_workflows_pin_their_runner(self):
        for name in ("cluster.yml", "cluster-run.yml"):
            text = (ROOT / ".github/workflows" / name).read_text()
            runners = re.findall(r"^\s+runs-on:\s*(\S+)", text, re.M)
            with self.subTest(workflow=name):
                self.assertTrue(runners)
                self.assertEqual(set(runners), {"ubuntu-24.04"})

    def test_every_signal_has_an_autoscaler_and_a_recorded_series(self):
        monitoring = (DEPLOY / "monitoring.yaml").read_text()
        for signal in ("concurrency", "queue", "utilization"):
            with self.subTest(signal=signal):
                self.assertTrue((DEPLOY / "hpa" / f"{signal}.yaml").exists())
                self.assertIn(f"record: iab_{signal}", monitoring)

    def test_the_autoscaler_targets_are_the_simulations_defaults(self):
        from inference_autoscaling_bench.policies import SIGNALS
        expected = {"concurrency": "6", "queue": "1", "utilization": "600m"}
        for signal, (_, target) in SIGNALS.items():
            if signal in expected:
                text = (DEPLOY / "hpa" / f"{signal}.yaml").read_text()
                value = re.search(r'averageValue: "?([\w.]+)"?', text).group(1)
                with self.subTest(signal=signal):
                    self.assertEqual(value, expected[signal])
                    self.assertEqual(float(target), 0.6 if signal == "utilization" else float(expected[signal]))


class KedaTests(unittest.TestCase):
    """KEDA must scale on exactly what the HPA scales on, so a difference between them is the path, not the policy."""

    def test_every_signal_has_a_scaled_object_beside_its_hpa(self):
        self.assertEqual(sorted(p.name for p in (DEPLOY / "keda").glob("*.yaml")),
                         sorted(p.name for p in (DEPLOY / "hpa").glob("*.yaml")))

    def test_keda_sums_the_series_prometheus_records_for_its_signal(self):
        recorded = set(re.findall(r"record: iab_(\w+)", (DEPLOY / "monitoring.yaml").read_text()))
        for path in (DEPLOY / "keda").glob("*.yaml"):
            query = re.search(r"query: (.+)", path.read_text()).group(1)
            with self.subTest(file=path.name):
                self.assertEqual(query, f'sum(iab_{path.stem}{{namespace="iab"}})')
                self.assertIn(path.stem, recorded)

    def test_keda_targets_the_hpas_value_as_an_average_per_pod(self):
        for path in (DEPLOY / "keda").glob("*.yaml"):
            text = path.read_text()
            hpa = re.search(r'averageValue: "?([\w.]+)"?', (DEPLOY / "hpa" / path.name).read_text()).group(1)
            hpa_value = float(hpa[:-1]) / 1000 if hpa.endswith("m") else float(hpa)
            with self.subTest(file=path.name):
                self.assertIn("metricType: AverageValue", text)
                self.assertEqual(float(re.search(r'threshold: "([\d.]+)"', text).group(1)), hpa_value)

    def test_keda_has_the_hpas_bounds_and_scale_down_window(self):
        for path in (DEPLOY / "keda").glob("*.yaml"):
            text = path.read_text()
            with self.subTest(file=path.name):
                for setting in ("minReplicaCount: ${MIN_REPLICAS}", "maxReplicaCount: ${MAX_REPLICAS}",
                                "scaleDown: {stabilizationWindowSeconds: ${DOWN_WINDOW_S}}", "scaleTargetRef: {name: sim}"):
                    self.assertIn(setting, text)

    def test_keda_is_installed_from_the_pinned_manifest_with_the_pinned_images(self):
        text = (SCRIPTS / "deploy-keda.sh").read_text()
        self.assertIn('sha256sum -c -', text)
        self.assertIn("${KEDA_MANIFEST_SHA256}", text)
        self.assertIn("releases/download/${KEDA_VERSION}/keda-${tag}.yaml", text)
        for key in ("KEDA_IMAGE", "KEDA_METRICS_APISERVER_IMAGE", "KEDA_ADMISSION_WEBHOOKS_IMAGE"):
            with self.subTest(image=key):
                self.assertIn("${%s}" % key, text)
        self.assertIn("--server-side", text)   # the CRDs are too large for a client-side apply

    def test_the_image_swap_replaces_each_image_exactly_once(self):
        # The swap refuses a manifest that does not name an image exactly once, so a new KEDA release that renames or
        # duplicates one fails the install instead of running an unpinned image.
        text = (SCRIPTS / "deploy-keda.sh").read_text()
        self.assertIn('grep -c "image: ghcr.io/kedacore/${name}:${tag}$" "$manifest")" = 1', text)
        names = re.findall(r'"(keda[a-z-]*):\$\{(KEDA_[A-Z_]+)\}"', text)
        self.assertEqual(sorted(n for n, _ in names), ["keda", "keda-admission-webhooks", "keda-metrics-apiserver"])
        for name, key in names:
            self.assertIn(f"/{name}:", versions()[key])

    def test_redeploying_the_servers_removes_either_autoscaler_first(self):
        text = (SCRIPTS / "deploy-servers.sh").read_text()
        servers = text.index("delete deployment sim")
        for autoscaler in ("delete scaledobject sim", "delete hpa sim"):
            with self.subTest(autoscaler=autoscaler):
                self.assertLess(text.index(autoscaler), servers)

    def test_a_keda_run_waits_for_the_autoscaler_keda_creates_to_read_the_external_metric(self):
        run = (SCRIPTS / "run.sh").read_text()
        self.assertIn('keda-*)', run)
        self.assertLess(run.index("scripts/deploy-monitoring.sh"), run.index("scripts/deploy-keda.sh"))   # KEDA asks Prometheus
        self.assertLess(run.index("scripts/deploy-keda.sh"), run.index('scripts/apply-keda.sh "$signal"'))
        self.assertIn("hpa=keda-hpa-sim values=('{.status.currentMetrics[0].external.current.averageValue}')", run)
        self.assertIn("kubectl -n \"$NS\" get hpa keda-hpa-sim", (SCRIPTS / "apply-keda.sh").read_text())

    def test_the_cluster_workflow_smoke_tests_keda_on_its_own_cluster(self):
        text = (ROOT / ".github/workflows/cluster.yml").read_text()
        jobs = re.split(r"^  (?=[a-z-]+:\n)", text.split("\njobs:\n", 1)[1], flags=re.M)
        keda = next(j for j in jobs if j.startswith("keda-smoke:"))
        self.assertIn("scripts/smoke-keda.sh", keda)
        self.assertNotIn("scripts/smoke.sh", keda)   # the HPA's smoke test applies an HPA to the same Deployment
        self.assertIn("scripts/cluster-up.sh", keda)

    def test_the_run_workflow_offers_every_policy_the_run_script_takes(self):
        text = (ROOT / ".github/workflows/cluster-run.yml").read_text()
        for policy in ("static-N", "hpa-SIGNAL", "keda-SIGNAL", "external-SIGNAL", "predict-SIGNAL"):
            self.assertIn(policy, text)
        for signal in ("concurrency", "queue", "utilization"):
            self.assertTrue((DEPLOY / "hpa" / f"{signal}.yaml").exists() and (DEPLOY / "keda" / f"{signal}.yaml").exists()
                            and (DEPLOY / "hpa-predict" / f"{signal}.yaml").exists())
            self.assertIn(signal, text)

    def test_a_pull_request_proves_the_runner_on_the_hpa_and_the_predictive_autoscaler(self):
        text = (ROOT / ".github/workflows/cluster-run.yml").read_text()
        self.assertIn("""fromJSON(inputs.policies || '["hpa-concurrency","predict-concurrency"]')""", text)
        self.assertIn("kubectl -n iab logs deployment/forecaster", text)
        # docs/cluster.md said "through one policy" in one place, and named predict-concurrency alone in another
        docs = " ".join((ROOT / "docs/cluster.md").read_text().split())
        self.assertIn("replays the one-minute `smoke` workload through `hpa-concurrency` and `predict-concurrency`", docs)
        self.assertNotIn("workload through one policy", docs)

    def test_keda_asks_the_same_prometheus(self):
        for path in (DEPLOY / "keda").glob("*.yaml"):
            self.assertIn("serverAddress: http://prometheus.monitoring.svc:9090", path.read_text())



class AdapterExternalTests(unittest.TestCase):
    """The adapter can serve each signal's sum as an external metric: KEDA's arithmetic on the adapter's path."""

    def test_the_adapter_sums_every_recorded_series_as_an_external_metric(self):
        monitoring = (DEPLOY / "monitoring.yaml").read_text()
        rules = monitoring.split("externalRules:", 1)[1].split("---", 1)[0]
        self.assertIn("'sum(<<.Series>>{<<.LabelMatchers>>}) by (<<.GroupBy>>)'", rules)
        self.assertIn('as: "${1}_sum"', rules)
        self.assertNotIn("pod: {resource: pod}", rules)   # summed over the namespace's pods, not per pod
        recorded = set(re.findall(r"record: iab_(\w+)", monitoring))
        self.assertEqual(set(re.search(r'iab_\(([a-z|]+)\)', rules).group(1).split("|")), recorded)

    def test_the_hpa_may_read_exactly_the_three_sums_and_the_three_forecasts(self):
        text = (DEPLOY / "adapter-external.yaml").read_text()
        self.assertIn("resources: [concurrency_sum, queue_sum, utilization_sum, forecast_concurrency, forecast_queue, "
                      "forecast_utilization]", text)
        self.assertIn("verbs: [get, list]", text)
        self.assertNotRegex(text, r"(verbs|resources|apiGroups):\s*\[?\s*[\"']?\*")

    def test_every_signal_has_an_external_hpa_with_the_hpas_target_bounds_and_window(self):
        self.assertEqual(sorted(p.name for p in (DEPLOY / "hpa-external").glob("*.yaml")),
                         sorted(p.name for p in (DEPLOY / "hpa").glob("*.yaml")))
        for path in (DEPLOY / "hpa-external").glob("*.yaml"):
            text, hpa = path.read_text(), (DEPLOY / "hpa" / path.name).read_text()
            with self.subTest(file=path.name):
                self.assertIn(f"metric: {{name: {path.stem}_sum}}", text)
                self.assertIn("type: External", text)
                self.assertEqual(re.search(r"averageValue: (\S+)\}", text).group(1), re.search(r"averageValue: (\S+)\}", hpa).group(1))
                for line in ("minReplicas: ${MIN_REPLICAS}", "maxReplicas: ${MAX_REPLICAS}",
                             "scaleDown: {stabilizationWindowSeconds: ${DOWN_WINDOW_S}}"):
                    self.assertIn(line, text)

    def test_the_external_script_substitutes_what_its_manifests_use_with_the_hpas_defaults(self):
        script = (SCRIPTS / "apply-external.sh").read_text()
        used = set()
        for path in (DEPLOY / "hpa-external").glob("*.yaml"):
            used |= set(re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", path.read_text()))
        self.assertEqual(used, set(re.findall(r"\$\{([A-Z_]+)\}", re.search(r"envsubst '([^']*)'", script).group(1))))
        self.assertEqual(re.search(r"export (MIN_REPLICAS=.*)", script).group(1),
                         re.search(r"export (MIN_REPLICAS=.*)", (SCRIPTS / "apply-hpa.sh").read_text()).group(1))
        self.assertIn("kubectl get namespace keda", script)   # refuses a cluster where KEDA owns the API

    def test_an_external_run_waits_for_the_hpa_to_read_the_sum_from_the_adapter(self):
        run = (SCRIPTS / "run.sh").read_text()
        self.assertIn("external-*)", run)
        branch = run.split('elif [ "$scaler" = external ]; then', 1)[1].split("else", 1)[0]
        self.assertIn('scripts/apply-external.sh "$signal"', branch)
        self.assertIn("hpa=sim values=('{.status.currentMetrics[0].external.current.averageValue}')", branch)
        self.assertNotIn("deploy-keda", branch)

    def test_the_smoke_job_checks_the_external_path_after_the_pods_metric_and_never_beside_keda(self):
        text = (ROOT / ".github/workflows/cluster.yml").read_text()
        smoke = text.split("\n  smoke:\n", 1)[1].split("\n  keda-smoke:\n", 1)[0]
        self.assertLess(smoke.index("scripts/smoke.sh"), smoke.index("scripts/smoke-external.sh"))
        self.assertNotIn("keda", smoke)

    def test_the_external_api_is_registered_apart_from_the_monitoring_every_run_applies(self):
        self.assertNotIn("external.metrics.k8s.io", (DEPLOY / "monitoring.yaml").read_text().split("externalRules:")[0])
        self.assertIn("name: v1beta1.external.metrics.k8s.io", (DEPLOY / "adapter-external.yaml").read_text())


if __name__ == "__main__":
    unittest.main()


class ForecasterManifestTests(unittest.TestCase):
    def test_the_forecaster_meets_the_restricted_standard(self):
        text = (DEPLOY / "forecaster.yaml").read_text()
        for setting in ("runAsNonRoot: true", "allowPrivilegeEscalation: false", 'capabilities: {drop: ["ALL"]}',
                        "readOnlyRootFilesystem: true", "RuntimeDefault", "automountServiceAccountToken: false"):
            with self.subTest(setting=setting):
                self.assertIn(setting, text)
        self.assertIn("namespace: iab", text)

    def test_its_variables_are_the_ones_its_script_substitutes_and_sets(self):
        used = set(re.findall(r"\$\{([A-Z_]+)\}", (DEPLOY / "forecaster.yaml").read_text()))
        script = (SCRIPTS / "deploy-forecaster.sh").read_text()
        listed = set(re.findall(r"\$\{([A-Z_]+)\}", re.search(r"envsubst '([^']*)'", script).group(1)))
        self.assertEqual(used, listed)
        for name in listed:
            self.assertRegex(script, rf"export {name}=")

    def test_it_runs_the_command_with_the_hpas_period_on_the_port_it_names(self):
        text = (DEPLOY / "forecaster.yaml").read_text()
        self.assertIn('"forecaster"', text)
        self.assertIn('"--period", "15"', text)
        self.assertIn('"--port", "9100"', text)
        self.assertIn("containerPort: 9100", text)

    def test_the_horizon_defaults_to_the_pod_startup(self):
        self.assertIn('HORIZON_S="${HORIZON_S:-${STARTUP_S:-45}}"', (SCRIPTS / "deploy-forecaster.sh").read_text())


class ForecastPathTests(unittest.TestCase):
    def test_prometheus_scrapes_the_forecaster_on_its_port(self):
        monitoring = (DEPLOY / "monitoring.yaml").read_text()
        job = monitoring[monitoring.index("job_name: forecaster"):]
        self.assertIn("regex: forecaster, action: keep", job)
        self.assertIn('regex: "9100", action: keep', job)
        self.assertIn("app: forecaster", (DEPLOY / "forecaster.yaml").read_text())

    def test_the_adapter_serves_each_forecast_the_controller_publishes(self):
        from inference_autoscaling_bench.forecaster import CLUSTER_SIGNALS, Step, exposition
        monitoring = (DEPLOY / "monitoring.yaml").read_text()
        served = set(re.search(r'iab_forecast_\(([a-z|]+)\)', monitoring).group(1).split("|"))
        self.assertEqual(served, set(CLUSTER_SIGNALS))
        published = exposition(Step(0, 1.0, 1.0, {s: 1.0 for s in CLUSTER_SIGNALS}), 1, 0)
        for signal in CLUSTER_SIGNALS:
            self.assertIn(f"\niab_forecast_{signal} ", "\n" + published)

    def test_the_hpa_may_read_each_forecast_and_nothing_wider(self):
        text = (DEPLOY / "adapter-external.yaml").read_text()
        resources = re.search(r"resources: \[([^\]]*)\]", text).group(1).replace(" ", "").split(",")
        for signal in ("concurrency", "queue", "utilization"):
            self.assertIn(f"forecast_{signal}", resources)
            self.assertIn(f"{signal}_sum", resources)
        self.assertNotIn("*", resources)


class PredictHpaTests(unittest.TestCase):
    def test_every_signal_on_the_cluster_has_a_predictive_hpa(self):
        from inference_autoscaling_bench.forecaster import CLUSTER_SIGNALS
        self.assertEqual(sorted(p.stem for p in (DEPLOY / "hpa-predict").glob("*.yaml")), sorted(CLUSTER_SIGNALS))

    def test_it_reads_the_signal_and_its_forecast_at_the_hpas_target(self):
        for path in (DEPLOY / "hpa-predict").glob("*.yaml"):
            text = path.read_text()
            hpa = (DEPLOY / "hpa" / path.name).read_text()
            with self.subTest(signal=path.stem):
                self.assertEqual(re.findall(r"metric: \{name: (\w+)\}", text), [path.stem, f"forecast_{path.stem}"])
                target = re.search(r"averageValue: (\"?[\w.]+\"?)", hpa).group(1)
                self.assertEqual(re.findall(r"averageValue: (\"?[\w.]+\"?)", text), [target, target])
                self.assertIn("type: Pods", text)
                self.assertIn("type: External", text)

    def test_it_has_the_hpas_bounds_window_and_name(self):
        for path in (DEPLOY / "hpa-predict").glob("*.yaml"):
            text = path.read_text()
            hpa = (DEPLOY / "hpa" / path.name).read_text()
            with self.subTest(signal=path.stem):
                for line in ("minReplicas: ${MIN_REPLICAS}", "maxReplicas: ${MAX_REPLICAS}",
                             "scaleDown: {stabilizationWindowSeconds: ${DOWN_WINDOW_S}}", "name: sim\n"):
                    self.assertIn(line, text)
                    self.assertIn(line, hpa)

    def test_the_script_substitutes_what_the_manifests_use_with_the_hpas_defaults(self):
        used = set()
        for path in (DEPLOY / "hpa-predict").glob("*.yaml"):
            used |= set(re.findall(r"\$\{([A-Z_]+)\}", path.read_text()))
        script = (SCRIPTS / "apply-predict.sh").read_text()
        listed = set(re.findall(r"\$\{([A-Z_]+)\}", re.search(r"envsubst '([^']*)'", script).group(1)))
        self.assertEqual(used, listed)
        defaults = re.search(r"export (MIN_REPLICAS=.*)", script).group(1)
        self.assertEqual(defaults, re.search(r"export (MIN_REPLICAS=.*)", (SCRIPTS / "apply-hpa.sh").read_text()).group(1))

    def test_the_script_deploys_the_forecaster_and_refuses_a_cluster_with_keda(self):
        script = (SCRIPTS / "apply-predict.sh").read_text()
        self.assertIn("scripts/deploy-forecaster.sh", script)
        self.assertIn("kubectl get namespace keda", script)
        self.assertIn("deploy/adapter-external.yaml", script)


class PredictRunTests(unittest.TestCase):
    def test_a_predict_run_applies_the_predictive_autoscaler(self):
        run = (SCRIPTS / "run.sh").read_text()
        self.assertIn('predict-*)     replicas="${MIN_REPLICAS:-2}"; signal="${policy#predict-}"; scaler=predict ;;', run)
        branch = run.split('elif [ "$scaler" = predict ]; then', 1)[1].split("elif", 1)[0]
        self.assertIn('scripts/apply-predict.sh "$signal"', branch)

    def test_it_waits_for_both_metrics_before_the_first_request(self):
        run = (SCRIPTS / "run.sh").read_text()
        branch = run.split('elif [ "$scaler" = predict ]; then', 1)[1].split("elif", 1)[0]
        self.assertIn('@.type=="Pods"', branch)
        self.assertIn('@.type=="External"', branch)
        self.assertIn('for value in "${values[@]}"; do', run)
        self.assertLess(run.index('for value in "${values[@]}"'), run.index("cluster-run --policy"))

    def test_the_script_parses(self):
        subprocess.run(["bash", "-n", str(SCRIPTS / "run.sh")], check=True)


class PredictSmokeTests(unittest.TestCase):
    def test_the_cluster_workflow_smoke_tests_the_predictive_path_after_building_its_image(self):
        text = (ROOT / ".github/workflows/cluster.yml").read_text()
        smoke = text.split("keda-smoke:", 1)[0]
        self.assertIn("run: scripts/smoke-predict.sh", smoke)
        self.assertLess(smoke.index("scripts/build-client.sh"), smoke.index("scripts/smoke-predict.sh"))
        self.assertLess(smoke.index("scripts/smoke-external.sh"), smoke.index("scripts/smoke-predict.sh"))

    def test_the_smoke_test_checks_every_hop(self):
        text = (SCRIPTS / "smoke-predict.sh").read_text()
        for hop in ("scripts/apply-predict.sh concurrency", "iab_forecast_looks_total",
                    "external.metrics.k8s.io/v1beta1/namespaces/$NS/forecast_concurrency", 'hpa_reads_both'):
            self.assertIn(hop, text)

    def test_the_smoke_workflow_runs_when_the_package_changes(self):
        # the forecaster is the package, so a change to it must prove the predictive path again
        text = (ROOT / ".github/workflows/cluster.yml").read_text()
        self.assertIn('"inference_autoscaling_bench/**"', text)
