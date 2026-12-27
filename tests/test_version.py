"""版本號一致性測試：__version__ 為唯一來源，CHANGELOG 與 pyproject.toml 須與其同步。"""

import re
import sys
import tomllib
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "utils"))

import update_osm_postcode as uop  # noqa: E402

RELEASE_HEADING_RE = re.compile(r"^## \[(\d+\.\d+\.\d+)\] - \d{4}-\d{2}-\d{2}$", re.M)


class VersionTest(unittest.TestCase):
    def test_latest_changelog_release_matches_version(self) -> None:
        changelog = (PROJECT_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")

        releases = RELEASE_HEADING_RE.findall(changelog)

        self.assertTrue(releases, "CHANGELOG.md 沒有任何已發布版本")
        self.assertEqual(releases[0], uop.__version__)

    def test_pyproject_reads_version_from_script(self) -> None:
        with open(PROJECT_ROOT / "pyproject.toml", "rb") as f:
            config = tomllib.load(f)

        self.assertNotIn("version", config["project"])
        self.assertIn("version", config["project"]["dynamic"])
        self.assertEqual(
            config["tool"]["setuptools"]["dynamic"]["version"],
            {"attr": "update_osm_postcode.__version__"},
        )


if __name__ == "__main__":
    unittest.main()
