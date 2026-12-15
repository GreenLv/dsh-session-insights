"""Keep published screenshot URLs, translations and reviewed image bytes in sync."""

import hashlib
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ReadmeScreenshots(unittest.TestCase):
    def test_localized_screenshots(self):
        catalog = json.loads((ROOT / "screenshots.json").read_text(encoding="utf-8"))
        inventory = (ROOT / "assets/README.md").read_text(encoding="utf-8")
        expected = []
        for doc, lang in (("README.md", "en"), ("README.zh-CN.md", "zh"), ("README.ru-RU.md", "ru")):
            with self.subTest(doc=doc):
                text = (ROOT / doc).read_text(encoding="utf-8")
                paths = [f"assets/screenshots/dashboard-{view}-{lang}.png" for view in ("overview", "sessions")]
                expected.extend(paths)
                urls = re.findall(r"!\[[^\]]+\]\(([^)]+/assets/screenshots/[^)]+)\)", text)
                base = "https://raw.githubusercontent.com/GreenLv/dsh-session-insights/main/"
                self.assertEqual(urls, [base + path for path in paths])
                for path in paths:
                    digest = hashlib.sha256((ROOT / path).read_bytes()).hexdigest()
                    name = Path(path).relative_to("assets").as_posix()
                    self.assertTrue(any(name in line and digest in line for line in inventory.splitlines()), name)
        self.assertCountEqual(catalog, expected)
