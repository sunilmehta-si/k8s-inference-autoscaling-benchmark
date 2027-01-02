"""A dataset's saved results: one JSON document, and the README and chart that are rendered from it."""
from __future__ import annotations

import json
import math
from pathlib import Path

from . import chart, report
from .policies import Bounds, Static
from .sim import SYNC_PERIOD_S, Run
from .spec import Spec
from .workload import Request, Workload, read_json


def demand_series(trace: list[Request], duration_s: float) -> list[list[float]]:
    """Arrivals per second in each sync period, placed at the middle of the period. A duration that is not a whole
    number of periods ends with a shorter one, divided by its own length: its arrivals are not added to the period
    before, which would overstate that period's rate and leave the chart short of the end."""
    count = max(1, math.ceil(duration_s / SYNC_PERIOD_S))
    bins = [0] * count
    for request in trace:
        bins[min(int(request.arrival // SYNC_PERIOD_S), count - 1)] += 1
    series = []
    for i, arrivals in enumerate(bins):
        start = i * SYNC_PERIOD_S
        width = min(SYNC_PERIOD_S, duration_s - start)
        series.append([round(start + width / 2, 3), arrivals / width])
    return series


def fewest_pods(s: Spec, bounds: Bounds) -> int:
    """The fewest pods this policy keeps: a static pool's size, its spec's own min=, or the matrix's minimum."""
    policy = s.make()
    if isinstance(policy, Static):
        return policy.replicas
    return bounds.min_replicas if s.min_replicas is None else s.min_replicas


def build(title: str, workload: Workload, bounds: Bounds, specs: list[Spec], rows: list[dict], kept: dict[str, Run],
          first_trace: list[Request]) -> dict:
    return {
        "title": title,
        "workload": {"name": workload.name, "duration_s": workload.duration_s, "slo_ttft_s": workload.slo_ttft_s},
        "bounds": {"min_replicas": bounds.min_replicas, "max_replicas": bounds.max_replicas},
        "policies": [{"label": s.label, "text": s.text, "startup_s": s.replica.startup_s, "sync_s": s.sync_s,
                      "min_replicas": fewest_pods(s, bounds)} for s in specs],
        "runs": rows,
        "demand": demand_series(first_trace, workload.duration_s),
        "timelines": {label: [list(row) for row in run.timeline] for label, run in kept.items()},
    }


def write(directory: str | Path, doc: dict) -> None:
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "runs.json").write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    render(directory, doc)


def render(directory: str | Path, doc: dict) -> None:
    directory = Path(directory)
    (directory / "README.md").write_text(report.markdown(doc, report.workloads_link(directory)), encoding="utf-8")
    (directory / "chart.svg").write_text(chart.svg(doc), encoding="utf-8")


def read(directory: str | Path) -> dict:
    return read_json(Path(directory) / "runs.json")
