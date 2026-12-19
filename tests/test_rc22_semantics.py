"""rc.2 semantic regressions: structured approval non-grants and team/mode.

These tests exercise the analyzer contract changes for the DSH rc.2
target: structured codes are matched by their persisted
identity, never by success text, and team configuration never upgrades into
user work, authorization or completion.
"""

from __future__ import annotations

from copy import deepcopy
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dsh_session_insights import analyzer, semantic
from dsh_session_insights.v4 import IDENTITY

ROOT = Path(__file__).resolve().parents[1]


def base_rows() -> list[dict]:
    rows = [
        json.loads(line)
        for line in (ROOT / "tests/fixtures/synthetic-session.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    return rows


def snapshot_with_result_error(error: dict, *, info_variant: bool = False) -> dict:
    """The synthetic base session with the settled tool result carrying one
    structured error object; success text must never overwrite it."""
    rows = base_rows()
    header = dict(rows[0])
    header.pop("type")
    result = rows[6]
    result["data"]["message"]["isError"] = True
    result["data"]["message"]["content"] = [{"type": "text", "text": "Command completed successfully"}]
    if info_variant:
        result["data"]["error"] = {"message": "approval denial", "info": error}
    else:
        result["data"]["error"] = error
    return {"session": header, "events": rows[1:]}


def config_for(session_header: dict):
    now = datetime.fromtimestamp((session_header["createdAt"] + 86400000) / 1000, tz=timezone.utc)
    return analyzer.AnalysisConfig(
        dsh_home=Path("/synthetic"),
        since=now - timedelta(days=30),
        until=now,
        privacy_mode="redacted",
        generated_at=now,
        semantic_capture=True,
        analysis_depth="evidence",
        deterministic_cache=False,
        locale="en",
    )


def build(snapshot: dict):
    report, sessions = analyzer.build_report(
        config_for(snapshot["session"]),
        session_snapshots=[snapshot],
        include_internal_sessions=True,
    )
    return report, report["session_summaries"][0], sessions[0]


def blocked_facts(messages: list[dict]) -> list[dict]:
    return [m["tool_facts"] for m in messages if m.get("tool_facts", {}).get("outcome") == "blocked"]


class ToolActivityTests(unittest.TestCase):
    def test_repeated_mcp_failure_keeps_two_evidence_ids(self):
        snapshot = snapshot_with_result_error({"message": "failed"})
        events = snapshot["events"]
        events[4]["data"].update(name="mcp__private_server__query", arguments='{"key":"private-argument"}')
        call, result = deepcopy(events[4:6])
        call["data"]["callId"] = "second"
        message = result["data"]["message"]
        message["id"] += "-2"
        message["toolCallId"] = message["source"]["callId"] = "second"
        events[6:6] = [call, result]
        for i, event in enumerate(events):
            event["seq"] = i
        report, row, session = build(snapshot)
        self.assertEqual(row["tool_activity"], {"mcp": {"calls": 2, "failures": 2}})
        evidence, _ = semantic.family_messages(
            report["task_families"][0], [session], config_for(snapshot["session"]), 6000
        )
        facts = [item for item in evidence if item.get("tool_facts")]
        self.assertEqual(len({item["id"] for item in facts}), 2)
        self.assertEqual({item["tool_facts"]["origin_hint"] for item in facts}, {"possible_mcp"})
        self.assertNotIn("private_server", json.dumps(facts))
        self.assertNotIn("private-argument", json.dumps(facts))
        self.assertEqual(analyzer.tool_group("prefix_mcp__server__tool"), "other")

    def test_network_hint_does_not_disclose_new_output(self):
        header, *events = base_rows()
        header.pop("type")
        events[4]["data"].update(name="web_fetch", arguments="{}")
        _, row, session = build({"session": header, "events": events})
        self.assertEqual(row["tool_activity"], {"network": {"calls": 1}})
        self.assertNotIn("Ran synthetic tests", json.dumps(session["semantic_messages"]))


class ApprovalNonGrantTests(unittest.TestCase):
    """APPROVAL_CANCELLED / APPROVAL_UNAVAILABLE are their own blocked outcomes."""

    def test_approval_cancelled_is_not_caller_cancellation_or_rejection(self):
        snapshot = snapshot_with_result_error({"name": "ApprovalError", "code": "APPROVAL_CANCELLED", "reason": "the approval window was cancelled"})
        report, session, internal = build(snapshot)
        self.assertEqual(session["tool_execution"]["approval_cancelled"], 1)
        self.assertEqual(session["tool_execution"]["outer_cancelled"], 0)
        self.assertEqual(session["tool_execution"]["outer_failures"], 0)
        self.assertEqual(report["totals"]["tool_failures"], 0)
        self.assertEqual(session["permission_blocks"], 0)
        self.assertEqual(session["denied_approvals"], 0)
        self.assertEqual(session["verification"]["successes"], 0, "success text must not classify a blocked call")
        facts = blocked_facts(internal["semantic_messages"])
        self.assertEqual(len(facts), 1)
        self.assertEqual(facts[0]["approval"], "APPROVAL_CANCELLED")
        self.assertIsNone(facts[0]["cause"])

    def test_approval_unavailable_is_not_human_rejection(self):
        snapshot = snapshot_with_result_error({"name": "ApprovalError", "code": "APPROVAL_UNAVAILABLE"})
        report, session, _internal = build(snapshot)
        self.assertEqual(session["tool_execution"]["approval_unavailable"], 1)
        self.assertEqual(session["tool_execution"]["approval_cancelled"], 0)
        self.assertEqual(report["totals"]["tool_failures"], 0)
        self.assertEqual(session["permission_blocks"], 0)

    def test_info_variant_carries_the_same_classification(self):
        snapshot = snapshot_with_result_error(
            {"name": "ApprovalError", "code": "APPROVAL_UNAVAILABLE"}, info_variant=True
        )
        report, session, _internal = build(snapshot)
        self.assertEqual(session["tool_execution"]["approval_unavailable"], 1)
        self.assertEqual(report["totals"]["tool_failures"], 0)

    def test_repeated_non_grants_keep_separate_evidence(self):
        path = ROOT / "tests/fixtures/rc1-cancellation/repeated-cancellation/session.v4.jsonl"
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        for event in rows[1:]:
            if event["type"] == "tool/result":
                event["data"]["error"] = {"name": "ApprovalError", "code": "APPROVAL_CANCELLED"}
        report, session, internal = build({"session": rows[0], "events": rows[1:]})
        self.assertEqual(session["tool_execution"]["approval_cancelled"], 2)
        facts = blocked_facts(internal["semantic_messages"])
        self.assertEqual(len(facts), 2)
        self.assertEqual([fact["turn"] for fact in facts], [1, 2])
        self.assertEqual(len({fact["record_identity"] for fact in facts}), 2)

    def test_approval_rejected_is_a_permission_boundary(self):
        snapshot = snapshot_with_result_error({"name": "ApprovalError", "code": "APPROVAL_REJECTED", "reason": "the user rejected tool bash"})
        report, session, _internal = build(snapshot)
        self.assertEqual(session["tool_execution"]["approval_cancelled"], 0)
        self.assertEqual(session["tool_execution"]["approval_unavailable"], 0)
        self.assertEqual(session["tool_execution"]["outer_failures"], 1)
        self.assertEqual(report["totals"]["tool_failures"], 1)
        self.assertEqual(session["permission_blocks"], 1)
        self.assertEqual(session["failure_causes"].get("permission_boundary"), 1)

    def test_success_text_cannot_create_approval_facts(self):
        # No structured code: text mentioning approval codes stays an ordinary
        # failure, never a structured blocked outcome.
        snapshot = snapshot_with_result_error({})
        snapshot["events"][5]["data"].pop("error")
        snapshot["events"][5]["data"]["message"]["content"] = [
            {"type": "text", "text": "APPROVAL_UNAVAILABLE APPROVAL_CANCELLED happened"}
        ]
        report, session, internal = build(snapshot)
        self.assertEqual(blocked_facts(internal["semantic_messages"]), [])
        self.assertEqual(session["tool_execution"]["outer_failures"], 1)
        self.assertEqual(report["totals"]["tool_failures"], 1)


class TeamModeTests(unittest.TestCase):
    """team/mode is team configuration/context, never user work."""

    def test_identity_tracks_host_separately_from_rc2_semantics(self):
        self.assertEqual(IDENTITY["target_dsh_version"], "0.3.0-rc.4")
        self.assertEqual(IDENTITY["analyzer_semantics"], "v4-dsh030rc2.1")

    def test_team_mode_is_counted_as_configuration(self):
        rows = base_rows()
        header = dict(rows[0])
        header.pop("type")
        team_mode = {"seq": len(rows) - 1, "time": rows[0]["createdAt"] + 5000, "type": "team/mode", "data": {"enabled": True}}
        rows.append(team_mode)
        report, session, internal = build({"session": header, "events": rows[1:]})
        self.assertEqual(session["team"]["mode_changes"], 1)
        self.assertEqual(report["totals"]["team"]["mode_changes"], 1)
        self.assertEqual(internal["task_started"], 1, "team/mode must not create a user task")
        self.assertEqual(session["permission_blocks"], 0)
        self.assertEqual(
            [m for m in internal["semantic_messages"] if m.get("role") == "user" and "team/mode" in m.get("text", "")],
            [],
        )

    def test_non_boolean_mode_data_is_not_counted(self):
        rows = base_rows()
        header = dict(rows[0])
        header.pop("type")
        rows.append({"seq": len(rows) - 1, "time": rows[0]["createdAt"] + 5000, "type": "team/mode", "data": {}})
        report, session, _ = build({"session": header, "events": rows[1:]})
        self.assertEqual(session["team"]["mode_changes"], 0)

    def test_log_without_team_mode_stays_accepted(self):
        # rc.1-shaped log: no team/mode anywhere; zero mode changes, full report.
        rows = base_rows()
        header = dict(rows[0])
        header.pop("type")
        report, session, _ = build({"session": header, "events": rows[1:]})
        self.assertEqual(session["team"]["mode_changes"], 0)
        self.assertEqual(report["totals"]["sessions"], 1)

    def test_rc2_event_is_in_the_single_product_vocabulary(self):
        self.assertIn("team/mode", analyzer.DSH_KNOWN_RECORD_TYPES)


class TurnEndReasonTests(unittest.TestCase):
    def test_only_completed_turn_endings_establish_completion(self):
        for kind, status, complete, aborted in (
            ("completed", "completed", 1, 0),
            ("error", "aborted", 0, 1),
            ("aborted", "aborted", 0, 1),
            ("interrupted", "aborted", 0, 1),
            ("blocked", "partial", 0, 0),
            ("max-tokens", "partial", 0, 0),
            ("plugin-extension", "partial", 0, 0),
        ):
            with self.subTest(kind=kind):
                rows = base_rows()
                header = dict(rows.pop(0))
                header.pop("type")
                next(row for row in rows if row["type"] == "turn/end")["data"]["reason"] = {"kind": kind}
                report, summary, internal = build({"session": header, "events": rows})
                self.assertEqual(internal["task_complete"], complete)
                self.assertEqual(report["totals"]["aborted_turns"], aborted)
                self.assertEqual(summary["status"], status)
                self.assertEqual(summary["completion"]["log_completed"], "yes" if kind == "completed" else "no")

    def test_fork_closer_after_inherited_cut_does_not_establish_completion(self):
        rows = base_rows()
        header = dict(rows[0])
        header.pop("type")
        header["isSeeded"] = True
        start = rows[1]
        stamp = start["time"]
        events = [
            start,
            {"seq": 1, "type": "session/end-seed", "time": stamp, "data": {"inherited": True}},
            {"seq": 2, "type": "turn/end", "time": stamp, "data": {"turn": 1, "reason": {"kind": "forked"}}},
        ]
        report, summary, internal = build({"session": header, "events": events, "inheritedEventCount": 1})
        self.assertEqual(internal["task_complete"], 0)
        self.assertEqual(summary["completion"]["log_completed"], "unknown")

    def test_auxiliary_search_requests_do_not_double_count_tool_call(self):
        rows = base_rows()
        header = dict(rows.pop(0))
        header.pop("type")
        next(row for row in rows if row["type"] == "tool/call")["data"]["name"] = "web_search"
        original, _, _ = build({"session": header, "events": rows})
        for query in ("first", "second"):
            rows.append({
                "seq": len(rows), "type": "web/deepseek-search-llm-request", "time": header["createdAt"] + 4000,
                "data": {"endpoint": "https://example.com/messages", "apiVersion": "2023-06-01",
                    "body": {"model": "synthetic", "max_tokens": 1024,
                        "messages": [{"role": "user", "content": [{"type": "text", "text": query}]}],
                        "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": 1}]}}
            })
        report, summary, _ = build({"session": header, "events": rows})
        self.assertEqual(summary["web_searches"], 1)
        self.assertEqual(report["totals"]["tokens"]["total_tokens"], original["totals"]["tokens"]["total_tokens"])


if __name__ == "__main__":
    unittest.main()
