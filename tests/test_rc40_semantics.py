"""Report regressions for V4 events and diagnostic fields in DSH 0.4.0-rc.2."""

import copy
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dsh_session_insights import analyzer


FIXTURE = Path(__file__).parent / "fixtures" / "synthetic-session.jsonl"
ROWS = [json.loads(line) for line in FIXTURE.read_text(encoding="utf-8").splitlines()]
STAMP = ROWS[0]["createdAt"]
NOW = datetime.fromtimestamp(STAMP / 1000, tz=timezone.utc) + timedelta(days=1)
ENVIRONMENT_ID = "45a5d531-bc63-4bc7-8862-29b73ad66c39"


def snapshot():
    header, *events = copy.deepcopy(ROWS)
    header.pop("type")
    return {"session": header, "events": events, "inheritedEventCount": 0}


def append(value, kind, data, **fields):
    event = {"type": kind, "seq": len(value["events"]), "time": value["events"][-1]["time"], "data": data}
    event.update(fields)
    value["events"].append(event)
    return event


def build(value, privacy="redacted"):
    config = analyzer.AnalysisConfig(
        dsh_home=Path("/synthetic"),
        since=NOW - timedelta(days=30),
        until=NOW,
        generated_at=NOW,
        privacy_mode=privacy,
        semantic_capture=True,
        deterministic_cache=False,
        locale="en",
        report_timezone=analyzer.resolve_report_timezone("UTC"),
    )
    return analyzer.build_report(config, session_snapshots=[value], include_internal_sessions=True)


class Rc40SemanticsTests(unittest.TestCase):
    def test_environment_reference_preserves_reports_and_other_required_events_still_fail(self):
        original = snapshot()
        followed = copy.deepcopy(original)
        append(followed, "environment/change", {"id": ENVIRONMENT_ID})
        for privacy in ("metrics", "redacted", "local"):
            with self.subTest(privacy=privacy):
                expected_report, _ = build(original, privacy)
                report, sessions = build(followed, privacy)
                self.assertEqual(report, expected_report)
                self.assertNotIn(ENVIRONMENT_ID, repr((report, sessions)))

        append(followed, "example/required", {})
        with self.assertRaisesRegex(ValueError, "unknown required V4 event"):
            build(followed)

    def test_fork_during_first_turn_counts_only_child_work(self):
        child = snapshot()
        child["session"].update(id="synthetic-first-turn-child", isSeeded=True, origin="subagent",
                                parentSession=ROWS[0]["id"], delegationDepth=1)
        child["events"] = child["events"][:1]  # The parent's active turn, before its first step.
        append(child, "environment/change", {"id": ENVIRONMENT_ID})
        queued = copy.deepcopy(ROWS[3]["data"])
        queued["content"][0]["text"] = "Parent input still queued."
        append(child, "user/message", queued, surfaceOp="append")
        child["inheritedEventCount"] = len(child["events"])
        append(child, "session/end-seed", {"inherited": True})
        append(child, "turn/end", {"turn": 1, "reason": {"kind": "forked"}})
        append(child, "turn/start", {"turn": 2})
        append(child, "step/start", {"turn": 2, "step": 1})
        append(child, "user/message", copy.deepcopy(ROWS[7]["data"]), surfaceOp="append")
        append(child, "step/end", {"turn": 2, "step": 1})
        append(child, "turn/end", {"turn": 2, "reason": {"kind": "completed"}})

        report, (session,) = build(child)
        self.assertEqual(report["session_summaries"][0]["turns"], 1)
        self.assertEqual(session["task_complete"], 1)
        self.assertEqual(session["user_messages"], 1)
        self.assertEqual([item["text"] for item in session["semantic_messages"]], ["Keep the change narrow."])

        child["inheritedEventCount"] -= 1
        with self.assertRaisesRegex(ValueError, "inherited cut"):
            build(child)

    def test_compaction_and_attempt_diagnostics_preserve_surface_and_usage(self):
        value = snapshot()
        base_report, _ = build(value)
        compaction = {"compactionId": "synthetic-compaction", "turn": None}
        start = append(value, "compaction/start", compaction)
        summary = [{"type": "text", "text": "Synthetic compaction checkpoint."}]
        summary_event = append(value, "compaction/summary", {
            "compactionId": compaction["compactionId"],
            "provider": "synthetic-provider",
            "model": "synthetic-model",
            "summary": summary,
            "shadowedRange": {"start": 2, "end": 5},
            "shadowedSeqs": [2, 3, 5],
            "omittedSeqs": [2],
            "toolResultLimits": {"thresholdChars": 10, "headChars": 2, "tailChars": 2},
            "shadowedTokenCount": 30,
        })
        append(value, "user/message", {
            "id": "synthetic-checkpoint",
            "role": "user",
            "source": {"kind": "compact-checkpoint", "compactionId": compaction["compactionId"]},
            "content": summary,
        }, surfaceOp={"op": "replace", "startSeq": 2, "endSeq": 5},
           sourceEventSeqs=[start["seq"], summary_event["seq"], *summary_event["data"]["shadowedSeqs"]])
        append(value, "compaction/end", compaction)
        append(value, "turn/start", {"turn": 2})
        append(value, "step/start", {"turn": 2, "step": 1})
        attempt_time = value["events"][-1]["time"]
        append(value, "assistant/attempt", {"turn": 2, "step": 1, "stream": [
            {"type": "text-chunks", "time0": attempt_time, "index": 0, "dt": [0], "texts": ["Undelivered attempt text."]},
            {"type": "chunk", "time": attempt_time, "chunk": {"type": "usage", "usage": {"inputTokens": 999}}},
            {"type": "chunk", "time": attempt_time, "chunk": {"type": "finish", "reason": {"kind": "error", "failure": {
                "code": "SYNTHETIC", "message": "Synthetic failure", "traceId": "synthetic-provider-trace",
            }}}},
        ]})
        append(value, "step/end", {"turn": 2, "step": 1})
        append(value, "turn/end", {"turn": 2, "reason": {"kind": "error"}})

        report, (session,) = build(value)
        totals = report["totals"]
        self.assertEqual(report["coverage"]["surface_replacements"], 1)
        self.assertEqual(session["compaction_shadowed_events"], 3)
        self.assertEqual(session["assistant_attempts_with_usage"], 1)
        for metric in ("assistant_messages", "tokens", "tool_calls"):
            self.assertEqual(totals[metric], base_report["totals"][metric], metric)
        self.assertEqual([item["text"] for item in session["semantic_messages"]], ["Keep the change narrow."])
        self.assertNotIn("synthetic-provider-trace", repr((report, session)))
