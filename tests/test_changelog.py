from __future__ import annotations

import json
import re
import unittest
from datetime import date
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
VERSION_HEADING = re.compile(r"## (\d+\.\d+\.\d+) - (\d{4}-\d{2}-\d{2})")
RELEASE_HEADING = re.compile(r"^## ", re.MULTILINE)
RELEASE_LINK = re.compile(r"\.\./\.\./(CHANGELOG(?:\.zh-CN)?\.md)#([^)\s]+)")
ANCHOR = re.compile(r'<a (?:name|id)="([^"]+)"></a>')
SECTION_HEADING = re.compile(r"^### (.+)$", re.MULTILINE)
SECTIONS = {
    "en": {
        "Improvements": "improvements",
        "Fixes": "fixes",
        "Upgrade and compatibility": "upgrade",
        "Security": "security",
    },
    "zh-CN": {"改进": "improvements", "修复": "fixes", "升级与兼容": "upgrade", "安全": "security"},
}
LEGACY_ANCHORS = {
    "en": ("release-guide", "060"),
    "zh-CN": ("版本概览", "060"),
}


class ChangelogTests(unittest.TestCase):
    def test_release_openings_give_matching_host_support(self):
        versions = {}
        for path, prefix, later in (
            ("CHANGELOG.md", r"Supports (only )?", " and later"),
            ("CHANGELOG.zh-CN.md", r"(仅)?支持 ", " 及更高版本"),
        ):
            entries = RELEASE_HEADING.split((ROOT / path).read_text(encoding="utf-8"))[1:]
            versions[path] = []
            for entry in entries:
                heading, _, body = entry.partition("\n")
                opening = re.match(prefix + r"DSH (\d+\.\d+\.\d+(?:-[\w.-]*\w)?)", body.lstrip())
                self.assertIsNotNone(opening, f"{path} {heading} must open with the supported DSH version")
                only, version = opening.groups()
                newer = opening.string[opening.end():].startswith(later)
                self.assertFalse(only and newer, heading)
                versions[path].append((version, bool(only), newer))
        self.assertEqual(versions["CHANGELOG.md"], versions["CHANGELOG.zh-CN.md"])
        package = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(versions["CHANGELOG.md"][0], (package["engines"]["dsh"].removeprefix(">="), False, True))

    def release_outline(
        self, markdown: str, language: str
    ) -> list[tuple[str, date, tuple[str, ...]]]:
        entries = RELEASE_HEADING.split(markdown)
        self.assertGreaterEqual(len(entries) - 1, 19, "Keep the 19 releases through 0.10.1")
        outline = []
        for entry in entries[1:]:
            heading, _, body = entry.partition("\n")
            with self.subTest(language=language, heading=heading):
                match = VERSION_HEADING.fullmatch(f"## {heading}")
                self.assertIsNotNone(match, "Use a version and an ISO date in every release heading")
                version, published = match.groups()
                paragraph = body.strip().split("\n\n", 1)[0]
                self.assertTrue(paragraph, "Open each release with a brief summary")
                self.assertFalse(
                    paragraph.startswith(("#", "-", "* ", "+ ", ">", "<", "```", "~~~"))
                    or re.match(r"^\d+[.)]\s", paragraph),
                    "Put the reader summary before subheadings, lists and links",
                )
                endings = (".", "!", "?") if language == "en" else ("。", "！", "？")
                self.assertTrue(paragraph.endswith(endings), "Use a complete opening sentence")
                section_names = SECTION_HEADING.findall(body)
                self.assertLessEqual(len(section_names), len(SECTIONS[language]))
                self.assertEqual(len(set(section_names)), len(section_names), "Repeated release section")
                self.assertTrue(all(name in SECTIONS[language] for name in section_names))
                outline.append(
                    (version, date.fromisoformat(published), tuple(SECTIONS[language][name] for name in section_names))
                )
        versions = [tuple(int(piece) for piece in version.split(".")) for version, _, _ in outline]
        self.assertEqual(versions, sorted(set(versions), reverse=True), "List unique releases newest first")
        dates = [published for _, published, _ in outline]
        self.assertEqual(dates, sorted(dates, reverse=True))
        return outline

    def test_bilingual_release_outline_and_current_version(self):
        current = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))["version"]
        outlines = {}
        release_links = {
            (file, anchor)
            for notes in (ROOT / "docs" / "releases").glob("*.md")
            for file, anchor in RELEASE_LINK.findall(notes.read_text(encoding="utf-8"))
        }
        for language, path in (("en", "CHANGELOG.md"), ("zh-CN", "CHANGELOG.zh-CN.md")):
            with self.subTest(language=language):
                markdown = (ROOT / path).read_text(encoding="utf-8")
                outline = self.release_outline(markdown, language)
                self.assertEqual(outline[0][0], current, "Record the package version first")
                aliases = set(ANCHOR.findall(markdown))
                self.assertTrue(set(LEGACY_ANCHORS[language]) <= aliases, "Keep legacy anchor aliases")
                heading_anchors = {
                    f"{version.replace('.', '')}---{published.isoformat()}"
                    for version, published, _ in outline
                }
                for file, anchor in release_links:
                    if file == path:
                        self.assertIn(anchor, heading_anchors | aliases, f"Broken release link in {path}")
                outlines[language] = outline
        if len(outlines) == 2:
            self.assertEqual(outlines["en"], outlines["zh-CN"], "Align versions, dates and section order")


if __name__ == "__main__":
    unittest.main()
