import json
import re
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from inference_autoscaling_bench import chart

ROOT = Path(__file__).resolve().parent.parent


def legend(svg: str) -> list[str]:
    root = ET.fromstring(svg)
    ns = "{http://www.w3.org/2000/svg}"
    first_panel = min(float(t.get("y")) for t in root.iter(f"{ns}text") if t.get("class") == "t")
    return [t.text for t in root.iter(f"{ns}text") if t.get("class") is None and float(t.get("y")) < first_panel - 10
            and t.get("text-anchor") is None]


class LegendTests(unittest.TestCase):
    def test_every_committed_chart_names_every_policy_it_draws(self):
        # The legend stopped at the right edge: eight committed charts drew two or three policies with no name.
        for path in sorted((ROOT / "results").glob("**/chart.svg")):
            doc = json.loads((path.parent / "runs.json").read_text())
            with self.subTest(chart=str(path.relative_to(ROOT))):
                self.assertEqual(legend(path.read_text()), [p["label"] for p in doc["policies"]])

    def test_a_long_legend_wraps_and_moves_the_panels_down(self):
        doc = json.loads((ROOT / "results/predictive/burst/runs.json").read_text())
        svg = chart.svg(doc)
        rows = sorted({float(y) for y in re.findall(r'<text x="[\d.]+" y="([\d.]+)">', svg)})
        self.assertEqual(rows[:2], [20.0, 38.0])
        self.assertIn('viewBox="0 0 760 578"', svg)
        self.assertIn('<text class="t" x="56" y="62">Requests per second arriving</text>', svg)
        for x in map(float, re.findall(r'<text x="([\d.]+)" y="(?:20|38)">', svg)):
            self.assertLess(x, chart.W - chart.RIGHT)

    def test_a_label_is_escaped(self):
        doc = json.loads((ROOT / "results/signals/runs.json").read_text())
        doc["policies"][0]["label"] = "a<b&c"
        doc["timelines"]["a<b&c"] = doc["timelines"].pop(next(iter(doc["timelines"])))
        ET.fromstring(chart.svg(doc))   # a parse error if not
