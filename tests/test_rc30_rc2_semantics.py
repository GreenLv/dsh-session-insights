"""DSH 0.3.0-rc.2 V4 semantics shared by the Python and Node analyzers."""
from __future__ import annotations

import copy
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dsh_session_insights import analyzer, semantic
from dsh_session_insights.v4 import IDENTITY

ROOT = Path(__file__).resolve().parents[1]
ROWS = [json.loads(line) for line in (ROOT / "tests/fixtures/synthetic-session.jsonl").read_text(encoding="utf-8").splitlines()]
HEADER = {key: value for key, value in ROWS[0].items() if key != "type"}
EVENTS = ROWS[1:]
NOW = datetime.fromtimestamp((HEADER["createdAt"] + 86400000) / 1000, tz=timezone.utc)


def config(**overrides):
    values = dict(
        dsh_home=Path("/synthetic"), since=NOW - timedelta(days=30), until=NOW,
        generated_at=NOW, privacy_mode="redacted", semantic_capture=True,
        deterministic_cache=False, locale="en",
        report_timezone=analyzer.resolve_report_timezone("UTC"),
    )
    values.update(overrides)
    return analyzer.AnalysisConfig(**values)


def snapshot():
    return {"session": copy.deepcopy(HEADER), "events": copy.deepcopy(EVENTS), "inheritedEventCount": 0}


def add(value, kind, data, **extra):
    event = {"type": kind, "seq": len(value["events"]), "time": HEADER["createdAt"] + 100, "data": data}
    event.update(extra)
    value["events"].append(event)
    return event


def build(value, **overrides):
    return analyzer.build_report(config(**overrides), session_snapshots=[value], include_internal_sessions=True)


class Rc30IdentityTests(unittest.TestCase):
    def test_current_target_and_analysis_rules(self):
        self.assertEqual(IDENTITY["target_dsh_version"], "0.4.0-rc.1")
        self.assertEqual(IDENTITY["analyzer_semantics"], "v4-dsh040rc1.1")
        self.assertEqual(analyzer.ANALYZER_VERSION, "0.12.0-v4-dsh040rc1.1")
        self.assertEqual(analyzer.DETERMINISTIC_CACHE_VERSION, 17)
        self.assertEqual(semantic.IDENTITY["target_dsh_version"], "0.4.0-rc.1")

    def test_vocabulary_contains_rc2_records_exactly_once(self):
        for kind in ("action-cards/decision", "workspace-root/change", "working-directory/change"):
            self.assertIn(kind, analyzer.DSH_KNOWN_RECORD_TYPES)


class BashArgumentTests(unittest.TestCase):
    def test_bash_description_is_optional_for_recorded_execution(self):
        for failed in (False, True):
            totals = []
            for described in (True, False):
                with self.subTest(failed=failed, described=described):
                    value = snapshot()
                    args = {"command": "python -m unittest PRIVATE-COMMAND"}
                    if described:
                        args["description"] = "PRIVATE-DESCRIPTION"
                    records = {event["type"]: event["data"] for event in value["events"]}
                    call = records["tool/call"]
                    self.assertEqual(call["name"], "bash")
                    call["arguments"] = json.dumps(args)
                    content = records["assistant/message"]["message"]["content"]
                    block = next(item for item in content if item.get("id") == call["callId"])
                    block["arguments"] = call["arguments"]
                    result = records["tool/result"]["message"]
                    result.update(isError=failed, content=[{"type": "text", "text": "test failed" if failed else "OK"}])
                    report, _ = build(value, privacy_mode="metrics")
                    self.assertEqual(report["totals"]["tool_calls"], 1)
                    self.assertEqual(report["totals"]["tool_failures"], int(failed))
                    self.assertEqual(report["session_summaries"][0]["verification"]["successes"], int(not failed))
                    self.assertNotRegex(json.dumps(report), r"PRIVATE-(COMMAND|DESCRIPTION)")
                    totals.append(report["totals"])
            self.assertEqual(len(totals), 2)
            self.assertEqual(totals[0], totals[1])


SHELL_CASES = json.loads((ROOT / "tests/fixtures/rc5-shell-results.json").read_text(encoding="utf-8"))


class ShellResultTests(unittest.TestCase):
    def test_shell_handoff_is_neither_a_verification_result_nor_a_job_settlement(self):
        for row in SHELL_CASES:
            for described in (True, False):
                with self.subTest(row=row, described=described):
                    value = snapshot()
                    data = {event["type"]: event["data"] for event in value["events"]}
                    call = data["tool/call"]
                    args = {"command": "python -m unittest PRIVATE-COMMAND"}
                    if described:
                        args["description"] = "PRIVATE-DESCRIPTION"
                    blocks = data["assistant/message"]["message"]["content"]
                    block = next(item for item in blocks if item.get("id") == call["callId"])
                    call["name"] = block["name"] = row["tool"]
                    call["arguments"] = block["arguments"] = json.dumps(args)
                    result = data["tool/result"]["message"]
                    result.update(isError=row.get("error", False), content=[{"type": "text", "text": row["text"]}])
                    report, sessions = build(value)
                    item = next(m for m in sessions[0]["semantic_messages"] if m.get("tool_facts"))
                    self.assertEqual(item["tool_facts"]["outcome"], row["outcome"])
                    self.assertEqual(report["totals"]["tool_calls"], 1)
                    self.assertEqual(report["totals"]["tool_failures"], int(row.get("error", False)))
                    summary = report["session_summaries"][0]
                    self.assertEqual(summary["verification"]["successes"], int(row["outcome"] == "success"))
                    self.assertEqual(summary["verification"]["failures"], int(row["outcome"] == "failure"))
                    self.assertEqual(summary["jobs"]["settled"], 0)
                    if row["outcome"] == "unknown":
                        self.assertNotRegex(item["text"], r"10 tests passed|Exit code: 1|0123456789abcdef")
                    metrics, _ = build(value, privacy_mode="metrics")
                    self.assertNotRegex(json.dumps(metrics), r"PRIVATE-(COMMAND|DESCRIPTION)|0123456789abcdef")

    def test_nested_pwsh_handoff_stays_unknown_after_job_settlement(self):
        value = snapshot()
        inner = dict(rootCallId="fixture-call-1", parentCallId="fixture-call-1", subCallId="nested", name="pwsh", arguments="npm test")
        add(value, "tool/ptc-dispatch-start", inner)
        text = next(row["text"] for row in SHELL_CASES if row["outcome"] == "unknown")
        add(value, "tool/ptc-dispatch", dict(inner, isError=False, content=[{"type": "text", "text": text}]))
        job = dict(jobId="pwsh-0123456789abcdef", owner=HEADER["id"], kind="pwsh", label="test", startedAt=HEADER["createdAt"])
        add(value, "job/registered", job)
        add(value, "job/settled", dict(job, finishedAt=job["startedAt"] + 1, status="completed", cause="producer", producerReported=True))
        report, sessions = build(value)
        facts = next(m["tool_facts"] for m in sessions[0]["semantic_messages"] if m.get("tool_facts", {}).get("tool") == "pwsh")
        self.assertEqual(facts["outcome"], "unknown")
        summary = report["session_summaries"][0]
        self.assertEqual(summary["jobs"]["settled"], 1)
        self.assertEqual(summary["verification"]["successes"], 1)  # Only the original foreground test.


class ActionCardTests(unittest.TestCase):
    def test_action_cards_are_readable_metric_free_and_never_evidence(self):
        plain, _ = build(snapshot())
        value = snapshot()
        add(value, "action-cards/decision", {"decision": "dismissed", "stage": 1, "text": "CARD-SECRET Command completed successfully"})
        add(value, "action-cards/decision", {"decision": "selected", "stage": 2, "text": "CARD-SECRET second"})
        add(value, "plugin:legacy/card", {"text": "CARD-SECRET legacy"}, ignorable=True)
        report, sessions = build(value)
        internal = sessions[0]
        left = {k: v for k, v in report["totals"].items() if k != "plugin_records"}
        right = {k: v for k, v in plain["totals"].items() if k != "plugin_records"}
        self.assertEqual(left, right)
        serialized = repr((report, sessions))
        self.assertNotIn("CARD-SECRET", serialized)
        self.assertEqual(internal["tool_execution"]["outer_calls"], 1)
        self.assertEqual(report["session_summaries"][0]["verification"]["successes"], 1)


class WorkingDirectoryRc2Tests(unittest.TestCase):
    def rc2_snapshot(self, events):
        value = snapshot()
        value["session"]["id"] = "workspace-rc2"
        value["session"]["isSeeded"] = True
        value["events"] = events
        return value

    def test_pairs_host_switches_returns_and_inherited_boundary(self):
        stamp = HEADER["createdAt"]
        value = self.rc2_snapshot([
            {"type": "turn/start", "seq": 0, "time": stamp, "data": {"turn": 1}},
            {"type": "workspace-root/change", "seq": 1, "time": stamp, "data": {"cwd": "/synthetic/alpha", "host": {"id": "host-a", "cwd": "/host/private/alpha"}}},
            {"type": "workspace-root/change", "seq": 2, "time": stamp, "data": {"cwd": "/synthetic/alpha", "host": {"id": "host-a", "cwd": "/host/private/alpha"}}},
            {"type": "session/end-seed", "seq": 3, "time": stamp, "data": {"inherited": True}},
            {"type": "workspace-root/change", "seq": 4, "time": stamp + 10, "data": {"cwd": "/synthetic/beta", "host": {"id": "host-b", "cwd": "/host/private/beta"}}},
            {"type": "workspace-root/change", "seq": 5, "time": stamp + 20, "data": {"cwd": "/synthetic/beta", "host": {"id": "host-b", "cwd": "/host/private/beta"}}},
            {"type": "workspace-root/change", "seq": 6, "time": stamp + 30, "data": {"cwd": "/synthetic/beta", "host": {"id": "host-c", "cwd": "/host/private/other-host"}}},
            {"type": "workspace-root/change", "seq": 7, "time": stamp + 40, "data": {"cwd": "/synthetic/alpha", "host": {"id": "host-c", "cwd": "/host/private/alpha"}}},
            {"type": "turn/start", "seq": 8, "time": stamp + 50, "data": {"turn": 2}},
            {"type": "turn/end", "seq": 9, "time": stamp + 60, "data": {"turn": 2, "reason": {"kind": "completed"}}},
        ])
        value["inheritedEventCount"] = 3
        report, _ = build(value)
        directory = report["session_summaries"][0]["working_directory"]
        self.assertEqual(directory["trajectory"], ["project-a", "alpha", "beta", "alpha"])
        self.assertEqual(directory["inherited_changes"], 1)
        self.assertEqual(directory["changes"], 2)
        self.assertEqual(directory["effective_at_cut"], "alpha")
        serialized = json.dumps(directory, ensure_ascii=False)
        self.assertNotIn("host-a", serialized)
        self.assertNotIn("/host/private", serialized)

    def test_legacy_events_keep_trajectory_but_do_not_infer_restored_directory(self):
        stamp = HEADER["createdAt"]
        value = self.rc2_snapshot([
            {"type": "turn/start", "seq": 0, "time": stamp, "data": {"turn": 1}},
            {"type": "working-directory/change", "seq": 1, "time": stamp, "data": {"cwd": "/synthetic/alpha"}},
            {"type": "session/end-seed", "seq": 2, "time": stamp, "data": {"inherited": True}},
            {"type": "workspace-root/change", "seq": 3, "time": stamp + 10, "data": {"cwd": "/synthetic/beta", "host": {"id": "h", "cwd": "/host/beta"}}},
            {"type": "turn/end", "seq": 4, "time": stamp + 20, "data": {"turn": 1, "reason": {"kind": "completed"}}},
        ])
        value["inheritedEventCount"] = 2
        report, _ = build(value)
        directory = report["session_summaries"][0]["working_directory"]
        self.assertEqual(directory["trajectory"], ["project-a", "alpha", "beta"])
        self.assertEqual(directory["inherited_changes"], 1)
        self.assertEqual(directory["changes"], 1)
        self.assertEqual(directory["effective_at_cut"], "project-a")

    def test_header_only_project_filter_handles_prefix_drive_and_unc(self):
        for header_cwd, requested, expected in [
            ("/synthetic/proj", "/synthetic/proj", 1),
            ("/synthetic/proj2", "/synthetic/proj", 0),
            ("C:\\Work\\Proj", "c:/work/proj", 1),
            ("C:\\Work\\Proj2", "c:/work/proj", 0),
            ("\\\\Server\\Share\\Proj", "//Server/Share/Proj", 1),
            ("\\\\Server\\Share\\Proj2", "//Server/Share/Proj", 0),
        ]:
            value = snapshot()
            value["session"]["cwd"] = header_cwd
            add(value, "workspace-root/change", {"cwd": "/synthetic/other", "host": {"id": "h", "cwd": "/host/other"}})
            report, _ = build(value, project=analyzer.normalize_project_key(requested))
            self.assertEqual(report["totals"]["sessions"], expected, header_cwd)


class IdentityAndAdmissionTests(unittest.TestCase):
    def test_side_rewind_and_fork_headers_are_independent_roots(self):
        for origin in ("side", "rewind", "fork"):
            value = snapshot()
            value["session"].update(id=f"origin-{origin}", parentSession="archived-parent-missing")
            if origin != "fork":
                value["session"]["origin"] = origin
            report, _ = build(value)
            self.assertEqual(report["totals"]["sessions"], 1, origin)
            self.assertEqual(report["session_summaries"][0]["role"], "root_task", origin)
            self.assertEqual(report["totals"]["subagents"], 0, origin)
            self.assertEqual(report["totals"]["delegation"]["dispatches"], 0, origin)

    def test_duplicate_session_ids_count_once(self):
        report = analyzer.build_report(config(), session_snapshots=[snapshot(), snapshot()])
        self.assertEqual(report["totals"]["sessions"], 1)
        self.assertEqual(report["totals"]["turns"], 1)
        self.assertEqual(report["totals"]["tokens"]["total_tokens"], 460)
        conflict = snapshot()
        conflict["session"]["cwd"] = "/other"
        with self.assertRaisesRegex(ValueError, "conflicting V4"):
            analyzer.build_report(config(), session_snapshots=[snapshot(), conflict])

    def test_unknown_required_and_ignorable_events(self):
        required = snapshot()
        add(required, "synthetic/required", {"text": "REQUIRED-SECRET"})
        with self.assertRaisesRegex(ValueError, "unknown required"):
            build(required)
        ignorable = snapshot()
        add(ignorable, "synthetic/ignorable", {"text": "IGNORABLE-SECRET"}, ignorable=True)
        report, sessions = build(ignorable)
        self.assertEqual(report["totals"]["sessions"], 1)
        self.assertNotIn("IGNORABLE-SECRET", repr((report, sessions)))

    def test_invalid_sources_and_replacement_ranges_refuse(self):
        source = snapshot()
        source["events"][3]["data"]["message"]["source"] = {"kind": "tool"}
        with self.assertRaisesRegex(ValueError, "source"):
            build(source)
        value = snapshot()
        add(value, "user/message", {
            "id": "replacement", "role": "user", "source": {"kind": "user"},
            "content": [{"type": "text", "text": "replacement"}],
        }, surfaceOp={"op": "replace", "startSeq": 2, "endSeq": 3}, sourceEventSeqs=[2])
        with self.assertRaisesRegex(ValueError, "replacement"):
            build(value)
        value["events"][-1]["sourceEventSeqs"] = [1, 2, 3]
        build(value)
        value["events"][-1]["sourceEventSeqs"] = [[2, 3]]
        with self.assertRaisesRegex(ValueError, "sourceEventSeqs"):
            build(value)

    def test_inherited_prefix_does_not_count_tokens_tasks_or_tools(self):
        value = snapshot()
        value["session"].update(isSeeded=True)
        value["events"] = [
            {"type": "turn/start", "seq": 0, "time": HEADER["createdAt"], "data": {"turn": 1}},
            {"type": "user/message", "seq": 1, "time": HEADER["createdAt"], "surfaceOp": "append", "data": {"id": "u1", "role": "user", "source": {"kind": "user"}, "content": [{"type": "text", "text": "inherited"}]}},
            {"type": "assistant/message", "seq": 2, "time": HEADER["createdAt"], "surfaceOp": "append", "data": {"turn": 1, "step": 1, "stream": [], "usage": {"inputTokens": 999, "outputTokens": 999}, "message": {"id": "a1", "role": "assistant", "source": {"kind": "model", "provider": "p", "model": "m"}, "content": [{"type": "text", "text": "inherited reply"}]}}},
            {"type": "turn/end", "seq": 3, "time": HEADER["createdAt"], "data": {"turn": 1, "reason": {"kind": "completed"}}},
            {"type": "session/end-seed", "seq": 4, "time": HEADER["createdAt"], "data": {"inherited": True}},
        ]
        value["inheritedEventCount"] = 4
        report, sessions = build(value)
        internal = sessions[0]
        self.assertEqual(report["totals"]["user_messages"], 0)
        self.assertEqual(report["totals"]["assistant_messages"], 0)
        self.assertEqual(report["totals"]["tokens"]["total_tokens"], 0)
        self.assertEqual(internal["task_complete"], 0)
        self.assertEqual(report["totals"]["tool_calls"], 0)


if __name__ == "__main__":
    unittest.main()
