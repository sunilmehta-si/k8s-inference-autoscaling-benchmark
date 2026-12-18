import re
import unittest
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent


class PythonVersionTests(unittest.TestCase):
    def test_the_readme_badge_lists_the_versions_ci_tests(self):
        ci = (ROOT / ".github/workflows/ci.yml").read_text()
        tested = re.findall(r'"(3\.\d+)"', re.search(r"python: \[([^\]]*)\]", ci).group(1))
        badge = unquote(re.search(r"badge/python-([^-]+)-", (ROOT / "README.md").read_text()).group(1))
        self.assertEqual(badge.split(" | "), tested)

    def test_the_oldest_version_tested_is_the_oldest_the_package_allows(self):
        ci = (ROOT / ".github/workflows/ci.yml").read_text()
        oldest = re.search(r'python: \["(3\.\d+)"', ci).group(1)
        self.assertIn(f'requires-python = ">={oldest}"', (ROOT / "pyproject.toml").read_text())


if __name__ == "__main__":
    unittest.main()
