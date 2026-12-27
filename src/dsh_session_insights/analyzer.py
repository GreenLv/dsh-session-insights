#!/usr/bin/env python3
"""Build an evidence-backed local insights report from DeepSeek Harness sessions."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import importlib.resources
import json
import math
import os
import re
import statistics
import sys
import uuid
import webbrowser
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from urllib.parse import urlsplit, urlunsplit

from .messages import (
    LOCALES,
    MARKDOWN_LABELS,
    english_count,
    russian_count,
    russian_number,
    t,
)
from .v4 import IDENTITY, validate_records


SCHEMA_VERSION = 1
SCHEMA_ID = "dsh-session-insights/1"
ANALYZER_VERSION = "0.12.0-v4-dsh040rc1.1"
FAILURE_RULE_VERSION = "5.1.0"
# Bumped whenever the selected log generation or the parse rules that feed a
# cached session change, so a stale cache cannot mask a generation upgrade.
# 10: 0.8.0 retargeted the input contract to DSH 0.2.2-rc.1 (v4-dsh022rc1.1),
# so deterministic caches built by older analyzers must invalidate.
# 11: 0.8.1 retargets the input contract to DSH 0.2.2-rc.2 (v4-dsh022rc2.1):
# the team/mode vocabulary, rc.2 structured approval non-grant accounting and
# team mode-change stats all change what a cached session records.
# 12: 0.8.2 retargeted the input contract to DSH 0.2.2-rc.3 (v4-dsh022rc3.1).
# 13: 0.8.3 targets rc.5 and only explicitly completed turns count as complete.
# 14: bounded per-session tool activity and behavior hints.
# 15: 0.10.0 targets DSH 0.3.0-rc.2: action-card and workspace-root records,
#     workspace transitions, duplicate snapshot handling and
#     message validation change cached session content.
# 16: Shell commands moved to the background no longer count as verified.
# 17: Accept workspace environment metadata in V4 sessions.
DETERMINISTIC_CACHE_VERSION = 17
ROLE_NAMES = ("root_task", "task_subagent", "action_reviewer", "unknown_system_rollout")

# Session-log generations understood by this reader. Native V3 is the current
# generation; earlier generations stay readable for backward compatibility.
# Reference: @deepseek-ai/dsh-session SESSION_FORMAT_VERSION = 3
# (dsh 0.1.5-rc.2).
DSH_SESSION_FORMAT_VERSION = 4
SUPPORTED_LOCALES = LOCALES
# Canonical basename grammar shared by every generation-addressed artifact:
# `session.jsonl` is generation 0, `session.vN.jsonl` is generation N >= 1.
# Uppercase, leading-zero, `.v0`, and temporary names are not canonical and
# never identify a committed generation.
DSH_SESSION_LOG_RE = re.compile(r"^session(?:\.v([1-9][0-9]*))?\.jsonl$")
# Physical encodings this reader accepts, keyed by their filename suffix.
DSH_LOG_COMPRESSION_SUFFIXES = (("zstd", ".zstd"), ("none", ""))

# Event-type vocabulary, split by the generation that introduced it.
#
# `DSH_BASE_RECORD_TYPES` covers the durable envelope and the pre-V3 vocabulary
# that older logs still use. `DSH_V3_RECORD_TYPES` is the native V3 addition:
# the surface system prompt, attempts that committed no message, the compaction
# lifecycle, and the PTC/workflow/team registries. Reference: the published
# KNOWN_SESSION_EVENT_TYPES set in @deepseek-ai/dsh-session (dsh 0.1.5-rc.2).
DSH_BASE_RECORD_TYPES = {
    "session",
    "agent-preset/selected",
    "agent/inbox/spliced",
    "approval/asked",
    "approval/decided",
    "approval/policy",
    "assistant/message",
    "command/done",
    "command/run",
    "goal/change",
    "llm/retry",
    "llm/retry-started",
    "permission/preset",
    "plan/mode",
    "request/context",
    "request/header",
    "sandbox/mode",
    "session/end-seed",
    "session/title",
    "session/title-llm-request",
    "step/end",
    "step/start",
    "subagent/descriptor",
    "todo/write",
    "tool/call",
    "tool/result",
    "turn/end",
    "turn/start",
    "user/message",
    "web/deepseek-search-llm-request",
}
DSH_V3_RECORD_TYPES = {
    "assistant/attempt",
    "compaction/end",
    "compaction/prune",
    "compaction/start",
    "compaction/summary",
    "deliverables/presented",
    "feedback/message-delete",
    "feedback/message-put",
    "feedback/record",
    "hook/invoked",
    "hook/result",
    "model/selection",
    "schedule/change",
    "session-log-deepseek/delivery-accepted",
    "subagent/catalog",
    "subagent/model-selection-policy",
    "system/message",
    "team/member",
    "team/message/delivered",
    "team/message/queued",
    "team/task",
    "tool-workflow/agent-end",
    "tool-workflow/agent-start",
    "tool-workflow/run-end",
    "tool-workflow/run-start",
    "tool/ptc-dispatch",
    "tool/ptc-dispatch-start",
}
DSH_V4_RECORD_TYPES = {"developer/message", "image/offload", "workspace/changes"}
# Host 0.2.1-rc.2 extends the same V4 format with background-job lifecycle and
# a durable working-directory projection. The format version stays 4, so a
# version-number check alone cannot detect this vocabulary growth.
DSH_V4_EXT_RECORD_TYPES = {
    "job/registered",
    "job/settled",
    "working-directory/change",
}
# Host 0.2.2-rc.2 adds the team-mode lifecycle (`{ enabled: boolean }`) to the
# same V4 format. It records team configuration/context only: it never counts
# as a new user task, an authorization or a completion. The vocabulary is the
# official 0.4.0-rc.1 catalog exactly — there is no dual-host union or per-version
# subset exemption: unknown required events keep the explicit rejection.
DSH_RC2_RECORD_TYPES = {"team/mode"}
# Host 0.3.0-rc.2 keeps format V4 and adds non-surface interaction records:
# action-card decisions are user-interface state (never approval, execution or
# completion), and workspace-root/change records the local workspace root. Neither introduces a public metric.
DSH_030RC2_RECORD_TYPES = {
    "action-cards/decision",
    "workspace-root/change",
}
# The environment ID associates a session with a workspace environment.
# It is neither a new working directory nor a message or tool result.
DSH_040RC1_RECORD_TYPES = {"environment/change"}
DSH_KNOWN_RECORD_TYPES = (
    DSH_BASE_RECORD_TYPES
    | DSH_V3_RECORD_TYPES
    | DSH_V4_RECORD_TYPES
    | DSH_V4_EXT_RECORD_TYPES
    | DSH_RC2_RECORD_TYPES
    | DSH_030RC2_RECORD_TYPES
    | DSH_040RC1_RECORD_TYPES
)

# The four message-producing event types. Only these may carry `surfaceOp`,
# and only these project to an LLM message.
DSH_SURFACE_RECORD_TYPES = {"developer/message", "system/message", "user/message", "assistant/message", "tool/result"}

# Host 0.2.1-rc.2 background-job vocabulary. `job/settled` is a registry
# settlement, not proof that a user task finished or that resources were
# released; `producerReported` records only the producer's acknowledgement.
JOB_TERMINAL_STATUSES = frozenset({"completed", "failed", "killed"})
JOB_SETTLE_CAUSES = frozenset({"producer", "kill", "teardown"})
# rc.1 tools pipeline settles a caller-cancelled call as a structured
# ABORTED / ABORTED_BEFORE_DISPATCH error result (TOOL_ABORTED and
# TOOL_ABORTED_BEFORE_DISPATCH in @deepseek-ai/dsh-tools; run_code caller
# cancellation moved from CODE_RUN_FAILED to ABORTED in rc.1). Cancellation is
# a settled outcome, never a success, never an execution failure and never an
# approval rejection. The body reaches quiescence before the outcome becomes
# ABORTED, so side effects remain possible and a cancelled result must not be
# reported as "not executed".
DSH_CANCELLED_ERROR_CODES = frozenset({"ABORTED", "ABORTED_BEFORE_DISPATCH"})
# rc.2 records non-granting approval outcomes as structured ApprovalError
# codes (@deepseek-ai/dsh-tools error-codes.ts). APPROVAL_REJECTED is a human
# rejection: a permission boundary, like the rc.1 sandbox/auto-review denials.
# APPROVAL_CANCELLED (approval window cancelled without a caller cancellation)
# and APPROVAL_UNAVAILABLE (no approval service, Agent or channel) are NOT
# caller cancellations and NOT human rejections; they are counted as their own
# blocked outcomes and never overwrite structured failures with success text.
DSH_APPROVAL_REJECTED_CODES = frozenset({"APPROVAL_REJECTED"})
DSH_APPROVAL_NON_GRANT_CODES = frozenset({"APPROVAL_CANCELLED", "APPROVAL_UNAVAILABLE"})
DSH_PERMISSION_ERROR_CODES = frozenset({"FS_SANDBOX_DENIED", "AUTO_REVIEW_DENIED"}) | DSH_APPROVAL_REJECTED_CODES


def scope_key(call_id: Any, turn: Any, step: Any) -> str:
    """Canonical cross-runtime call-scope identity: a JSON array with null for
    absent parts. The native analyzer derives the identical string, so scoped
    lookups, recovery/cancellation record identities and evidence IDs agree
    across implementations instead of mixing language-specific repr forms."""
    return json.dumps([call_id, turn, step], ensure_ascii=False, separators=(",", ":"))
# Default tool names that dispatch work into another runtime unit. Job `kind`
# stays opaque; these names are the producing side, not a job-kind allowlist.
DELEGATION_TOOL_NAMES = frozenset({"subagent", "subagent_fork", "workflow", "spawn_teammate"})

# `user/message.data.source.kind` values that mark a direct human prompt. The
# source union is merge-extensible, so every other kind (plugin, goal,
# agent-instructions, skill-catalog, subagent-report, ...) is synthetic
# injected context and must not count as user work.
DSH_HUMAN_SOURCE_KIND = "user"
DSH_SENSITIVE_BLOCK_RE = re.compile(
    r"<(?P<tag>skill_content|system-reminder|available_skills)\b[^>]*>"
    r"(?:.*?</(?P=tag)>|.*)",
    re.IGNORECASE | re.DOTALL,
)
DSH_SANDBOX_DENIED_RE = re.compile(
    r"\[sandbox:\s*file access denied under\s+[^]]+\s+mode\]",
    re.IGNORECASE,
)
DSH_USER_REJECTED_RE = re.compile(
    r"user rejected escalating|approval (?:was )?rejected",
    re.IGNORECASE,
)
TOKEN_KEYS = (
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
    "total_tokens",
)
TOKEN_KEYS_WITH_DERIVED = (*TOKEN_KEYS, "uncached_input_tokens")
SENSITIVE_BLOCK_RE = re.compile(
    r"<(?:environment_context|permissions instructions|skills_instructions|apps_instructions)\b[^>]*>.*?</(?:environment_context|permissions instructions|skills_instructions|apps_instructions)>",
    re.IGNORECASE | re.DOTALL,
)
FENCED_CODE_RE = re.compile(r"```.*?```", re.DOTALL)
EMAIL_RE = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
UUID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\b", re.IGNORECASE)
HOME_UNIX_RE = re.compile(r"/(?:Users|home)/[^/\s]+")
HOME_WINDOWS_RE = re.compile(r"\b[A-Za-z]:\\Users\\[^\\\s]+", re.IGNORECASE)
ABS_UNIX_PATH_RE = re.compile(r"(?<![:/\w])/(?:[^/\s]+/)+[^/\s,;:)\]]+")
ABS_WINDOWS_PATH_RE = re.compile(r"\b[A-Za-z]:\\(?:[^\\\s]+\\)+[^\\\s,;:)\]]+")
BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}")
NAMED_SECRET_RE = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|auth[_-]?token|secret|password)\b\s*[:=]\s*['\"]?[^\s'\",;]{4,}"
)
KNOWN_SECRET_RE = re.compile(
    r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})\b"
)
LONG_TOKEN_RE = re.compile(r"\b(?=[A-Za-z0-9+/=]{32,}\b)(?=[A-Za-z0-9+/=]*[A-Za-z])(?=[A-Za-z0-9+/=]*\d)[A-Za-z0-9+/=]+\b")
# Output-boundary rules for model-produced text. Input sanitize removes URL
# userinfo, query and fragment in every mode, so validated output may not carry
# them either; these patterns drive the shared accept/reject decision.
URL_USERINFO_RE = re.compile(r"https?://[^\s/?#]+@", re.IGNORECASE)
URL_QUERY_RE = re.compile(r"https?://[^\s<>\"']+[?#]", re.IGNORECASE)
CORRECTION_RE = re.compile(
    r"(?:\b(?:no|not that|instead|wrong|stop|actually|rather than|misunderstood)\b|不要|不是这样|不对|错了|改为|重新|你误解|别这样)",
    re.IGNORECASE,
)
PERMISSION_RE = re.compile(
    r"(?:permission denied|operation not permitted|approval (?:required|denied)|not allowed|access denied|outside (?:the )?sandbox|sandbox(?:ed)? (?:denied|blocked|violation|restriction)|requires escalated permissions)",
    re.IGNORECASE,
)
EXIT_CODE_RE = re.compile(
    r"(?:exit[_ ]code|exited with code|process exited with code)\D{0,8}(-?\d+)",
    re.IGNORECASE,
)
SHELL_HANDOFF_RE = re.compile(r"(?:^|\n)\[still running after [0-9]+(?:\.[0-9]+)?(?:e[+-]?[0-9]+)?ms; moved to background job [^\]\s]+\](?:\r?\n)*$")
RUNTIME_EXIT_LINE_RE = re.compile(r"^(?:Process exited with code|Exit code:|exit_code\s*[:=])\s*(-?\d+)\s*$", re.IGNORECASE)
RUNTIME_SUCCESS_LINE_RE = re.compile(r"^(?:Script completed|Command completed)$")
RUNTIME_FAILURE_LINE_RE = re.compile(r"^(?:Script failed|Command failed)$", re.IGNORECASE)
WALL_TIME_LINE_RE = re.compile(r"^Wall time\s+([0-9]+(?:\.[0-9]+)?)\s+seconds$", re.IGNORECASE)
TOOL_EVIDENCE_LINE_RE = re.compile(
    r"(?:^Ran\s+\d+\s+tests?\b|\b\d+\s+(?:passed|failed|errors?|skipped)\b|"
    r"\b(?:tests?|validation|doctor|smoke|audit|check)\b.{0,100}\b(?:passed|failed|success|complete)\b|"
    r"\b\d+\s+files? changed\b|^\[[^]\r\n]+\s+[0-9a-f]{7,40}\]|"
    r"^(?:HEAD|origin/main|remote/main)=|^(?:Script|Command) (?:completed|failed)$)",
    re.IGNORECASE,
)
TEXT_ERROR_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("shell_syntax", re.compile(r"^(?:ParserError|SyntaxError)(?::.*)?$", re.IGNORECASE)),
    ("encoding_locale", re.compile(r"^Unicode(?:Encode|Decode|Translate)?Error(?::.*)?$", re.IGNORECASE)),
    ("other", re.compile(r"^Traceback \(most recent call last\):$")),
    ("missing_dependency", re.compile(r"^(?:ModuleNotFoundError|ImportError)(?::.*)?$", re.IGNORECASE)),
)
FAILURE_CAUSE_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("permission_boundary", re.compile(r"(?:permission denied|operation not permitted|access is denied|outside (?:the )?sandbox|requires escalated permissions|EACCES)", re.IGNORECASE)),
    ("timeout", re.compile(r"(?:timed? out|timeout expired|TimeoutExpired)", re.IGNORECASE)),
    ("missing_dependency", re.compile(r"(?:ModuleNotFoundError|No module named|command not found|is not recognized as the name)", re.IGNORECASE)),
    ("encoding_locale", re.compile(r"(?:Unicode(?:Encode|Decode|Translate)?Error|codec can't encode|invalid utf-?8)", re.IGNORECASE)),
    ("shell_syntax", re.compile(r"(?:ParserError|SyntaxError|unexpected token|parse error)", re.IGNORECASE)),
    ("missing_path", re.compile(r"(?:cannot find path|no such file or directory|path does not exist|找不到路径)", re.IGNORECASE)),
    ("network_auth", re.compile(r"(?:authentication failed|permission denied \(publickey\)|could not resolve host|connection refused|proxy error|HTTP (?:401|403|407))", re.IGNORECASE)),
    ("test_validation", re.compile(r"(?:\bFAILED\b|tests? failed|validation failed|doctor.*failure)", re.IGNORECASE)),
)
USER_ACCEPTANCE_RE = re.compile(
    r"^\s*(?:验收通过|我接受(?:这个)?结果|结果可以|通过验收|accepted|i accept(?: this result)?|looks good)\s*[。.!！]?\s*$",
    re.IGNORECASE,
)
CONTENT_DUMP_COMMAND_RE = re.compile(
    r"(?:Get-Content|Select-String|\brg\b|\bgrep\b|\bcat\b|\btype\b|sed\s+-n\b|\bhead\b|\btail\b)",
    re.IGNORECASE,
)
DIAGNOSTIC_COMMAND_RE = re.compile(
    r"(?:\b(?:Test-Path|Get-Command|where\.exe|git\s+diff\s+--quiet|git\s+rev-parse|rg\b|grep\b|Select-String)\b)",
    re.IGNORECASE,
)
VERIFICATION_COMMAND_RE = re.compile(
    r"(?:\b(?:pytest|unittest)\b|\bpython(?:\.exe)?\b[^\r\n]{0,200}\b(?:test|validate|doctor|smoke|audit|check)[\w.-]*\.py\b|\b(?:npm|pnpm|yarn)\s+(?:run\s+)?test\b|\b(?:validate|doctor|smoke|audit|check)[\w.-]*(?:\.py|\.ps1|\.sh)?\b)",
    re.IGNORECASE,
)
STATE_CHANGE_COMMAND_RE = re.compile(
    r"(?:\b(?:apply_patch|install|pip\s+install|npm\s+install|git\s+(?:pull|fetch|merge|rebase)|New-Item|Set-Content|Copy-Item|Move-Item|Remove-Item|mkdir|touch)\b)",
    re.IGNORECASE,
)
FILE_EXTENSION_RE = re.compile(r"(?i)(?:^|[\\/\s\"'])[^\s\"']+\.([a-z0-9]{1,10})(?=$|[\s\"',:;)}\]])")
COMMON_FILE_EXTENSIONS = {
    "bib", "c", "cc", "cpp", "css", "csv", "docx", "gradle", "go", "h", "hpp", "html", "java", "jpeg", "jpg",
    "js", "json", "jsonl", "jsx", "kt", "log", "md", "pdf", "png", "pptx", "properties", "ps1", "py", "rs", "sh",
    "sql", "svg", "swift", "tex", "toml", "ts", "tsx", "txt", "xml", "xlsx", "yaml", "yml", "zip", "zsh",
}
SKILL_MENTION_RE = re.compile(r"(?<![\w-])\$([a-z0-9]+(?:-[a-z0-9]+)+)(?![\w-])", re.IGNORECASE)

WORK_AREA_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("research_writing", ("paper", "manuscript", "reviewer", "latex", "abstract", "introduction", "论文", "稿件", "投稿", "审稿", "章节")),
    ("experiments_data", ("experiment", "dataset", "analysis", "metric", "csv", "benchmark", "实验", "数据", "分析", "指标", "结果")),
    ("skills_configuration", ("skill", "plugin", "mcp", "agents.md", "dsh", "config", "技能", "插件", "配置", "同步")),
    ("documents_presentations", ("docx", "document", "ppt", "slide", "pdf", "report", "文档", "报告", "幻灯片", "演示", "验收", "合同", "材料")),
    ("software_engineering", ("code", "bug", "test", "implement", "refactor", "build", "api", "代码", "实现", "修复", "测试", "重构", "开发")),
    ("web_sites", ("website", "html", "css", "jekyll", "frontend", "page", "网页", "网站", "前端", "页面", "主页")),
)


@dataclass(frozen=True)
class AnalysisConfig:
    dsh_home: Path
    since: datetime
    until: datetime
    project: str | None = None
    privacy_mode: str = "redacted"
    metrics_only: bool = False
    max_excerpts: int = 80
    max_excerpt_chars: int = 800
    generated_at: datetime | None = None
    semantic_capture: bool = False
    analysis_privacy_mode: str | None = None
    analysis_depth: str = "evidence"
    deterministic_cache: bool = True
    refresh_deterministic_cache: bool = False
    locale: str = "zh-CN"
    # IANA name or explicit UTC offset (UTC+08:00). Resolved once at the
    # request entry; every date/hour/weekday projection and date filter in the
    # report derives from it, while raw timestamps stay UTC instants.
    report_timezone: str | None = None


def parse_datetime(value: str, *, end_of_day: bool = False) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        parsed_date = date.fromisoformat(text)
        parsed = datetime.combine(parsed_date, time.max if end_of_day else time.min)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def parse_dsh_timestamp(value: Any) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


_UTC_OFFSET_RE = re.compile(r"^(?:UTC|GMT)?([+-])([0-9]{2}):?([0-9]{2})$")
_ZONE_CACHE: dict[str, Any] = {}


def resolve_report_timezone(value: str | None) -> str:
    """Validate an explicit report timezone, or capture the host local one.

    Accepts IANA names (validated through zoneinfo) and explicit fixed offsets
    like ``UTC+08:00``. A missing IANA database — the usual Windows situation —
    is an actionable error asking for ``tzdata`` or an explicit offset, never a
    silent fallback to UTC.
    """
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    if value:
        text = value.strip()
        match = _UTC_OFFSET_RE.match(text)
        if match:
            sign, hours, minutes = match.groups()
            if int(hours) > 23 or int(minutes) > 59:
                raise ValueError(f"报告时区偏移无效：{text}")
            return f"UTC{sign}{hours}:{minutes}"
        try:
            ZoneInfo(text)
        except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
            raise ValueError(
                f"报告时区不可用：{text}。Windows 下请安装 tzdata（python -m pip install tzdata）或改用 UTC+HH:MM 形式。"
            ) from exc
        return text
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    named = None
    tz_env = os.environ.get("TZ")
    # Any valid IANA name counts, with or without a slash ("UTC", "GMT",
    # "Asia/Shanghai"): TZ=UTC is a legal POSIX setting and must not be
    # silently ignored in favor of /etc/localtime.
    if tz_env:
        try:
            ZoneInfo(tz_env)
            named = tz_env
        except (ZoneInfoNotFoundError, ValueError, OSError):
            named = None
    if named is None:
        # macOS/Linux expose the active zone through the /etc/localtime link;
        # Windows has no equivalent, so it falls through to the UTC offset form
        # and an explicit --report-timezone remains available.
        try:
            target = os.readlink("/etc/localtime")
            if "zoneinfo/" in target:
                candidate = target.split("zoneinfo/")[-1]
                try:
                    ZoneInfo(candidate)
                    named = candidate
                except (ZoneInfoNotFoundError, ValueError, OSError):
                    named = None
        except OSError:
            named = None
    if named:
        return named
    local = datetime.now().astimezone().tzinfo
    offset = local.utcoffset(datetime.now()) or timedelta(0)
    total = int(offset.total_seconds() // 60)
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    return f"UTC{sign}{total // 60:02d}:{total % 60:02d}"


def report_zone(config: "AnalysisConfig") -> timezone | Any:
    """The tzinfo this report's calendar fields derive from."""
    name = config.report_timezone or resolve_report_timezone(None)
    if name not in _ZONE_CACHE:
        from zoneinfo import ZoneInfo

        match = _UTC_OFFSET_RE.match(name)
        if match:
            sign, hours, minutes = match.groups()
            delta = timedelta(hours=int(hours), minutes=int(minutes))
            _ZONE_CACHE[name] = timezone(delta if sign == "+" else -delta)
        else:
            _ZONE_CACHE[name] = ZoneInfo(name)
    return _ZONE_CACHE[name]


def strip_dsh_sensitive_blocks(text: str) -> str:
    """Remove DSH-injected blocks, including unterminated openings."""
    value = text
    for _ in range(8):
        value, count = DSH_SENSITIVE_BLOCK_RE.subn(" [context omitted] ", value)
        if count == 0:
            return value
    return re.sub(
        r"<(?:skill_content|system-reminder|available_skills)\b[^>]*>.*",
        " [context omitted] ",
        value,
        flags=re.IGNORECASE | re.DOTALL,
    )


def dsh_project_key(cwd: str) -> str:
    """Mirror DSH's lossy human-readable project directory key."""
    if not cwd:
        return "_no-cwd"
    readable = ""
    separator_run = False
    for char in cwd:
        if char in "/\\:":
            if not separator_run:
                readable += "-"
            separator_run = True
        elif char != "~" and (char.isascii() and (char.isalnum() or char in "._-")):
            readable += char
            separator_run = False
        else:
            readable += "~" + format(ord(char), "04X").upper()
            separator_run = False
    body = readable.lstrip("-") or "root"
    return "--" + body[:251] + "--"


def decode_dsh_workspace_key(value: str | None) -> str | None:
    """Best-effort inverse of DSH's lossy projectKey.

    DSH collapses every separator run to a single ``-``, so literal hyphens in
    path components are not recoverable without the session header. Callers
    must prefer ``session.cwd``; this decoder is only a project-filter fallback.
    """
    if not value:
        return None
    body = value.strip()
    if body.startswith("--"):
        body = body[2:]
    if body.endswith("--"):
        body = body[:-2]
    if not body or body == "_no-cwd":
        return None
    parts = [part for part in body.split("-") if part]
    if not parts:
        return None
    if len(parts[0]) == 1:
        return parts[0] + ":/" + "/".join(parts[1:])
    return "/" + "/".join(parts)


def matches_dsh_project(cwd: str | None, workspace_key: str | None, requested: str | None) -> bool:
    if not requested:
        return True
    actuals: list[str] = []
    if cwd:
        actuals.append(cwd)
    if not cwd and workspace_key:
        decoded = decode_dsh_workspace_key(workspace_key)
        if decoded:
            actuals.append(decoded)
    for actual in actuals:
        if matches_project(actual, requested):
            return True
    if not cwd and workspace_key and dsh_project_key(requested).casefold() == workspace_key.casefold():
        return True
    return False


def percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, math.ceil(fraction * len(ordered)) - 1))
    return float(ordered[index])


def safe_round(value: float, digits: int = 2) -> float:
    return round(value, digits)

def strip_url_queries(text: str) -> str:
    """Remove URL userinfo in every mode, plus query/fragment credentials.

    Rebuilt authority keeps only host and port, so percent-encoded or plain
    username/password material never survives into any report, cache, or model
    input. Unparseable URLs collapse to a placeholder instead of failing the
    surrounding report.
    """
    url_re = re.compile(r"https?://[^\s<>\]\[\)\(]+", re.IGNORECASE)

    def replace(match: re.Match[str]) -> str:
        raw = match.group(0)
        trailing = ""
        while raw and raw[-1] in ".,;:!?":
            trailing = raw[-1] + trailing
            raw = raw[:-1]
        try:
            parts = urlsplit(raw)
            port = parts.port
            hostname = parts.hostname
        except ValueError:
            return "<url>" + trailing
        if not parts.scheme or hostname is None:
            return "<url>" + trailing
        authority = hostname if port is None else f"{hostname}:{port}"
        if parts.query or parts.fragment:
            return urlunsplit((parts.scheme, authority, parts.path, "<redacted-query>", "")) + trailing
        return urlunsplit((parts.scheme, authority, parts.path, "", "")) + trailing

    return url_re.sub(replace, text)


def redact_text(text: str, max_chars: int = 600) -> str:
    value = strip_dsh_sensitive_blocks(SENSITIVE_BLOCK_RE.sub(" [context omitted] ", text))
    value = FENCED_CODE_RE.sub(" [code omitted] ", value)
    value = strip_url_queries(value)
    value = BEARER_RE.sub("Bearer <redacted>", value)
    value = NAMED_SECRET_RE.sub(lambda match: f"{match.group(1)}=<redacted>", value)
    value = KNOWN_SECRET_RE.sub("<redacted-secret>", value)
    value = EMAIL_RE.sub("<redacted-email>", value)
    value = UUID_RE.sub("<id>", value)
    value = HOME_UNIX_RE.sub("~", value)
    value = HOME_WINDOWS_RE.sub("~", value)
    value = ABS_UNIX_PATH_RE.sub("<path>", value)
    value = ABS_WINDOWS_PATH_RE.sub("<path>", value)
    value = LONG_TOKEN_RE.sub("<redacted-token>", value)
    value = re.sub(r"\s+", " ", value).strip()
    if len(value) > max_chars:
        value = value[: max(0, max_chars - 1)].rstrip() + "…"
    return value


def local_text(text: str, max_chars: int = 800) -> str:
    """Keep useful local context while always removing credential-like content."""
    value = strip_dsh_sensitive_blocks(SENSITIVE_BLOCK_RE.sub(" [context omitted] ", text))
    value = FENCED_CODE_RE.sub(" [code omitted] ", value)
    value = strip_url_queries(value)
    value = BEARER_RE.sub("Bearer <redacted>", value)
    value = NAMED_SECRET_RE.sub(lambda match: f"{match.group(1)}=<redacted>", value)
    value = KNOWN_SECRET_RE.sub("<redacted-secret>", value)
    value = LONG_TOKEN_RE.sub("<redacted-token>", value)
    value = re.sub(r"\s+", " ", value).strip()
    if len(value) > max_chars:
        value = value[: max(0, max_chars - 1)].rstrip() + "…"
    return value


def excerpt_text(text: str, config: AnalysisConfig, max_chars: int | None = None) -> str:
    limit = max_chars or config.max_excerpt_chars
    if config.privacy_mode == "redacted":
        return redact_text(text, limit)
    return local_text(text, limit)


CATEGORY_VOCABULARY = {
    "kind": {"bash", "pwsh", "pty-send", "workflow", "subagent"},
    "phase": {"provisioning", "active", "failed", "unknown"},
    "status": {"pending", "in_progress", "completed", "deleted", "unknown"},
    "effort": {"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"},
    "mode": {"one-shot", "continuable"},
    # Recorded `user/message.data.source.kind` values documented by the host.
    # The union is merge-extensible, so any other value is an extension source
    # and is pseudonymized or redacted like every other free category string.
    "source": {
        "user",
        "subagent-settled",
        "tool-jobs",
        "agent-message",
        "goal",
        "agent-instructions",
        "skill-catalog",
        "subagent-report",
        "session-log-deepseek",
    },
}


def public_category(value: Any, config: AnalysisConfig, category: str) -> str | None:
    """Shape category values identically in individual rows and counter keys."""
    if not isinstance(value, str):
        return None
    if config.metrics_only or config.privacy_mode == "metrics":
        if value in CATEGORY_VOCABULARY.get(category, set()):
            return value
        return f"{category}-{hashlib.sha256(value.encode('utf-8')).hexdigest()[:12]}"
    if config.privacy_mode == "redacted" and re.search(r"(^|[\s:=])(?:/|[A-Za-z]:[\\/]|\\\\)", value):
        return f"{category}-{hashlib.sha256(value.encode('utf-8')).hexdigest()[:12]}"
    return excerpt_text(value, config, 100) or "unknown"


def public_counts(values: Any, config: AnalysisConfig, category: str) -> dict[str, int]:
    result: Counter[str] = Counter()
    for key, count in values.items():
        result[public_category(key, config, category)] += count
    return dict(sorted(result.items()))


def note_provider_model(session: dict[str, Any], provider: Any, model: Any, config: AnalysisConfig) -> None:
    """Record one provider/model observation in its public form at capture time.

    Raw provider and model strings are host/runtime metadata; every projection
    site (session view, provider stats, deterministic cache) consumes the same
    pre-projected pair so the value is projected exactly once per source.
    """
    if not isinstance(provider, str) or not provider or not isinstance(model, str) or not model:
        return
    pair = (public_category(provider, config, "provider"), public_category(model, config, "model"))
    session["provider_models"][pair] += 1


def public_descriptor(value: Any, config: AnalysisConfig) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    version = value.get("version")
    return {
        "version": version if isinstance(version, int) and not isinstance(version, bool) and abs(version) <= 2**53 - 1 else None,
        "mode": public_category(value.get("mode"), config, "mode"),
        "provider": public_category(value.get("provider"), config, "provider"),
        "agent_provider": public_category(value.get("agent_provider"), config, "provider"),
        "agent_model": public_category(value.get("agent_model"), config, "model"),
    }


def analysis_privacy(config: AnalysisConfig) -> str:
    return config.analysis_privacy_mode or config.privacy_mode


def analysis_text(text: str, config: AnalysisConfig, max_chars: int = 800) -> str:
    """Sanitize text for model analysis independently from report output privacy."""
    if analysis_privacy(config) == "redacted":
        return redact_text(text, max_chars)
    return local_text(text, max_chars)


def deterministic_cache_home(config: AnalysisConfig) -> Path:
    return session_source_root(config) / "insights" / "cache" / f"deterministic-{DETERMINISTIC_CACHE_VERSION}"


def cache_encode(value: Any) -> Any:
    if isinstance(value, datetime):
        return {"__cache_type__": "datetime", "value": value.isoformat()}
    if isinstance(value, Counter):
        return {
            "__cache_type__": "counter",
            "items": [[cache_encode(key), cache_encode(item)] for key, item in value.items()],
        }
    if isinstance(value, set):
        return {"__cache_type__": "set", "items": [cache_encode(item) for item in sorted(value, key=str)]}
    if isinstance(value, dict):
        if all(isinstance(key, str) for key in value):
            return {key: cache_encode(item) for key, item in value.items()}
        return {
            "__cache_type__": "mapping",
            "items": [[cache_encode(key), cache_encode(item)] for key, item in value.items()],
        }
    if isinstance(value, tuple):
        return {"__cache_type__": "tuple", "items": [cache_encode(item) for item in value]}
    if isinstance(value, list):
        return [cache_encode(item) for item in value]
    return value


def cache_decode(value: Any) -> Any:
    if isinstance(value, list):
        return [cache_decode(item) for item in value]
    if not isinstance(value, dict):
        return value
    cache_type = value.get("__cache_type__")
    if cache_type == "datetime":
        return parse_datetime(value["value"])
    if cache_type == "counter":
        return Counter({cache_decode(key): cache_decode(item) for key, item in value["items"]})
    if cache_type == "set":
        return set(cache_decode(item) for item in value["items"])
    if cache_type == "tuple":
        return tuple(cache_decode(item) for item in value["items"])
    if cache_type == "mapping":
        return {cache_decode(key): cache_decode(item) for key, item in value["items"]}
    return {key: cache_decode(item) for key, item in value.items()}


def deterministic_parser_contract(config: AnalysisConfig) -> dict[str, Any]:
    return {
        **IDENTITY,
        "version": DETERMINISTIC_CACHE_VERSION,
        "analyzer": ANALYZER_VERSION,
        "failure_rules": FAILURE_RULE_VERSION,
        "runtime": "dsh",
        "report_privacy": config.privacy_mode,
        "analysis_privacy": analysis_privacy(config),
        "analysis_depth": config.analysis_depth,
        "semantic_capture": config.semantic_capture,
        "max_excerpt_chars": config.max_excerpt_chars,
    }


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def apply_coverage_delta(coverage: dict[str, Any], delta: dict[str, Any]) -> None:
    for key, value in delta.items():
        if key in {"unknown_record_types", "plugin_records"}:
            coverage[key].update(value)
        else:
            coverage[key] += int(value)


def parse_coverage_state() -> dict[str, Any]:
    return {
        "skipped_outside_window": 0,
        "skipped_project": 0,
        "missing_metadata": 0,
        "unreadable_files": 0,
        "resource_limited_files": 0,
        "malformed_lines": 0,
        "partial_sessions": 0,
        "unknown_record_types": Counter(),
        "plugin_records": Counter(),
        "surface_replacements": 0,
    }


def cached_parse_delta(coverage: dict[str, Any]) -> dict[str, Any]:
    return {
        "missing_metadata": int(coverage["missing_metadata"]),
        "unreadable_files": int(coverage["unreadable_files"]),
        "resource_limited_files": int(coverage.get("resource_limited_files", 0)),
        "malformed_lines": int(coverage["malformed_lines"]),
        "unknown_record_types": Counter(coverage["unknown_record_types"]),
        "plugin_records": Counter(coverage.get("plugin_records", {})),
        "surface_replacements": int(coverage.get("surface_replacements", 0)),
    }


def apply_cached_scope(
    session: dict[str, Any] | None,
    config: AnalysisConfig,
    coverage: dict[str, Any],
    *,
    project_already_checked: bool = False,
) -> dict[str, Any] | None:
    if session is None:
        return None
    timestamp = session.get("timestamp")
    if not isinstance(timestamp, datetime) or timestamp < config.since or timestamp > config.until:
        coverage["skipped_outside_window"] += 1
        return None
    if not project_already_checked:
        cwd = str(session.get("cwd") or "")
        if not matches_dsh_project(cwd or None, session.get("workspace_key"), config.project):
            coverage["skipped_project"] += 1
            return None
    if session["task_started"] > session["task_complete"] + session["aborted_turns"]:
        coverage["partial_sessions"] += 1
    return session


def classify_work_area(text: str) -> str:
    lowered = text.casefold()
    best_name = "general"
    best_score = 0
    for name, terms in WORK_AREA_RULES:
        score = sum(lowered.count(term.casefold()) for term in terms)
        if score > best_score:
            best_name = name
            best_score = score
    return best_name


def classify_session(session: dict[str, Any]) -> str:
    if len(session["turn_ids"]) <= 1 and session["tool_calls"] <= 2 and session["duration_ms"] < 2 * 60 * 1000:
        return "quick_check"
    if session["subagents"] > 0:
        return "multi_agent"
    if session["patches"] > 0:
        return "implementation"
    if session["web_searches"] > 0 or session["mcp_calls"] > 0:
        return "research"
    if session["tool_calls"] >= 10:
        return "tool_driven"
    return "conversation"


def is_insights_meta_analysis(session: dict[str, Any]) -> bool:
    if session.get("insights_command_seen"):
        return True
    mentions = {str(item).casefold() for item in session.get("skill_mentions", {})}
    if "dsh-session-insights" in mentions:
        return True
    first_prompt = str(session.get("first_prompt") or "").casefold()
    return "insights" in first_prompt and any(
        marker in first_prompt
        for marker in ("使用洞察", "semantic_insights", "analyze_dsh_sessions", "$dsh-session-insights")
    )


def extract_file_extensions(arguments: Any) -> Counter[str]:
    raw = arguments if isinstance(arguments, str) else json.dumps(arguments, ensure_ascii=False)
    result: Counter[str] = Counter()
    for extension in FILE_EXTENSION_RE.findall(raw):
        lowered = extension.casefold()
        if lowered in COMMON_FILE_EXTENSIONS:
            result[lowered] += 1
    return result


def project_label(cwd: str) -> str:
    """Public display only; filtering still uses the raw header cwd/path key."""
    return cwd_label(cwd)


def project_identity(cwd: str) -> str:
    """Stable anonymous project identity from the lexical path key.

    Byte-identical to the Node `projectIdOf`: sha256 over the shared path key,
    truncated to 12 hex characters. Case folding follows the path's own form
    (Windows drives fold, POSIX stays sensitive), never the analyzing machine,
    and the digest never exposes the source path.
    """
    key = cwd_path_key(cwd)
    digest = hashlib.sha256(key.encode("utf-8", errors="replace")).hexdigest()[:12]
    return f"project-{digest}"


def normalize_path(value: str) -> str:
    normalized = value.replace("\\", "/").rstrip("/")
    return normalized.casefold() if re.match(r"^[A-Za-z]:/", normalized) else normalized


def normalize_project_key(value: str) -> str:
    """Canonical project key shared by the Node runtime (normalizeProjectKey).

    Forward slashes, dot segments collapsed lexically, no trailing separator
    (a bare drive root keeps ``c:/``), case-folded for Windows drives and on
    Windows itself. Foreign paths keep their own case semantics: a POSIX path
    is never case-folded just because the analyzing machine is Windows, and
    vice versa. Byte-identical to the Node export, and the same rule as
    cwd_path_key so filter, identity and scope never diverge.
    """
    original = str(value).replace("\\", "/")
    path = lexically_resolve_path(original)
    path = re.sub(r"/+$", "", path) or "/"
    drive_form = re.match(r"^[A-Za-z]:/", original)
    if drive_form:
        key = path if re.fullmatch(r"[A-Za-z]:", path) else path
        return (key + ("/" if re.fullmatch(r"[A-Za-z]:", path) else "")).lower()
    if os.name == "nt":
        return path.lower()
    return path


def is_absolute_project_path(value: str) -> bool:
    """Platform-form absoluteness, independent of the analyzing machine."""
    return bool(
        value.startswith("/")
        or re.match(r"^[A-Za-z]:[\\/]", value)
        or value.startswith("\\\\")
        or value.startswith("//")
    )


def lexically_resolve_path(value: str) -> str:
    """Collapse ``.`` and ``..`` segments lexically, per path platform form.

    No filesystem access: a historical session's project directory may not
    exist, and realpath must never be required to compare identities. POSIX
    paths keep a leading ``/``; Windows drive/UNC forms keep their anchors.
    A ``..`` at the anchor root is dropped (stays at the root).
    """
    path = value.replace("\\", "/")
    if re.match(r"^[A-Za-z]:/", path):
        prefix, rest = path[:3], path[3:]
    elif path.startswith("//"):
        # UNC: keep the //server/share anchor intact, resolve only below it.
        parts = path[2:].split("/", 2)
        server = parts[0] if parts else ""
        share = parts[1] if len(parts) > 1 else ""
        prefix = f"//{server}/{share}" if share else f"//{server}"
        rest = parts[2] if len(parts) > 2 else ""
    elif path.startswith("/"):
        prefix, rest = "/", path[1:]
    else:
        prefix, rest = "", path
    segments = []
    for segment in rest.split("/"):
        if segment in ("", "."):
            continue
        if segment == "..":
            if segments and segments[-1] != "..":
                segments.pop()
            elif prefix:
                continue  # .. at an absolute anchor stays at the anchor
            else:
                segments.append(segment)  # relative .. stays lexical
            continue
        segments.append(segment)
    if not segments:
        return prefix or "/"
    return (prefix.rstrip("/") + "/" if prefix else "") + "/".join(segments)


def canonical_project_input(value: str) -> str:
    """Resolve and canonicalize one CLI --project value exactly once.

    The CLI resolves a relative value against the invoking working directory
    (documented CLI semantics); the native plugin entry refuses relative paths
    instead of guessing a host cwd. Dot segments collapse lexically, so
    ``/a/x/../b`` selects exactly what ``/a/b`` selects. Every later consumer —
    selection, parsing, cache scope, resume records — sees the same key.
    """
    expanded = os.path.expanduser(value)
    if not is_absolute_project_path(expanded):
        expanded = str(Path.cwd() / expanded)
    return normalize_project_key(lexically_resolve_path(expanded))


def matches_project(cwd: str, requested: str | None) -> bool:
    if not requested:
        return True
    actual = normalize_project_key(cwd)
    target = normalize_project_key(requested)
    if target == "/":
        return actual.startswith("/")  # the absolute root selects every absolute descendant
    return actual == target or actual.startswith(target + "/")


def iter_scalars(value: Any) -> Iterable[tuple[str | None, Any]]:
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(item, (dict, list)):
                yield from iter_scalars(item)
            else:
                yield str(key), item
    elif isinstance(value, list):
        for item in value:
            yield from iter_scalars(item)
    else:
        yield None, value


def jsonish_arguments(arguments: Any) -> str:
    if isinstance(arguments, str):
        try:
            decoded = json.loads(arguments)
        except (json.JSONDecodeError, TypeError):
            return arguments
        return json.dumps(decoded, ensure_ascii=False, sort_keys=True)
    return json.dumps(arguments, ensure_ascii=False, sort_keys=True)


def classify_platform(cwd: str) -> str:
    if re.match(r"^[A-Za-z]:\\", cwd.strip()):
        return "windows"
    if cwd.strip().startswith("/"):
        return "macos" if cwd.strip().startswith("/Users/") else "posix_other"
    return "unknown"


def classify_rollout_role(meta: dict[str, Any]) -> tuple[str, str]:
    thread_source = str(meta.get("thread_source") or "").casefold()
    source = meta.get("source")
    if thread_source in {"user", "realtime_voice"}:
        return "root_task", "structured"
    if thread_source == "subagent" and isinstance(source, dict):
        subagent = source.get("subagent")
        if isinstance(subagent, dict):
            if isinstance(subagent.get("thread_spawn"), dict):
                return "task_subagent", "structured"
            if str(subagent.get("other") or "").casefold() == "guardian":
                return "action_reviewer", "structured"
    source_text = json.dumps(source, ensure_ascii=False, sort_keys=True) if not isinstance(source, str) else source
    if thread_source == "subagent" and "guardian" in source_text.casefold():
        return "action_reviewer", "heuristic"
    if thread_source == "subagent" and meta.get("parent_thread_id"):
        return "task_subagent", "heuristic"
    if not thread_source and not meta.get("parent_thread_id"):
        return "root_task", "heuristic"
    return "unknown_system_rollout", "structured" if thread_source else "heuristic"


def stable_identifier(value: str, config: AnalysisConfig, prefix: str) -> str:
    if config.privacy_mode == "local" and not config.metrics_only:
        return value
    digest = hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()[:12]
    return f"{prefix}-{digest}"


def output_text(value: Any) -> str:
    parts: list[str] = []

    def visit(item: Any, parent_key: str | None = None) -> None:
        if isinstance(item, dict):
            block_type = str(item.get("type") or "").casefold()
            if block_type in {"image", "audio", "input_image", "input_audio"}:
                return
            for key, child in item.items():
                lowered = str(key).casefold()
                if lowered in {"data", "image_url", "audio_url", "authorization", "token", "credential"}:
                    continue
                visit(child, lowered)
        elif isinstance(item, list):
            for child in item:
                visit(child, parent_key)
        elif isinstance(item, str) and parent_key in {None, "text", "message", "output", "content"}:
            if item.startswith("data:") or (len(item) > 512 and LONG_TOKEN_RE.fullmatch(item.strip())):
                return
            parts.append(item)

    visit(value)
    return "\n".join(parts)


def structured_outcome(value: Any) -> tuple[str, int | None]:
    success_seen = False
    exit_code: int | None = None
    for key, scalar in iter_scalars(value):
        lowered_key = (key or "").casefold()
        if lowered_key in {"exit_code", "exitcode", "returncode"}:
            try:
                current = int(scalar)
            except (TypeError, ValueError):
                continue
            exit_code = current if exit_code is None else exit_code
            if current != 0:
                return "failure", current
            success_seen = True
        elif lowered_key in {"success", "ok"}:
            if scalar is False:
                return "failure", exit_code
            if scalar is True:
                success_seen = True
        elif lowered_key in {"is_error", "iserror"} and scalar is True:
            return "failure", exit_code
        elif lowered_key == "status":
            status = str(scalar).casefold()
            if status in {"failed", "failure", "error", "denied"}:
                return "failure", exit_code
            if status in {"completed", "complete", "success", "succeeded", "ok", "passed"}:
                success_seen = True
    return ("success" if success_seen else "unknown"), exit_code


def analyze_tool_output(value: Any, call: dict[str, Any]) -> dict[str, Any]:
    outcome, exit_code = structured_outcome(value)
    text = output_text(value)
    # The tool returned a job handle. Partial stdout cannot establish the command's outcome.
    moved_to_background = (
        call.get("tool") in {"bash", "pwsh"} and outcome != "failure"
        and exit_code is None and SHELL_HANDOFF_RE.search(text) is not None
    )
    if moved_to_background:
        outcome = "unknown"
        text = ""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    runtime_exit_codes = [int(match.group(1)) for line in lines if (match := RUNTIME_EXIT_LINE_RE.fullmatch(line))]
    if outcome == "unknown":
        if runtime_exit_codes:
            exit_code = next((code for code in runtime_exit_codes if code != 0), runtime_exit_codes[-1])
            outcome = "failure" if exit_code != 0 else "success"
        elif any(RUNTIME_FAILURE_LINE_RE.fullmatch(line) for line in lines):
            outcome = "failure"
        elif any(RUNTIME_SUCCESS_LINE_RE.fullmatch(line) for line in lines):
            outcome = "success"
    diagnostic_nonzero = outcome == "failure" and bool(call.get("diagnostic"))
    structured_failure = outcome == "failure" and not diagnostic_nonzero
    text_signal = False
    text_signal_cause: str | None = None
    if outcome != "failure" and not call.get("content_dump"):
        for line in lines:
            for cause, pattern in TEXT_ERROR_RULES:
                if pattern.fullmatch(line):
                    text_signal = True
                    text_signal_cause = cause
                    break
            if text_signal:
                break
    cause = None
    if structured_failure or text_signal:
        for candidate, pattern in FAILURE_CAUSE_RULES:
            if pattern.search(text):
                cause = candidate
                break
        cause = cause or text_signal_cause or "other"
    wall_seconds = 0.0
    for line in lines:
        match = WALL_TIME_LINE_RE.fullmatch(line)
        if match:
            wall_seconds = max(wall_seconds, float(match.group(1)))
    for key, scalar in iter_scalars(value):
        if (key or "").casefold() in {"wall_time_seconds", "elapsed_seconds", "duration_seconds"}:
            try:
                wall_seconds = max(wall_seconds, float(scalar))
            except (TypeError, ValueError):
                pass
    return {
        "outcome": outcome,
        "exit_code": exit_code,
        "moved_to_background": moved_to_background,
        "structured_failure": structured_failure,
        "text_error_signal": text_signal,
        "diagnostic_nonzero": diagnostic_nonzero,
        "cause": cause,
        "wall_seconds": wall_seconds,
        "rule_version": FAILURE_RULE_VERSION,
        "confidence": "high" if structured_failure or diagnostic_nonzero else ("medium" if text_signal else "none"),
    }


def canonical_tool_name(name: str) -> str:
    return name.rsplit("__", 1)[-1].rsplit(".", 1)[-1]


def mcp_server_name(tool_name: str) -> str | None:
    """Derive the MCP server / plugin name from a namespaced tool name."""
    lowered = tool_name.casefold()
    if "mcp__" in lowered:
        parts = tool_name.split("__")
        return parts[1] if len(parts) > 1 else parts[0]
    if lowered.startswith("mcp"):
        return derived_mcp_server_after_prefix(tool_name)
    return None


def derived_mcp_server_after_prefix(tool_name: str) -> str:
    return tool_name[3:].split("_")[0] or tool_name


def skill_name(arguments: Any) -> str:
    """Extract the skill name from a skill tool call, with a stable fallback bucket."""
    decoded = arguments
    if isinstance(arguments, str):
        try:
            decoded = json.loads(arguments)
        except (json.JSONDecodeError, TypeError):
            decoded = arguments
    if isinstance(decoded, dict):
        value = decoded.get("name")
    elif isinstance(decoded, str):
        match = re.search(r'"name"\s*:\s*"([^"]+)"', decoded)
        value = match.group(1) if match else None
    else:
        value = None
    if isinstance(value, str) and value.strip():
        return value.strip()
    return "skill"


def call_fingerprint(name: str, arguments: Any) -> str:
    decoded = arguments
    if isinstance(arguments, str):
        try:
            decoded = json.loads(arguments)
        except (json.JSONDecodeError, TypeError):
            decoded = arguments
    if isinstance(decoded, dict):
        transport_only = {"sandbox_permissions", "justification", "prefix_rule", "yield_time_ms", "max_output_tokens"}
        decoded = {key: value for key, value in decoded.items() if key not in transport_only}
    raw = decoded if isinstance(decoded, str) else json.dumps(decoded, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256((name + "\0" + raw).encode("utf-8", errors="replace")).hexdigest()


def call_approval_mode(arguments: Any) -> str:
    decoded = arguments
    if isinstance(arguments, str):
        try:
            decoded = json.loads(arguments)
        except (json.JSONDecodeError, TypeError):
            return "default"
    if not isinstance(decoded, dict):
        return "default"
    return str(decoded.get("sandbox_permissions") or "default")


def contains_git_commit(arguments: Any) -> bool:
    raw = arguments if isinstance(arguments, str) else json.dumps(arguments, ensure_ascii=False)
    return bool(re.search(r"(?:^|[\s;|&])git\s+commit(?:\s|$)", raw))


def message_text(payload: dict[str, Any]) -> str:
    value = payload.get("message")
    if isinstance(value, str):
        return value
    content = payload.get("content")
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for item in content:
        if isinstance(item, dict) and isinstance(item.get("text"), str):
            parts.append(item["text"])
    return "\n".join(parts)


def session_source_root(config: AnalysisConfig) -> Path:
    return config.dsh_home


def parse_dsh_generation_filename(filename: str, compression: str = "zstd") -> int | None:
    """Read the Session format generation named by one canonical log filename.

    Mirrors the upstream grammar: `session.jsonl[.zstd]` is generation 0 and
    `session.vN.jsonl[.zstd]` is generation N >= 1. Temporary, uppercase,
    leading-zero, `.v0`, and opposite-encoding names are not canonical and
    return `None`, so an in-flight write is never mistaken for a committed
    generation.
    """
    suffix = dict(DSH_LOG_COMPRESSION_SUFFIXES).get(compression)
    if suffix is None:
        raise ValueError(f"unsupported DSH log compression: {compression}")
    if not filename.endswith(suffix):
        return None
    stem = filename[: len(filename) - len(suffix)]
    match = DSH_SESSION_LOG_RE.match(stem)
    if match is None:
        return None
    if match.group(1) is None:
        return 0
    version = int(match.group(1))
    return version if version <= sys.maxsize else None


@dataclass(frozen=True)
class DshSessionLog:
    """One selected generation for one logical DSH session."""

    path: Path
    version: int
    workspace_key: str
    session_id: str
    compression: str = "zstd"


def discover_dsh_session_logs(sessions_root: Path, coverage: dict[str, Any]) -> list[DshSessionLog]:
    """Select exactly one log generation per logical session directory.

    Mirrors the upstream resolver: only immediate children of the sessions root
    are project directories, only immediate children of those are session
    directories, and the highest canonical generation version inside a session
    directory wins. Selection never consults file mtime and never sums
    generations, so a migrated session is counted once and a temporary or
    noncanonical artifact is never selected.

    A session whose newest generation is newer than this reader, corrupt, or
    stored under the opposite encoding is diagnosed and skipped rather than
    silently reported from an older generation.
    """
    entries = coverage.setdefault("generation_diagnostics", {})
    readable: list[DshSessionLog] = []
    if not sessions_root.is_dir():
        return readable
    try:
        projects = sorted(entry for entry in sessions_root.iterdir() if entry.is_dir())
    except OSError:
        coverage["unreadable_files"] += 1
        return readable
    for project in projects:
        try:
            session_dirs = sorted(entry for entry in project.iterdir() if entry.is_dir())
        except OSError:
            coverage["unreadable_files"] += 1
            continue
        for session_dir in session_dirs:
            try:
                names = sorted(entry.name for entry in session_dir.iterdir() if entry.is_file())
            except OSError:
                coverage["unreadable_files"] += 1
                continue
            # A DSH_HOME is configured for exactly one physical encoding, so a
            # directory holding both is ambiguous and reported rather than
            # guessed at.
            by_compression: dict[str, list[tuple[int, str]]] = {}
            for compression, _ in DSH_LOG_COMPRESSION_SUFFIXES:
                for name in names:
                    version = parse_dsh_generation_filename(name, compression)
                    if version is not None:
                        by_compression.setdefault(compression, []).append((version, name))
            if len(by_compression) > 1:
                entries["encoding_mismatch"] = entries.get("encoding_mismatch", 0) + 1
                continue
            if not by_compression:
                continue
            compression, generations = next(iter(by_compression.items()))
            version, name = max(generations, key=lambda item: item[0])
            if version > DSH_SESSION_FORMAT_VERSION:
                entries["newer_generation"] = entries.get("newer_generation", 0) + 1
                continue
            if version < 4:
                entries["migration_required"] = entries.get("migration_required", 0) + 1
                continue
            if version >= 1:
                entries["versioned_generations"] = entries.get("versioned_generations", 0) + 1
            else:
                entries["legacy_generations"] = entries.get("legacy_generations", 0) + 1
            if compression != "zstd":
                entries["plaintext_generations"] = entries.get("plaintext_generations", 0) + 1
            if len(generations) > 1:
                entries["coexisting_generations"] = entries.get("coexisting_generations", 0) + 1
            readable.append(
                DshSessionLog(
                    path=session_dir / name,
                    version=version,
                    workspace_key=project.name,
                    session_id=session_dir.name,
                    compression=compression,
                )
            )
    readable.sort(key=lambda item: (item.workspace_key, item.session_id, item.version))
    return readable


def detect_legacy_flat_session_logs(sessions_root: Path, coverage: dict[str, Any]) -> int:
    """Count pre-directory session artifacts that this reader refuses to select.

    Upstream rejects a flat `<project>/<session-id>.jsonl[.zstd]` layout, which
    predates the per-session directory. Counting it keeps an unreadable old
    deployment visible instead of silently reporting fewer sessions.
    """
    if not sessions_root.is_dir():
        return 0
    suffixes = (".jsonl.zstd", ".jsonl")
    found = 0
    try:
        for project in sessions_root.iterdir():
            if not project.is_dir():
                continue
            for entry in project.iterdir():
                if entry.is_file() and entry.name.endswith(suffixes) and entry.name != "session.jsonl":
                    found += 1
    except OSError:
        coverage["unreadable_files"] += 1
    return found


def new_session(meta: dict[str, Any], timestamp: datetime, path: Path, config: AnalysisConfig) -> dict[str, Any]:
    cwd = str(meta.get("cwd") or "unknown")
    rollout_id = str(meta.get("id") or path.stem)
    session_id = str(meta.get("session_id") or "")
    parent_thread_id = str(meta.get("parent_thread_id") or "")
    family_id = session_id or parent_thread_id or rollout_id
    role, classification_basis = classify_rollout_role(meta)
    try:
        rollout_file = path.relative_to(session_source_root(config) / "sessions").as_posix()
    except ValueError:
        rollout_file = path.name
    return {
        "rollout_id": rollout_id,
        "family_id": family_id,
        "parent_thread_id": parent_thread_id,
        "thread_source": str(meta.get("thread_source") or ""),
        "originator": str(meta.get("originator") or ""),
        "role": role,
        "classification_basis": classification_basis,
        "rollout_file": rollout_file,
        "session_header_records": 1,
        "insights_command_seen": False,
        "timestamp": timestamp,
        "observed_start": timestamp,
        "observed_end": timestamp,
        "project": project_label(cwd),
        "cwd": cwd,
        "platform": classify_platform(cwd),
        "turn_ids": set(),
        "task_started": 0,
        "task_complete": 0,
        "duration_ms": 0,
        "user_messages": 0,
        "assistant_messages": 0,
        "prompt_lengths": [],
        "topic_text_parts": [],
        "first_prompt": "",
        "correction_messages": 0,
        "clarification_requests": 0,
        "tool_calls": 0,
        "tool_activity": {},
        "tool_counts": Counter(),
        "tool_failures": 0,
        "text_error_signals": 0,
        "diagnostic_nonzero": 0,
        "failure_causes": Counter(),
        "failure_confidence": Counter(),
        "failure_tools": Counter(),
        "permission_blocks": 0,
        "patches": 0,
        "failed_patches": 0,
        "subagents": 0,
        "web_searches": 0,
        "web_fetches": 0,
        "model_selections": 0,
        "reasoning_efforts": Counter(),
        "mcp_calls": 0,
        "skill_calls": 0,
        "skill_counts": Counter(),
        "mcp_server_counts": Counter(),
        "web_search_events": 0,
        "mcp_call_events": 0,
        "aborted_turns": 0,
        "git_commits": 0,
        "tokens": {key: 0 for key in TOKEN_KEYS},
        "calls": {},
        "call_sequence": 0,
        "state_epoch": 0,
        "last_failed_calls": {},
        "fingerprint_counts": Counter(),
        "failed_fingerprints": Counter(),
        "repeated_retries": 0,
        "unchanged_retries": 0,
        "state_change_retries": 0,
        "polling_retries": 0,
        "tool_run_seconds": 0.0,
        "wait_seconds": 0.0,
        "verification_successes": 0,
        "verification_failures": 0,
        "verification_kinds": Counter(),
        "accepted_evidence": 0,
        "file_extensions": Counter(),
        "skill_mentions": Counter(),
        "assistant_latency_seconds": [],
        "user_response_seconds": [],
        "last_user_at": None,
        "last_agent_at": None,
        "awaiting_agent": False,
        "work_area": "general",
        "session_type": "conversation",
        "excerpt_candidates": [],
        "semantic_messages": [],
        "semantic_message_digests": set(),
        "meta_analysis": False,
        "usage_by_step": {},
        "provider_models": Counter(),
        "provider_title": "",
        "fallback_title": "",
        "turn_started_at": {},
        "llm_retries": 0,
        "llm_retries_performed": 0,
        "llm_retry_chains": set(),
        "denied_approvals": 0,
        "approval_requests": {},
        "rejected_approval_call_ids": set(),
        "permission_counted_call_ids": set(),
        "denied_decision_ids": set(),
    }


def add_semantic_message(
    session: dict[str, Any],
    role: str,
    raw: str,
    config: AnalysisConfig,
    *,
    record_identity: str = "",
    seq: int | None = None,
) -> None:
    """Capture bounded, sanitized conversation text only for semantic preparation."""
    if not config.semantic_capture or config.metrics_only or config.privacy_mode == "metrics":
        return
    if role not in {"user", "assistant"} or not raw:
        return
    cleaned = strip_dsh_sensitive_blocks(SENSITIVE_BLOCK_RE.sub("", raw))
    cleaned = analysis_text(cleaned, config, 12000)
    if not cleaned or cleaned in {"[context omitted]", "[code omitted]"}:
        return
    digest = hashlib.sha256(f"{role}\0{cleaned}".encode("utf-8")).hexdigest()
    if digest in session["semantic_message_digests"]:
        return
    session["semantic_message_digests"].add(digest)
    session["semantic_messages"].append(
        {
            "id": f"message-{digest[:16]}",
            "role": role,
            "text": cleaned,
            "record_identity": record_identity,
            "seq": seq,
            "digest": digest,
        }
    )


def shadow_semantic_messages(session: dict[str, Any], shadowed_seqs: set[int]) -> None:
    """Drop semantic evidence that a later surface replacement shadowed.

    `surfaceOp: {op: 'replace', startSeq, endSeq}` means the replacing node
    covers those surface nodes; the model-visible surface no longer contains
    them. Event statistics stay historical (tool execution is still counted),
    but shadowed conversation text must not re-enter the semantic summary as if
    it were still live.
    """
    retained = []
    removed = 0
    for message in session["semantic_messages"]:
        seq = message.get("seq")
        if isinstance(seq, int) and not isinstance(seq, bool) and seq in shadowed_seqs:
            digest = message.get("digest")
            if isinstance(digest, str):
                session["semantic_message_digests"].discard(digest)
            removed += 1
            continue
        retained.append(message)
    if removed:
        session["semantic_messages"] = retained
        session["semantic_shadowed_messages"] += removed


def surface_shadow_range(surface_op: Any) -> tuple[int, int] | None:
    """Return the inclusive shadowed sequence range of a replacement surfaceOp."""
    if not isinstance(surface_op, dict):
        return None
    if surface_op.get("op") != "replace":
        return None
    start = surface_op.get("startSeq")
    end = surface_op.get("endSeq")
    if not isinstance(start, int) or not isinstance(end, int) or isinstance(start, bool) or isinstance(end, bool):
        return None
    if start < 0 or end < 0:
        return None
    return start, end


def dsh_user_message_is_human(data: dict[str, Any]) -> bool:
    """Whether a `user/message` is a direct human prompt rather than injected context.

    Native DSH projects a direct human prompt, synthetic `agent.inject()`
    context, and entered goal rounds into the same user-role event; `source`
    is what separates them. The source union is merge-extensible, so only the
    documented human kind counts as human and every other (or absent, as in
    invalid messages without a source) value cannot be inferred to be human input.
    """
    source = data.get("source")
    if not isinstance(source, dict):
        raise ValueError("V4 user message requires source")
    return str(source.get("kind") or "") == DSH_HUMAN_SOURCE_KIND


def tool_evidence_summary(value: Any, call: dict[str, Any], analysis: dict[str, Any], config: AnalysisConfig) -> str:
    facts = [f"工具 {call.get('tool', 'unknown')}", f"结果 {analysis['outcome']}"]
    if analysis.get("exit_code") is not None:
        facts.append(f"退出码 {analysis['exit_code']}")
    if analysis.get("cause"):
        facts.append(f"原因 {analysis['cause']}")
    if call.get("verification"):
        facts.append("验证命令")
    if call.get("state_change"):
        facts.append("状态变更")
    if call.get("git_commit") and analysis["outcome"] == "success":
        facts.append("Git 提交成功")
    if not call.get("content_dump"):
        lines = [line.strip() for line in output_text(value).splitlines() if line.strip()]
        selected = [line for line in lines if TOOL_EVIDENCE_LINE_RE.search(line)][:3]
        if not selected and analysis.get("cause"):
            selected = [line for line in lines if any(pattern.search(line) for _, pattern in FAILURE_CAUSE_RULES)][:1]
        if selected:
            facts.append("；".join(selected))
    return analysis_text("；".join(facts), config, 700)


def add_semantic_tool_evidence(
    session: dict[str, Any],
    value: Any,
    call: dict[str, Any],
    analysis: dict[str, Any],
    config: AnalysisConfig,
    *,
    record_identity: str,
    seq: int | None = None,
) -> None:
    if (
        not config.semantic_capture
        or config.metrics_only
        or analysis_privacy(config) == "metrics"
        or config.analysis_depth != "evidence"
    ):
        return
    detailed = call.get("verification") or call.get("state_change") or analysis.get("outcome") == "failure" or call.get("git_commit")
    if not detailed and call.get("group", "other") == "other":
        return
    include_output = detailed and call.get("group") != "mcp" and not analysis.get("moved_to_background")
    summary = tool_evidence_summary(value if include_output else "", call, analysis, config)
    if not summary:
        return
    digest = hashlib.sha256(f"tool\0{record_identity}\0{summary}".encode("utf-8")).hexdigest()
    if digest in session["semantic_message_digests"]:
        return
    session["semantic_message_digests"].add(digest)
    session["semantic_messages"].append(
        {
            "id": f"tool-{digest[:16]}",
            "role": "tool",
            "text": summary,
            "record_identity": record_identity,
            "seq": seq,
            "digest": digest,
            "tool_facts": {
                "tool": call.get("tool", "unknown"),
                "group": call.get("group", "other"),
                "outcome": analysis.get("outcome", "unknown"),
                "exit_code": analysis.get("exit_code"),
                "cause": analysis.get("cause"),
                "verification": bool(call.get("verification")),
                "state_change": bool(call.get("state_change")),
                "git_commit": bool(call.get("git_commit")),
            },
        }
    )


def add_cancelled_tool_evidence(
    session: dict[str, Any],
    config: AnalysisConfig,
    summary: str,
    call: dict[str, Any],
    *,
    cancelled: str,
    record_identity: str,
    seq: int | None = None,
) -> None:
    """Retain one structured caller-cancellation as bounded settled evidence."""
    if (
        not config.semantic_capture
        or config.metrics_only
        or analysis_privacy(config) == "metrics"
        or config.analysis_depth != "evidence"
    ):
        return
    if not summary:
        return
    digest = hashlib.sha256(f"tool\0{record_identity}\0{summary}".encode("utf-8")).hexdigest()
    if digest in session["semantic_message_digests"]:
        return
    session["semantic_message_digests"].add(digest)
    session["semantic_messages"].append(
        {
            "id": f"tool-{digest[:16]}",
            "role": "tool",
            "text": summary,
            "record_identity": record_identity,
            "seq": seq,
            "digest": digest,
            "tool_facts": {
                "tool": call.get("tool", "unknown"),
                "group": call.get("group", "other"),
                "outcome": "cancelled",
                "cancelled": cancelled,
                "record_identity": record_identity,
                "call_id": call.get("call_id"),
                "turn": call.get("turn"),
                "step": call.get("step"),
                "exit_code": None,
                "cause": None,
                "verification": bool(call.get("verification")),
                "state_change": bool(call.get("state_change")),
                "git_commit": bool(call.get("git_commit")),
            },
        }
    )


def add_blocked_tool_evidence(
    session: dict[str, Any],
    config: AnalysisConfig,
    summary: str,
    call: dict[str, Any],
    *,
    approval: str,
    record_identity: str,
    seq: int | None = None,
) -> None:
    """Retain one structured approval non-grant (rc.2 APPROVAL_CANCELLED /
    APPROVAL_UNAVAILABLE) as bounded blocked evidence. It is neither a caller
    cancellation nor a human rejection and never attributes a failure."""
    if (
        not config.semantic_capture
        or config.metrics_only
        or analysis_privacy(config) == "metrics"
        or config.analysis_depth != "evidence"
    ):
        return
    if not summary:
        return
    digest = hashlib.sha256(f"tool\0{record_identity}\0{summary}".encode("utf-8")).hexdigest()
    if digest in session["semantic_message_digests"]:
        return
    session["semantic_message_digests"].add(digest)
    session["semantic_messages"].append(
        {
            "id": f"tool-{digest[:16]}",
            "role": "tool",
            "text": summary,
            "record_identity": record_identity,
            "seq": seq,
            "digest": digest,
            "tool_facts": {
                "tool": call.get("tool", "unknown"),
                "group": call.get("group", "other"),
                "outcome": "blocked",
                "approval": approval,
                "record_identity": record_identity,
                "call_id": call.get("call_id"),
                "turn": call.get("turn"),
                "step": call.get("step"),
                "exit_code": None,
                "cause": None,
                "verification": bool(call.get("verification")),
                "state_change": bool(call.get("state_change")),
                "git_commit": bool(call.get("git_commit")),
            },
        }
    )


def add_recovery_tool_evidence(
    session: dict[str, Any],
    config: AnalysisConfig,
    summary: str,
    call: dict[str, Any],
    recovery: str,
    *,
    record_identity: str,
    seq: int | None = None,
) -> None:
    """Retain one official recovery result as bounded uncertainty evidence."""
    if (
        not config.semantic_capture
        or config.metrics_only
        or analysis_privacy(config) == "metrics"
        or config.analysis_depth != "evidence"
    ):
        return
    if not summary:
        return
    digest = hashlib.sha256(f"tool\0{record_identity}\0{summary}".encode("utf-8")).hexdigest()
    if digest in session["semantic_message_digests"]:
        return
    session["semantic_message_digests"].add(digest)
    session["semantic_messages"].append(
        {
            "id": f"tool-{digest[:16]}",
            "role": "tool",
            "text": summary,
            "record_identity": record_identity,
            "seq": seq,
            "digest": digest,
            "tool_facts": {
                "tool": call.get("tool", "unknown"),
                "group": call.get("group", "other"),
                "outcome": "unknown",
                "recovery": recovery,
                "record_identity": record_identity,
                "call_id": call.get("call_id"),
                "turn": call.get("turn"),
                "step": call.get("step"),
                "exit_code": None,
                "cause": None,
                "verification": bool(call.get("verification")),
                "state_change": bool(call.get("state_change")),
                "git_commit": bool(call.get("git_commit")),
            },
        }
    )


def add_excerpt_candidate(session: dict[str, Any], kind: str, raw: str, config: AnalysisConfig) -> None:
    if config.metrics_only or config.privacy_mode == "metrics" or not raw:
        return
    sanitized = excerpt_text(raw, config)
    if not sanitized or sanitized in {"[context omitted]", "[code omitted]"}:
        return
    session["excerpt_candidates"].append({"kind": kind, "text": sanitized})


def update_token_maxima(session: dict[str, Any], payload: dict[str, Any]) -> None:
    info = payload.get("info")
    if not isinstance(info, dict):
        return
    usage = info.get("total_token_usage")
    if not isinstance(usage, dict):
        return
    for key in TOKEN_KEYS:
        value = usage.get(key)
        if isinstance(value, (int, float)) and value >= 0:
            session["tokens"][key] = max(session["tokens"][key], int(value))


def process_event(
    session: dict[str, Any],
    payload: dict[str, Any],
    config: AnalysisConfig,
    record_timestamp: datetime | None = None,
    *,
    seq: int | None = None,
) -> None:
    event_type = str(payload.get("type") or "")
    turn_id = payload.get("turn_id")
    if isinstance(turn_id, str) and event_type in {"task_started", "task_complete", "turn_aborted"}:
        session["turn_ids"].add(turn_id)
    if event_type == "task_started":
        session["task_started"] += 1
    elif event_type == "task_complete":
        session["task_complete"] += 1
        duration = payload.get("duration_ms")
        if isinstance(duration, (int, float)) and duration >= 0:
            session["duration_ms"] += int(duration)
    elif event_type == "token_count":
        update_token_maxima(session, payload)
    elif event_type == "user_message":
        raw = message_text(payload)
        cleaned = strip_dsh_sensitive_blocks(SENSITIVE_BLOCK_RE.sub("", raw))
        session["user_messages"] += 1
        session["prompt_lengths"].append(len(cleaned.strip()))
        if not session["first_prompt"]:
            session["first_prompt"] = cleaned
        safe_topic_text = local_text(cleaned, 5000)
        if len(" ".join(session["topic_text_parts"])) < 50000:
            session["topic_text_parts"].append(safe_topic_text)
        for mention in SKILL_MENTION_RE.findall(safe_topic_text):
            if "-" in mention:
                session["skill_mentions"][mention.casefold()] += 1
        if session["user_messages"] > 1 and USER_ACCEPTANCE_RE.fullmatch(cleaned.strip()):
            session["accepted_evidence"] += 1
        if record_timestamp is not None:
            last_agent = session.get("last_agent_at")
            if isinstance(last_agent, datetime) and record_timestamp >= last_agent:
                session["user_response_seconds"].append((record_timestamp - last_agent).total_seconds())
            session["last_user_at"] = record_timestamp
            session["awaiting_agent"] = True
        is_correction = session["user_messages"] > 1 and bool(CORRECTION_RE.search(cleaned))
        if is_correction:
            session["correction_messages"] += 1
            add_excerpt_candidate(session, "correction", cleaned, config)
        elif session["user_messages"] == 1:
            add_excerpt_candidate(session, "prompt", cleaned, config)
        elif session["user_messages"] <= 4:
            add_excerpt_candidate(session, "follow_up", cleaned, config)
        add_semantic_message(session, "user", cleaned, config, record_identity=str(turn_id or ""), seq=seq)
    elif event_type == "agent_message":
        session["assistant_messages"] += 1
        add_semantic_message(
            session,
            "assistant",
            message_text(payload),
            config,
            record_identity=str(turn_id or ""),
            seq=seq,
        )
        if record_timestamp is not None:
            last_user = session.get("last_user_at")
            if session.get("awaiting_agent") and isinstance(last_user, datetime) and record_timestamp >= last_user:
                session["assistant_latency_seconds"].append((record_timestamp - last_user).total_seconds())
                session["awaiting_agent"] = False
            session["last_agent_at"] = record_timestamp
    elif event_type == "patch_apply_end":
        session["patches"] += 1
        if payload.get("success") is False or str(payload.get("status", "")).casefold() in {"failed", "error"}:
            session["failed_patches"] += 1
    elif event_type == "turn_aborted":
        session["aborted_turns"] += 1
    elif event_type == "web_search_end":
        session["web_search_events"] += 1
    elif event_type == "mcp_tool_call_end":
        session["mcp_call_events"] += 1


def tool_group(name: str) -> str:
    """Name-based hints only. Never infer plugin ownership from an unfamiliar name."""
    if len(name) <= 64 and re.fullmatch(r"mcp__[A-Za-z0-9_-]{1,32}__[A-Za-z0-9_-]+", name):
        return "mcp"
    if name in {"bash", "pwsh", "shell", "exec_command", "powershell"}:
        return "shell"
    if name in {"apply_patch", "write_file", "str_replace_editor", "edit_file"}:
        return "file"
    if name in {"web_fetch", "web_search"}:
        return "network"
    return "other"


def note_activity(session: dict[str, Any], group: str, key: str) -> None:
    row = session["tool_activity"].setdefault(group, {})
    row[key] = row.get(key, 0) + 1


def process_call(
    session: dict[str, Any],
    payload: dict[str, Any],
    *,
    canonical_name: str | None = None,
) -> None:
    raw_name = str(payload.get("name") or "unknown")
    name = canonical_name or canonical_tool_name(raw_name)
    call_id = str(payload.get("call_id") or payload.get("id") or "")
    arguments = payload.get("arguments", payload.get("input", ""))
    arguments_text = jsonish_arguments(arguments)
    fingerprint = call_fingerprint(name, arguments)
    approval_mode = call_approval_mode(arguments)
    session["call_sequence"] += 1
    session["tool_calls"] += 1
    group = tool_group(raw_name)
    note_activity(session, group, "calls")
    session["tool_counts"][name] += 1
    session["fingerprint_counts"][fingerprint] += 1
    session["file_extensions"].update(extract_file_extensions(arguments))
    lowered = name.casefold()
    if lowered == "request_user_input":
        session["clarification_requests"] += 1
    if lowered in {"spawn_agent", "create_agent"}:
        session["subagents"] += 1
    if "web" in lowered and any(term in lowered for term in ("run", "search", "query")):
        session["web_searches"] += 1
    # Fetch is a distinct tool in DSH 0.2.1-rc.2 and any earlier `web.fetch`
    # alias; one search call returning many sources is still one call.
    if "web" in lowered and "fetch" in lowered:
        session["web_fetches"] += 1
    if lowered.startswith("mcp") or "mcp__" in raw_name.casefold():
        session["mcp_calls"] += 1
        server = mcp_server_name(name) or mcp_server_name(raw_name) or name
        session["mcp_server_counts"][server] += 1
    if lowered == "skill":
        session["skill_calls"] += 1
        session["skill_counts"][skill_name(arguments)] += 1
    polling = lowered in {"wait", "wait_agent", "wait_threads", "write_stdin"}
    prior_failure = session["last_failed_calls"].get(fingerprint)
    retry_kind = None
    if polling and session["fingerprint_counts"][fingerprint] > 1:
        retry_kind = "polling_retries"
    elif prior_failure:
        if approval_mode != prior_failure.get("approval_mode", "default") or session["state_epoch"] > prior_failure["state_epoch"]:
            retry_kind = "state_change_retries"
        else:
            retry_kind = "unchanged_retries"
    if retry_kind:
        session[retry_kind] += 1
    if call_id:
        session["calls"][call_id] = {
            "tool": "mcp" if group == "mcp" else name,
            "group": group,
            "retry_kind": retry_kind,
            "fingerprint": fingerprint,
            "git_commit": contains_git_commit(arguments),
            "arguments_text": arguments_text,
            "content_dump": bool(CONTENT_DUMP_COMMAND_RE.search(arguments_text)),
            "diagnostic": bool(DIAGNOSTIC_COMMAND_RE.search(arguments_text)),
            "verification": bool(VERIFICATION_COMMAND_RE.search(arguments_text)),
            "state_change": lowered in {"apply_patch", "request_user_input"} or bool(STATE_CHANGE_COMMAND_RE.search(arguments_text)),
            "polling": polling,
            "sequence": session["call_sequence"],
            "approval_mode": approval_mode,
        }


def process_call_output(
    session: dict[str, Any],
    payload: dict[str, Any],
    config: AnalysisConfig,
    *,
    cause_override: str | None = None,
    structured_permission: bool | None = None,
    seq: int | None = None,
) -> None:
    call_id = str(payload.get("call_id") or "")
    calls = session["scoped_calls"] if "scope" in payload else session["calls"]
    call = calls.get(
        payload.get("scope", call_id),
        {
            "tool": "unknown",
            "fingerprint": None,
            "git_commit": False,
            "content_dump": False,
            "diagnostic": False,
            "verification": False,
            "state_change": False,
            "polling": False,
            "sequence": session["call_sequence"],
        },
    )
    analysis = analyze_tool_output(payload.get("output"), call)
    if structured_permission is False and analysis["cause"] == "permission_boundary":
        analysis["cause"] = "other"
    if cause_override and analysis["structured_failure"]:
        analysis["cause"] = cause_override
    if analysis["structured_failure"]:
        note_activity(session, call.get("group", "other"), "failures")
        session["tool_failures"] += 1
        session["failure_tools"][call["tool"]] += 1
        if call.get("fingerprint"):
            session["failed_fingerprints"][call["fingerprint"]] += 1
            session["last_failed_calls"][call["fingerprint"]] = {
                "state_epoch": session["state_epoch"],
                "sequence": call.get("sequence", 0),
                "approval_mode": call.get("approval_mode", "default"),
            }
    if analysis["text_error_signal"]:
        session["text_error_signals"] += 1
    if analysis["diagnostic_nonzero"]:
        session["diagnostic_nonzero"] += 1
    if analysis["cause"]:
        session["failure_causes"][analysis["cause"]] += 1
        session["failure_confidence"][analysis["confidence"]] += 1
    if call.get("verification") and cause_override != "permission_boundary":
        if analysis["outcome"] == "success":
            session["verification_successes"] += 1
            session["verification_kinds"][call["tool"]] += 1
        elif analysis["structured_failure"] or analysis["text_error_signal"]:
            session["verification_failures"] += 1
    if analysis["outcome"] == "success" and call.get("state_change"):
        session["state_epoch"] += 1
    session["tool_run_seconds"] += analysis["wall_seconds"]
    if call.get("polling"):
        session["wait_seconds"] += analysis["wall_seconds"]
    if analysis["outcome"] == "success" and call.get("git_commit"):
        session["git_commits"] += 1
    if (
        analysis["cause"] == "permission_boundary"
        and analysis["structured_failure"]
    ):
        if call_id not in session["permission_counted_call_ids"]:
            session["permission_blocks"] += 1
            session["permission_counted_call_ids"].add(call_id)
    add_semantic_tool_evidence(
        session,
        payload.get("output"),
        call,
        analysis,
        config,
        record_identity=payload.get("scope") or call_id or f"sequence-{call.get('sequence', 0)}",
        seq=seq,
    )


def process_response(session: dict[str, Any], payload: dict[str, Any], config: AnalysisConfig) -> None:
    response_type = str(payload.get("type") or "")
    if response_type in {"function_call", "custom_tool_call", "web_search_call", "tool_search_call"}:
        process_call(session, payload)
    elif response_type in {"function_call_output", "custom_tool_call_output", "tool_search_output"}:
        process_call_output(session, payload, config)
    elif response_type == "message":
        role = str(payload.get("role") or "")
        if role in {"user", "assistant"}:
            add_semantic_message(
                session,
                role,
                message_text(payload),
                config,
                record_identity=str(payload.get("id") or ""),
            )


_zstandard_module: Any = None


def get_zstandard() -> Any:
    """Lazily import the only non-standard runtime dependency."""
    global _zstandard_module
    if _zstandard_module is None:
        try:
            _zstandard_module = importlib.import_module("zstandard")
        except ImportError as exc:
            raise ValueError(
                "DSH 会话分析需要 zstandard；请先安装本项目（例如 python -m pip install .）。"
            ) from exc
    return _zstandard_module


def dsh_log_compression(path: Path) -> str:
    """Physical encoding of one selected generation, from its filename suffix."""
    return "zstd" if path.name.endswith(".zstd") else "none"


# Hard read budgets for one session log. A log that exceeds any budget is
# refused with an explainable error (counted as a resource-limited file), never
# silently truncated and never replaced by an older generation.
MAX_DECODED_LOG_BYTES = 512 * 1024 * 1024
MAX_LOG_LINES = 200_000
MAX_LOG_LINE_BYTES = 32 * 1024 * 1024
MAX_HEADER_FRAME_BYTES = 4 * 1024 * 1024
_DECODE_CHUNK_BYTES = 1024 * 1024
MAX_ZSTD_WINDOW_BYTES = 64 * 1024 * 1024
_ZSTD_BLOCK_BYTES = 128 * 1024


class DshSessionLogResourceLimit(ValueError):
    """One session log exceeds a hard read budget; refuse instead of truncating."""


def _read_capped_lines(stream: Any) -> list[str]:
    return _read_capped_chunks(iter(lambda: stream.read(_DECODE_CHUNK_BYTES), b""))


def _read_capped_chunks(chunks: Any) -> list[str]:
    """Stream-split a decoded byte stream into JSONL lines under read budgets."""
    lines: list[str] = []
    total = 0
    pending = bytearray()
    for chunk in chunks:
        total += len(chunk)
        if total > MAX_DECODED_LOG_BYTES:
            raise DshSessionLogResourceLimit(
                f"decoded log exceeds {MAX_DECODED_LOG_BYTES} bytes; refusing to truncate"
            )
        pending += chunk
        start = 0
        while True:
            index = pending.find(b"\n", start)
            if index < 0:
                break
            line = bytes(pending[start:index])
            start = index + 1
            if len(line) > MAX_LOG_LINE_BYTES:
                raise DshSessionLogResourceLimit(
                    f"log line exceeds {MAX_LOG_LINE_BYTES} bytes; refusing to truncate"
                )
            if len(lines) >= MAX_LOG_LINES:
                raise DshSessionLogResourceLimit(
                    f"log exceeds {MAX_LOG_LINES} lines; refusing to truncate"
                )
            lines.append(line.decode("utf-8"))
        del pending[:start]
        if len(pending) > MAX_LOG_LINE_BYTES:
            raise DshSessionLogResourceLimit(
                f"log line exceeds {MAX_LOG_LINE_BYTES} bytes; refusing to truncate"
            )
    if pending:
        if len(pending) > MAX_LOG_LINE_BYTES:
            raise DshSessionLogResourceLimit(
                f"log line exceeds {MAX_LOG_LINE_BYTES} bytes; refusing to truncate"
            )
        if len(lines) >= MAX_LOG_LINES:
            raise DshSessionLogResourceLimit(
                f"log exceeds {MAX_LOG_LINES} lines; refusing to truncate"
            )
        lines.append(bytes(pending).decode("utf-8"))
    return lines


def read_dsh_jsonl_lines(path: Path) -> list[str] | None:
    """Read one selected generation, or `None` when it cannot be decoded.

    A corrupt generation is reported by the caller as an unreadable file. It is
    never silently replaced by an older generation. Decoding is streaming and
    bounded by `MAX_DECODED_LOG_BYTES`, `MAX_LOG_LINES` and `MAX_LOG_LINE_BYTES`
    so highly compressed or pathological logs are refused with an explainable
    error instead of exhausting the host.
    """
    if dsh_log_compression(path) == "none":
        try:
            with path.open("rb") as stream:
                return _read_capped_lines(stream)
        except OSError:
            return None
        except UnicodeDecodeError:
            return None
    zstandard = get_zstandard()
    try:
        with path.open("rb") as stream:
            return _read_capped_chunks(_iter_zstd_blocks(stream, zstandard))
    except (OSError, EOFError, UnicodeDecodeError, zstandard.ZstdError):
        return None


@dataclass(frozen=True)
class SessionHeaderScope:
    """Bounded first-record scope decision for one session log.

    `status` is one of:
    - ``read_error``   the file cannot be opened/decoded at all
    - ``outside_window`` / ``outside_project``  provably out of scope; the body
      is never parsed, cached, or read past the bounded header budget
    - ``corrupt_first_line``  the first JSONL line is not valid JSON; parsing
      must fail closed with a locator rather than guess
    - ``undecidable``  scope cannot be proven from the header (missing
      createdAt/cwd or a non-session first record); the full parse decides
    - ``in_scope``  provably inside the requested window and project filter
    """

    status: str
    timestamp: datetime | None = None
    cwd: str | None = None


def _first_line_from_chunks(chunks: Any, budget: int) -> str | None:
    """Return the first newline-terminated line from a decoded chunk stream.

    `None` means the stream ended without a newline (single-line payload is
    returned by the caller from the remaining bytes) or the budget was exceeded,
    which callers treat as an undecidable header.
    """
    pending = bytearray()
    total = 0
    for chunk in chunks:
        total += len(chunk)
        if total > budget:
            return None
        pending += chunk
        index = pending.find(b"\n")
        if index >= 0:
            if index > MAX_LOG_LINE_BYTES:
                return None
            return bytes(pending[:index]).decode("utf-8")
        if len(pending) > budget:
            return None
    return None


def read_session_header_line(path: Path) -> str | None:
    """Read only the first JSONL line of a session log under a hard budget.

    DSH writes the session header as its own first Zstandard frame, so a zstd
    log yields the header after decoding at most one frame; plaintext logs are
    read up to the first newline. Returns `None` when the line cannot be
    obtained within the budget (callers then treat scope as undecidable).
    """
    if dsh_log_compression(path) == "none":
        def plain_chunks() -> Any:
            with path.open("rb") as stream:
                while True:
                    chunk = stream.read(min(64 * 1024, MAX_HEADER_FRAME_BYTES + 1))
                    if not chunk:
                        return
                    yield chunk
        try:
            return _first_line_from_chunks(plain_chunks(), MAX_HEADER_FRAME_BYTES)
        except (OSError, UnicodeDecodeError):
            return None
    zstandard = get_zstandard()
    try:
        with path.open("rb") as stream:
            return _first_line_from_chunks(_iter_zstd_blocks(stream, zstandard), MAX_HEADER_FRAME_BYTES)
    except (OSError, EOFError, UnicodeDecodeError, zstandard.ZstdError, DshSessionLogResourceLimit):
        return None


def session_header_scope(path: Path, config: AnalysisConfig, workspace_key: str | None) -> SessionHeaderScope:
    """Decide one log's scope from its bounded header record alone."""
    try:
        line = read_session_header_line(path)
    except OSError:
        return SessionHeaderScope("read_error")
    if line is None or not line.strip():
        # An empty file cannot produce a session; a header larger than the
        # budget cannot be trusted to bound anything. Both fall through to the
        # full parse, which fails closed or reports unreadable as before.
        return SessionHeaderScope("undecidable")
    try:
        header = json.loads(line)
    except json.JSONDecodeError:
        return SessionHeaderScope("corrupt_first_line")
    if not isinstance(header, dict) or str(header.get("type") or "") != "session":
        return SessionHeaderScope("undecidable")
    timestamp = parse_dsh_timestamp(header.get("createdAt"))
    if timestamp is None:
        return SessionHeaderScope("undecidable")
    if timestamp < config.since or timestamp > config.until:
        return SessionHeaderScope("outside_window", timestamp=timestamp)
    if config.project:
        cwd = header.get("cwd") if isinstance(header.get("cwd"), str) and header.get("cwd") else None
        # The same matching contract as the in-record path: header cwd first,
        # then the lossy workspace key (decode and exact-key equality). Only a
        # decision from these inputs bounds the log; otherwise fall through.
        if matches_dsh_project(cwd, workspace_key, config.project):
            return SessionHeaderScope("in_scope", timestamp=timestamp, cwd=cwd)
        if cwd is not None:
            return SessionHeaderScope("outside_project", timestamp=timestamp, cwd=cwd)
        # cwd missing: the workspace key may still prove scope through the
        # exact-key equality inside matches_dsh_project; if it could not, the
        # decision is undecidable rather than out-of-scope.
        if workspace_key and dsh_project_key(config.project).casefold() == workspace_key.casefold():
            return SessionHeaderScope("in_scope", timestamp=timestamp)
        decoded = decode_dsh_workspace_key(workspace_key)
        if decoded is not None:
            return SessionHeaderScope("outside_project", timestamp=timestamp)
        return SessionHeaderScope("undecidable", timestamp=timestamp)
    return SessionHeaderScope("in_scope", timestamp=timestamp, cwd=header.get("cwd") if isinstance(header.get("cwd"), str) else None)


def session_log_locator(path: Path) -> str:
    """Privacy-safe locator for one session log, used in fail-closed errors.

    Directory names come from the host's lossy project key grammar and the
    session directory id; both pass through redaction so no raw private path
    is echoed into an error that may reach a model or report.
    """
    workspace = path.parent.parent.name if path.parent.parent.name else "unknown"
    session_dir = path.parent.name or "unknown"
    return f"{redact_text(workspace, 100)}/{redact_text(session_dir, 100)}"


def _iter_zstd_blocks(stream: Any, zstandard: Any) -> Any:
    """Decode at most one 128 KiB Zstandard block per call, retaining EOF checks.

    Block framing follows the official Zstandard format. The library validates
    headers, compressed data, checksums and EOF; this reader only limits each
    input call so decompressobj cannot allocate a whole expanded frame first.
    https://github.com/facebook/zstd/blob/dev/doc/zstd_compression_format.md
    """
    encoded = 0
    decoded = 0
    frame_index = 0

    def exact(size: int) -> bytes:
        nonlocal encoded
        data = stream.read(size)
        encoded += len(data)
        if encoded > MAX_DECODED_LOG_BYTES:
            raise DshSessionLogResourceLimit(
                f"encoded log exceeds {MAX_DECODED_LOG_BYTES} bytes; refusing to truncate"
            )
        if len(data) != size:
            raise EOFError("truncated Zstandard frame")
        return data

    while True:
        # Frame headers occupy at most 18 bytes including the magic number.
        start = stream.tell()
        probe = stream.read(18)
        if not probe:
            if frame_index == 0:
                raise EOFError("empty Zstandard log")
            return
        header_size = zstandard.frame_header_size(probe)
        stream.seek(start)
        header = exact(header_size)
        parameters = zstandard.get_frame_parameters(header)
        if parameters.window_size > MAX_ZSTD_WINDOW_BYTES:
            raise DshSessionLogResourceLimit(
                f"Zstandard window exceeds {MAX_ZSTD_WINDOW_BYTES} bytes; refusing to truncate"
            )
        known_size = parameters.content_size not in {
            zstandard.CONTENTSIZE_UNKNOWN, zstandard.CONTENTSIZE_ERROR
        }
        if known_size and parameters.content_size > MAX_DECODED_LOG_BYTES - decoded:
            raise DshSessionLogResourceLimit(
                f"decoded log exceeds {MAX_DECODED_LOG_BYTES} bytes; refusing to truncate"
            )
        if frame_index == 0 and known_size and parameters.content_size > MAX_HEADER_FRAME_BYTES:
            raise DshSessionLogResourceLimit(
                f"V4 header frame exceeds {MAX_HEADER_FRAME_BYTES} bytes"
            )
        obj = zstandard.ZstdDecompressor().decompressobj()
        obj.decompress(header)
        first = bytearray()
        while True:
            block_header = exact(3)
            value = int.from_bytes(block_header, "little")
            last, kind, size = value & 1, (value >> 1) & 3, value >> 3
            if kind == 3 or size > _ZSTD_BLOCK_BYTES:
                raise zstandard.ZstdError("invalid Zstandard block header")
            payload = exact(1 if kind == 1 else size)
            chunk = obj.decompress(block_header + payload)
            decoded += len(chunk)
            if decoded > MAX_DECODED_LOG_BYTES:
                raise DshSessionLogResourceLimit(
                    f"decoded log exceeds {MAX_DECODED_LOG_BYTES} bytes; refusing to truncate"
                )
            if frame_index == 0:
                first.extend(chunk)
                if len(first) > MAX_HEADER_FRAME_BYTES:
                    raise DshSessionLogResourceLimit(
                        f"V4 header frame exceeds {MAX_HEADER_FRAME_BYTES} bytes"
                    )
            elif chunk:
                yield chunk
            if last:
                break
        if parameters.has_checksum:
            obj.decompress(exact(4))
        if not obj.eof:
            raise EOFError("truncated Zstandard frame")
        if frame_index == 0:
            if not first or first.count(b"\n") != 1 or not first.endswith(b"\n"):
                raise ValueError("V4 first frame must contain exactly the header line")
            yield bytes(first)
        frame_index += 1


def dsh_content_text(value: Any) -> str:
    if not isinstance(value, dict):
        return ""
    content = value.get("content")
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for item in content:
        if isinstance(item, dict) and isinstance(item.get("text"), str):
            parts.append(item["text"])
    return "\n".join(parts)


def canonical_dsh_tool_name(name: str) -> str:
    value = str(name or "unknown")
    if value.casefold().startswith("mcp__zotero__"):
        return "mcp__zotero"
    return value


def dsh_tool_call_id(data: dict[str, Any]) -> str:
    message = data["message"]
    if message["toolCallId"] != message["source"]["callId"]:
        raise ValueError("V4 tool result call identity conflict")
    return message["toolCallId"]


def record_dsh_usage(
    session: dict[str, Any],
    turn: Any,
    step: Any,
    usage: Any,
    source: str,
) -> None:
    if not isinstance(usage, dict):
        return
    key = (str(turn or ""), str(step or ""))
    existing = session["usage_by_step"].get(key)
    if source == "message" or existing is None or existing.get("source") != "message":
        session["usage_by_step"][key] = {"source": source, "usage": dict(usage)}


def finalize_dsh_tokens(session: dict[str, Any]) -> None:
    """Align DSH tokens with the native token-meter projection.

    Native DSH projects each deduplicated (turn,step) usage sample as:
    usage.inputTokens -> uncachedInputTokens and usage.cacheReadTokens ->
    cacheReadTokens (both summed per step). usage.outputTokens already includes
    reasoning as an output subdivision, so reasoningTokens is reported as a
    breakdown and must not be added to total_tokens again.
    """
    tokens = {key: 0 for key in (*TOKEN_KEYS, "uncached_input_tokens")}
    cache_write_tokens = 0
    for entry in session["usage_by_step"].values():
        usage = entry.get("usage")
        if not isinstance(usage, dict):
            continue
        for source_key, target_key in (
            ("inputTokens", "uncached_input_tokens"),
            ("outputTokens", "output_tokens"),
            ("reasoningTokens", "reasoning_output_tokens"),
            ("cacheReadTokens", "cached_input_tokens"),
        ):
            value = usage.get(source_key)
            if isinstance(value, (int, float)) and value >= 0:
                tokens[target_key] += int(value)
        cache_write = usage.get("cacheWriteTokens")
        if isinstance(cache_write, (int, float)) and cache_write >= 0:
            cache_write_tokens += int(cache_write)
    tokens["input_tokens"] = tokens["uncached_input_tokens"] + tokens["cached_input_tokens"]
    tokens["cache_write_tokens"] = cache_write_tokens
    tokens["total_tokens"] = (
        tokens["uncached_input_tokens"]
        + tokens["cached_input_tokens"]
        + tokens["output_tokens"]
        + cache_write_tokens
    )
    session["tokens"] = tokens
    samples = [entry["usage"] for entry in session["usage_by_step"].values() if isinstance(entry.get("usage"), dict)]
    session["token_measurement"] = {
        # Per-step values are recorded by the host. `total_tokens` is a
        # consistent derived sum (uncached + cached + output + cache-write), so
        # it is never presented as a provider-reported total.
        "input_tokens": "derived",
        "uncached_input_tokens": "recorded",
        "cached_input_tokens": "recorded",
        "output_tokens": "recorded",
        "reasoning_output_tokens": "recorded",
        "cache_write_tokens": "recorded",
        "total_tokens": "derived",
        "usage_samples": len(samples),
        "usage_total_samples": sum(
            1 for usage in samples
            if isinstance(usage.get("totalTokens"), (int, float)) and not isinstance(usage.get("totalTokens"), bool)
        ),
    }


def new_dsh_session(
    header: dict[str, Any],
    workspace_key: str | None,
    timestamp: datetime,
    path: Path,
    config: AnalysisConfig,
) -> dict[str, Any]:
    rollout_id = str(header.get("id") or path.parent.name or path.stem)
    parent_session = str(header.get("parentSession") or "")
    cwd = str(
        header.get("cwd")
        or decode_dsh_workspace_key(workspace_key)
        or "unknown"
    )
    origin = str(header.get("origin") or "")
    if origin == "subagent":
        thread_source = "subagent"
        source: object = {
            "subagent": {
                "thread_spawn": {
                    "parent_thread_id": parent_session,
                    "depth": header.get("delegationDepth", 1),
                }
            }
        }
        family_session_id = parent_session or rollout_id
    else:
        thread_source = "user"
        source = "dsh"
        family_session_id = rollout_id
    meta: dict[str, Any] = {
        "cwd": cwd,
        "id": rollout_id,
        "session_id": family_session_id,
        "parent_thread_id": parent_session,
        "thread_source": thread_source,
        "originator": str(header.get("agentPreset") or "DeepSeek Harness"),
        "source": source,
    }
    session = new_session(meta, timestamp, path, config)
    session["project_id"] = project_identity(cwd)
    session["workspace_key"] = workspace_key
    session["session_header_records"] = 1
    session["log_generation_version"] = header.get("version")
    session["surface_seqs"] = []
    session["ptc"] = {}
    session["child_sessions"] = set()
    session["tool_execution"] = dict(outer_calls=0, inner_calls=0, outer_failures=0, inner_failures=0, inner_incomplete=0, outer_cancelled=0, inner_cancelled=0, approval_cancelled=0, approval_unavailable=0)
    # Official host recovery results (DSH >= 0.2.0-rc.2) are uncertainty records,
    # never confirmed failures; they are counted separately per status.
    session["tool_recovery"] = {"outcome_unknown": 0, "not_started": 0}
    session["recovery_seen"] = set()
    session["settled_calls"] = set()
    session["scoped_calls"] = {}
    # Native V3 conversation accounting. `system_messages` and
    # `injected_user_messages` are deliberately kept out of user work, and
    # `assistant_attempts` counts settlements that committed no visible reply.
    session["system_messages"] = 0
    session["injected_user_messages"] = 0
    session["injected_source_kinds"] = Counter()
    session["assistant_attempts"] = 0
    session["assistant_attempts_with_usage"] = 0
    session["compaction_events"] = 0
    session["compaction_shadowed_events"] = 0
    session["semantic_shadowed_messages"] = 0
    session["inherited_event_count"] = 0
    # Host 0.2.1-rc.2 durable registries. Jobs are keyed by their unique jobId;
    # the trajectory starts with the header cwd as the origin segment. Raw cwd
    # values stay in private session state; public views carry project labels.
    session["jobs"] = {}
    session["cwd_segments"] = [{
        "seq": -1,
        "key": cwd_path_key(cwd),
        "label": cwd_label(cwd),
        "inherited": False,
        "restorable": False,
    }]
    session["working_directory_changes"] = 0
    # Integrity anomalies are counted rather than hidden; only structurally
    # impossible identities refuse the whole session.
    session["unpaired_job_settlements"] = 0
    session["jobs_busy_turn_ends"] = 0
    session["cwd_anomalies"] = Counter()
    session["delegation"] = {
        "dispatches": 0,
        "dispatches_by_tool": Counter(),
        "settlements": 0,
        "completion_notices": 0,
        "relays_received": 0,
        "relays_sent": 0,
        "workflow_runs_started": 0,
        "workflow_runs_ended": 0,
        "workflow_agents_started": 0,
        "workflow_agents_ended": 0,
    }
    session["subagent_descriptor"] = None
    session["team"] = {
        "members": {},
        "tasks": {},
        "mailbox_legacy": 0,
        "task_transitions": 0,
        "mode_changes": 0,
    }
    return session


def apply_dsh_surface_shadow(session: dict[str, Any], record: dict[str, Any], coverage: dict[str, Any]) -> None:
    """Fold replacement endpoints in live surface order, never numeric order."""
    if record.get("type") not in DSH_SURFACE_RECORD_TYPES:
        return
    seq = record.get("seq")
    if not isinstance(seq, int) or isinstance(seq, bool):
        return
    surface = session["surface_seqs"]
    span = surface_shadow_range(record.get("surfaceOp"))
    if span is None:
        surface.append(seq)
        return
    start_seq, end_seq = span
    try:
        start, end = surface.index(start_seq), surface.index(end_seq)
    except ValueError:
        coverage["malformed_lines"] += 1
        return
    if end < start:
        coverage["malformed_lines"] += 1
        return
    shadowed = set(surface[start:end + 1])
    shadow_semantic_messages(session, shadowed)
    surface[start:end + 1] = [seq]
    session["compaction_shadowed_events"] += len(shadowed)
    coverage["surface_replacements"] = coverage.get("surface_replacements", 0) + 1


def _is_finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _job_registration(data: dict[str, Any]) -> dict[str, Any]:
    """Validate the registration facts shared by both job events.

    A malformed required record is an explainable refusal, never a silent drop:
    dropping it could change how the rest of the session is interpreted.
    """
    job_id = data.get("jobId")
    owner = data.get("owner")
    kind = data.get("kind")
    label = data.get("label")
    started_at = data.get("startedAt")
    tool_call = data.get("toolCall")
    if not isinstance(job_id, str) or not job_id:
        raise ValueError("invalid job identity: jobId")
    if not isinstance(owner, str) or not owner:
        raise ValueError("invalid job identity: owner")
    if not isinstance(kind, str) or not kind:
        raise ValueError("invalid job identity: kind")
    if label is not None and not isinstance(label, str):
        raise ValueError("invalid job identity: label")
    if not _is_finite_number(started_at):
        raise ValueError("invalid job identity: startedAt")
    call_identity = None
    if tool_call is not None:
        if not isinstance(tool_call, dict):
            raise ValueError("invalid job tool call identity")
        call_id, root_call_id = tool_call.get("callId"), tool_call.get("rootCallId")
        if not isinstance(call_id, str) or not call_id or not isinstance(root_call_id, str) or not root_call_id:
            raise ValueError("invalid job tool call identity")
        call_identity = {"callId": call_id, "rootCallId": root_call_id}
    return {
        "job_id": job_id,
        "owner": owner,
        "kind": kind,
        "label": label or "",
        "started_at": started_at,
        "tool_call": call_identity,
        "settled": False,
        "status": "running",
        "cause": None,
        "producer_reported": None,
        "finished_at": None,
        "detail": "",
        "inherited": False,
    }


def register_job(session: dict[str, Any], data: dict[str, Any]) -> None:
    record = _job_registration(data)
    if record["job_id"] in session["jobs"]:
        raise ValueError("duplicate job registration")
    session["jobs"][record["job_id"]] = record


def settle_job(session: dict[str, Any], data: dict[str, Any]) -> None:
    record = _job_registration(data)
    finished_at = data.get("finishedAt")
    status = data.get("status")
    cause = data.get("cause")
    producer_reported = data.get("producerReported")
    detail = data.get("detail")
    if not _is_finite_number(finished_at):
        raise ValueError("invalid job settlement: finishedAt")
    if not isinstance(status, str) or status not in JOB_TERMINAL_STATUSES:
        raise ValueError("invalid job settlement: status")
    if not isinstance(cause, str) or cause not in JOB_SETTLE_CAUSES:
        raise ValueError("invalid job settlement: cause")
    if not isinstance(producer_reported, bool):
        raise ValueError("invalid job settlement: producerReported")
    if detail is not None and not isinstance(detail, str):
        raise ValueError("invalid job settlement: detail")
    prior = session["jobs"].get(record["job_id"])
    if prior is None:
        # Host registration is a best-effort append; a lost registration must
        # not make an otherwise readable session refuse. Count the anomaly.
        session["unpaired_job_settlements"] += 1
        return
    if prior["settled"]:
        # Registry settlement is first-wins; a second terminal record is
        # corruption, not a duplicate observation to merge.
        raise ValueError("duplicate job settlement")
    for key in ("owner", "kind", "started_at", "tool_call"):
        if prior[key] != record[key]:
            raise ValueError("job settlement identity conflict")
    prior.update(
        settled=True,
        status=status,
        cause=cause,
        producer_reported=producer_reported,
        finished_at=finished_at,
        detail=detail or "",
    )


def record_working_directory(
    session: dict[str, Any],
    data: dict[str, Any],
    seq: int | None,
    *,
    new_event: bool = False,
) -> None:
    cwd = data.get("cwd")
    if not isinstance(cwd, str) or not cwd.strip():
        session["cwd_anomalies"]["invalid"] += 1
        return
    key = cwd_path_key(cwd)
    if not key.startswith("/") and not re.match(r"^[A-Za-z]:/", key) and not key.startswith("//"):
        session["cwd_anomalies"]["relative"] += 1
    previous_segment = session["cwd_segments"][-1]
    previous = previous_segment["key"]
    if key == previous:
        if new_event or previous_segment.get("restorable"):
            if new_event and not previous_segment["inherited"]:
                previous_segment["restorable"] = True
            return
        # Legacy events suppressed a change to the current directory; seeing
        # one means a foreign writer or corruption in the old projection.
        session["cwd_anomalies"]["duplicate"] += 1
    session["working_directory_changes"] += 1
    session["cwd_segments"].append({
        "seq": seq,
        "key": key,
        "label": cwd_label(cwd),
        "inherited": False,
        "restorable": bool(new_event),
    })


def process_dsh_record(
    session: dict[str, Any],
    record_type: str,
    data: dict[str, Any],
    config: AnalysisConfig,
    record_timestamp: datetime | None,
    *,
    seq: int | None = None,
) -> None:
    if record_type == "subagent/catalog":
        child_id = data.get("childId")
        if isinstance(child_id, str) and child_id:
            session["child_sessions"].add(child_id)
        return
    if record_type == "subagent/descriptor":
        # First descriptor wins; it is child-owned identity, not completion.
        if session["subagent_descriptor"] is None:
            session["subagent_descriptor"] = {
                "version": data.get("version"),
                "mode": data.get("mode"),
                "provider": data.get("provider"),
                "agent_provider": data.get("agentProvider"),
                "agent_model": data.get("agentModel"),
            }
        return
    if record_type in {"tool-workflow/run-start", "tool-workflow/run-end", "tool-workflow/agent-start", "tool-workflow/agent-end"}:
        key = {
            "tool-workflow/run-start": "workflow_runs_started",
            "tool-workflow/run-end": "workflow_runs_ended",
            "tool-workflow/agent-start": "workflow_agents_started",
            "tool-workflow/agent-end": "workflow_agents_ended",
        }[record_type]
        session["delegation"][key] += 1
        return
    if record_type in {"team/member", "team/task", "team/message/queued", "team/message/delivered"}:
        # Team records carry the whole current snapshot, not a delta. Folding
        # last-wins keeps roster/task state without treating any of it as task
        # completion or user work.
        if record_type == "team/member":
            member = data.get("member")
            if isinstance(member, dict) and isinstance(member.get("id"), str) and member["id"]:
                session["team"]["members"][member["id"]] = dict(member)
        elif record_type == "team/task":
            task = data.get("task")
            if isinstance(task, dict) and isinstance(task.get("id"), str) and task["id"]:
                session["team"]["tasks"][task["id"]] = dict(task)
                session["team"]["task_transitions"] += 1
        else:
            session["team"]["mailbox_legacy"] += 1
        return
    if record_type == "team/mode":
        # rc.2 team-mode lifecycle ({ enabled: boolean }): configuration and
        # context only. It never counts as a new user task, an authorization
        # or a completion; a log without it stays fully accepted.
        if isinstance(data.get("enabled"), bool):
            session["team"]["mode_changes"] += 1
        return
    if record_type in {"tool/ptc-dispatch-start", "tool/ptc-dispatch"}:
        key = data.get("subCallId")
        prior = session["ptc"].get(key)
        if not all(data.get(k) for k in ("subCallId", "rootCallId", "parentCallId", "name")):
            raise ValueError("invalid PTC identity")
        if record_type.endswith("-start"):
            if prior: raise ValueError("duplicate PTC start")
            session["ptc"][key] = {**data, "settled": False}
            session["tool_execution"]["inner_calls"] += 1
            record_type, data = "tool/call", {**data, "callId": key, "inner": True}
        else:
            if not prior or prior["settled"] or any(prior[k] != data[k] for k in ("name", "rootCallId", "parentCallId")):
                raise ValueError("unpaired PTC result")
            prior["settled"] = True
            record_type, data = "tool/result", {"inner": True, "error": data.get("error"), "message": {"toolCallId": key, "source": {"callId": key}, "isError": data.get("isError", False), "content": data["content"]}}
    if record_type == "turn/start":
        turn = data.get("turn")
        if turn is not None:
            turn_key = str(turn)
            session["turn_ids"].add(turn_key)
            session["task_started"] += 1
            if record_timestamp is not None:
                session["turn_started_at"][turn_key] = record_timestamp
        return
    if record_type == "turn/end":
        # A parent turn can end while an owned job is still running; that is a
        # recorded fact, not a failed job and not a completed user task.
        if any(not job["settled"] and not job["inherited"] for job in session["jobs"].values()):
            session["jobs_busy_turn_ends"] += 1
        turn = data.get("turn")
        if turn is not None:
            turn_key = str(turn)
            start = session["turn_started_at"].get(turn_key)
            if isinstance(start, datetime) and record_timestamp is not None:
                elapsed_ms = max(0, int((record_timestamp - start).total_seconds() * 1000))
                session["duration_ms"] += elapsed_ms
            session["turn_started_at"].pop(turn_key, None)
            reason = data.get("reason")
            kind = str(reason.get("kind") or "") if isinstance(reason, dict) else ""
            if kind == "completed":
                session["task_complete"] += 1
            elif kind in {"aborted", "interrupted", "error"}:
                session["aborted_turns"] += 1
        return
    if record_type == "session/end-seed":
        # Only a tagged `inherited: true` marker establishes the fork cut; its
        # sequence IS the inherited event count. Untagged markers establish
        # nothing.
        if data.get("inherited") is True and seq is not None:
            session["inherited_event_count"] = seq
        return
    if record_type == "job/registered":
        register_job(session, data)
        return
    if record_type == "job/settled":
        settle_job(session, data)
        return
    if record_type in {"working-directory/change", "workspace-root/change"}:
        new_event = record_type == "workspace-root/change"
        record_working_directory(session, data, seq, new_event=new_event)
        return
    if record_type == "action-cards/decision":
        # UI card decisions are interaction state, never tool approval,
        # execution or task completion. Their payload is intentionally ignored:
        # no public metric, no semantic evidence and no forged success signal.
        return
    if record_type == "user/message":
        if not dsh_user_message_is_human(data):
            # Synthetic `agent.inject()` context, goal rounds, skill catalogs
            # and the like share the user role but are not user work: they must
            # not inflate user metrics, seed the first prompt, or enter the
            # semantic user-request evidence.
            source = data.get("source")
            kind = str(source.get("kind") or "unknown") if isinstance(source, dict) else "unknown"
            session["injected_user_messages"] += 1
            # Projection happens here, once: the counter holds only the public
            # form, so reports and the deterministic cache can never carry the
            # raw extension string. Delegation logic below keeps using the raw
            # kind — an injected notice never becomes human input by renaming.
            session["injected_source_kinds"][public_category(kind, config, "source") or "unknown"] += 1
            form = str(source.get("form") or "") if isinstance(source, dict) else ""
            if kind == "subagent-settled":
                # A runtime-owned completion notice settles a delegation; it
                # never counts as a user prompt or as task completion.
                session["delegation"]["settlements"] += 1
            elif kind == "tool-jobs" and form == "notice":
                session["delegation"]["completion_notices"] += 1
            elif kind == "agent-message" and form == "relay":
                session["delegation"]["relays_received"] += 1
            return
        payload: dict[str, Any] = {"type": "user_message"}
        if isinstance(data.get("content"), list):
            payload["content"] = data["content"]
        elif isinstance(data.get("message"), str):
            payload["message"] = data["message"]
        process_event(session, payload, config, record_timestamp, seq=seq)
        return
    if record_type == "developer/message":
        return
    if record_type == "system/message":
        # The rendered system prompt is surface content, never user work. Only
        # its presence is counted; its text is never captured as evidence and
        # must not leak into excerpts, titles, or semantic material.
        session["system_messages"] += 1
        return
    if record_type == "assistant/attempt":
        # One model attempt that committed no surface message: a failed,
        # retried, cancelled, or stream-error settlement. It is counted as an
        # attempt and never fabricated into a visible assistant reply.
        session["assistant_attempts"] += 1
        stream = data.get("stream")
        # A stream record is `{type: 'chunk', time, chunk: {...}}`; the payload
        # kind lives one level down, so testing the outer record alone would
        # never find a usage sample.
        if isinstance(stream, list) and any(
            isinstance(record, dict)
            and isinstance(record.get("chunk"), dict)
            and str(record["chunk"].get("type") or "") == "usage"
            for record in stream
        ):
            session["assistant_attempts_with_usage"] += 1
        return
    if record_type in {"compaction/start", "compaction/summary", "compaction/end", "compaction/prune"}:
        session["compaction_events"] += 1
        return
    if record_type == "assistant/message":
        process_event(session, {"type": "agent_message"}, config, record_timestamp)
        message = data.get("message")
        if isinstance(message, dict):
            add_semantic_message(
                session,
                "assistant",
                dsh_content_text(message),
                config,
                record_identity=f"{data.get('turn', '')}:{data.get('step', '')}",
                seq=seq,
            )
        usage = data.get("usage")
        if not isinstance(usage, dict) and isinstance(message, dict):
            usage = message.get("usage")
        record_dsh_usage(session, data.get("turn"), data.get("step"), usage, "message")
        if isinstance(message, dict):
            source = message.get("source")
            if isinstance(source, dict):
                note_provider_model(session, source.get("provider"), source.get("model"), config)
        return
    if record_type == "command/run":
        if str(data.get("name") or "").casefold() == "session-insights":
            session["insights_command_seen"] = True
        return
    if record_type == "tool/call":
        if not data.get("inner"): session["tool_execution"]["outer_calls"] += 1
        name = str(data.get("name") or "unknown")
        call_id = str(data.get("callId") or "")
        payload = {
            "type": "function_call",
            "name": name,
            "call_id": call_id,
            "arguments": data.get("arguments", data.get("input", "")),
        }
        process_call(session, payload, canonical_name=canonical_dsh_tool_name(name))
        call = session["calls"].get(call_id)
        if isinstance(call, dict):
            session["scoped_calls"][scope_key(call_id, data.get("turn"), data.get("step"))] = call
        if isinstance(call, dict) and call_id in session["rejected_approval_call_ids"]:
            call["approval_rejected"] = True
        lowered = name.casefold()
        if lowered in {"subagent", "subagent_fork", "workflow", "spawn_teammate"}:
            session["subagents"] += 1
        if lowered == "send_message":
            session["delegation"]["relays_sent"] += 1
        return
    if record_type == "tool/result":
        call_id = dsh_tool_call_id(data)
        message = data.get("message")
        output_value: Any = message if isinstance(message, dict) else data
        error_object = data.get("error")
        # Official host recovery results are identified only by their structured
        # error code and a valid call identity; message text never classifies.
        # Settlement scope follows the official recoverer: (callId, turn, step),
        # so the same id in a later turn is a distinct pending request. The
        # scope string is the canonical cross-runtime JSON array form shared
        # with the native analyzer.
        scope = scope_key(call_id, data.get("turn"), data.get("step"))
        recovery_kind = (
            isinstance(error_object, dict)
            and isinstance(call_id, str)
            and bool(call_id)
            and {"TOOL_OUTCOME_UNKNOWN": "outcome_unknown", "TOOL_NOT_STARTED": "not_started"}.get(error_object.get("code"))
        ) or None
        if recovery_kind is not None:
            # A settled call keeps its recorded outcome; a recovery result is
            # counted at most once per call scope and never over it. Recovery
            # changes no failure, verification, permission or state counters.
            if scope not in session["settled_calls"] and scope not in session["recovery_seen"]:
                session["recovery_seen"].add(scope)
                session["tool_recovery"][recovery_kind] += 1
                note_activity(session, session["scoped_calls"].get(scope, {}).get("group", "other"), "unknown")
                scoped_call = session["scoped_calls"].get(scope, {})
                if scoped_call.get("retry_kind"):
                    session[scoped_call["retry_kind"]] -= 1
                    scoped_call["retry_kind"] = None
                if scoped_call.get("fingerprint"):
                    session["last_failed_calls"].pop(scoped_call["fingerprint"], None)
                call = {**scoped_call, "call_id": call_id,
                        "turn": data.get("turn") if data.get("turn") is not None else scoped_call.get("turn"),
                        "step": data.get("step") if data.get("step") is not None else scoped_call.get("step")}
                recovery_summary = analysis_text(
                    f"工具 {call.get('tool', 'unknown')}；恢复 {recovery_kind}；未记录到最终结果；可能有副作用；重试前先核实外部状态",
                    config,
                    700,
                )
                add_recovery_tool_evidence(session, config, recovery_summary, call, recovery_kind, record_identity=scope, seq=seq)
            return
        session["settled_calls"].add(scope)
        error_present = isinstance(error_object, dict) and bool(error_object)
        # Structured caller cancellation (rc.1 ABORTED classifications) is
        # counted separately from execution failures before any failure,
        # retry or verification attribution. The code lives at error.code or
        # error.info.code depending on whether the pipeline aborted the call
        # before or after dispatch.
        cancelled_code = None
        if error_present and isinstance(call_id, str) and call_id:
            error_info = error_object.get("info")
            if error_object.get("code") in DSH_CANCELLED_ERROR_CODES:
                cancelled_code = error_object.get("code")
            elif isinstance(error_info, dict) and error_info.get("code") in DSH_CANCELLED_ERROR_CODES:
                cancelled_code = error_info.get("code")
        if cancelled_code is not None:
            session["tool_execution"]["inner_cancelled" if data.get("inner") else "outer_cancelled"] += 1
            scoped_call = session["scoped_calls"].get(scope, {})
            # A cancelled result without its own turn/step (a PTC settlement,
            # for example) keeps the recorded scope's position instead of
            # reporting a fabricated null position for a call we do know.
            note_activity(session, scoped_call.get("group", "other"), "cancelled")
            cancelled_call = {**scoped_call, "call_id": call_id,
                              "turn": data.get("turn") if data.get("turn") is not None else scoped_call.get("turn"),
                              "step": data.get("step") if data.get("step") is not None else scoped_call.get("step")}
            cancelled_summary = analysis_text(
                f"工具 {cancelled_call.get('tool', 'unknown')}；调用者取消（{cancelled_code}）；可能已产生副作用",
                config,
                700,
            )
            add_cancelled_tool_evidence(
                session, config, cancelled_summary, cancelled_call,
                cancelled=cancelled_code, record_identity=scope, seq=seq,
            )
            return
        # rc.2 structured approval non-grants. APPROVAL_CANCELLED (approval
        # window cancelled without a caller cancellation) and
        # APPROVAL_UNAVAILABLE (no approval service, Agent or channel) are
        # their own blocked outcomes: never caller cancellations, never human
        # rejections, never execution failures. The call did not run, so no
        # failure, retry or verification attribution applies.
        approval_code = None
        if error_present and isinstance(call_id, str) and call_id:
            error_info = error_object.get("info")
            candidate = error_object.get("code")
            if candidate not in DSH_CANCELLED_ERROR_CODES and candidate in DSH_APPROVAL_NON_GRANT_CODES:
                approval_code = candidate
            elif isinstance(error_info, dict) and error_info.get("code") in DSH_APPROVAL_NON_GRANT_CODES:
                approval_code = error_info.get("code")
        if approval_code is not None:
            session["tool_execution"]["approval_unavailable" if approval_code == "APPROVAL_UNAVAILABLE" else "approval_cancelled"] += 1
            scoped_call = session["scoped_calls"].get(scope, {})
            note_activity(session, scoped_call.get("group", "other"), "blocked")
            blocked_call = {**scoped_call, "call_id": call_id,
                            "turn": data.get("turn") if data.get("turn") is not None else scoped_call.get("turn"),
                            "step": data.get("step") if data.get("step") is not None else scoped_call.get("step")}
            blocked_summary = analysis_text(
                f"工具 {blocked_call.get('tool', 'unknown')}；审批未放行（{approval_code}）；调用未执行",
                config,
                700,
            )
            add_blocked_tool_evidence(
                session, config, blocked_summary, blocked_call,
                approval=approval_code, record_identity=scope, seq=seq,
            )
            return
        if error_present or message.get("isError") is True:
            session["tool_execution"]["inner_failures" if data.get("inner") else "outer_failures"] += 1
        text = output_text(output_value)
        sandbox_denied = isinstance(error_object, dict) and error_object.get("code") in DSH_PERMISSION_ERROR_CODES
        user_rejected = call_id in session["rejected_approval_call_ids"]
        analysis_input: dict[str, Any] = {"content": message["content"]}
        if error_present:
            analysis_input["error"] = error_object
        explicit_success = message.get("isError", False) is False
        if explicit_success and not error_present and not sandbox_denied and not user_rejected:
            analysis_input["success"] = True
        analysis_input["isError"] = (
            message.get("isError", False)
            or error_present
            or sandbox_denied
            or user_rejected
        )
        cause_override = None
        if sandbox_denied or user_rejected or (
            isinstance(error_object, dict) and error_object.get("code") == "FS_SANDBOX_DENIED"
        ):
            cause_override = "permission_boundary"
        call = session["scoped_calls"].get(scope, {})
        tool_name = str(call.get("tool") or "")
        if tool_name in DELEGATION_TOOL_NAMES:
            # Dispatch acknowledgement only: the eventual subagent settlement
            # notice, workflow run-end, or job settlement is separate evidence.
            session["delegation"]["dispatches"] += 1
            session["delegation"]["dispatches_by_tool"][tool_name] += 1
        # PTC ancestry is not proof of duplicated causality; count failed outcomes.
        process_call_output(
            session,
            {"call_id": call_id, "output": analysis_input, "scope": scope},
            config,
            cause_override=cause_override,
            structured_permission=sandbox_denied or user_rejected,
            seq=seq,
        )
        return
    if record_type == "request/header":
        header = data.get("header")
        if isinstance(header, dict):
            header_config = header.get("config")
            if isinstance(header_config, dict):
                note_provider_model(session, header_config.get("provider"), header_config.get("model"), config)
        # request/header contains system prompts; deliberately never excerpt it.
        return
    if record_type == "request/context":
        note_provider_model(session, data.get("provider"), data.get("model"), config)
        return
    if record_type == "approval/asked":
        approval_id = str(data.get("id") or "")
        if approval_id:
            session["approval_requests"][approval_id] = data
        return
    if record_type == "approval/decided":
        outcome = str(data.get("outcome") or "").casefold()
        approval_id = str(data.get("id") or "")
        request = session["approval_requests"].get(approval_id, {})
        call_id = str(request.get("callId") or "")
        if outcome in {"rejected", "denied"}:
            if approval_id not in session["denied_decision_ids"]:
                session["denied_approvals"] += 1
                session["denied_decision_ids"].add(approval_id)
            if call_id:
                if call_id not in session["permission_counted_call_ids"]:
                    session["permission_blocks"] += 1
                    session["permission_counted_call_ids"].add(call_id)
                session["rejected_approval_call_ids"].add(call_id)
        elif outcome in {"approved", "allowed"} and call_id:
            session["rejected_approval_call_ids"].discard(call_id)
        return
    if record_type == "model/selection":
        note_provider_model(session, data.get("provider"), data.get("model"), config)
        session["model_selections"] += 1
        effort = data.get("reasoningEffort")
        if isinstance(effort, str) and effort:
            session["reasoning_efforts"][public_category(effort, config, "effort") or "unknown"] += 1
        return
    if record_type == "llm/retry":
        # Scheduled retry (appended before backoff); not proof an attempt ran.
        session["llm_retries"] += 1
        retry_id = data.get("retryId")
        if isinstance(retry_id, str) and retry_id:
            session["llm_retry_chains"].add(retry_id)
        session["failure_causes"]["llm_retry"] += 1
        return
    if record_type == "llm/retry-started":
        # The next request attempt actually started after a successful wait.
        session["llm_retries_performed"] += 1
        return
    if record_type == "session/title":
        title = data.get("title")
        if not isinstance(title, str) or not title:
            return
        source = data.get("source")
        kind = str(source.get("kind") or "") if isinstance(source, dict) else ""
        if kind == "provider":
            session["provider_title"] = title
        elif not session["fallback_title"]:
            session["fallback_title"] = title
        return
    # Remaining known DSH record types are parsed as structural no-ops:
    # permission/preset, sandbox/mode, approval/policy, agent/inbox/spliced,
    # todo/write, step/start, step/end, session/end-seed, and aggregate chunks.


def cwd_label(cwd: str) -> str:
    """Lexical trajectory basename, independent of host Path/anchor semantics.

    Match Node's separator splitting and secret cleanup. Never recover an empty
    root basename by returning the original path; header filtering is separate.
    """
    label = re.split(r"[\\/]", re.sub(r"[\\/]+$", "", cwd))[-1] or "unknown"
    clean = redact_text(label) or "unknown"
    if clean.startswith("<redacted-"):
        return f"project-{hashlib.sha256(label.encode('utf-8')).hexdigest()[:8]}"
    return clean


def cwd_path_key(cwd: str) -> str:
    """Trajectory and project-identity key: the shared lexical platform rule.

    Dot segments collapse exactly as in normalize_project_key/lexically_resolve_path,
    so a filter spelled with ``..`` groups under the same project_id as its
    canonical spelling. Drive roots keep their trailing slash (``c:/``); a bare
    root stays ``/``. No filesystem access: historical project directories may
    not exist.
    """
    path = cwd.replace("\\", "/")
    if path and not path.strip("/"):
        return "/"
    resolved = lexically_resolve_path(path)
    key = resolved.rstrip("/")
    if re.match(r"^[A-Za-z]:/", path):
        return (key + ("/" if re.fullmatch(r"[A-Za-z]:", key) else "")).lower()
    return key or "/"


def cwd_platform_form(key: str) -> str:
    if not key:
        return "empty"
    if key.startswith("//"):
        return "unc"
    if re.match(r"^[A-Za-z]:/", key):
        return "drive"
    if key.startswith("/"):
        return "home_prefix" if re.match(r"^/(?:Users|home)/", key) else "posix"
    return "relative"


def finalize_jobs(session: dict[str, Any], config: AnalysisConfig) -> None:
    """Derive job counters from durable records, never from notices or prose.

    `completed` is a registry/producer outcome. It does not certify resource
    release, user-task completion, or that an async child produced a deliverable.
    Free category strings (kind, cause) are projected to their public form here,
    once, so downstream views and the deterministic cache never see raw values.
    """
    counts = {
        "registered": 0,
        "settled": 0,
        "completed": 0,
        "failed": 0,
        "killed": 0,
        "pending": 0,
        "inherited": 0,
        "inherited_pending": 0,
        "producer_reported": 0,
        "unreported": 0,
        "teardown": 0,
        "duration_negative": 0,
        "detail_present": 0,
        "busy_turn_ends": session.get("jobs_busy_turn_ends", 0),
        "unpaired_settlement": session.get("unpaired_job_settlements", 0),
        "by_kind": Counter(),
        "by_cause": Counter(),
    }
    for job in session["jobs"].values():
        counts["registered"] += 1
        counts["by_kind"][public_category(str(job["kind"]), config, "kind") or "unknown"] += 1
        if job["inherited"]:
            counts["inherited"] += 1
        if job["settled"]:
            counts["settled"] += 1
            counts[str(job["status"])] += 1
            if job["cause"]:
                counts["by_cause"][str(job["cause"])] += 1
            if job["cause"] == "teardown":
                counts["teardown"] += 1
            if job["producer_reported"] is True:
                counts["producer_reported"] += 1
            elif job["producer_reported"] is False:
                counts["unreported"] += 1
            if isinstance(job["finished_at"], (int, float)) and job["finished_at"] < job["started_at"]:
                counts["duration_negative"] += 1
            if job["detail"]:
                counts["detail_present"] += 1
        else:
            counts["pending"] += 1
            if job["inherited"]:
                counts["inherited_pending"] += 1
    session["job_counts"] = counts


def finalize_working_directory(session: dict[str, Any]) -> None:
    segments = session["cwd_segments"]
    keys: list[str] = []
    projects: list[str] = []
    own: list[str] = []
    inherited: list[str] = []
    own_keys: list[str] = []
    inherited_keys: list[str] = []
    for segment in segments:
        if segment["key"] not in keys:
            keys.append(segment["key"])
            projects.append(segment["label"])
        bucket_keys, bucket = (inherited_keys, inherited) if segment["inherited"] else (own_keys, own)
        if segment["key"] not in bucket_keys:
            bucket_keys.append(segment["key"])
            bucket.append(segment["label"])
    session["cwd_projects"] = projects
    session["cwd_cross_project"] = len(keys) > 1
    session["cwd_changes_inherited"] = sum(1 for segment in segments if segment["inherited"])
    session["cwd_changes"] = max(0, session["working_directory_changes"] - session["cwd_changes_inherited"])
    session["cwd_origin_label"] = segments[0]["label"] if segments else "unknown"
    if any(segment.get("restorable") for segment in segments):
        # Legacy working-directory/change records keep their historical
        # trajectory, but only rc.2 host-aware records can establish the
        # restored directory for a newer host.
        session["cwd_effective_at_cut"] = next(
            (
                segment["label"] for segment in reversed(segments)
                if segment["inherited"] and segment.get("restorable")
            ),
            session["cwd_origin_label"],
        )
    else:
        session["cwd_effective_at_cut"] = next(
            (segment["label"] for segment in reversed(segments) if segment["inherited"]),
            session["cwd_origin_label"],
        )
    session["cwd_own_labels"] = own
    session["cwd_inherited_labels"] = inherited
    session["cwd_platform_forms"] = Counter(cwd_platform_form(segment["key"]) for segment in segments)
    session["cwd_changes_same_as_previous"] = session["cwd_anomalies"]["duplicate"]
    session["cwd_invalid_changes"] = session["cwd_anomalies"]["invalid"]
    session["cwd_relative_changes"] = session["cwd_anomalies"]["relative"]


def finalize_delegation(session: dict[str, Any], config: AnalysisConfig) -> None:
    """Finalize delegation counters; team phase/status maps project once here."""
    delegation = session["delegation"]
    delegation["dispatches_by_tool"] = dict(sorted(delegation["dispatches_by_tool"].items()))
    team = session["team"]
    phases: Counter[str] = Counter()
    for member in team["members"].values():
        raw = member["phase"] if isinstance(member.get("phase"), str) and member["phase"] else "unknown"
        phases[public_category(raw, config, "phase") or "unknown"] += 1
    statuses: Counter[str] = Counter()
    for task in team["tasks"].values():
        raw = task["status"] if isinstance(task.get("status"), str) and task["status"] else "unknown"
        statuses[public_category(raw, config, "status") or "unknown"] += 1
    session["team_summary"] = {
        "members": len(team["members"]),
        "members_by_phase": dict(sorted(phases.items())),
        "tasks": len(team["tasks"]),
        "tasks_by_status": dict(sorted(statuses.items())),
        "task_transitions": team["task_transitions"],
        "mailbox_legacy": team["mailbox_legacy"],
        # rc.2 team/mode lifecycle records: configuration context, never task
        # completion or user work. 0 on logs without the event (rc.1).
        "mode_changes": team["mode_changes"],
    }
    # Team snapshots are durable identity/state, never Lead task completion.


def finalize_dsh_session(session: dict[str, Any], coverage: dict[str, Any], config: AnalysisConfig) -> dict[str, Any]:
    session["tool_execution"]["inner_incomplete"] = sum(not p["settled"] and not p.get("inherited") for p in session["ptc"].values())
    finalize_dsh_tokens(session)
    finalize_jobs(session, config)
    finalize_working_directory(session)
    finalize_delegation(session, config)
    session["repeated_retries"] = (
        session["unchanged_retries"] + session["state_change_retries"] + session["polling_retries"]
    )
    session["web_searches"] = max(session["web_searches"], session["web_search_events"])
    session["mcp_calls"] = max(session["mcp_calls"], session["mcp_call_events"])
    if session["task_started"] > session["task_complete"] + session["aborted_turns"]:
        coverage["partial_sessions"] += 1
    session["complexity_score"] = session_complexity(session)
    session["work_area"] = classify_work_area(" ".join(session["topic_text_parts"]))
    session["session_type"] = classify_session(session)
    session["meta_analysis"] = is_insights_meta_analysis(session)
    project_public_fields(session, config)
    return session


def project_public_fields(session: dict[str, Any], config: AnalysisConfig) -> None:
    """Project identity-bearing fields once, at parse time.

    Every consumer — session views, family aggregation, provider stats, and
    the deterministic cache — uses these public forms directly, so a cached
    session and a freshly parsed one carry byte-identical values and no view
    can hash or redact a value twice.
    """
    session["rollout_id"] = stable_identifier(session["rollout_id"], config, "rollout")
    session["family_id"] = stable_identifier(session["family_id"], config, "task")
    if config.privacy_mode == "local" and not config.metrics_only:
        pass  # local keeps the relative log locator as-is
    else:
        session["rollout_file"] = stable_identifier(session["rollout_file"], config, "file")
    session["first_prompt"] = excerpt_text(session.get("first_prompt") or "", config, 12000)
    session["provider_title"] = excerpt_text(session.get("provider_title") or "", config, 12000)
    session["fallback_title"] = excerpt_text(session.get("fallback_title") or "", config, 12000)
    session["job_items_public"] = job_public_items(session, config)
    # The raw registry stays in process memory but never enters the cache:
    # CACHE_SESSION_FIELDS excludes it, and public consumers use the counts and
    # bounded public items above.


def parse_dsh_session_file(
    path: Path,
    config: AnalysisConfig,
    coverage: dict[str, Any],
) -> dict[str, Any] | None:
    compression = 'zstd' if path.name.endswith('.zstd') else 'none'
    if parse_dsh_generation_filename(path.name, compression) != 4:
        raise ValueError("only session.v4 logs are supported; migrate upstream")
    locator = session_log_locator(path)
    try:
        lines = read_dsh_jsonl_lines(path)
    except DshSessionLogResourceLimit:
        # Explainable refusal: the log exceeds a hard read budget. It is not
        # truncated, not replaced by an older generation and visible in coverage.
        coverage["resource_limited_files"] += 1
        return None
    if lines is None:
        coverage["unreadable_files"] += 1
        return None
    records: list[Any] = []
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError as error:
            # Fail closed with a privacy-safe locator: no raw path and no log
            # body content is echoed into the error surface.
            raise ValueError(
                f"session {locator} line {number}: corrupt V4 JSON; no older-generation fallback"
            ) from error
    try:
        validate_records(records, DSH_KNOWN_RECORD_TYPES, physical=True)
    except ValueError as error:
        raise ValueError(f"session {locator}: {redact_text(str(error), 300)}") from error
    try:
        return parse_dsh_session_records(
            records,
            config,
            coverage,
            source_path=path,
            workspace_key=path.parent.parent.name,
        )
    except ValueError as error:
        # Structurally impossible input (identity conflicts, replay violations)
        # fails closed with the same privacy-safe locator; the message itself is
        # redacted so a free-string field can never echo private content.
        raise ValueError(f"session {locator}: {redact_text(str(error), 300)}") from error


def parse_dsh_session_records(
    records: Iterable[Any],
    config: AnalysisConfig,
    coverage: dict[str, Any],
    *,
    source_path: Path,
    workspace_key: str,
) -> dict[str, Any] | None:
    """Parse one replay-validated DSH record stream without writing it to disk."""
    records = list(records)
    inherited_cut = validate_records(records, DSH_KNOWN_RECORD_TYPES)
    session: dict[str, Any] | None = None
    prefix_state = None
    prefix_transferred = False
    buffered: list[tuple[dict[str, Any], datetime | None]] = []
    for record in records:
        if not isinstance(record, dict):
            coverage["malformed_lines"] += 1
            continue
        record_type = str(record.get("type") or "")
        if record_type not in DSH_KNOWN_RECORD_TYPES:
            # Third-party `plugin:` records are ignorable by contract. Only the
            # opaque type and count are retained; their payload never becomes
            # user intent, task-completion evidence or model context.
            if record_type.startswith("plugin:"):
                coverage.setdefault("plugin_records", Counter())[public_category(record_type, config, "plugin")] += 1
            elif record.get("ignorable") is True:
                # Forward-compatible extension explicitly marked ignorable by
                # the producer: skip without counting it as malformed/unknown.
                continue
            else:
                # Unknown types are free strings; only their redacted form is
                # public (matching the Node projection), never the raw value.
                coverage["unknown_record_types"][redact_text(record_type or "<missing>", 100)] += 1
            continue
        record_timestamp = parse_dsh_timestamp(record.get("time"))
        record_seq = record.get("seq")
        if not isinstance(record_seq, int) or isinstance(record_seq, bool):
            record_seq = None
        if session is None:
            if record_type != "session":
                if len(buffered) < 50:
                    buffered.append((record, record_timestamp))
                continue
            header = record
            timestamp = parse_dsh_timestamp(header.get("createdAt"))
            if timestamp is None:
                timestamp = next(
                    (pending_time for _, pending_time in buffered if pending_time is not None),
                    None,
                )
            if timestamp is None:
                coverage["missing_metadata"] += 1
                return None
            if timestamp < config.since or timestamp > config.until:
                coverage["skipped_outside_window"] += 1
                return None
            cwd = str(header.get("cwd") or "")
            if not matches_dsh_project(cwd or None, workspace_key, config.project):
                coverage["skipped_project"] += 1
                return None
            session = new_dsh_session(header, workspace_key, timestamp, source_path, config)
            prefix_state = new_dsh_session(header, workspace_key, timestamp, source_path, config)
            for pending, pending_time in buffered:
                if pending_time is not None:
                    session["observed_start"] = min(session["observed_start"], pending_time)
                    session["observed_end"] = max(session["observed_end"], pending_time)
                pending_data = pending.get("data")
                if isinstance(pending_data, dict):
                    pending_seq = pending.get("seq")
                    if not isinstance(pending_seq, int) or isinstance(pending_seq, bool):
                        pending_seq = None
                    apply_dsh_surface_shadow(session, pending, coverage)
                    process_dsh_record(
                        session, pending["type"], pending_data, config, pending_time, seq=pending_seq
                    )
            buffered.clear()
            continue
        if record_type == "session":
            session["session_header_records"] += 1
            continue
        data = record.get("data")
        if not isinstance(data, dict):
            coverage["malformed_lines"] += 1
            continue
        if record_timestamp is not None:
            session["observed_start"] = min(session["observed_start"], record_timestamp)
            session["observed_end"] = max(session["observed_end"], record_timestamp)
        apply_dsh_surface_shadow(session, record, coverage)
        if record_seq is not None and record_seq < inherited_cut:
            if record_type in {"tool/call", "tool/ptc-dispatch-start", "tool/ptc-dispatch", "approval/asked", "approval/decided", "job/registered", "job/settled", "working-directory/change", "workspace-root/change"}:
                process_dsh_record(prefix_state, record_type, data, config, record_timestamp, seq=record_seq)
            continue
        if not prefix_transferred and prefix_state is not None:
            # Scoped call identity travels with the prefix: a settlement or
            # recovery recorded after the inherited cut must still resolve the
            # tool identity, verification facts and position of the call that
            # started inside the prefix. Unknown stays unknown only when no
            # matching scope exists at all.
            for key in ("calls", "approval_requests", "ptc", "rejected_approval_call_ids", "scoped_calls", "settled_calls", "recovery_seen"): session[key].update(prefix_state[key])
            for entry in session["ptc"].values(): entry["inherited"] = True
            # Inherited job history is retained for identity and outcome
            # continuity but never counted as the child's own work.
            for entry in prefix_state["jobs"].values(): entry["inherited"] = True
            session["jobs"].update(prefix_state["jobs"])
            inherited_segments = prefix_state["cwd_segments"][1:]
            session["cwd_segments"].extend({**segment, "inherited": True} for segment in inherited_segments)
            session["working_directory_changes"] += prefix_state["working_directory_changes"]
            session["cwd_anomalies"].update(prefix_state["cwd_anomalies"])
            session["unpaired_job_settlements"] += prefix_state["unpaired_job_settlements"]
            prefix_transferred = True
        process_dsh_record(session, record_type, data, config, record_timestamp, seq=record_seq)
    if session is None:
        coverage["missing_metadata"] += 1
        return None
    return finalize_dsh_session(session, coverage, config)


def session_complexity(session: dict[str, Any]) -> float:
    duration_minutes = session["duration_ms"] / 60000
    return safe_round(
        len(session["turn_ids"]) * 2
        + min(session["tool_calls"], 50)
        + session["patches"] * 4
        + session["subagents"] * 6
        + min(duration_minutes, 120) / 5,
        1,
    )


def session_status(session: dict[str, Any]) -> str:
    if session["task_started"] > session["task_complete"] + session["aborted_turns"]:
        return "partial"
    if session["aborted_turns"] > 0:
        return "aborted"
    return "completed"


def token_view(tokens: dict[str, int]) -> dict[str, int]:
    result = {key: int(tokens.get(key, 0)) for key in TOKEN_KEYS}
    result["uncached_input_tokens"] = max(0, result["input_tokens"] - result["cached_input_tokens"])
    if "cache_write_tokens" in tokens:
        result["cache_write_tokens"] = int(tokens.get("cache_write_tokens", 0))
    return result


def completion_view(session: dict[str, Any]) -> dict[str, str]:
    status = session_status(session)
    return {
        "log_completed": (
            "yes" if status == "completed" and session["task_complete"] > 0
            else "unknown" if status == "completed" else "no"
        ),
        "verified_completed": (
            "yes"
            if session["verification_successes"] > 0
            else ("no" if session["verification_failures"] > 0 else "unknown")
        ),
        "accepted": "yes" if session["accepted_evidence"] > 0 else "unknown",
    }


def job_public_items(session: dict[str, Any], config: AnalysisConfig) -> list[dict[str, Any]]:
    """Bounded, privacy-shaped job rows; labels are report content, not IDs."""
    metrics = config.metrics_only or config.privacy_mode == "metrics"
    items: list[dict[str, Any]] = []
    for job in list(session["jobs"].values())[:20]:
        finished = job.get("finished_at")
        items.append({
            "job_id": stable_identifier(str(job["job_id"]), config, "job"),
            "kind": public_category(job["kind"], config, "kind"),
            "status": job["status"],
            "cause": job["cause"],
            "settled": bool(job["settled"]),
            "producer_reported": job["producer_reported"],
            "inherited": bool(job["inherited"]),
            "duration_ms": (
                max(0, int(finished - job["started_at"]))
                if isinstance(finished, (int, float)) and not isinstance(finished, bool)
                else None
            ),
            "label": "omitted" if metrics else public_category(job["label"], config, "label"),
        })
    return items


def session_public_view(session: dict[str, Any], config: AnalysisConfig) -> dict[str, Any]:
    status = session_status(session)
    # One report timezone derives date, hour and weekday together; the raw
    # timestamp stays a UTC instant for machine consumers.
    zone = report_zone(config)
    calendar = session["timestamp"].astimezone(zone)
    title_source = "prompt"
    if config.metrics_only or config.privacy_mode == "metrics":
        title = t(config.locale, "excerpt.content_omitted")
        title_source = "omitted"
    else:
        if session.get("provider_title"):
            raw_title = session["provider_title"]
            title_source = "provider"
        elif session.get("fallback_title"):
            raw_title = session["fallback_title"]
            title_source = "fallback"
        else:
            raw_title = session.get("first_prompt", "")
        title = excerpt_text(raw_title, config, 140) if raw_title else t(
            config.locale, "excerpt.no_title"
        )
    provider, model = (None, None)
    if session.get("provider_models"):
        provider, model = session["provider_models"].most_common(1)[0][0]  # already projected at capture
    view = {
        # Identity fields were projected once at parse (project_public_fields).
        "rollout_id": session["rollout_id"],
        "task_family_id": session["family_id"],
        "rollout_file": session["rollout_file"],
        "role": session["role"],
        "classification_basis": session["classification_basis"],
        "platform": session["platform"],
        "session_header_records": session["session_header_records"],
        "project": session["project"],
        "project_id": session.get("project_id") or project_identity(session.get("cwd") or ""),
        "date": calendar.date().isoformat(),
        "start_hour_local": calendar.hour,
        "weekday": calendar.weekday(),
        "timezone": config.report_timezone or resolve_report_timezone(None),
        "observed_minutes": safe_round((session["observed_end"] - session["observed_start"]).total_seconds() / 60, 1),
        "status": status,
        "title": title,
        "work_area": session["work_area"],
        "session_type": session["session_type"],
        "meta_analysis": bool(session.get("meta_analysis")),
        "complexity_score": session["complexity_score"],
        "turns": len(session["turn_ids"]),
        "active_minutes": safe_round(session["duration_ms"] / 60000, 1),
        "user_messages": session["user_messages"],
        "assistant_messages": session["assistant_messages"],
        "log_generation_version": session.get("log_generation_version"),
        "tool_activity": session["tool_activity"],
        "tool_execution": session["tool_execution"],
        "tool_recovery": dict(session.get("tool_recovery") or {"outcome_unknown": 0, "not_started": 0}),
        "child_sessions": len(session["child_sessions"]),
        "jobs": {
            **dict(session.get("job_counts") or {}),
            "by_kind": dict(sorted(session["job_counts"]["by_kind"].items())),
            "by_cause": dict(sorted(session["job_counts"].get("by_cause", {}).items())),
            "items": list(session.get("job_items_public") or []),
        },
        "working_directory": {
            "changes": session.get("cwd_changes", 0),
            "inherited_changes": session.get("cwd_changes_inherited", 0),
            "trajectory": [segment["label"] for segment in session.get("cwd_segments", [])],
            "projects_visited": list(session.get("cwd_projects") or []),
            "cross_project": bool(session.get("cwd_cross_project")),
            "origin_label": session.get("cwd_origin_label"),
            "effective_at_cut": session.get("cwd_effective_at_cut"),
            "own_labels": list(session.get("cwd_own_labels") or []),
            "inherited_labels": list(session.get("cwd_inherited_labels") or []),
            "platform_forms": dict(sorted(session.get("cwd_platform_forms", {}).items())),
            "changes_same_as_previous": session.get("cwd_changes_same_as_previous", 0),
            "invalid_changes": session.get("cwd_invalid_changes", 0),
            "relative_changes": session.get("cwd_relative_changes", 0),
            "attribution": "header-origin-with-change-trajectory",
        },
        "delegation": {
            **dict(session.get("delegation") or {}),
            "measurement": "recorded-source-kinds; delivery and turn end are not completion",
        },
        "team": {
            **dict(session.get("team_summary") or {}),
        },
        "subagent": public_descriptor(session.get("subagent_descriptor"), config),
        "system_messages": session.get("system_messages", 0),
        "injected_user_messages": session.get("injected_user_messages", 0),
        "injected_source_kinds": dict(sorted(session.get("injected_source_kinds", {}).items())),
        "assistant_attempts": session.get("assistant_attempts", 0),
        "compaction_events": session.get("compaction_events", 0),
        "compaction_shadowed_events": session.get("compaction_shadowed_events", 0),
        "semantic_shadowed_messages": session.get("semantic_shadowed_messages", 0),
        "inherited_event_count": session.get("inherited_event_count", 0),
        "median_prompt_chars": int(statistics.median(session["prompt_lengths"])) if session["prompt_lengths"] else 0,
        "correction_messages": session["correction_messages"],
        "clarification_requests": session["clarification_requests"],
        "tool_calls": session["tool_calls"],
        "tool_failures": session["tool_failures"],
        "text_error_signals": session["text_error_signals"],
        "diagnostic_nonzero": session["diagnostic_nonzero"],
        "failure_causes": dict(sorted(session["failure_causes"].items())),
        "failure_rule_version": FAILURE_RULE_VERSION,
        "patches": session["patches"],
        "failed_patches": session["failed_patches"],
        "subagents": session["subagents"],
        "web_searches": session["web_searches"],
        "web_fetches": session["web_fetches"],
        "model_selections": session["model_selections"],
        "reasoning_efforts": dict(sorted(session["reasoning_efforts"].items())),
        "mcp_calls": session["mcp_calls"],
        "skill_calls": session["skill_calls"],
        "aborted_turns": session["aborted_turns"],
        "permission_blocks": session["permission_blocks"],
        "repeated_retries": session["repeated_retries"],
        "unchanged_retries": session["unchanged_retries"],
        "state_change_retries": session["state_change_retries"],
        "polling_retries": session["polling_retries"],
        "git_commits": session["git_commits"],
        "completion": completion_view(session),
        "verification": {
            "successes": session["verification_successes"],
            "failures": session["verification_failures"],
            "kinds": dict(sorted(session["verification_kinds"].items())),
        },
        "timing": {
            "observed_wall_seconds": max(0.0, (session["observed_end"] - session["observed_start"]).total_seconds()),
            "active_seconds": session["duration_ms"] / 1000,
            "tool_run_seconds": safe_round(session["tool_run_seconds"]),
            "wait_seconds": safe_round(session["wait_seconds"]),
            "measurement": {
                "observed_wall_seconds": "measured",
                "active_seconds": "proxy",
                "tool_run_seconds": "proxy",
                "wait_seconds": "proxy",
            },
        },
        "median_assistant_latency_seconds": safe_round(statistics.median(session["assistant_latency_seconds"])) if session["assistant_latency_seconds"] else 0,
        "median_user_response_seconds": safe_round(statistics.median(session["user_response_seconds"])) if session["user_response_seconds"] else 0,
        "tokens": token_view(session["tokens"]),
        "token_measurement": dict(session.get("token_measurement") or {}),
        "tool_frequencies": [list(pair) for pair in session["tool_counts"].most_common(5)],
        "tool_frequencies_omitted": max(0, len(session["tool_counts"]) - 5),
        "top_tools": [name for name, _ in session["tool_counts"].most_common(5)],
        "file_extensions": [name for name, _ in session["file_extensions"].most_common(5)],
        "skill_mentions": [name for name, _ in session["skill_mentions"].most_common(5)],
    }
    view["title_source"] = title_source
    # provider/model come from the capture-time projection; use them as-is so
    # the value is never hashed twice across cache and fresh paths.
    view["provider"] = provider
    view["model"] = model
    view["llm_retries"] = session["llm_retries"]
    view["llm_retries_performed"] = session["llm_retries_performed"]
    view["llm_retry_chains"] = len(session["llm_retry_chains"])
    view["denied_approvals"] = session["denied_approvals"]
    return view


def select_excerpts(sessions: list[dict[str, Any]], config: AnalysisConfig) -> list[dict[str, Any]]:
    if config.metrics_only or config.max_excerpts <= 0:
        return []
    friction_order = sorted(
        sessions,
        key=lambda item: (
            item["tool_failures"] + item["aborted_turns"] + item["permission_blocks"] > 0,
            item["complexity_score"],
            item["timestamp"],
        ),
        reverse=True,
    )
    complexity_order = sorted(sessions, key=lambda item: item["complexity_score"], reverse=True)
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    session_counts: Counter[int] = Counter()
    project_counts: Counter[str] = Counter()
    project_limit = max(2, math.ceil(config.max_excerpts / 4))

    def add(session: dict[str, Any], candidate: dict[str, str]) -> bool:
        session_key = id(session)
        if session_counts[session_key] >= 2 or project_counts[session["project"]] >= project_limit:
            return False
        digest = hashlib.sha256(candidate["text"].encode("utf-8")).hexdigest()
        if digest in seen:
            return False
        seen.add(digest)
        session_counts[session_key] += 1
        project_counts[session["project_id"]] += 1
        result.append(
            {
                "kind": candidate["kind"],
                "rollout_id": session["rollout_id"],
                "project": session["project"],
                "project_id": session["project_id"],
                "date": session["timestamp"].astimezone(report_zone(config)).date().isoformat(),
                "status": session_status(session),
                "work_area": session["work_area"],
                "role": session["role"],
                "platform": session["platform"],
                "task_family_id": session["family_id"],
                "text": candidate["text"],
            }
        )
        return True

    for session in complexity_order:
        prompt = next((item for item in session["excerpt_candidates"] if item["kind"] == "prompt"), None)
        if prompt:
            add(session, prompt)
        if len(result) >= min(5, config.max_excerpts):
            break
    for session in friction_order:
        for candidate in session["excerpt_candidates"]:
            if candidate["kind"] == "correction":
                add(session, candidate)
            if len(result) >= config.max_excerpts:
                return result
    for session in complexity_order:
        for candidate in session["excerpt_candidates"]:
            add(session, candidate)
            if len(result) >= config.max_excerpts:
                return result
    return result


def concurrency_metrics(sessions: list[dict[str, Any]]) -> dict[str, int]:
    intervals = [
        (session["observed_start"], session["observed_end"])
        for session in sessions
        if session["observed_end"] > session["observed_start"]
    ]
    overlapping: set[int] = set()
    overlap_pairs = 0
    for left in range(len(intervals)):
        for right in range(left + 1, len(intervals)):
            if max(intervals[left][0], intervals[right][0]) < min(intervals[left][1], intervals[right][1]):
                overlapping.update((left, right))
                overlap_pairs += 1
    events = sorted(
        [(start, 1) for start, _ in intervals] + [(end, -1) for _, end in intervals],
        key=lambda item: (item[0], item[1]),
    )
    active = 0
    maximum = 0
    for _, delta in events:
        active += delta
        maximum = max(maximum, active)
    return {"overlapping_sessions": len(overlapping), "overlap_pairs": overlap_pairs, "max_concurrent": maximum}


def aggregate_tokens(sessions: list[dict[str, Any]]) -> dict[str, int]:
    totals = {key: sum(int(session["tokens"].get(key, 0)) for session in sessions) for key in TOKEN_KEYS}
    totals["uncached_input_tokens"] = max(0, totals["input_tokens"] - totals["cached_input_tokens"])
    if any("cache_write_tokens" in session["tokens"] for session in sessions):
        totals["cache_write_tokens"] = sum(
            int(session["tokens"].get("cache_write_tokens", 0)) for session in sessions
        )
    return totals


def family_completion(members: list[dict[str, Any]]) -> dict[str, str]:
    root = next((member for member in members if member["role"] == "root_task"), None)
    root_completion = completion_view(root) if root else None
    return {
        "log_completed": root_completion["log_completed"] if root_completion else "unknown",
        "verified_completed": (
            "yes"
            if any(member["verification_successes"] > 0 for member in members)
            else ("no" if any(member["verification_failures"] > 0 for member in members) else "unknown")
        ),
        "accepted": "yes" if root and root["accepted_evidence"] > 0 else "unknown",
    }


def build_task_families(
    sessions: list[dict[str, Any]],
    public_by_rollout: dict[str, dict[str, Any]],
    config: AnalysisConfig,
) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for session in sessions:
        grouped[session["family_id"]].append(session)
    families: list[dict[str, Any]] = []
    for family_id, members in grouped.items():
        ordered = sorted(members, key=lambda item: (item["timestamp"], item["rollout_id"]))
        role_counts = Counter(member["role"] for member in ordered)
        role_tokens = {
            role: aggregate_tokens([member for member in ordered if member["role"] == role])
            for role in ROLE_NAMES
            if role_counts[role]
        }
        root = next((member for member in ordered if member["role"] == "root_task"), ordered[0])
        observed_start = min(member["observed_start"] for member in ordered)
        observed_end = max(member["observed_end"] for member in ordered)
        assistant_latencies = [value for member in ordered for value in member["assistant_latency_seconds"]]
        family_view = {
            "task_family_id": family_id,
            "root_rollout_id": root["rollout_id"] if root["role"] == "root_task" else None,
            "date": root["timestamp"].astimezone(report_zone(config)).date().isoformat(),
            "project": root["project"],
            "project_id": root.get("project_id"),
            "platform": root["platform"],
            "title": public_by_rollout[root["rollout_id"]]["title"],
            "work_area": root["work_area"],
            "meta_analysis": any(bool(member.get("meta_analysis")) for member in ordered),
            "user_messages": sum(member["user_messages"] for member in ordered),
            "correction_messages": sum(member["correction_messages"] for member in ordered),
            "complexity_score": safe_round(sum(member["complexity_score"] for member in ordered)),
            "rollout_count": len(ordered),
            "rollout_ids": [member["rollout_id"] for member in ordered],
            "role_counts": dict(sorted(role_counts.items())),
            "role_token_totals": role_tokens,
            "tokens": aggregate_tokens(ordered),
            "tool_calls": sum(member["tool_calls"] for member in ordered),
            "structured_failures": sum(member["tool_failures"] for member in ordered),
            "text_error_signals": sum(member["text_error_signals"] for member in ordered),
            "diagnostic_nonzero": sum(member["diagnostic_nonzero"] for member in ordered),
            "failure_causes": dict(sum((member["failure_causes"] for member in ordered), Counter())),
            "retry_classification": {
                "unchanged": sum(member["unchanged_retries"] for member in ordered),
                "after_state_change": sum(member["state_change_retries"] for member in ordered),
                "polling": sum(member["polling_retries"] for member in ordered),
            },
            "completion": family_completion(ordered),
            "timing": {
                "first_response_seconds": safe_round(assistant_latencies[0]) if assistant_latencies else 0,
                "median_response_seconds": safe_round(statistics.median(assistant_latencies)) if assistant_latencies else 0,
                "p90_response_seconds": safe_round(percentile(assistant_latencies, 0.9)) if assistant_latencies else 0,
                "observed_wall_seconds": safe_round((observed_end - observed_start).total_seconds()),
                "active_seconds": safe_round(sum(member["duration_ms"] for member in ordered) / 1000),
                "tool_run_seconds": safe_round(sum(member["tool_run_seconds"] for member in ordered)),
                "wait_seconds": safe_round(sum(member["wait_seconds"] for member in ordered)),
                "action_reviewer_active_seconds_proxy": safe_round(
                    sum(member["duration_ms"] for member in ordered if member["role"] == "action_reviewer") / 1000
                ),
                "measurement": {
                    "first_response_seconds": "measured",
                    "median_response_seconds": "measured",
                    "p90_response_seconds": "measured",
                    "observed_wall_seconds": "measured",
                    "active_seconds": "proxy",
                    "tool_run_seconds": "proxy",
                    "wait_seconds": "proxy",
                    "action_reviewer_active_seconds_proxy": "proxy",
                },
            },
            "classification_basis": (
                "structured" if all(member["classification_basis"] == "structured" for member in ordered) else "heuristic"
            ),
        }
        families.append(family_view)
    return sorted(families, key=lambda item: (item["date"], item["task_family_id"]), reverse=True)


def build_recommendations(
    totals: dict[str, Any],
    interaction_metrics: dict[str, Any],
    coverage: dict[str, Any],
    projects: list[dict[str, Any]],
    locale: str = "zh-CN",
) -> list[dict[str, Any]]:
    recommendations: list[dict[str, Any]] = []

    def add(
        key: str, feature: str, title: str, why: str, evidence: str, action: str, prompt: str, priority: str
    ) -> None:
        recommendation_id = "rec-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]
        recommendations.append(
            {
                "id": recommendation_id,
                "feature": feature,
                "title": title,
                "why": why,
                "evidence": evidence,
                "action": action,
                "copy_prompt": prompt,
                "priority": priority,
            }
        )

    specs = (
        (
            "verification",
            "high",
            lambda t, m, c, p: bool(t["tool_failures"] or t["unchanged_retries"]),
            lambda t, m, c, p: {"failures": t["tool_failures"], "retries": t["unchanged_retries"]},
        ),
        (
            "permissions",
            "high",
            lambda t, m, c, p: bool(t["permission_blocks"]),
            lambda t, m, c, p: {"blocks": t["permission_blocks"]},
        ),
        (
            "correction",
            "high",
            lambda t, m, c, p: m["correction_rate_per_user_message"] >= 0.12,
            lambda t, m, c, p: {
                "messages": m["correction_like_messages"],
                "rate": m["correction_rate_per_user_message"],
            },
        ),
        (
            "long_tasks",
            "medium",
            lambda t, m, c, p: bool(
                (c["partial_sessions"] + t["aborted_turns"]) or m["long_running_sessions"]
            ),
            lambda t, m, c, p: {
                "long_sessions": m["long_running_sessions"],
                "partial_sessions": c["partial_sessions"],
                "aborted_turns": t["aborted_turns"],
            },
        ),
        (
            "parallel",
            "medium",
            lambda t, m, c, p: t["patches"] >= 20
            and m["multi_agent_sessions"] <= max(2, t["sessions"] // 20),
            lambda t, m, c, p: {
                "patches": t["patches"],
                "multi_agent": m["multi_agent_sessions"],
            },
        ),
        (
            "skill",
            "medium",
            lambda t, m, c, p: bool(p and p[0]["sessions"] >= 5),
            lambda t, m, c, p: {
                "project": p[0]["project"],
                "sessions": p[0]["sessions"],
                "tool_calls": p[0]["tool_calls"],
            },
        ),
    )
    for key, priority, condition, params in specs:
        if not condition(totals, interaction_metrics, coverage, projects):
            continue
        values = params(totals, interaction_metrics, coverage, projects)
        add(
            key,
            t(locale, f"rec.{key}.feature", **values),
            t(locale, f"rec.{key}.title", **values),
            t(locale, f"rec.{key}.why", **values),
            t(locale, f"rec.{key}.evidence", **values),
            t(locale, f"rec.{key}.action", **values),
            t(locale, f"rec.{key}.copy_prompt", **values),
            priority,
        )
    return recommendations[:6]


def build_insight_narrative(
    sessions: list[dict[str, Any]],
    session_summaries: list[dict[str, Any]],
    totals: dict[str, Any],
    coverage: dict[str, Any],
    projects: list[dict[str, Any]],
    interaction_metrics: dict[str, Any],
    recommendations: list[dict[str, Any]],
    locale: str = "zh-CN",
) -> dict[str, Any]:
    completed = [row for row in session_summaries if row["status"] == "completed"]
    completed_complex = [row for row in completed if row["complexity_score"] >= 40]
    dominant = projects[0] if projects else None
    completion_rate = len(completed) / max(1, len(session_summaries))
    quick_win = (
        recommendations[0]["title"]
        if recommendations
        else t(locale, "narrative.quick_win.default")
    )

    if dominant:
        strength = t(
            locale,
            "narrative.strength.focus",
            project=dominant["project"],
            sessions=dominant["sessions"],
            hours=dominant["active_hours"],
            tools=dominant["tool_calls"],
        )
    else:
        strength = t(locale, "narrative.strength.empty")
    blocker = t(
        locale,
        "narrative.blocker",
        failures=totals["tool_failures"],
        retries=totals["unchanged_retries"],
        blocks=totals["permission_blocks"],
    )
    ambition = t(
        locale,
        "narrative.ambition",
        completed_complex=len(completed_complex),
        long_sessions=interaction_metrics["long_running_sessions"],
    )

    wins: list[dict[str, str]] = []
    if dominant:
        wins.append(
            {
                "title": t(locale, "narrative.win.focus.title"),
                "description": strength,
                "evidence": t(
                    locale,
                    "narrative.win.focus.evidence",
                    share=dominant["sessions"] / max(1, totals["sessions"]),
                ),
            }
        )
    wins.append(
        {
            "title": t(locale, "narrative.win.complexity.title"),
            "description": t(
                locale,
                "narrative.win.complexity.description",
                completed_complex=len(completed_complex),
                rate=completion_rate,
            ),
            "evidence": t(locale, "narrative.win.complexity.evidence"),
        }
    )
    if totals["patches"]:
        wins.append(
            {
                "title": t(locale, "narrative.win.patches.title"),
                "description": t(
                    locale,
                    "narrative.win.patches.description",
                    patches=totals["patches"],
                    commits=totals["git_commits"],
                ),
                "evidence": t(
                    locale,
                    "narrative.win.patches.evidence",
                    failed_patches=totals["failed_patches"],
                ),
            }
        )

    horizon = [
        {
            "title": t(locale, "narrative.horizon.recoverable.title"),
            "possible": t(locale, "narrative.horizon.recoverable.possible"),
            "starting_point": t(locale, "narrative.horizon.recoverable.starting_point"),
        },
        {
            "title": t(locale, "narrative.horizon.quality.title"),
            "possible": t(locale, "narrative.horizon.quality.possible"),
            "starting_point": t(locale, "narrative.horizon.quality.starting_point"),
        },
        {
            "title": t(locale, "narrative.horizon.skill.title"),
            "possible": t(locale, "narrative.horizon.skill.possible"),
            "starting_point": t(locale, "narrative.horizon.skill.starting_point"),
        },
    ]
    return {
        "glance": [
            {"label": t(locale, "narrative.glance.strength"), "text": strength},
            {"label": t(locale, "narrative.glance.friction"), "text": blocker},
            {"label": t(locale, "narrative.glance.quick_win"), "text": quick_win},
            {"label": t(locale, "narrative.glance.ambition"), "text": ambition},
        ],
        "wins": wins,
        "horizon": horizon,
    }


def build_provider_stats(sessions: list[dict[str, Any]], config: AnalysisConfig) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    model_session_ids: dict[tuple[str, str], set[str]] = defaultdict(set)
    provider_session_ids: dict[str, set[str]] = defaultdict(set)
    for session in sessions:
        session_id = str(session.get("rollout_id") or id(session))
        for provider, model in session["provider_models"]:
            # Pairs are public forms projected once at capture.
            model_session_ids[(provider, model)].add(session_id)
            provider_session_ids[provider].add(session_id)
    provider_models = [
        {"provider": provider, "model": model, "sessions": len(session_ids)}
        for (provider, model), session_ids in sorted(model_session_ids.items())
    ]
    by_provider: dict[str, dict[str, int]] = defaultdict(dict)
    for (provider, model), session_ids in model_session_ids.items():
        by_provider[provider][model] = len(session_ids)
    providers = [
        {
            "provider": provider,
            "sessions": len(provider_session_ids[provider]),
            "models": [
                {"model": model, "sessions": count}
                for model, count in sorted(by_provider[provider].items())
            ],
        }
        for provider in sorted(by_provider)
    ]
    return providers, provider_models


# Field whitelist for the deterministic parse cache. The cached value carries
# the same field names the report views consume, restricted to these keys and
# with identity-bearing fields already projected by project_public_fields.
# Anything not listed here — raw registries (jobs/team), source metadata, call
# state, usage-by-step rows, topic text, or the raw cwd — is never persisted.
CACHE_SESSION_FIELDS: frozenset[str] = frozenset({
    # identity and classification (public forms)
    "rollout_id", "family_id", "rollout_file", "role", "classification_basis",
    "thread_source", "originator", "platform", "log_generation_version",
    "session_header_records",
    # instants (UTC) needed for windows, trends and family ordering
    "timestamp", "observed_start", "observed_end",
    # project display and derived working-directory aggregates (labels only)
    "project", "project_id", "cwd_segments", "cwd_projects", "cwd_cross_project",
    "cwd_changes_inherited", "cwd_changes", "cwd_origin_label",
    "cwd_effective_at_cut", "cwd_own_labels", "cwd_inherited_labels",
    "cwd_platform_forms", "cwd_changes_same_as_previous", "cwd_invalid_changes",
    "cwd_relative_changes", "working_directory_changes",
    "unpaired_job_settlements", "jobs_busy_turn_ends",
    # registries reduced to counts, projected categories, and bounded items
    "job_counts", "job_items_public", "child_sessions",
    "delegation", "team_summary", "tool_activity", "tool_execution", "tool_recovery",
    # counters and measurement lists
    "task_started", "task_complete", "duration_ms", "user_messages",
    "assistant_messages", "prompt_lengths", "correction_messages",
    "clarification_requests", "tool_calls", "tool_counts", "tool_failures",
    "text_error_signals", "diagnostic_nonzero", "failure_causes",
    "failure_tools", "permission_blocks", "patches", "failed_patches",
    "subagents", "web_searches", "web_fetches", "model_selections",
    "reasoning_efforts", "mcp_calls", "skill_calls", "skill_counts",
    "mcp_server_counts", "aborted_turns", "git_commits", "tokens",
    "token_measurement", "unchanged_retries", "state_change_retries",
    "polling_retries", "repeated_retries", "tool_run_seconds", "wait_seconds",
    "verification_successes", "verification_failures", "verification_kinds",
    "accepted_evidence", "file_extensions", "skill_mentions",
    "assistant_latency_seconds", "user_response_seconds",
    "turn_ids", "llm_retry_chains", "llm_retries", "llm_retries_performed",
    "denied_approvals",
    # already-privacy-shaped content the report and semantic flow need
    "first_prompt", "provider_title", "fallback_title", "excerpt_candidates",
    "semantic_messages",
    # projected category counters and derived labels
    "injected_source_kinds", "provider_models",
    "system_messages", "injected_user_messages", "assistant_attempts",
    "assistant_attempts_with_usage", "compaction_events",
    "compaction_shadowed_events", "semantic_shadowed_messages",
    "inherited_event_count",
    # finalize outputs
    "work_area", "session_type", "meta_analysis", "complexity_score",
})


def check_cache_entry_path(cache_path: Path, cache_dir: Path, sessions_root: Path | None = None) -> None:
    """Reject links, hard links, or special files on a cache-entry path.

    Applies to reads and writes of every cache entry:
    - the entry itself and every existing ancestor component must be link-free,
      regular directories/files without extra hard links;
    - the resolved location must stay outside the session source tree, so a
      redirected cache root can never drop entries (or a deterministic-9/
      directory) into the source tree;
    - the cache root must be a real directory.
    ``sessions_root`` is the resolved ``<home>/sessions`` boundary; when given,
    both the undereferenced and resolved forms of the cache path are checked
    against it.
    """
    import stat as stat_module
    from .output_safety import UnsafeOutputError, resolve_sessions_root

    for component in [cache_path, *cache_path.parents]:
        if not component.exists() and not component.is_symlink():
            continue
        metadata = component.lstat()
        if stat_module.S_ISLNK(metadata.st_mode):
            # Root-owned prefix aliases (macOS /var -> /private/var) are not
            # user-writable redirects; user-owned links are refused. Resolution
            # containment below binds the final location either way.
            from .output_safety import _is_os_managed
            if not _is_os_managed(component, metadata):
                raise OSError(f"缓存路径包含符号链接组件，拒绝跟随：{component}")
            continue
        is_terminal = component == cache_path
        if is_terminal:
            if not stat_module.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
                raise OSError(f"缓存条目不是普通单链文件：{cache_path}")
        elif not stat_module.S_ISDIR(metadata.st_mode):
            raise OSError(f"缓存路径的父组件不是目录：{component}")
    if cache_dir.is_symlink() or (cache_dir.exists() and not cache_dir.is_dir()):
        raise OSError(f"缓存根不是目录：{cache_dir}")
    if sessions_root is not None:
        boundary = resolve_sessions_root(sessions_root)
        for form in (cache_path, cache_path.resolve()):
            if form == boundary or form.is_relative_to(boundary):
                raise OSError(f"缓存条目位于会话源目录内，已拒绝：{cache_path}")


def project_session_for_cache(session: dict[str, Any] | None) -> dict[str, Any] | None:
    """Reduce one parsed session to the whitelisted, pre-projected cache form."""
    if session is None:
        return None
    projected: dict[str, Any] = {}
    for key in CACHE_SESSION_FIELDS:
        if key not in session:
            continue
        value = session[key]
        if key == "cwd_segments":
            # Keep only display labels and inherited flags; the path keys stay
            # out of the persistent cache.
            value = [
                {"label": segment.get("label"), "inherited": bool(segment.get("inherited"))}
                for segment in value
            ]
        projected[key] = value
    return projected


def restore_cached_session(session: dict[str, Any]) -> dict[str, Any]:
    """Rebuild the runtime shapes a decoded cache entry needs.

    Decoding yields lists for sets and plain dicts for counters; the report
    views expect the original containers.
    """
    session["turn_ids"] = set(session.get("turn_ids") or [])
    session["llm_retry_chains"] = set(session.get("llm_retry_chains") or [])
    session["child_sessions"] = set(session.get("child_sessions") or [])
    for key in (
        "tool_counts", "failure_causes", "failure_tools", "verification_kinds",
        "skill_counts", "mcp_server_counts", "file_extensions", "skill_mentions",
        "reasoning_efforts", "injected_source_kinds", "provider_models",
        "cwd_platform_forms",
    ):
        if key in session:
            session[key] = Counter(session[key])
    job_counts = session.get("job_counts")
    if isinstance(job_counts, dict):
        for key in ("by_kind", "by_cause"):
            if key in job_counts:
                job_counts[key] = Counter(job_counts[key])
    return session


def parse_with_deterministic_cache(
    path: Path,
    config: AnalysisConfig,
    coverage: dict[str, Any],
    parse_file: Any,
) -> dict[str, Any] | None:
    workspace_key = path.parent.parent.name if path.parent.parent.name else None
    scope = session_header_scope(path, config, workspace_key)
    if scope.status == "outside_window":
        # Provably out of scope from the bounded header: the body is never
        # read, parsed, or cached, regardless of cache settings.
        coverage["skipped_outside_window"] += 1
        if not config.deterministic_cache:
            coverage["deterministic_cache"]["disabled"] += 1
        return None
    if scope.status == "outside_project":
        coverage["skipped_project"] += 1
        if not config.deterministic_cache:
            coverage["deterministic_cache"]["disabled"] += 1
        return None
    if not config.deterministic_cache:
        coverage["deterministic_cache"]["disabled"] += 1
        return parse_file(path, config, coverage)
    if scope.status == "read_error":
        coverage["deterministic_cache"]["misses"] += 1
        return parse_file(path, config, coverage)
    try:
        source_digest = file_sha256(path)
    except OSError:
        coverage["deterministic_cache"]["misses"] += 1
        return parse_file(path, config, coverage)
    contract = deterministic_parser_contract(config)
    fingerprint = hashlib.sha256(
        json.dumps(
            {"source_sha256": source_digest, "contract": contract},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    path_key = hashlib.sha256(str(path.resolve()).encode("utf-8", errors="replace")).hexdigest()
    cache_dir = deterministic_cache_home(config)
    cache_path = cache_dir / f"{path_key}.json"
    header_proven_in_scope = scope.status == "in_scope"
    if header_proven_in_scope and not config.refresh_deterministic_cache and cache_path.is_file():
        try:
            check_cache_entry_path(cache_path, cache_dir, session_source_root(config) / "sessions")
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if (
                cached.get("cache_version") == DETERMINISTIC_CACHE_VERSION
                and cached.get("fingerprint") == fingerprint
            ):
                delta = cache_decode(cached.get("coverage_delta", {}))
                session = cache_decode(cached.get("session"))
                if not isinstance(delta, dict) or (session is not None and not isinstance(session, dict)):
                    raise ValueError("invalid deterministic cache payload")
                apply_coverage_delta(coverage, delta)
                coverage["deterministic_cache"]["hits"] += 1
                if session is None:
                    return None
                restore_cached_session(session)
                return apply_cached_scope(session, config, coverage, project_already_checked=True)
            coverage["deterministic_cache"]["invalidations"] += 1
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            coverage["deterministic_cache"]["invalidations"] += 1
    elif config.refresh_deterministic_cache and cache_path.is_file():
        coverage["deterministic_cache"]["invalidations"] += 1
    parse_config = replace(
        config,
        since=datetime.min.replace(tzinfo=timezone.utc),
        until=datetime.max.replace(tzinfo=timezone.utc),
        project=None,
    )
    parse_coverage = parse_coverage_state()
    session = parse_file(path, parse_config, parse_coverage)
    delta = cached_parse_delta(parse_coverage)
    apply_coverage_delta(coverage, delta)
    coverage["deterministic_cache"]["misses"] += 1
    scoped = apply_cached_scope(session, config, coverage, project_already_checked=header_proven_in_scope)
    if scoped is None:
        # Undecidable-at-header logs that turn out out of scope are never
        # written to the cache; only in-scope content is persisted.
        return None
    payload = {
        "cache_version": DETERMINISTIC_CACHE_VERSION,
        "fingerprint": fingerprint,
        "source_sha256": source_digest,
        "contract": contract,
        "coverage_delta": cache_encode(delta),
        "session": cache_encode(project_session_for_cache(scoped)),
    }
    temporary = cache_path.with_name(f".{cache_path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        check_cache_entry_path(cache_path, cache_dir, session_source_root(config) / "sessions")
        cache_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        # mkdir applies umask; enforce the private mode explicitly and never
        # follow a pre-existing link at the cache root.
        if cache_dir.is_symlink() or not cache_dir.is_dir():
            raise OSError("deterministic cache root is not a private directory")
        os.chmod(cache_dir, 0o700)
        descriptor = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temporary, 0o600)
            os.replace(temporary, cache_path)
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise
    except OSError:
        coverage["deterministic_cache"]["write_errors"] += 1
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
    return scoped


def build_report(
    config: AnalysisConfig,
    *,
    include_internal_sessions: bool = False,
    session_snapshots: Iterable[dict[str, Any]] | None = None,
) -> dict[str, Any] | tuple[dict[str, Any], list[dict[str, Any]]]:
    snapshots = list(session_snapshots) if session_snapshots is not None else None
    sessions_root = session_source_root(config) / "sessions"
    parse_file = parse_dsh_session_file
    coverage: dict[str, Any] = {
        "files_scanned": len(snapshots) if snapshots is not None else 0,
        "sessions_analyzed": 0,
        "skipped_outside_window": 0,
        "skipped_project": 0,
        "missing_metadata": 0,
        "unreadable_files": 0,
        "resource_limited_files": 0,
        "malformed_lines": 0,
        "partial_sessions": 0,
        "unknown_record_types": Counter(),
        "plugin_records": Counter(),
        "deterministic_cache": {"enabled": config.deterministic_cache, "hits": 0, "misses": 0, "invalidations": 0, "disabled": 0, "write_errors": 0},
        "generation_diagnostics": {},
        "surface_replacements": 0,
        "since": config.since.isoformat().replace("+00:00", "Z"),
        "until": config.until.isoformat().replace("+00:00", "Z"),
    }
    generations: list[DshSessionLog] = []
    paths: list[Path] = []
    if snapshots is None:
        generations = discover_dsh_session_logs(sessions_root, coverage)
        paths = [generation.path for generation in generations]
        coverage["files_scanned"] = len(paths)
        # zstandard is only needed when a selected generation is compressed.
        if any(generation.compression == "zstd" for generation in generations):
            get_zstandard()
        legacy_flat = detect_legacy_flat_session_logs(sessions_root, coverage)
        if legacy_flat:
            coverage["generation_diagnostics"]["legacy_flat_artifacts"] = legacy_flat
    sessions: list[dict[str, Any]] = []
    if snapshots is None:
        for path in paths:
            parsed = parse_with_deterministic_cache(path, config, coverage, parse_file)
            if parsed is not None:
                sessions.append(parsed)
    else:
        coverage["deterministic_cache"]["enabled"] = False
        seen_snapshots: dict[str, dict[str, Any]] = {}
        for index, snapshot in enumerate(snapshots):
            if not isinstance(snapshot, dict):
                coverage["malformed_lines"] += 1
                continue
            header = snapshot.get("session")
            events = snapshot.get("events")
            if not isinstance(header, dict) or not isinstance(events, list):
                coverage["malformed_lines"] += 1
                continue
            session_id = str(header.get("id") or f"stream-{index:06d}")
            if header.get("id"):
                if session_id in seen_snapshots:
                    if snapshot != seen_snapshots[session_id]:
                        raise ValueError("conflicting V4 session identity")
                    continue
                seen_snapshots[session_id] = snapshot
            synthetic_path = sessions_root / "session-query" / session_id / "session.v4.jsonl"
            records = [{"type": "session", **header}]
            records.extend(events)
            cut = validate_records(records, DSH_KNOWN_RECORD_TYPES)
            if snapshot.get("inheritedEventCount", cut) != cut:
                raise ValueError("V4 inherited cut disagrees with marker")
            parsed = parse_dsh_session_records(
                records,
                config,
                coverage,
                source_path=synthetic_path,
                workspace_key="session-query",
            )
            coverage["deterministic_cache"]["disabled"] += 1
            if parsed is not None:
                sessions.append(parsed)
    coverage["sessions_analyzed"] = len(sessions)
    # Display labels are basename-derived and can collide across distinct
    # projects; identity (project_id) is separate and drives every grouping.
    # Colliding labels get a short, stable, anonymous suffix. This runs before
    # any aggregation so projects, families, excerpts and rows share one label.
    project_labels: dict[str, str] = {}
    for session in sessions:
        project_labels.setdefault(session["project_id"], session["project"])
    label_counts: Counter[str] = Counter(project_labels.values())
    for identity, label in list(project_labels.items()):
        if label_counts[label] > 1:
            project_labels[identity] = f"{label}-{hashlib.sha256(identity.encode('utf-8')).hexdigest()[:8]}"
    for session in sessions:
        session["project"] = project_labels[session["project_id"]]
    coverage["unknown_record_types"] = dict(sorted(coverage["unknown_record_types"].items()))
    coverage["plugin_records"] = dict(sorted(coverage.get("plugin_records", {}).items()))

    total_tokens = aggregate_tokens(sessions)
    totals = {
        "sessions": len(sessions),
        "turns": sum(len(session["turn_ids"]) for session in sessions),
        "user_messages": sum(session["user_messages"] for session in sessions),
        "assistant_messages": sum(session["assistant_messages"] for session in sessions),
        "active_hours": safe_round(sum(session["duration_ms"] for session in sessions) / 3600000),
        "tool_calls": sum(session["tool_calls"] for session in sessions),
        "tool_failures": sum(session["tool_failures"] for session in sessions),
        "structured_failures": sum(session["tool_failures"] for session in sessions),
        "text_error_signals": sum(session["text_error_signals"] for session in sessions),
        "diagnostic_nonzero": sum(session["diagnostic_nonzero"] for session in sessions),
        "patches": sum(session["patches"] for session in sessions),
        "failed_patches": sum(session["failed_patches"] for session in sessions),
        "subagents": sum(session["subagents"] for session in sessions),
        "web_searches": sum(session["web_searches"] for session in sessions),
        "web_fetches": sum(session["web_fetches"] for session in sessions),
        "model_selections": sum(session["model_selections"] for session in sessions),
        "mcp_calls": sum(session["mcp_calls"] for session in sessions),
        "aborted_turns": sum(session["aborted_turns"] for session in sessions),
        "permission_blocks": sum(session["permission_blocks"] for session in sessions),
        "repeated_retries": sum(session["repeated_retries"] for session in sessions),
        "unchanged_retries": sum(session["unchanged_retries"] for session in sessions),
        "state_change_retries": sum(session["state_change_retries"] for session in sessions),
        "polling_retries": sum(session["polling_retries"] for session in sessions),
        "git_commits": sum(session["git_commits"] for session in sessions),
        "tokens": total_tokens,
    }
    totals["llm_retries"] = sum(session["llm_retries"] for session in sessions)
    totals["llm_retries_performed"] = sum(session["llm_retries_performed"] for session in sessions)
    totals["llm_retry_chains"] = len({chain for session in sessions for chain in session["llm_retry_chains"]})
    totals["denied_approvals"] = sum(session["denied_approvals"] for session in sessions)
    # Official recovery results are uncertainty records; neither status is a
    # structured failure, so they are reported outside tool_failures.
    totals["tool_recovery"] = {
        "outcome_unknown": sum(session.get("tool_recovery", {}).get("outcome_unknown", 0) for session in sessions),
        "not_started": sum(session.get("tool_recovery", {}).get("not_started", 0) for session in sessions),
    }
    # Native V3 conversation accounting. Injected user-role context and the
    # rendered system prompt are reported separately so they can never be read
    # as user work, and attempts are reported so a failed settlement is visible
    # without being mistaken for a delivered reply.
    totals["system_messages"] = sum(session.get("system_messages", 0) for session in sessions)
    totals["injected_user_messages"] = sum(session.get("injected_user_messages", 0) for session in sessions)
    totals["assistant_attempts"] = sum(session.get("assistant_attempts", 0) for session in sessions)
    totals["compaction_events"] = sum(session.get("compaction_events", 0) for session in sessions)
    # Host 0.2.1-rc.2 background jobs. Recorded registry outcomes are reported
    # separately from user-task completion; pending means registered without a
    # durable settlement, not necessarily failed or still consuming resources.
    job_totals = {
        "registered": sum(session.get("job_counts", {}).get("registered", 0) for session in sessions),
        "settled": sum(session.get("job_counts", {}).get("settled", 0) for session in sessions),
        "completed": sum(session.get("job_counts", {}).get("completed", 0) for session in sessions),
        "failed": sum(session.get("job_counts", {}).get("failed", 0) for session in sessions),
        "killed": sum(session.get("job_counts", {}).get("killed", 0) for session in sessions),
        "pending": sum(session.get("job_counts", {}).get("pending", 0) for session in sessions),
        "inherited": sum(session.get("job_counts", {}).get("inherited", 0) for session in sessions),
        "inherited_pending": sum(session.get("job_counts", {}).get("inherited_pending", 0) for session in sessions),
        "producer_reported": sum(session.get("job_counts", {}).get("producer_reported", 0) for session in sessions),
        "unreported": sum(session.get("job_counts", {}).get("unreported", 0) for session in sessions),
        "teardown": sum(session.get("job_counts", {}).get("teardown", 0) for session in sessions),
        "duration_negative": sum(session.get("job_counts", {}).get("duration_negative", 0) for session in sessions),
        "detail_present": sum(session.get("job_counts", {}).get("detail_present", 0) for session in sessions),
        "busy_turn_ends": sum(session.get("job_counts", {}).get("busy_turn_ends", 0) for session in sessions),
        "unpaired_settlement": sum(session.get("job_counts", {}).get("unpaired_settlement", 0) for session in sessions),
        "measurement": "recorded",
        "completion_scope": "registry-or-producer-outcome; not user-task completion or resource release",
    }
    job_kinds: Counter[str] = Counter()
    job_causes: Counter[str] = Counter()
    for session in sessions:
        # by_kind is already public (projected once at parse); merge directly.
        job_kinds.update(session.get("job_counts", {}).get("by_kind", {}))
        job_causes.update(session.get("job_counts", {}).get("by_cause", {}))
    job_totals["by_kind"] = dict(sorted(job_kinds.items()))
    job_totals["by_cause"] = dict(sorted(job_causes.items()))
    totals["jobs"] = job_totals
    totals["working_directory_changes"] = sum(session.get("cwd_changes", 0) for session in sessions)
    totals["working_directory_inherited_changes"] = sum(session.get("cwd_changes_inherited", 0) for session in sessions)
    totals["cross_project_sessions"] = sum(1 for session in sessions if session.get("cwd_cross_project"))
    totals["cwd_invalid_changes"] = sum(session.get("cwd_invalid_changes", 0) for session in sessions)
    totals["cwd_changes_same_as_previous"] = sum(session.get("cwd_changes_same_as_previous", 0) for session in sessions)
    platform_forms: Counter[str] = Counter()
    for session in sessions:
        platform_forms.update(session.get("cwd_platform_forms", {}))
    totals["cwd_platform_forms"] = dict(sorted(platform_forms.items()))
    delegation_totals = {
        key: sum(int(session.get("delegation", {}).get(key, 0)) for session in sessions)
        for key in (
            "dispatches", "settlements", "completion_notices", "relays_received", "relays_sent",
            "workflow_runs_started", "workflow_runs_ended", "workflow_agents_started", "workflow_agents_ended",
        )
    }
    dispatch_tools: Counter[str] = Counter()
    for session in sessions:
        dispatch_tools.update(session.get("delegation", {}).get("dispatches_by_tool", {}))
    delegation_totals["dispatches_by_tool"] = dict(sorted(dispatch_tools.items()))
    delegation_totals["measurement"] = "recorded-source-kinds; delivery and turn end are not completion"
    totals["delegation"] = delegation_totals
    team_totals = {
        "members": sum(session.get("team_summary", {}).get("members", 0) for session in sessions),
        "tasks": sum(session.get("team_summary", {}).get("tasks", 0) for session in sessions),
        "task_transitions": sum(session.get("team_summary", {}).get("task_transitions", 0) for session in sessions),
        "mailbox_legacy": sum(session.get("team_summary", {}).get("mailbox_legacy", 0) for session in sessions),
        "mode_changes": sum(session.get("team_summary", {}).get("mode_changes", 0) for session in sessions),
        "measurement": "last-wins roster/task snapshots; not Lead task completion",
    }
    for key in ("members_by_phase", "tasks_by_status"):
        merged: Counter[str] = Counter()
        for session in sessions:
            # Phase/status maps are already public (projected once at parse).
            merged.update(session.get("team_summary", {}).get(key, {}))
        team_totals[key] = dict(sorted(merged.items()))
    totals["team"] = team_totals
    # Third-party plugin records are ignorable and opaque; the report retains
    # only their type and count, never their payload.
    totals["plugin_records"] = dict(sorted(coverage.get("plugin_records", {}).items()))

    project_map: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for session in sessions:
        project_map[session["project_id"]].append(session)
    projects = []
    for identity, project_sessions in project_map.items():
        project_tools = Counter()
        for session in project_sessions:
            project_tools.update(session["tool_counts"])
        projects.append(
            {
                "project": project_sessions[0]["project"],
                "project_id": identity,
                "sessions": len(project_sessions),
                "turns": sum(len(item["turn_ids"]) for item in project_sessions),
                "active_hours": safe_round(sum(item["duration_ms"] for item in project_sessions) / 3600000),
                "tool_calls": sum(item["tool_calls"] for item in project_sessions),
                "tool_failures": sum(item["tool_failures"] for item in project_sessions),
                "total_tokens": sum(item["tokens"]["total_tokens"] for item in project_sessions),
                "top_tools": [name for name, _ in project_tools.most_common(5)],
            }
        )
    projects.sort(key=lambda item: (item["sessions"], item["tool_calls"]), reverse=True)

    prompts = [length for session in sessions for length in session["prompt_lengths"]]
    turns = [len(session["turn_ids"]) for session in sessions]
    assistant_latencies = [value for session in sessions for value in session["assistant_latency_seconds"]]
    user_responses = [value for session in sessions for value in session["user_response_seconds"]]
    concurrency = concurrency_metrics(sessions)
    interaction_metrics = {
        "average_turns_per_session": safe_round(statistics.mean(turns) if turns else 0.0),
        "median_turns_per_session": safe_round(statistics.median(turns) if turns else 0.0),
        "median_prompt_chars": int(statistics.median(prompts)) if prompts else 0,
        "p90_prompt_chars": int(percentile([float(value) for value in prompts], 0.9)) if prompts else 0,
        "correction_like_messages": sum(session["correction_messages"] for session in sessions),
        "correction_rate_per_user_message": safe_round(
            sum(session["correction_messages"] for session in sessions) / max(1, totals["user_messages"])
        ),
        "clarification_requests": sum(session["clarification_requests"] for session in sessions),
        "aborted_turn_rate": safe_round(totals["aborted_turns"] / max(1, totals["turns"])),
        "tool_calls_per_turn": safe_round(totals["tool_calls"] / max(1, totals["turns"])),
        "multi_agent_sessions": sum(1 for session in sessions if session["subagents"] > 0),
        "long_running_sessions": sum(1 for session in sessions if session["duration_ms"] >= 30 * 60 * 1000),
        "quick_check_sessions": sum(1 for session in sessions if session["session_type"] == "quick_check"),
        "median_assistant_latency_seconds": safe_round(statistics.median(assistant_latencies)) if assistant_latencies else 0,
        "median_user_response_seconds": safe_round(statistics.median(user_responses)) if user_responses else 0,
        **concurrency,
    }

    failure_tools = Counter()
    for session in sessions:
        failure_tools.update(session["failure_tools"])
    friction_signals = [
        {
            "signal": "tool_failures",
            "count": totals["tool_failures"],
            "affected_sessions": sum(1 for session in sessions if session["tool_failures"] > 0),
            "top_tools": [name for name, _ in failure_tools.most_common(5)],
        },
        {
            "signal": "aborted_turns",
            "count": totals["aborted_turns"],
            "affected_sessions": sum(1 for session in sessions if session["aborted_turns"] > 0),
        },
        {
            "signal": "repeated_retries_after_failure",
            "count": totals["unchanged_retries"],
            "affected_sessions": sum(1 for session in sessions if session["unchanged_retries"] > 0),
        },
        {
            "signal": "retries_after_state_change",
            "count": totals["state_change_retries"],
            "affected_sessions": sum(1 for session in sessions if session["state_change_retries"] > 0),
        },
        {
            "signal": "polling_retries",
            "count": totals["polling_retries"],
            "affected_sessions": sum(1 for session in sessions if session["polling_retries"] > 0),
        },
        {
            "signal": "permission_blocks",
            "count": totals["permission_blocks"],
            "affected_sessions": sum(1 for session in sessions if session["permission_blocks"] > 0),
        },
        {
            "signal": "failed_patches",
            "count": totals["failed_patches"],
            "affected_sessions": sum(1 for session in sessions if session["failed_patches"] > 0),
        },
    ]
    friction_signals.extend(
        [
            {
                "signal": "llm_retries",
                "count": totals["llm_retries"],
                "affected_sessions": sum(1 for session in sessions if session["llm_retries"] > 0),
            },
            {
                "signal": "denied_approvals",
                "count": totals["denied_approvals"],
                "affected_sessions": sum(1 for session in sessions if session["denied_approvals"] > 0),
            },
        ]
    )
    friction_signals = [item for item in friction_signals if item["count"] > 0]

    session_summaries = [session_public_view(session, config) for session in sessions]
    public_by_rollout = {session["rollout_id"]: public for session, public in zip(sessions, session_summaries)}
    task_families = build_task_families(sessions, public_by_rollout, config)
    coverage["heuristic_role_rollouts"] = sum(
        1 for session in sessions if session["classification_basis"] == "heuristic"
    )
    coverage["unknown_system_rollouts"] = sum(
        1 for session in sessions if session["role"] == "unknown_system_rollout"
    )
    coverage["task_families_without_root"] = sum(
        1 for family in task_families if family["root_rollout_id"] is None
    )
    role_metrics = []
    all_token_total = max(1, total_tokens["total_tokens"])
    for role in ROLE_NAMES:
        role_sessions = [session for session in sessions if session["role"] == role]
        if not role_sessions:
            continue
        role_token_totals = aggregate_tokens(role_sessions)
        role_metrics.append(
            {
                "role": role,
                "rollouts": len(role_sessions),
                "task_families": len({session["family_id"] for session in role_sessions}),
                "tokens": role_token_totals,
                "total_token_share": safe_round(role_token_totals["total_tokens"] / all_token_total, 4),
                "tool_calls": sum(session["tool_calls"] for session in role_sessions),
                "structured_failures": sum(session["tool_failures"] for session in role_sessions),
            }
        )
    platform_metrics = []
    for platform in sorted({session["platform"] for session in sessions}):
        platform_sessions = [session for session in sessions if session["platform"] == platform]
        platform_tokens = aggregate_tokens(platform_sessions)
        platform_metrics.append(
            {
                "platform": platform,
                "rollouts": len(platform_sessions),
                "task_families": len({session["family_id"] for session in platform_sessions}),
                "tokens": platform_tokens,
                "total_token_share": safe_round(platform_tokens["total_tokens"] / all_token_total, 4),
                "tool_calls": sum(session["tool_calls"] for session in platform_sessions),
                "structured_failures": sum(session["tool_failures"] for session in platform_sessions),
            }
        )
    workflow_candidates = sorted(session_summaries, key=lambda item: item["complexity_score"], reverse=True)[:5]
    area_map: dict[str, list[dict[str, Any]]] = defaultdict(list)
    type_counter: Counter[str] = Counter()
    tool_counter: Counter[str] = Counter()
    extension_counter: Counter[str] = Counter()
    skill_counter: Counter[str] = Counter()
    hour_counter: Counter[int] = Counter()
    weekday_counter: Counter[int] = Counter()
    skill_usage_counter: Counter[str] = Counter()
    plugin_usage_counter: Counter[str] = Counter()
    for session, public in zip(sessions, session_summaries):
        area_map[public["work_area"]].append(public)
        type_counter[public["session_type"]] += 1
        tool_counter.update(session["tool_counts"])
        extension_counter.update(session["file_extensions"])
        skill_counter.update(session["skill_mentions"])
        skill_usage_counter.update(session["skill_counts"])
        plugin_usage_counter.update(session["mcp_server_counts"])
        hour_counter[public["start_hour_local"]] += 1
        weekday_counter[public["weekday"]] += 1
    work_areas = []
    for name, rows in area_map.items():
        examples: list[str] = []
        for row in sorted(rows, key=lambda item: item["complexity_score"], reverse=True):
            title = row["title"]
            if title not in {"未提供可用标题", "内容已省略"} and title not in examples:
                examples.append(title)
            if len(examples) >= 3:
                break
        work_areas.append(
            {
                "area": name,
                "sessions": len(rows),
                "turns": sum(row["turns"] for row in rows),
                "active_hours": safe_round(sum(row["active_minutes"] for row in rows) / 60),
                "tool_calls": sum(row["tool_calls"] for row in rows),
                "examples": examples,
            }
        )
    work_areas.sort(key=lambda item: (item["sessions"], item["tool_calls"]), reverse=True)
    usage_profile = {
        "session_types": [{"type": name, "count": count} for name, count in type_counter.most_common()],
        "top_tools": [{"tool": name, "count": count} for name, count in tool_counter.most_common(12)],
        "file_types": [{"extension": name, "count": count} for name, count in extension_counter.most_common(12)],
        "skill_mentions": [{"skill": name, "count": count} for name, count in skill_counter.most_common(12)],
        "skill_usage": [{"skill": name, "count": count} for name, count in skill_usage_counter.most_common(10)],
        "plugin_usage": [{"name": name, "count": count} for name, count in plugin_usage_counter.most_common(10)],
        "hours_local": [{"hour": hour, "count": hour_counter.get(hour, 0)} for hour in range(24)],
        "weekdays": [{"weekday": day, "count": weekday_counter.get(day, 0)} for day in range(7)],
    }
    recommendations = build_recommendations(totals, interaction_metrics, coverage, projects, config.locale)
    narrative = build_insight_narrative(
        sessions,
        session_summaries,
        totals,
        coverage,
        projects,
        interaction_metrics,
        recommendations,
        config.locale,
    )
    warnings = []
    def warning(key: str, **params: Any) -> None:
        warnings.append(t(config.locale, f"warning.{key}", **params))
    if not paths and snapshots is None:
        warning("empty_home")
    generation = coverage.get("generation_diagnostics") or {}
    if generation.get("migration_required"):
        warning("migration_required")
    if generation.get("newer_generation"):
        warning(
            "newer_generation",
            count=generation["newer_generation"],
            version=DSH_SESSION_FORMAT_VERSION,
        )
    if generation.get("encoding_mismatch"):
        warning("encoding_mismatch", count=generation["encoding_mismatch"])
    if generation.get("legacy_flat_artifacts"):
        warning("legacy_flat", count=generation["legacy_flat_artifacts"])
    if 0 < len(sessions) < 5:
        warning("few_sessions")
    if coverage["malformed_lines"] or coverage["unknown_record_types"] or coverage["unreadable_files"]:
        warning("malformed")
    if coverage.get("resource_limited_files"):
        warning("resource_limited", count=coverage["resource_limited_files"])
    if coverage["partial_sessions"]:
        warning("partial_sessions", count=coverage["partial_sessions"])
    shadowed = sum(session.get("semantic_shadowed_messages", 0) for session in sessions)
    if shadowed:
        warning("shadowed", count=shadowed)
    attempts = totals.get("assistant_attempts", 0)
    if attempts:
        covered = sum(session.get("assistant_attempts_with_usage", 0) for session in sessions)
        if covered < attempts:
            warning("attempts", attempts=attempts, covered=covered)
    if coverage["heuristic_role_rollouts"] or coverage["unknown_system_rollouts"]:
        warning("heuristic_roles")
    if coverage["deterministic_cache"].get("write_errors"):
        warning("cache_write")

    report = {
        "schema": SCHEMA_ID,
        "schema_version": SCHEMA_VERSION,
        "analyzer_version": ANALYZER_VERSION,
        "product": "dsh-session-insights",
        "runtime": "dsh",
        "generated_at": (config.generated_at or config.until).isoformat().replace("+00:00", "Z"),
        "scope": {
            "runtime": "dsh",
            "project": project_label(config.project) if config.project else None,
            "privacy_mode": "metrics_only" if config.metrics_only or config.privacy_mode == "metrics" else ("redacted_sample" if config.privacy_mode == "redacted" else "local_content"),
            "analysis_privacy_mode": analysis_privacy(config),
            "analysis_depth": config.analysis_depth,
            "locale": config.locale,
            "report_timezone": config.report_timezone or resolve_report_timezone(None),
            "max_excerpts": 0 if config.metrics_only or config.privacy_mode == "metrics" else config.max_excerpts,
        },
        "coverage": coverage,
        "totals": totals,
        "measurement_contract": {
            "tokens": (
                "DSH usage is deduplicated per (turn,step); usage.inputTokens maps to "
                "uncached_input_tokens and cacheReadTokens/cacheWriteTokens are summed per step; "
                "outputTokens already includes reasoningTokens as a subdivision and total is "
                "uncached+cacheRead+cacheWrite+output; not billing or quota"
            ),
            "cached_input_tokens": "measured but not equivalent to free or ordinary input",
            "attempts": (
                "assistant/attempt events record settlements that committed no visible reply; "
                "they are counted as attempts and never materialized as assistant messages. "
                "Attempts with usage samples are counted. Sample usage is excluded from token totals; missing usage is not estimated"
            ),
            "injected_context": (
                "user/message carries both direct human prompts and synthetic injected context; "
                "only source.kind == 'user' counts as user work, and system/message is never captured as evidence"
            ),
            "timing": "wall time measured where timestamps exist; active/tool/wait/reviewer fields are proxies unless noted",
            "causality": "savings and recommendations require measured, proxy, or inferred labels",
            "failure_rule_version": FAILURE_RULE_VERSION,
            "patches": "not_applicable",
        },
        "task_family_totals": {
            "task_families": len(task_families),
            "rollouts": len(sessions),
            "root_tasks": sum(1 for session in sessions if session["role"] == "root_task"),
            "verified_completed": sum(1 for family in task_families if family["completion"]["verified_completed"] == "yes"),
            "accepted": sum(1 for family in task_families if family["completion"]["accepted"] == "yes"),
        },
        "role_metrics": role_metrics,
        "platform_metrics": platform_metrics,
        "projects": projects,
        "work_areas": work_areas,
        "usage_profile": usage_profile,
        "interaction_metrics": interaction_metrics,
        "friction_signals": friction_signals,
        "narrative": narrative,
        "recommendations": recommendations,
        "visualization_capabilities": {
            "time_comparison": "selected_range_halves",
            "work_area_drilldown": True,
            "recommendation_tracking": "browser_local_storage",
        },
        "workflow_candidates": workflow_candidates,
        "rollout_summaries": session_summaries,
        "task_families": task_families,
        "session_summaries": session_summaries,
        "excerpts": select_excerpts(sessions, config),
        "warnings": warnings,
    }
    providers, provider_models = build_provider_stats(sessions, config)
    report["providers"] = providers
    report["provider_models"] = provider_models
    if include_internal_sessions:
        return report, sessions
    return report


def render_markdown(report: dict[str, Any]) -> str:
    locale = str(report.get("scope", {}).get("locale", "zh-CN"))
    if locale not in SUPPORTED_LOCALES:
        locale = "zh-CN"
    labels = MARKDOWN_LABELS[locale]
    number = russian_number if locale == "ru" else lambda value: value
    coverage = report["coverage"]
    totals = report["totals"]
    metrics = report["interaction_metrics"]
    lines = [
        f"# {labels['title']}", "",
        labels["range"].format(since=coverage["since"], until=coverage["until"]),
        labels["mode"].format(mode=labels["privacy"].get(report["scope"]["privacy_mode"], report["scope"]["privacy_mode"])),
        labels["analyzer"].format(version=report["analyzer_version"], schema=report["schema_version"]),
        labels["token_note"],
        "", f"## {labels['glance']}", "",
    ]
    lines.extend(
        labels["glance_item"].format(label=item["label"], text=item["text"])
        for item in report.get("narrative", {}).get("glance", [])
    )
    lines.extend([
        "", f"## {labels['coverage']}", "",
        labels["files"].format(n=coverage["files_scanned"]),
        labels["rollouts"].format(n=coverage["sessions_analyzed"]),
        labels["families"].format(n=report["task_family_totals"]["task_families"]),
        labels["skipped_window"].format(n=coverage["skipped_outside_window"]),
        labels["skipped_project"].format(n=coverage["skipped_project"]),
        labels["malformed"].format(n=coverage["malformed_lines"]),
        labels["partial"].format(n=coverage["partial_sessions"]),
        "", f"## {labels['overview']}", "",
        labels["rollout"].format(n=totals["sessions"]),
        labels["turns"].format(n=totals["turns"]),
        labels["active_hours"].format(n=number(totals["active_hours"])),
        labels["tool_calls"].format(
            n=totals["tool_calls"], failures=totals["structured_failures"],
            text=totals["text_error_signals"], nonzero=totals["diagnostic_nonzero"],
        ),
        labels["tokens"].format(
            input=totals["tokens"]["input_tokens"], cached=totals["tokens"]["cached_input_tokens"],
            uncached=totals["tokens"]["uncached_input_tokens"], output=totals["tokens"]["output_tokens"],
            total=totals["tokens"]["total_tokens"],
        ),
        labels["verified"].format(
            verified=report["task_family_totals"]["verified_completed"],
            accepted=report["task_family_totals"]["accepted"],
        ),
        labels["patches"].format(patches=totals["patches"], failed=totals["failed_patches"]),
        labels["subagents"].format(n=totals["subagents"]),
        "", f"## {labels['work_areas']}", "",
    ])
    if report.get("work_areas"):
        for area in report["work_areas"]:
            lines.append(
                labels["area_line"].format(
                    area=labels["areas"].get(area["area"], area["area"]),
                    sessions=area["sessions"], turns=area["turns"],
                    hours=number(area["active_hours"]), tools=area["tool_calls"],
                )
            )
            if area.get("examples"):
                lines.append(
                    labels["examples"].format(examples=labels["examples_sep"].join(area["examples"][:3]))
                )
    else:
        lines.append(labels["no_areas"])
    lines.extend([
        "", f"## {labels['usage']}", "",
        labels["avg_turns"].format(n=number(metrics["average_turns_per_session"])),
        labels["median_prompt"].format(n=metrics["median_prompt_chars"]),
        labels["corrections"].format(n=metrics["correction_like_messages"]),
        labels["clarifications"].format(n=metrics["clarification_requests"]),
        labels["multi_agent"].format(n=metrics["multi_agent_sessions"]),
        labels["quick_check"].format(n=metrics["quick_check_sessions"]),
        labels["median_latency"].format(n=number(metrics["median_assistant_latency_seconds"])),
        labels["max_concurrent"].format(n=metrics["max_concurrent"]),
        "", f"### {labels['session_types']}", "",
    ])
    lines.extend(
        labels["session_type_line"].format(
            type=labels["types"].get(item["type"], item["type"]), n=item["count"]
        )
        for item in report.get("usage_profile", {}).get("session_types", [])
    )
    lines.extend(["", f"## {labels['roles']}", ""])
    for role in report.get("role_metrics", []):
        lines.append(
            labels["role_line"].format(
                role=labels["roles_map"].get(role["role"], role["role"]),
                rollouts=role["rollouts"], families=role["task_families"],
                share=f"{number(round(role['total_token_share'] * 100, 1))}%",
            )
        )
    lines.extend(["", f"## {labels['strengths']}", ""])
    wins = report.get("narrative", {}).get("wins", [])
    lines.extend(
        labels["win_line"].format(title=win["title"], description=win["description"], evidence=win["evidence"])
        for win in wins
    )
    if not wins:
        lines.append(labels["no_wins"])
    lines.extend(["", f"## {labels['friction']}", ""])
    if report["friction_signals"]:
        for signal in report["friction_signals"]:
            lines.append(
                labels["signal_line"].format(
                    signal=labels["signals"].get(signal["signal"], signal["signal"]),
                    count=signal["count"], sessions=signal["affected_sessions"],
                )
            )
    else:
        lines.append(labels["no_friction"])
    lines.extend(["", f"## {labels['recommendations']}", ""])
    if report.get("recommendations"):
        for item in report["recommendations"]:
            lines.extend([
                f"### {item['title']}", "",
                labels["rec_feature"].format(feature=item["feature"]),
                labels["rec_why"].format(why=item["why"]),
                labels["rec_evidence"].format(evidence=item["evidence"]),
                labels["rec_action"].format(action=item["action"]),
                labels["rec_prompt"].format(prompt=item["copy_prompt"]),
            ])
    else:
        lines.append(labels["no_recs"])
    lines.extend(["", f"## {labels['horizon']}", ""])
    lines.extend(
        labels["horizon_line"].format(
            title=item["title"], possible=item["possible"], starting_point=item["starting_point"]
        )
        for item in report.get("narrative", {}).get("horizon", [])
    )
    lines.extend(["", f"## {labels['workflows']}", ""])
    if report["workflow_candidates"]:
        for workflow in report["workflow_candidates"]:
            lines.append(
                labels["workflow_line"].format(
                    title=workflow["title"], project=workflow["project"], date=workflow["date"],
                    complexity=workflow["complexity_score"], turns=workflow["turns"], tools=workflow["tool_calls"],
                )
            )
    else:
        lines.append(labels["no_workflows"])
    if report["excerpts"]:
        evidence_key = "evidence_local" if report["scope"]["privacy_mode"] == "local_content" else "evidence_redacted"
        lines.extend(["", f"## {labels[evidence_key]}", ""])
        for excerpt in report["excerpts"]:
            lines.append(
                labels["excerpt_line"].format(
                    kind=labels["kinds"].get(excerpt["kind"], excerpt["kind"]),
                    project=excerpt["project"], date=excerpt["date"], text=excerpt["text"],
                )
            )
    if report["warnings"]:
        lines.extend(["", f"## {labels['notes']}", ""])
        lines.extend(f"- {warning}" for warning in report["warnings"])
    return "\n".join(lines) + "\n"

def render_html(report: dict[str, Any]) -> str:
    template = importlib.resources.files("dsh_session_insights.assets").joinpath("dashboard.html").read_text(encoding="utf-8")
    locale = str(report.get("scope", {}).get("locale", "zh-CN"))
    if locale not in SUPPORTED_LOCALES:
        locale = "zh-CN"
    template = template.replace('<html lang="zh-CN">', f'<html lang="{locale}">')
    safe_json = json.dumps(report, ensure_ascii=False, separators=(",", ":"))
    safe_json = safe_json.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    return template.replace("__DSH_SESSION_INSIGHTS_DATA__", safe_json)


def default_html_output(config: AnalysisConfig) -> Path:
    generated_at = config.generated_at or datetime.now(timezone.utc)
    stamp = generated_at.astimezone(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return session_source_root(config) / "insights" / "reports" / f"dsh-session-insights-{stamp}.html"


def resolve_config(args: argparse.Namespace) -> AnalysisConfig:
    now = parse_datetime(args.now) if args.now else datetime.now(timezone.utc)
    until = parse_datetime(args.until, end_of_day=True) if args.until else now
    if args.since:
        since = parse_datetime(args.since)
    else:
        days = 30 if args.days is None else args.days
        if days <= 0:
            raise ValueError("--days must be positive")
        since = until - timedelta(days=days)
    if since > until:
        raise ValueError("analysis start must not be after the end")
    if args.max_excerpts < 0:
        raise ValueError("--max-excerpts must not be negative")
    project = canonical_project_input(args.project) if args.project else None
    dsh_home = args.dsh_home or Path(os.environ.get("DSH_HOME", Path.home() / ".dsh"))
    privacy_mode = "metrics" if args.metrics_only else args.privacy
    analysis_privacy_mode = "metrics" if privacy_mode == "metrics" else (args.analysis_privacy or privacy_mode)
    return AnalysisConfig(
        dsh_home=dsh_home.expanduser(),
        since=since,
        until=until,
        project=project,
        privacy_mode=privacy_mode,
        metrics_only=privacy_mode == "metrics",
        max_excerpts=args.max_excerpts,
        generated_at=now,
        analysis_privacy_mode=analysis_privacy_mode,
        analysis_depth=args.analysis_depth,
        deterministic_cache=not args.no_deterministic_cache,
        refresh_deterministic_cache=args.refresh_deterministic_cache,
        locale=args.locale,
        report_timezone=resolve_report_timezone(args.report_timezone),
    )


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsh-home", type=Path, help="DSH state root; defaults to DSH_HOME or ~/.dsh")
    window = parser.add_mutually_exclusive_group()
    window.add_argument("--days", type=int, help="rolling window in days; defaults to 30 unless --since is used")
    window.add_argument("--since", help="inclusive ISO date or timestamp")
    parser.add_argument("--until", help="inclusive ISO date or timestamp; defaults to now")
    parser.add_argument("--project", help="include sessions whose cwd is this path or a descendant")
    parser.add_argument(
        "--privacy",
        choices=("local", "redacted", "metrics"),
        default="redacted",
        help="content mode: redacted anonymizes paths and identity; local keeps useful local text while scrubbing credentials; metrics omits excerpts",
    )
    parser.add_argument("--metrics-only", action="store_true", help="deprecated alias for --privacy metrics")
    parser.add_argument(
        "--analysis-privacy",
        choices=("local", "redacted", "metrics"),
        help="semantic input privacy; defaults to --privacy and is forced to metrics when report privacy is metrics",
    )
    parser.add_argument(
        "--analysis-depth", choices=("conversation", "evidence"), default="evidence",
        help="evidence adds bounded sanitized verification/state-change/failure tool facts to conversation text",
    )
    parser.add_argument("--refresh-deterministic-cache", action="store_true", help="reparse every source file and replace deterministic cache entries")
    parser.add_argument("--no-deterministic-cache", action="store_true", help="disable deterministic per-source-file parse cache")
    parser.add_argument("--max-excerpts", type=int, default=80, help="maximum local or redacted excerpts (default: 80)")
    parser.add_argument("--locale", choices=SUPPORTED_LOCALES, default="zh-CN", help="report language")
    parser.add_argument("--report-timezone", help="IANA zone (Asia/Shanghai) or fixed offset (UTC+08:00) for date/hour/weekday projections; defaults to the host local zone captured at startup")
    parser.add_argument("--format", choices=("json", "markdown", "html"), default="json")
    parser.add_argument("--output", type=Path, help="write output to a file instead of stdout")
    parser.add_argument("--open", action="store_true", help="open an HTML report in the default browser")
    parser.add_argument("--now", help=argparse.SUPPRESS)
    return parser


def main(argv: list[str] | None = None) -> int:
    from .output_safety import configure_cli_text_streams

    configure_cli_text_streams()
    parser = make_parser()
    args = parser.parse_args(argv)
    try:
        config = resolve_config(args)
        report = build_report(config)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if args.open and args.format != "html":
        parser.error("--open requires --format html")
    if args.format == "markdown":
        rendered = render_markdown(report)
    elif args.format == "html":
        rendered = render_html(report)
    else:
        rendered = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    output = args.output.expanduser() if args.output else None
    if args.format == "html" and args.open and output is None:
        output = default_html_output(config)
    if output:
        from .output_safety import (
            UnsafeOutputError,
            atomic_write_text,
            html_companion_path,
            prepare_output_targets,
        )

        sessions_root = session_source_root(config) / "sessions"
        companion = html_companion_path(output) if args.format == "html" else None
        targets = [output] + ([companion] if companion is not None else [])
        try:
            checked = prepare_output_targets(targets, sessions_root)
        except UnsafeOutputError as exc:
            parser.error(str(exc))
        try:
            atomic_write_text(checked[0], rendered)
            print(checked[0])
            if companion is not None:
                companion_json = (
                    json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
                )
                atomic_write_text(checked[1], companion_json)
                print(checked[1])
        except UnsafeOutputError as exc:
            parser.error(str(exc))
        if args.open and not webbrowser.open_new_tab(checked[0].resolve().as_uri()):
            print(f"warning: browser did not report a successful open; report remains at {checked[0]}", file=sys.stderr)
    else:
        sys.stdout.write(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
