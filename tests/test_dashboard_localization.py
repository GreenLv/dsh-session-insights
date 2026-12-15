from __future__ import annotations

import json
import re
import unittest
from html.parser import HTMLParser
from pathlib import Path


TEMPLATE = Path(__file__).parents[1] / "src" / "dsh_session_insights" / "assets" / "dashboard.html"
CJK_RE = re.compile(r"[\u3400-\u9fff]")


class _StaticTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ignored_depth = 0
        self.values: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"style", "script"}:
            self.ignored_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in {"style", "script"}:
            self.ignored_depth -= 1

    def handle_data(self, data: str) -> None:
        value = data.strip()
        if self.ignored_depth == 0 and value and CJK_RE.search(value):
            self.values.append(value)


class DashboardLocalizationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.template = TEMPLATE.read_text(encoding="utf-8")
        match = re.search(
            r"const staticText = new Map\((\[.*?\])\);",
            cls.template,
            flags=re.DOTALL,
        )
        if match is None:
            raise AssertionError("static translation map is missing")
        cls.static_rows = json.loads(match.group(1))
        cls.static_map = {row[0]: row[1] for row in cls.static_rows}

    def test_static_ui_uses_complete_string_lookup(self) -> None:
        self.assertNotIn("englishReplacements", self.template)
        self.assertNotIn("split(source).join(target)", self.template)
        self.assertEqual(len(self.static_rows), len(self.static_map), "duplicate static localization key")
        self.assertEqual(self.static_map["全部项目"], ["All projects", "Все проекты"])
        self.assertEqual(self.static_map["你的工作内容"], ["What you work on", "Над чем вы работаете"])
        self.assertEqual(
            self.static_map["任务族、角色与完成证据"],
            ["Task families, roles, and completion evidence", "Семейства задач, роли и свидетельства завершения"],
        )
        for source, translations in self.static_map.items():
            self.assertEqual(len(translations), 2, f"expected English and Russian for {source}")
            for translation in translations:
                self.assertTrue(translation.strip(), f"empty translation for {source}")
            self.assertNotRegex(translations[1], CJK_RE, f"Russian translation keeps CJK text: {source}")

    def test_every_static_chinese_text_node_has_an_exact_translation(self) -> None:
        parser = _StaticTextParser()
        parser.feed(self.template.split('<script id="report-data"', 1)[0])
        missing = sorted(set(parser.values).difference(self.static_map))
        self.assertEqual(missing, [], f"static UI text lacks exact translations: {missing}")

    def test_dynamic_ui_routes_trilingual_text_explicitly(self) -> None:
        required_contracts = [
            'ui(`前段样本稀疏',
            'Search session titles',
            'Поиск по заголовку',
            'per session on average',
            '"# DSH Session Insights"',
            'Local self-contained report with no network requests.',
            'Локальный автономный отчёт без сетевых запросов.',
            '## Области проектов',
        ]
        for contract in required_contracts:
            self.assertIn(contract, self.template)

    def test_russian_dynamic_labels_cover_primary_views(self) -> None:
        required_contracts = [
            'Семейства задач, роли и использование rollout',
            'Сбои вызовов инструментов',
            'Свидетельства локального содержимого',
            'Первый период',
            'Семантический анализ завершён',
            'Статус внедрения',
        ]
        for contract in required_contracts:
            self.assertIn(contract, self.template)


    def test_every_ui_call_has_three_localized_arguments(self) -> None:
        source = self.template.split('"use strict";', 1)[1]
        calls: list[list[str]] = []
        offset = 0
        while True:
            start = source.find('ui(', offset)
            if start == -1:
                break
            if source[max(0, start - 9):start].endswith('function '):
                offset = start + 3
                continue
            index = start + 3
            depth = 1
            state = 'code'
            args: list[str] = []
            arg_start = index
            while index < len(source) and depth:
                char = source[index]
                if state == 'code':
                    if char in "'\"`":
                        state = char
                    elif char == '(':
                        depth += 1
                    elif char == ')':
                        depth -= 1
                        if depth == 0:
                            break
                    elif char == ',' and depth == 1:
                        args.append(source[arg_start:index])
                        arg_start = index + 1
                    index += 1
                elif state == 'template':
                    if char == '\\':
                        index += 2
                    elif char == '`':
                        state = 'code'
                        index += 1
                    elif char == '$' and source[index + 1:index + 2] == '{':
                        index += 2
                        braces = 1
                        while index < len(source) and braces:
                            if source[index] == '{':
                                braces += 1
                            elif source[index] == '}':
                                braces -= 1
                            index += 1
                    else:
                        index += 1
                else:
                    if char == '\\':
                        index += 2
                    elif char == state:
                        state = 'code'
                        index += 1
                    else:
                        index += 1
            args.append(source[arg_start:index])
            calls.append([arg.strip() for arg in args if arg.strip()])
            offset = index + 1
        self.assertTrue(calls)
        wrong = [args for args in calls if len(args) != 3]
        self.assertEqual(wrong, [], f"ui() must receive zh, en and ru: {wrong}")

    def test_attention_summary_precedes_metrics_and_distinguishes_failures_from_sessions(self) -> None:
        template = self.template
        self.assertLess(template.index('id="attention-summary"'), template.index('id="kpi-hours"'))
        self.assertIn("function renderAttentionSummary(rows, stats = summarize(rows))", template)
        self.assertIn("const failedSessions = rows.reduce(", template)
        self.assertIn("stats.toolFailures > 0", template)
        self.assertIn("查看相关会话", template)
        self.assertIn("重置筛选", template)
        self.assertIn("未发现工具调用失败", template)

    def test_export_metadata_and_limits_track_scope_and_privacy(self) -> None:
        template = self.template
        self.assertIn('id="export-meta"', template)
        self.assertIn('id="export-limits"', template)
        self.assertIn('id="export-limits-text"', template)
        self.assertIn("function renderExportInfo(rows)", template)
        self.assertIn('setText("export-meta"', template)
        self.assertIn("筛选不会删除原 HTML 中的其他会话", template)
        self.assertIn("脱敏抽样不能保证整份报告匿名", template)
        self.assertIn("最多列出 5 个工作流示例", template)

    def test_filtered_and_empty_exports_never_carry_full_scope_analysis(self) -> None:
        self.assertIn("const full = sessions.length > 0 && rows.length === sessions.length;", self.template)
        export_match = re.search(r"function filteredExport\(\) \{.*?\n    \}", self.template, flags=re.DOTALL)
        self.assertIsNotNone(export_match, "filteredExport function is missing")
        export_source = export_match.group(0)
        self.assertIn("full_scope_recommendations: (full ? report.recommendations || [] : [])", export_source)
        self.assertIn("semantic_analysis: full ? report.semantic_analysis || null : null", export_source)
        self.assertIn("semantic_workflows: full ? report.semantic_workflows || [] : []", export_source)
        self.assertIn("semantic_facets: full ? report.semantic_facets || [] : []", export_source)

    def test_filter_and_search_updates_keep_attention_and_export_in_sync(self) -> None:
        apply_match = re.search(r"function applyFilters\(\) \{.*?\n    \}", self.template, flags=re.DOTALL)
        self.assertIsNotNone(apply_match, "applyFilters function is missing")
        apply_source = apply_match.group(0)
        self.assertIn("const rows = currentRows = filteredSessions();", apply_source)
        self.assertIn("renderAttentionSummary(rows, stats);", apply_source)
        self.assertIn("renderExportInfo(rows);", apply_source)
        self.assertIn("showScope(rows);", apply_source)
        self.assertIn('byId("search").addEventListener("input",applyFilters)', self.template)

    def test_responsive_focus_and_failure_marker_contracts(self) -> None:
        template = self.template
        self.assertIn("a:focus-visible", template)
        self.assertIn("@media (max-width: 390px)", template)
        self.assertIn(".attention-line .issue { color: var(--destructive)", template)
        self.assertIn(".export-panel", template)


if __name__ == "__main__":
    unittest.main()
