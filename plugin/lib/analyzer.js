import { validateV4 } from './v4.js'
// Native snapshot analysis. No subprocesses, provider calls, or source-log reads.
import { isDeepStrictEqual } from 'node:util'
import { createHash } from 'node:crypto'
import rules from './rules.js'
import { t } from './messages.js'
export const hash = (value) =>
  createHash('sha256').update(String(value)).digest('hex')
export const round = (n, digits = 2) => Number(n.toFixed(digits))
const object = (value) =>
  value !== null && typeof value === 'object' && !Array.isArray(value)
const regex = (name, global = false) =>
  new RegExp(rules[name].source, rules[name].flags + (global ? 'g' : ''))
const test = (name, text) => regex(name).test(text)
const count = (map, key, n = 1) => map.set(key, (map.get(key) || 0) + n)
const ranked = (map) => [...map].sort((a, b) => b[1] - a[1])
const dict = (map) => Object.fromEntries(map)
const sum = (rows, key) =>
  rows.reduce((n, row) => n + (Number(row[key]) || 0), 0)
const median = values => {
  if (!values.length) return 0
  const sorted = [...values].sort((a,b)=>a-b), mid = Math.floor(sorted.length/2)
  return sorted.length % 2 ? sorted[mid] : (sorted[mid-1]+sorted[mid])/2
}
function percentile(values, p) {
  if (!values.length) return 0
  const sorted = [...values].sort((a,b)=>a-b)
  return sorted[Math.max(0,Math.min(sorted.length-1,Math.ceil(p*sorted.length)-1))]
}
const canonical = (value) =>
  JSON.stringify(value, function (key, item) {
    return object(item)
      ? Object.fromEntries(
          Object.keys(item)
            .sort()
            .map((k) => [k, item[k]]),
        )
      : item
  })
const charCount = (value) => [...value].length
const truncate = (value, n) =>
  charCount(value) > n
    ? [...value]
        .slice(0, n - 1)
        .join('')
        .trimEnd() + '…'
    : value
export function cleanContext(value) {
  return String(value || '')
    .replace(regex('SENSITIVE_BLOCK_RE', true), '')
    .replace(
      /<(skill_content|system-reminder|available_skills)\b[^>]*>(?:[\s\S]*?<\/\1>|[\s\S]*$)/gi,
      '',
    )
    .trim()
}
export function sanitize(text, privacy = 'redacted', limit = 600) {
  if (privacy === 'metrics') return ''
  let v = cleanContext(text).replace(
    regex('FENCED_CODE_RE', true),
    ' [code omitted] ',
  )
  v = v.replace(/https?:\/\/[^\s<>"']+/g, (raw) => {
    try {
      const url = new URL(raw)
      url.search = ''
      url.hash = ''
      url.username = ''
      url.password = ''
      return url.toString()
    } catch {
      return '<url>'
    }
  })
  for (const [key, replacement] of [
    ['BEARER_RE', 'Bearer <redacted>'],
    ['NAMED_SECRET_RE', '$1=<redacted>'],
    ['KNOWN_SECRET_RE', '<redacted-secret>'],
  ])
    v = v.replace(regex(key, true), replacement)
  if (privacy === 'redacted')
    for (const [key, replacement] of [
      ['EMAIL_RE', '<redacted-email>'],
      ['UUID_RE', '<id>'],
      ['HOME_UNIX_RE', '~'],
      ['HOME_WINDOWS_RE', '~'],
      ['ABS_UNIX_PATH_RE', '<path>'],
      ['ABS_WINDOWS_PATH_RE', '<path>'],
    ])
      v = v.replace(regex(key, true), replacement)
  v = v
    .replace(regex('LONG_TOKEN_RE', true), '<redacted-token>')
    .replace(/\s+/g, ' ')
    .trim()
  return truncate(v, limit)
}
// Recorded category strings are not trusted enums. Preserve standard vocabulary
// in metrics and pseudonymize extensions; use the same mapping for rows and keys.
const CATEGORY_VOCABULARY = {
  kind: ['bash', 'pwsh', 'pty-send', 'workflow', 'subagent'],
  phase: ['provisioning', 'active', 'failed', 'unknown'],
  status: ['pending', 'in_progress', 'completed', 'deleted', 'unknown'],
  effort: ['none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'ultra'],
  mode: ['one-shot', 'continuable'],
  // Documented `user/message.data.source.kind` values; anything else is an
  // extension source and is projected like every other free category string.
  source: [
    'user',
    'subagent-settled',
    'tool-jobs',
    'agent-message',
    'goal',
    'agent-instructions',
    'skill-catalog',
    'subagent-report',
    'session-log-deepseek',
  ],
}
function publicCategory(value, opts, category) {
  if (typeof value !== 'string') return null
  if (opts.privacy === 'metrics')
    return CATEGORY_VOCABULARY[category]?.includes(value) ? value : `${category}-${hash(value).slice(0, 12)}`
  if (opts.privacy === 'redacted' && /(^|[\s:=])(?:\/|[A-Za-z]:[\\/]|\\\\)/.test(value))
    return `${category}-${hash(value).slice(0, 12)}`
  return sanitize(value, opts.privacy, 100) || 'unknown'
}
function publicCounts(values, opts, category) {
  const result = new Map()
  for (const [key, value] of values) count(result, publicCategory(key, opts, category), value)
  return dict(result)
}
function publicDescriptor(value, opts) {
  if (value === null) return null
  return {
    version: Number.isSafeInteger(value.version) ? value.version : null,
    mode: publicCategory(value.mode, opts, 'mode'),
    provider: publicCategory(value.provider, opts, 'provider'),
    agent_provider: publicCategory(value.agent_provider, opts, 'provider'),
    agent_model: publicCategory(value.agent_model, opts, 'model'),
  }
}
export function secretErrors(value, privacy) {
  const errors = []
  // Check strings separately: JSON backslash escaping must not hide Windows paths.
  // The checked categories mirror what input sanitize removes, so a validated
  // output can never be wider than the evidence the model was shown.
  const visit = (item) => {
    if (typeof item === 'string') {
      for (const key of [
        'BEARER_RE',
        'NAMED_SECRET_RE',
        'KNOWN_SECRET_RE',
        'LONG_TOKEN_RE',
      ])
        if (test(key, item)) errors.push('output contains a secret signal')
      if (test('URL_USERINFO_RE', item) || test('URL_QUERY_RE', item))
        errors.push('output contains a URL with credentials or query')
      if (privacy === 'redacted') {
        if (test('EMAIL_RE', item))
          errors.push('redacted output contains an email address')
        if (test('UUID_RE', item))
          errors.push('redacted output contains an identifier')
        if (test('ABS_UNIX_PATH_RE', item) || test('ABS_WINDOWS_PATH_RE', item))
          errors.push('redacted output contains an absolute path')
      }
    } else if (Array.isArray(item)) item.forEach(visit)
    else if (object(item))
      for (const [k, v] of Object.entries(item)) {
        visit(k)
        visit(v)
      }
  }
  visit(value)
  return [...new Set(errors)]
}
export function outputText(value) {
  const parts = []
  const visit = (item, key = null) => {
    if (object(item)) {
      if (['image', 'audio', 'input_image', 'input_audio'].includes(item.type))
        return
      for (const [k, v] of Object.entries(item))
        if (
          ![
            'data',
            'image_url',
            'audio_url',
            'authorization',
            'token',
            'credential',
          ].includes(k.toLowerCase())
        )
          visit(v, k.toLowerCase())
    } else if (Array.isArray(item)) item.forEach((v) => visit(v, key))
    else if (
      typeof item === 'string' &&
      [null, 'text', 'message', 'output', 'content'].includes(key) &&
      !item.startsWith('data:')
    )
      parts.push(item)
  }
  visit(value)
  return parts.join('\n')
}
function scalars(value) {
  if (Array.isArray(value)) return value.flatMap(scalars)
  if (object(value))
    return Object.entries(value).flatMap(([key, v]) =>
      v !== null && typeof v === 'object'
        ? scalars(v)
        : [[key.toLowerCase(), v]],
    )
  return [[null, value]]
}
export function analyzeTool(value, call = {}) {
  let outcome = 'unknown',
    exit = null
  for (const [key, v] of scalars(value)) {
    if (
      ['exit_code', 'exitcode', 'returncode'].includes(key) &&
      v !== null &&
      v !== '' &&
      Number.isFinite(Number(v))
    ) {
      exit = Math.trunc(Number(v))
      outcome = exit ? 'failure' : 'success'
      if (exit) break
    } else if (['success', 'ok'].includes(key)) {
      if (v === false) {
        outcome = 'failure'
        break
      }
      if (v === true) outcome = 'success'
    } else if (['is_error', 'iserror'].includes(key)) {
      if (v === true) {
        outcome = 'failure'
        break
      }
      if (v === false) outcome = 'success'
    } else if (key === 'status') {
      if (
        ['failed', 'failure', 'error', 'denied'].includes(
          String(v).toLowerCase(),
        )
      ) {
        outcome = 'failure'
        break
      }
      if (
        [
          'completed',
          'complete',
          'success',
          'succeeded',
          'ok',
          'passed',
        ].includes(String(v).toLowerCase())
      )
        outcome = 'success'
    }
  }
  const text = outputText(value)
  // A successful handoff says nothing about the command's eventual exit status.
  const movedToBackground = (call.tool === 'bash' || call.tool === 'pwsh') &&
    outcome !== 'failure' && exit === null && test('SHELL_HANDOFF_RE', text)
  if (movedToBackground) outcome = 'unknown'
  const lines = movedToBackground ? [] : text.split(/\r?\n/).map(s => s.trim()).filter(Boolean)
  const codes = lines.flatMap((line) => {
    const m = line.match(regex('RUNTIME_EXIT_LINE_RE'))
    return m ? [Number(m[1])] : []
  })
  // Explicit failures dominate success-looking text in a tool's output.
  if (outcome === 'unknown') {
    if (codes.length) {
      exit = codes.find((v) => v !== 0) ?? codes.at(-1)
      outcome = exit ? 'failure' : 'success'
    } else if (lines.some((l) => test('RUNTIME_FAILURE_LINE_RE', l)))
      outcome = 'failure'
    else if (lines.some((l) => test('RUNTIME_SUCCESS_LINE_RE', l)))
      outcome = 'success'
  }
  const diagnostic = outcome === 'failure' && !!call.diagnostic
  const failure = outcome === 'failure' && !diagnostic
  let textCause = null
  if (outcome !== 'failure' && !call.content_dump)
    for (const line of lines) {
      const rule = rules.TEXT_ERROR_RULES.find(([, r]) =>
        new RegExp(r.source, r.flags).test(line),
      )
      if (rule) {
        textCause = rule[0]
        break
      }
    }
  const cause =
    failure || textCause
      ? rules.FAILURE_CAUSE_RULES.find(([, r]) =>
          new RegExp(r.source, r.flags).test(text),
        )?.[0] ||
        textCause ||
        'other'
      : null
  let wall = 0
  for (const line of lines) {
    const m = line.match(regex('WALL_TIME_LINE_RE'))
    if (m) wall = Math.max(wall, Number(m[1]))
  }
  for (const [k, v] of scalars(value))
    if (
      ['wall_time_seconds', 'elapsed_seconds', 'duration_seconds'].includes(
        k,
      ) &&
      Number.isFinite(Number(v))
    )
      wall = Math.max(wall, Number(v))
  return {
    outcome,
    exit_code: exit,
    moved_to_background: movedToBackground,
    structured_failure: failure,
    diagnostic_nonzero: diagnostic,
    text_error_signal: !!textCause,
    cause,
    wall_seconds: wall,
    confidence: failure || diagnostic ? 'high' : textCause ? 'medium' : 'none',
  }
}
const zeroTokens = () =>
  Object.fromEntries(
    [...rules.TOKEN_KEYS, 'uncached_input_tokens', 'cache_write_tokens'].map(
      (k) => [k, 0],
    ),
  )
function tokensFor(usage) {
  const tokens = zeroTokens()
  for (const { value } of usage.values())
    for (const [source, target] of [
      ['inputTokens', 'uncached_input_tokens'],
      ['cacheReadTokens', 'cached_input_tokens'],
      ['cacheWriteTokens', 'cache_write_tokens'],
      ['outputTokens', 'output_tokens'],
      ['reasoningTokens', 'reasoning_output_tokens'],
    ])
      if (
        typeof value[source] === 'number' &&
        Number.isFinite(value[source]) &&
        value[source] >= 0
      )
        tokens[target] += Math.trunc(value[source])
  tokens.input_tokens =
    tokens.uncached_input_tokens + tokens.cached_input_tokens
  tokens.total_tokens =
    tokens.input_tokens + tokens.output_tokens + tokens.cache_write_tokens
  return tokens
}
const aggregateTokens = (rows) =>
  Object.fromEntries(
    Object.keys(zeroTokens()).map((k) => [
      k,
      rows.reduce((n, s) => n + s.tokens[k], 0),
    ]),
  )
const counters = [
  'task_started',
  'task_complete',
  'duration_ms',
  'user_messages',
  'assistant_messages',
  'correction_messages',
  'clarification_requests',
  'tool_calls',
  'tool_failures',
  'text_error_signals',
  'diagnostic_nonzero',
  'permission_blocks',
  'patches',
  'failed_patches',
  'subagents',
  'web_searches',
  'web_fetches',
  'model_selections',
  'mcp_calls',
  'skill_calls',
  'aborted_turns',
  'git_commits',
  'unchanged_retries',
  'state_change_retries',
  'polling_retries',
  'tool_run_seconds',
  'wait_seconds',
  'verification_successes',
  'verification_failures',
  'accepted_evidence',
  'llm_retries',
  'llm_retries_performed',
  'denied_approvals',
  'system_messages',
  'injected_user_messages',
  'assistant_attempts',
  'assistant_attempts_with_usage',
  'compaction_events',
  'compaction_shadowed_events',
  'semantic_shadowed_messages',
  'inherited_event_count',
]
const maps = [
  'tool_counts',
  'failure_causes',
  'failure_tools',
  'verification_kinds',
  'skill_counts',
  'mcp_server_counts',
  'reasoning_efforts',
  'file_extensions',
  'skill_mentions',
  'injected_source_kinds',
  'provider_models',
  'calls',
  'last_failed_calls',
  'fingerprints',
  'approvals',
  'usage',
  'turn_starts',
]
const identifier = (id, opts, prefix) =>
  opts.privacy === 'local'
    ? sanitize(id, 'local', 300)
    : `${prefix}-${hash(id).slice(0, 12)}`
// Project and trajectory display are lexical, not filesystem interpretation.
// UNC share roots must never fall back to their raw anchor as a public label.
const cwdLabel = (cwd) => {
  const label = String(cwd).replace(/[\\/]+$/, '').split(/[\\/]/).at(-1) || 'unknown'
  const clean = sanitize(label) || 'unknown'
  return clean.startsWith('<redacted-') ? `project-${hash(label).slice(0, 8)}` : clean
}
// Selection continues to use the raw immutable header cwd and existing path keys.
const projectLabel = cwdLabel
// Stable anonymous project identity from the lexical path key. Case folding
// follows the path's own form (drives fold, POSIX stays sensitive), never the
// analyzing machine, and the hash never exposes the source path.
export const projectIdOf = (cwd) => 'project-' + hash(pathKey(String(cwd))).slice(0, 12)
const timestamp = (value) =>
  typeof value === 'number' &&
  Number.isFinite(value) &&
  Math.abs(value) < 8.64e15
    ? value
    : null
// Report-timezone calendar projection. The zone is captured or validated once
// at the entry and travels explicitly with the options — the Worker runs with
// an empty environment, so no process/locale setting can drift the projection.
const WEEKDAY_BY_NAME = {Sun: 6, Mon: 0, Tue: 1, Wed: 2, Thu: 3, Fri: 4, Sat: 5}
const zoneFormatters = new Map()
// Canonical fixed-offset form for this runtime: Python accepts UTC+HH:MM and
// Intl accepts +HH:MM; both names denote the same zone and are exchanged here
// so the two runtimes share one wire format.
const intlZone = (zone) => (/^UTC([+-]\d{2}:\d{2})$/.test(zone) ? zone.slice(3) : zone)
export function validateReportTimezone(zone) {
  const name = String(zone)
  new Intl.DateTimeFormat('en-US', { timeZone: intlZone(name) }) // throws RangeError when unsupported
  return name
}
export function hostReportTimezone() {
  return validateReportTimezone(
    new Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC',
  )
}
export function calendarInZone(epochMs, zone) {
  let formatter = zoneFormatters.get(zone)
  if (!formatter) {
    formatter = new Intl.DateTimeFormat('en-US', {
      timeZone: intlZone(zone),
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    })
    zoneFormatters.set(zone, formatter)
  }
  const parts = {}
  for (const part of formatter.formatToParts(new Date(epochMs)))
    parts[part.type] = part.value
  const hour = parts.hour === '24' ? 0 : Number(parts.hour)
  const date = `${parts.year}-${parts.month}-${parts.day}`
  // Weekday from the zone's own calendar date, not the host clock.
  const [y, m, d] = date.split('-').map(Number)
  const weekdayName = new Date(Date.UTC(y, m - 1, d))
    .toLocaleDateString('en-US', { weekday: 'short', timeZone: 'UTC' })
  return { date, hour, weekday: WEEKDAY_BY_NAME[weekdayName] }
}
const pathKey = (value) => {
  const path = String(value).replace(/\\/g, '/')
  // Dot segments collapse exactly as in normalizeProjectKey, so a cwd spelled
  // with '..' shares one project identity with its canonical spelling. A bare
  // root stays '/'; drive roots keep their trailing slash (c:/).
  const resolved = lexicallyResolvePath(path)
  const key = resolved.replace(/\/+$/, '') || '/'
  if (/^[A-Za-z]:\//.test(path))
    return (key + (/^[A-Za-z]:$/.test(key) ? '/' : '')).toLowerCase()
  return key
}
const finiteNumber = (value) => typeof value === 'number' && Number.isFinite(value)
const JOB_TERMINAL_STATUSES = new Set(['completed', 'failed', 'killed'])
const DELEGATION_TOOL_NAMES = new Set(['subagent', 'subagent_fork', 'workflow', 'spawn_teammate'])
const JOB_SETTLE_CAUSES = new Set(['producer', 'kill', 'teardown'])
// rc.1 tools pipeline settles a caller-cancelled call as a structured
// ABORTED / ABORTED_BEFORE_DISPATCH error result (TOOL_ABORTED and
// TOOL_ABORTED_BEFORE_DISPATCH in @deepseek-ai/dsh-tools; run_code caller
// cancellation moved from CODE_RUN_FAILED to ABORTED in rc.1). Cancellation
// is a settled outcome, never a success, never an execution failure and
// never an approval rejection. The body reaches quiescence before the
// outcome becomes ABORTED, so side effects remain possible and a cancelled
// result must not be reported as "not executed".
const CANCELLED_ERROR_CODES = new Set(['ABORTED', 'ABORTED_BEFORE_DISPATCH'])
// rc.2 records non-granting approval outcomes as structured ApprovalError
// codes (@deepseek-ai/dsh-tools error-codes.ts). APPROVAL_REJECTED is a human
// rejection: a permission boundary, like the rc.1 sandbox/auto-review denials.
// APPROVAL_CANCELLED (approval window cancelled without a caller cancellation)
// and APPROVAL_UNAVAILABLE (no approval service, Agent or channel) are NOT
// caller cancellations and NOT human rejections; they are counted as their own
// blocked outcomes and never overwrite structured failures with success text.
const APPROVAL_REJECTED_CODES = new Set(['APPROVAL_REJECTED'])
const APPROVAL_NON_GRANT_CODES = new Set(['APPROVAL_CANCELLED', 'APPROVAL_UNAVAILABLE'])
const PERMISSION_ERROR_CODES = new Set(['FS_SANDBOX_DENIED', 'AUTO_REVIEW_DENIED', ...APPROVAL_REJECTED_CODES])
function jobRegistration(d) {
  const jobId = d.jobId, owner = d.owner, kind = d.kind, label = d.label,
    startedAt = d.startedAt, toolCall = d.toolCall
  if (typeof jobId !== 'string' || !jobId) throw new Error('invalid job identity: jobId')
  if (typeof owner !== 'string' || !owner) throw new Error('invalid job identity: owner')
  if (typeof kind !== 'string' || !kind) throw new Error('invalid job identity: kind')
  if (label !== undefined && label !== null && typeof label !== 'string') throw new Error('invalid job identity: label')
  if (!finiteNumber(startedAt)) throw new Error('invalid job identity: startedAt')
  let call = null
  if (toolCall !== undefined && toolCall !== null) {
    if (!object(toolCall)) throw new Error('invalid job tool call identity')
    const callId = toolCall.callId, rootCallId = toolCall.rootCallId
    if (typeof callId !== 'string' || !callId || typeof rootCallId !== 'string' || !rootCallId)
      throw new Error('invalid job tool call identity')
    call = {callId, rootCallId}
  }
  return {job_id: jobId, owner, kind, label: label || '', started_at: startedAt,
    tool_call: call, settled: false, status: 'running', cause: null,
    producer_reported: null, finished_at: null, detail: '', inherited: false}
}
function registerJob(s, d, inherited = false) {
  const record = jobRegistration(d)
  if (s.jobs.has(record.job_id)) throw new Error('duplicate job registration')
  record.inherited = inherited
  s.jobs.set(record.job_id, record)
}
function settleJob(s, d) {
  const record = jobRegistration(d)
  const {finishedAt, status, cause, producerReported, detail} = d
  if (!finiteNumber(finishedAt)) throw new Error('invalid job settlement: finishedAt')
  if (!JOB_TERMINAL_STATUSES.has(status)) throw new Error('invalid job settlement: status')
  if (!JOB_SETTLE_CAUSES.has(cause)) throw new Error('invalid job settlement: cause')
  if (typeof producerReported !== 'boolean') throw new Error('invalid job settlement: producerReported')
  if (detail !== undefined && detail !== null && typeof detail !== 'string') throw new Error('invalid job settlement: detail')
  const prior = s.jobs.get(record.job_id)
  if (!prior) {
    // Registration is a best-effort host append; a lost registration must not
    // make an otherwise readable session refuse. Count the anomaly instead.
    s.unpaired_job_settlements++
    return
  }
  if (prior.settled) throw new Error('duplicate job settlement')
  for (const key of ['owner', 'kind', 'started_at', 'tool_call'])
    if (canonical(prior[key]) !== canonical(record[key])) throw new Error('job settlement identity conflict')
  Object.assign(prior, {settled: true, status, cause, producer_reported: producerReported,
    finished_at: finishedAt, detail: detail || ''})
}
function recordWorkingDirectory(s, d, seq, inherited = false, eventType = 'working-directory/change') {
  if (typeof d.cwd !== 'string' || !d.cwd.trim()) {
    count(s.cwd_anomalies, 'invalid')
    return
  }
  const key = pathKey(d.cwd)
  if (!key.startsWith('/') && !/^[A-Za-z]:\//.test(key) && !key.startsWith('//'))
    count(s.cwd_anomalies, 'relative')
  const newEvent = eventType === 'workspace-root/change'
  if (key === s.cwd_segments.at(-1).key) {
    const previous = s.cwd_segments.at(-1)
    if (newEvent || previous.restorable) {
      if (newEvent && previous.inherited === inherited) previous.restorable = true
      return
    }
    count(s.cwd_anomalies, 'duplicate')
  }
  s.working_directory_changes++
  s.cwd_segments.push({seq, key, label: cwdLabel(d.cwd), inherited, restorable: newEvent})
}
// A V4 call carries a name, not a trustworthy provider identity.
// Keep this vocabulary bounded and never send command arguments to the UI.
export function toolGroup(name) {
  if (typeof name === 'string' && name.length <= 64 && /^mcp__[A-Za-z0-9_-]{1,32}__[A-Za-z0-9_-]+$/.test(name)) return 'mcp'
  if (['bash', 'pwsh', 'shell', 'exec_command', 'powershell'].includes(name)) return 'shell'
  if (['apply_patch', 'write_file', 'str_replace_editor', 'edit_file'].includes(name)) return 'file'
  if (['web_fetch', 'web_search'].includes(name)) return 'network'
  return 'other'
}
function activity(session, group, key) {
  const row = session.tool_activity[group] ??= {}
  row[key] = (row[key] || 0) + 1
}

export function parseSnapshot(snapshot, opts, coverage) {
  if (
    !object(snapshot) ||
    !object(snapshot.session) ||
    !Array.isArray(snapshot.events)
  ) {
    throw new Error("invalid V4 snapshot")
  }
  const inheritedCut = validateV4(snapshot)
  const h = snapshot.session,
    time = timestamp(h.createdAt)
  if (time === null) {
    throw new Error("invalid V4 session metadata")
  }
  if (time < opts.now - opts.days * 86400000 || time > opts.now) {
    coverage.skipped_outside_window++
    return null
  }
  const cwd = String(h.cwd || 'unknown'),
    rawId = String(h.id || 'unknown')
  if (opts.project) {
    // opts.project is the canonical key from the entry; the header cwd is
    // absolute, so the same shared key function decides membership here.
    const actual = normalizeProjectKey(cwd),
      requested = String(opts.project)
    const member = requested === '/'
      ? actual.startsWith('/')
      : actual === requested || actual.startsWith(requested.endsWith('/') ? requested : requested + '/')
    if (!member) {
      coverage.skipped_project++
      return null
    }
  }
  const s = {
    ...Object.fromEntries(counters.map((k) => [k, 0])),
    ...Object.fromEntries(maps.map((k) => [k, new Map()])),
    tool_activity: {},
    rawId,
    family: h.origin === 'subagent' ? String(h.parentSession || rawId) : rawId,
    cwd,
    time,
    start: time,
    end: time,
    project: projectLabel(cwd),
    projectId: projectIdOf(cwd),
    role: h.origin === 'subagent' ? 'task_subagent' : 'root_task',
    platform: /^[A-Za-z]:\\/.test(cwd)
      ? 'windows'
      : cwd.startsWith('/Users/')
        ? 'macos'
        : cwd.startsWith('/')
          ? 'posix_other'
          : 'unknown',
    generation: h.version ?? null,
    turn_ids: new Set(),
    rejected: new Set(),
    surface: [],
    messages: [],
    excerpts: [],
    prompt_lengths: [],
    assistant_latencies: [],
    user_responses: [],
    topic: '',
    first: '',
    provider_title: '',
    fallback_title: '',
    meta_analysis: false,
    epoch: 0,
    session_header_records: 1,
    ptc: new Map(), children: new Set(), permissionSeen: new Set(), deniedDecisions: new Set(),
    tool_execution: {outer_calls: 0, inner_calls: 0, outer_failures: 0, inner_failures: 0, inner_incomplete: 0, outer_cancelled: 0, inner_cancelled: 0, approval_cancelled: 0, approval_unavailable: 0},
    // Official host recovery results (DSH >= 0.2.0-rc.2) are uncertainty records,
    // never confirmed failures; they are counted separately per status.
    tool_recovery: {outcome_unknown: 0, not_started: 0},
    recovery_seen: new Set(), settled_calls: new Set(), scoped_calls: new Map(),
    llm_retry_chains: new Set(),
    jobs: new Map(),
    cwd_segments: [{seq: -1, key: pathKey(cwd), label: cwdLabel(cwd), inherited: false, restorable: false}],
    working_directory_changes: 0,
    unpaired_job_settlements: 0,
    jobs_busy_turn_ends: 0,
    cwd_anomalies: new Map(),
    delegation: {
      dispatches: 0, dispatches_by_tool: new Map(), settlements: 0,
      completion_notices: 0, relays_received: 0, relays_sent: 0,
      workflow_runs_started: 0, workflow_runs_ended: 0,
      workflow_agents_started: 0, workflow_agents_ended: 0,
    },
    subagent_descriptor: null,
    team: {members: new Map(), tasks: new Map(), mailbox_legacy: 0, task_transitions: 0, mode_changes: 0},
  }
  const analysisPrivacy =
    opts.privacy === 'metrics'
      ? 'metrics'
      : opts.analysis_privacy || opts.privacy
  const messageDigests = new Set()
  function message(role, raw, seq, facts) {
    if (
      analysisPrivacy === 'metrics' ||
      (role === 'tool' && opts.analysis_depth !== 'evidence')
    )
      return
    const text = sanitize(raw, analysisPrivacy, role === 'tool' ? 700 : 12000)
    if (!text || text === '[code omitted]') return
    const digest = hash(`${role}\0${facts ? `${facts.record_identity ?? seq}\0` : ''}${text}`)
    if (messageDigests.has(digest)) return
    messageDigests.add(digest)
    s.messages.push({
      role,
      text,
      seq,
      digest,
      ...(facts ? { tool_facts: facts } : {}),
    })
  }
  for (const r of snapshot.events) {
    if (!object(r)) {
      coverage.malformed_lines++
      continue
    }
    let type = r.type,
      d = r.data,
      seq = Number.isInteger(r.seq) ? r.seq : null,
      at = timestamp(r.time)
    if (!rules.DSH_KNOWN_RECORD_TYPES.includes(type)) {
      // Third-party `plugin:` records are ignorable by contract; retain only
      // the opaque type and count, never the payload.
      if (typeof type === 'string' && type.startsWith('plugin:')) {
        const key = publicCategory(type, opts, 'plugin')
        coverage.plugin_records[key] = (coverage.plugin_records[key] || 0) + 1
      } else if (r.ignorable !== true) {
        coverage.unknown_record_types[
          sanitize(type || '<missing>', 'redacted', 100)
        ] =
          (coverage.unknown_record_types[
            sanitize(type || '<missing>', 'redacted', 100)
          ] || 0) + 1
      }
      continue
    }
    if (type === 'session') {
      s.session_header_records++
      continue
    }
    if (!object(d)) {
      coverage.malformed_lines++
      continue
    }
    if (at !== null) {
      s.start = Math.min(s.start, at)
      s.end = Math.max(s.end, at)
    }
    if (
      [
        'user/message',
        'assistant/message',
        'system/message',
        'developer/message',
        'tool/result',
      ].includes(type) &&
      seq !== null
    ) {
      const op = r.surfaceOp
      if (
        object(op) &&
        op.op === 'replace' &&
        Number.isInteger(op.startSeq) &&
        Number.isInteger(op.endSeq)
      ) {
        const start = s.surface.indexOf(op.startSeq),
          end = s.surface.indexOf(op.endSeq)
        if (start < 0 || end < start) {
          coverage.malformed_lines++
        } else {
          const shadowed = new Set(
              s.surface.splice(start, end - start + 1, seq),
            ),
            before = s.messages.length
          s.messages = s.messages.filter((m) => !shadowed.has(m.seq))
          s.semantic_shadowed_messages += before - s.messages.length
          s.compaction_shadowed_events += shadowed.size
          coverage.surface_replacements++
        }
      } else s.surface.push(seq)
    }
    if (seq < inheritedCut) {
      if (type === 'approval/asked') s.approvals.set(String(d.id), d)
      if (type === 'approval/decided') {
        const call = s.approvals.get(String(d.id))?.callId
        if (call && ['rejected','denied'].includes(d.outcome)) s.rejected.add(String(call))
        else if (call && ['approved','allowed'].includes(d.outcome)) s.rejected.delete(String(call))
      }
      if (type === 'tool/call' || type === 'tool/ptc-dispatch-start') {
        const inner = type === 'tool/ptc-dispatch-start', id = inner ? d.subCallId : d.callId
        const argumentText = typeof d.arguments === 'string' ? d.arguments : canonical(d.arguments)
        const tool = toolGroup(d.name) === 'mcp' ? 'mcp' : sanitize(d.name, 'redacted', 100)
        const call = {tool, group: toolGroup(d.name), verification:test('VERIFICATION_COMMAND_RE',argumentText), diagnostic:test('DIAGNOSTIC_COMMAND_RE',argumentText), content_dump:test('CONTENT_DUMP_COMMAND_RE',argumentText), state_change:test('STATE_CHANGE_COMMAND_RE',argumentText), git_commit:/(?:^|\s)git\s+commit/.test(argumentText)}
        s.calls.set(id, call)
        // Scoped identity travels with the prefix: a settlement or recovery
        // recorded after the inherited cut must still resolve this call.
        s.scoped_calls.set(JSON.stringify([String(id), d.turn ?? null, d.step ?? null]), call)
        if (inner) s.ptc.set(d.subCallId,{...d,settled:false,inherited:true})
      }
      if (type === 'tool/ptc-dispatch' && s.ptc.has(d.subCallId)) s.ptc.get(d.subCallId).settled=true
      if (type === 'job/registered') registerJob(s, d, true)
      if (type === 'job/settled') settleJob(s, d)
      if (type === 'working-directory/change' || type === 'workspace-root/change')
        recordWorkingDirectory(s, d, seq, true, type)
      continue
    }
    if (type === 'job/registered') { registerJob(s, d); continue }
    if (type === 'job/settled') { settleJob(s, d); continue }
    if (type === 'working-directory/change' || type === 'workspace-root/change') {
      recordWorkingDirectory(s, d, seq, false, type)
      continue
    }
    if (type === 'action-cards/decision') continue
    if (type === 'subagent/catalog') { if (typeof d.childId === 'string' && d.childId) s.children.add(d.childId); continue }
    if (type === 'subagent/descriptor') {
      if (s.subagent_descriptor === null)
        s.subagent_descriptor = {
          version: d.version ?? null, mode: d.mode ?? null, provider: d.provider ?? null,
          agent_provider: d.agentProvider ?? null, agent_model: d.agentModel ?? null,
        }
      continue
    }
    if (type.startsWith('tool-workflow/') && ['run-start','run-end','agent-start','agent-end'].includes(type.slice('tool-workflow/'.length))) {
      const key = {
        'tool-workflow/run-start': 'workflow_runs_started',
        'tool-workflow/run-end': 'workflow_runs_ended',
        'tool-workflow/agent-start': 'workflow_agents_started',
        'tool-workflow/agent-end': 'workflow_agents_ended',
      }[type]
      s.delegation[key]++
      continue
    }
    if (['team/member','team/task','team/message/queued','team/message/delivered'].includes(type)) {
      if (type === 'team/member') {
        if (object(d.member) && typeof d.member.id === 'string' && d.member.id)
          s.team.members.set(d.member.id, {...d.member})
      } else if (type === 'team/task') {
        if (object(d.task) && typeof d.task.id === 'string' && d.task.id) {
          s.team.tasks.set(d.task.id, {...d.task})
          s.team.task_transitions++
        }
      } else s.team.mailbox_legacy++
      continue
    }
    if (type === 'team/mode') {
      // rc.2 team-mode lifecycle ({ enabled: boolean }): configuration and
      // context only. It never counts as a new user task, an authorization
      // or a completion; a log without it stays fully accepted.
      if (typeof d.enabled === 'boolean') s.team.mode_changes++
      continue
    }
    if (type === 'tool/ptc-dispatch-start' || type === 'tool/ptc-dispatch') {
      const key = d.subCallId, prior = s.ptc.get(key)
      if (!key || !d.rootCallId || !d.parentCallId || !d.name) throw new Error('invalid PTC identity')
      if (type.endsWith('-start')) {
        if (prior) throw new Error('duplicate PTC start')
        s.ptc.set(key, {...d, settled: false})
        s.tool_execution.inner_calls++
        type = 'tool/call'; d = {...d, callId: key, inner: true}
      } else {
        if (!prior || prior.settled || prior.name !== d.name || prior.rootCallId !== d.rootCallId || prior.parentCallId !== d.parentCallId) throw new Error('unpaired PTC result')
        prior.settled = true
        type = 'tool/result'; d = {inner: true, error: d.error, message: {toolCallId: key, isError: d.isError, content: d.content}}
      }
    }
    if (type === 'turn/start' && d.turn != null) {
      const key = String(d.turn)
      s.turn_ids.add(key)
      s.task_started++
      if (at !== null) s.turn_starts.set(key, at)
    } else if (type === 'turn/end' && d.turn != null) {
      if ([...s.jobs.values()].some(job => !job.settled && !job.inherited)) s.jobs_busy_turn_ends++
      const key = String(d.turn),
        start = s.turn_starts.get(key)
      if (start !== undefined && at !== null)
        s.duration_ms += Math.max(0, at - start)
      s.turn_starts.delete(key)
      if (d.reason?.kind === 'completed') s.task_complete++
      else if (['aborted', 'interrupted', 'error'].includes(d.reason?.kind))
        s.aborted_turns++
    } else if (type === 'user/message') {
      if (object(d.source) && d.source.kind !== 'user') {
        s.injected_user_messages++
        const kind = String(d.source.kind || 'unknown'), form = String(d.source.form || '')
        count(s.injected_source_kinds, kind)
        if (kind === 'subagent-settled') s.delegation.settlements++
        else if (kind === 'tool-jobs' && form === 'notice') s.delegation.completion_notices++
        else if (kind === 'agent-message' && form === 'relay') s.delegation.relays_received++
        continue
      }
      const raw = cleanContext(outputText(d.content || d.message || ''))
      s.user_messages++
      s.prompt_lengths.push(charCount(raw))
      if (!s.first) s.first = raw
      if (s.topic.length < 50000) s.topic += ' ' + sanitize(raw, 'local', 5000)
      for (const m of s.topic
        ? sanitize(raw, 'local', 5000).matchAll(regex('SKILL_MENTION_RE', true))
        : [])
        count(s.skill_mentions, m[1].toLowerCase())
      if (s.user_messages > 1 && test('USER_ACCEPTANCE_RE', raw))
        s.accepted_evidence++
      if (at !== null) {
        if (s.lastAgent != null)
          s.user_responses.push(Math.max(0, at - s.lastAgent) / 1000)
        s.lastUser = at
        s.awaiting = true
      }
      const correction = s.user_messages > 1 && test('CORRECTION_RE', raw)
      if (correction) s.correction_messages++
      if (opts.privacy !== 'metrics' && (correction || s.user_messages <= 4))
        s.excerpts.push({
          kind: correction
            ? 'correction'
            : s.user_messages === 1
              ? 'prompt'
              : 'follow_up',
          text: sanitize(raw, opts.privacy, 600),
        })
      message('user', raw, seq)
    } else if (type === 'developer/message') continue
    else if (type === 'system/message') s.system_messages++
    else if (type === 'assistant/attempt') {
      s.assistant_attempts++
      if (d.stream?.some((r) => r?.chunk?.type === 'usage'))
        s.assistant_attempts_with_usage++
    } else if (type.startsWith('compaction/')) s.compaction_events++
    else if (type === 'assistant/message') {
      const committed = type === 'assistant/message',
        value = committed
          ? d.usage || d.message?.usage
          : d.chunk?.type === 'usage'
            ? d.chunk.usage
            : null,
        key = JSON.stringify([String(d.turn || ''), String(d.step || '')])
      if (object(value) && (committed || !s.usage.get(key)?.committed))
        s.usage.set(key, { value, committed })
      if (committed) {
        s.assistant_messages++
        message('assistant', outputText(d.message), seq)
        if (at !== null) {
          if (s.awaiting && s.lastUser != null) {
            s.assistant_latencies.push(Math.max(0, at - s.lastUser) / 1000)
            s.awaiting = false
          }
          s.lastAgent = at
        }
        const src = d.message?.source
        if (src?.provider && src?.model)
          count(s.provider_models, JSON.stringify([src.provider, src.model]))
      }
    } else if (type === 'command/run') {
      if (String(d.name).toLowerCase() === 'session-insights')
        s.meta_analysis = true
    } else if (type === 'tool/call') {
      const raw = String(d.name || 'unknown'),
        name = raw.toLowerCase().startsWith('mcp__zotero__')
          ? 'mcp__zotero'
          : sanitize(raw, 'redacted', 100)
      let args = d.arguments ?? d.input ?? ''
      try {
        if (typeof args === 'string') args = JSON.parse(args)
      } catch {
        /* plain command */
      }
      const argumentText = typeof args === 'string' ? args : canonical(args),
        transport = new Set([
          'sandbox_permissions',
          'justification',
          'prefix_rule',
          'yield_time_ms',
          'max_output_tokens',
        ])
      const fp = hash(
          name +
            '\0' +
            canonical(
              object(args)
                ? Object.fromEntries(
                    Object.entries(args).filter(([k]) => !transport.has(k)),
                  )
                : args,
            ),
        ),
        approval = args?.sandbox_permissions || 'default'
      count(s.fingerprints, fp)
      const group = toolGroup(raw)
      activity(s, group, 'calls')
      s.tool_calls++
      if (!d.inner) s.tool_execution.outer_calls++
      count(s.tool_counts, name)
      for (const m of argumentText.matchAll(regex('FILE_EXTENSION_RE', true)))
        if (rules.COMMON_FILE_EXTENSIONS.includes(m[1].toLowerCase()))
          count(s.file_extensions, m[1].toLowerCase())
      if (name === 'request_user_input') s.clarification_requests++
      if (
        ['spawn_agent', 'create_agent', 'subagent', 'subagent_fork', 'workflow', 'spawn_teammate'].includes(name)
      )
        s.subagents++
      if (name === 'send_message') s.delegation.relays_sent++
      if (/web.*(run|search|query)/i.test(name)) s.web_searches++
      // DSH 0.2.1-rc.2 exposes web_fetch as a distinct tool; one search call
      // with many sources is still one call.
      if (/web.*fetch/i.test(name)) s.web_fetches++
      if (/^mcp|mcp__/i.test(raw)) {
        s.mcp_calls++
        count(
          s.mcp_server_counts,
          raw.includes('__')
            ? raw.split('__')[1]
            : raw.slice(3).split('_')[0] || raw,
        )
      }
      if (name === 'skill') {
        s.skill_calls++
        count(
          s.skill_counts,
          typeof args?.name === 'string'
            ? sanitize(args.name, 'redacted', 100)
            : 'skill',
        )
      }
      const polling = [
          'wait',
          'wait_agent',
          'wait_threads',
          'write_stdin',
        ].includes(name),
        prior = s.last_failed_calls.get(fp)
      const retryKind = polling && s.fingerprints.get(fp) > 1 ? 'polling_retries'
        : prior ? (prior.epoch < s.epoch || prior.approval !== approval ? 'state_change_retries' : 'unchanged_retries') : null
      if (retryKind) s[retryKind]++
      const call = {
        tool: group === 'mcp' ? 'mcp' : name,
        group,
        retry_kind: retryKind,
        fingerprint: fp,
        approval,
        polling,
        content_dump: test('CONTENT_DUMP_COMMAND_RE', argumentText),
        diagnostic: test('DIAGNOSTIC_COMMAND_RE', argumentText),
        verification: test('VERIFICATION_COMMAND_RE', argumentText),
        state_change:
          ['apply_patch', 'request_user_input'].includes(name) ||
          test('STATE_CHANGE_COMMAND_RE', argumentText),
        git_commit: /(?:^|[\s;|&])git\s+commit(?:\s|$)/.test(argumentText),
      }
      s.calls.set(String(d.callId || ''), call)
      s.scoped_calls.set(JSON.stringify([String(d.callId || ''), d.turn ?? null, d.step ?? null]), call)
    } else if (type === 'tool/result') {
      const id = d.message.toolCallId
      // Official host recovery results are identified only by their structured
      // error code and a valid call identity; message text never classifies.
      // Settlement scope follows the official recoverer: (callId, turn, step),
      // so the same id in a later turn is a distinct pending request.
      const scope = JSON.stringify([id, d.turn ?? null, d.step ?? null])
      const recovery =
        object(d.error) && typeof id === 'string' && id
          ? (d.error.code === 'TOOL_OUTCOME_UNKNOWN' ? 'outcome_unknown'
            : d.error.code === 'TOOL_NOT_STARTED' ? 'not_started' : null)
          : null
      if (recovery) {
        // A settled call keeps its recorded outcome; a recovery result is
        // counted at most once per call scope and never over it. Recovery
        // changes no failure, verification, permission or state counter.
        if (!s.settled_calls.has(scope) && !s.recovery_seen.has(scope)) {
          s.recovery_seen.add(scope)
          s.tool_recovery[recovery]++
          activity(s, s.scoped_calls.get(scope)?.group || 'other', 'unknown')
          const call = s.scoped_calls.get(scope) || { tool: 'unknown' }
          // A recorded call can be provisionally classified as a retry before
          // its result arrives. Recovery removes that attribution and breaks
          // the confirmed-failure chain for later calls of this operation.
          if (call.retry_kind) { s[call.retry_kind]--; call.retry_kind = null }
          if (call.fingerprint) s.last_failed_calls.delete(call.fingerprint)
          message(
            'tool',
            `Tool ${call.tool}; recovery ${recovery}; recorded outcome missing; side effects possible; verify external state before retrying`,
            seq,
            {
              tool: call.tool,
              group: call.group || 'other',
              outcome: 'unknown',
              recovery,
              record_identity: scope,
              call_id: id,
              turn: d.turn ?? null,
              step: d.step ?? null,
              exit_code: null,
              cause: null,
              verification: !!call.verification,
              state_change: !!call.state_change,
              git_commit: !!call.git_commit,
            },
          )
        }
        continue
      }
      s.settled_calls.add(scope)
      const matched = s.scoped_calls.get(scope) || { tool: 'unknown', group: 'other' }
      // Structured caller cancellation (rc.1 ABORTED classifications) is
      // counted separately from execution failures before any failure,
      // retry or verification attribution. The code lives at error.code or
      // error.info.code depending on whether the pipeline aborted the call
      // before or after dispatch.
      const cancelledCode =
        object(d.error) && typeof id === 'string' && id
          ? (CANCELLED_ERROR_CODES.has(d.error.code) ? d.error.code
            : object(d.error.info) && CANCELLED_ERROR_CODES.has(d.error.info.code) ? d.error.info.code
            : null)
          : null
      if (cancelledCode) {
        activity(s, matched.group, 'cancelled')
        s.tool_execution[d.inner ? 'inner_cancelled' : 'outer_cancelled']++
        // Scoped lookup only: a same-callId call in another turn/step must
        // never impersonate this settlement's metadata; without a matching
        // scope the record stays unknown.
        const call = s.scoped_calls.get(scope) || { tool: 'unknown' }
        // A cancelled call settled: never a success, never an execution
        // failure and never an approval rejection. Side effects remain
        // possible, so the record never claims the call "did not run".
        message(
          'tool',
          `Tool ${call.tool || 'unknown'}; caller cancelled (${cancelledCode}); side effects possible`,
          seq,
          {
            tool: call.tool || 'unknown',
            group: call.group || 'other',
            outcome: 'cancelled',
            cancelled: cancelledCode,
            record_identity: scope,
            call_id: id,
            turn: d.turn ?? call.turn ?? null,
            step: d.step ?? call.step ?? null,
            exit_code: null,
            cause: null,
            verification: !!call.verification,
            state_change: !!call.state_change,
            git_commit: !!call.git_commit,
          },
        )
        continue
      }
      // rc.2 structured approval non-grants. APPROVAL_CANCELLED (approval
      // window cancelled without a caller cancellation) and
      // APPROVAL_UNAVAILABLE (no approval service, Agent or channel) are
      // their own blocked outcomes: never caller cancellations, never human
      // rejections, never execution failures. The call did not run, so no
      // failure, retry or verification attribution applies.
      const approvalCode =
        object(d.error) && typeof id === 'string' && id
          ? (APPROVAL_NON_GRANT_CODES.has(d.error.code) ? d.error.code
            : object(d.error.info) && APPROVAL_NON_GRANT_CODES.has(d.error.info.code) ? d.error.info.code
            : null)
          : null
      if (approvalCode) {
        activity(s, matched.group, 'blocked')
        s.tool_execution[approvalCode === 'APPROVAL_UNAVAILABLE' ? 'approval_unavailable' : 'approval_cancelled']++
        const call = s.scoped_calls.get(scope) || { tool: 'unknown' }
        message(
          'tool',
          `Tool ${call.tool || 'unknown'}; approval non-grant (${approvalCode}); call not executed`,
          seq,
          {
            tool: call.tool || 'unknown',
            group: call.group || 'other',
            outcome: 'blocked',
            approval: approvalCode,
            record_identity: scope,
            call_id: id,
            turn: d.turn ?? call.turn ?? null,
            step: d.step ?? call.step ?? null,
            exit_code: null,
            cause: null,
            verification: !!call.verification,
            state_change: !!call.state_change,
            git_commit: !!call.git_commit,
          },
        )
        continue
      }
      const call = matched,
        value = d.message || d
      if (DELEGATION_TOOL_NAMES.has(String(call.tool || ''))) {
        s.delegation.dispatches++
        count(s.delegation.dispatches_by_tool, String(call.tool))
      }
      const txt = outputText(value),
        permission =
          PERMISSION_ERROR_CODES.has(d.error?.code) || s.rejected.has(id)
      const a = analyzeTool(
        {
          isError: value.isError ?? false,
          content: value.content,
          ...(d.error && Object.keys(d.error).length
            ? { isError: true, error: d.error }
            : {}),
          ...(permission ? { isError: true } : {}),
        },
        call,
      )
      if (permission && a.structured_failure) a.cause = 'permission_boundary'
      else if (a.cause === 'permission_boundary') a.cause = 'other'
      // Count failed call outcomes, not inferred unique causal incidents.
      // PTC ancestry alone does not prove an outer failure duplicates an inner one.
      if (a.structured_failure) s.tool_execution[d.inner ? 'inner_failures' : 'outer_failures']++
      if (a.structured_failure) {
        activity(s, call.group, 'failures')
        s.tool_failures++
        count(s.failure_tools, call.tool)
        if (call.fingerprint)
          s.last_failed_calls.set(call.fingerprint, {
            epoch: s.epoch,
            approval: call.approval,
          })
      }
      if (a.text_error_signal) s.text_error_signals++
      if (a.diagnostic_nonzero) s.diagnostic_nonzero++
      if (a.cause) count(s.failure_causes, a.cause)
      if (call.verification && !permission) {
        if (a.outcome === 'success') {
          s.verification_successes++
          count(s.verification_kinds, call.tool)
        } else if (a.structured_failure || a.text_error_signal)
          s.verification_failures++
      }
      if (a.outcome === 'success' && call.state_change) s.epoch++
      s.tool_run_seconds += a.wall_seconds
      if (call.polling) s.wait_seconds += a.wall_seconds
      if (a.outcome === 'success' && call.git_commit) s.git_commits++
      if (
        a.cause === 'permission_boundary' &&
        a.structured_failure &&
        !s.permissionSeen.has(id)
      )
        { s.permission_blocks++; s.permissionSeen.add(id) }
      const detailed = call.verification || call.state_change || a.outcome === 'failure' || call.git_commit
      if (detailed || call.group !== 'other') {
        const facts = {
          tool: call.tool,
          group: call.group,
          outcome: a.outcome,
          exit_code: a.exit_code,
          cause: a.cause,
          verification: !!call.verification,
          state_change: !!call.state_change,
          git_commit: !!call.git_commit,
        }
        const lines = !detailed || call.content_dump || call.group === 'mcp' || a.moved_to_background
          ? []
          : txt
              .split(/\r?\n/)
              .filter((l) => test('TOOL_EVIDENCE_LINE_RE', l))
              .slice(0, 3)
        message(
          'tool',
          `Tool ${call.tool}; outcome ${a.outcome}; exit ${a.exit_code}; cause ${a.cause || 'none'}; ${lines.join('; ')}`,
          seq,
          facts,
        )
      }
    } else if (type === 'approval/asked') s.approvals.set(String(d.id), d)
    else if (type === 'approval/decided') {
      const outcome = String(d.outcome).toLowerCase(), call = s.approvals.get(String(d.id))?.callId
      if (['rejected', 'denied'].includes(outcome)) {
        if (!s.deniedDecisions.has(String(d.id))) { s.denied_approvals++; s.deniedDecisions.add(String(d.id)) }
        if (call) {
          s.rejected.add(String(call))
          if (!s.permissionSeen.has(String(call))) { s.permission_blocks++; s.permissionSeen.add(String(call)) }
        }
      } else if (['approved', 'allowed'].includes(outcome) && call) s.rejected.delete(String(call))
    } else if (type === 'llm/retry') {
      s.llm_retries++
      if (typeof d.retryId === 'string' && d.retryId) s.llm_retry_chains.add(d.retryId)
      count(s.failure_causes, 'llm_retry')
    } else if (type === 'llm/retry-started') {
      s.llm_retries_performed++
    } else if (type === 'session/title' && typeof d.title === 'string') {
      if (d.source?.kind === 'provider') s.provider_title = d.title
      else if (!s.fallback_title) s.fallback_title = d.title
    } else if (
      type === 'session/end-seed' &&
      d.inherited === true &&
      seq !== null
    )
      s.inherited_event_count = seq
    else if (type === 'model/selection') {
      if (typeof d.provider === 'string' && d.provider && typeof d.model === 'string' && d.model)
        count(s.provider_models, JSON.stringify([d.provider, d.model]))
      s.model_selections++
      if (typeof d.reasoningEffort === 'string' && d.reasoningEffort)
        count(s.reasoning_efforts, d.reasoningEffort)
    }
    else if (type === 'request/header' || type === 'request/context') {
      const c = type === 'request/header' ? d.header?.config : d
      if (c?.provider && c?.model)
        count(s.provider_models, JSON.stringify([c.provider, c.model]))
    }
  }
  s.job_counts = {
    registered: 0, settled: 0, completed: 0, failed: 0, killed: 0,
    pending: 0, inherited: 0, inherited_pending: 0, producer_reported: 0,
    unreported: 0, teardown: 0, duration_negative: 0, detail_present: 0,
    busy_turn_ends: s.jobs_busy_turn_ends, unpaired_settlement: s.unpaired_job_settlements,
    by_kind: new Map(), by_cause: new Map(),
  }
  for (const job of s.jobs.values()) {
    s.job_counts.registered++
    count(s.job_counts.by_kind, String(job.kind))
    if (job.inherited) s.job_counts.inherited++
    if (job.settled) {
      s.job_counts.settled++
      s.job_counts[job.status]++
      if (job.cause) count(s.job_counts.by_cause, String(job.cause))
      if (job.cause === 'teardown') s.job_counts.teardown++
      if (job.producer_reported === true) s.job_counts.producer_reported++
      else if (job.producer_reported === false) s.job_counts.unreported++
      if (finiteNumber(job.finished_at) && job.finished_at < job.started_at) s.job_counts.duration_negative++
      if (job.detail) s.job_counts.detail_present++
    } else {
      s.job_counts.pending++
      if (job.inherited) s.job_counts.inherited_pending++
    }
  }
  {
    const keys = [], projects = [], own = [], inherited = [],
      ownKeys = [], inheritedKeys = []
    for (const segment of s.cwd_segments) {
      if (!keys.includes(segment.key)) { keys.push(segment.key); projects.push(segment.label) }
      const bucketKeys = segment.inherited ? inheritedKeys : ownKeys
      const bucket = segment.inherited ? inherited : own
      if (!bucketKeys.includes(segment.key)) { bucketKeys.push(segment.key); bucket.push(segment.label) }
    }
    s.cwd_projects = projects
    s.cwd_cross_project = keys.length > 1
    s.cwd_changes_inherited = s.cwd_segments.filter(segment => segment.inherited).length
    s.cwd_changes = Math.max(0, s.working_directory_changes - s.cwd_changes_inherited)
    s.cwd_origin_label = s.cwd_segments[0]?.label || 'unknown'
    const hasRc2Directory = s.cwd_segments.some(segment => segment.restorable)
    s.cwd_effective_at_cut = (
      hasRc2Directory
        ? s.cwd_segments.findLast(segment => segment.inherited && segment.restorable)?.label
        : s.cwd_segments.findLast(segment => segment.inherited)?.label
    ) || s.cwd_origin_label
    s.cwd_own_labels = own
    s.cwd_inherited_labels = inherited
    const forms = new Map()
    for (const segment of s.cwd_segments) {
      const key = segment.key
      const form = key.startsWith('//') ? 'unc' : /^[A-Za-z]:\//.test(key) ? 'drive'
        : key.startsWith('/') ? (/^\/(?:Users|home)\//.test(key) ? 'home_prefix' : 'posix') : 'relative'
      count(forms, form)
    }
    s.cwd_platform_forms = forms
    s.cwd_changes_same_as_previous = s.cwd_anomalies.get('duplicate') || 0
    s.cwd_invalid_changes = s.cwd_anomalies.get('invalid') || 0
    s.cwd_relative_changes = s.cwd_anomalies.get('relative') || 0
  }
  {
    const membersByPhase = new Map(), tasksByStatus = new Map()
    for (const member of s.team.members.values()) count(membersByPhase, typeof member.phase === 'string' && member.phase ? member.phase : 'unknown')
    for (const task of s.team.tasks.values()) count(tasksByStatus, typeof task.status === 'string' && task.status ? task.status : 'unknown')
    s.team_summary = {
      members: s.team.members.size,
      members_by_phase: membersByPhase,
      tasks: s.team.tasks.size,
      tasks_by_status: tasksByStatus,
      task_transitions: s.team.task_transitions,
      mailbox_legacy: s.team.mailbox_legacy,
      // rc.2 team/mode lifecycle records: configuration context, never task
      // completion or user work. 0 on logs without the event (rc.1).
      mode_changes: s.team.mode_changes,
    }
    s.delegation.dispatches_by_tool = new Map(s.delegation.dispatches_by_tool)
  }
  s.tool_execution.inner_incomplete = [...s.ptc.values()].filter(p => !p.settled && !p.inherited).length
  s.tokens = tokensFor(s.usage)
  {
    const samples = [...s.usage.values()].map((entry) => entry.value).filter((value) => object(value))
    s.token_measurement = {
      input_tokens: 'derived',
      uncached_input_tokens: 'recorded',
      cached_input_tokens: 'recorded',
      output_tokens: 'recorded',
      reasoning_output_tokens: 'recorded',
      cache_write_tokens: 'recorded',
      total_tokens: 'derived',
      usage_samples: samples.length,
      usage_total_samples: samples.filter((usage) => finiteNumber(usage.totalTokens)).length,
    }
  }
  s.repeated_retries =
    s.unchanged_retries + s.state_change_retries + s.polling_retries
  s.status =
    s.task_started > s.task_complete + s.aborted_turns
      ? 'partial'
      : s.aborted_turns
        ? 'aborted'
        : 'completed'
  if (s.status === 'partial') coverage.partial_sessions++
  s.completion = {
    log_completed: s.status === 'completed' ? (s.task_complete > 0 ? 'yes' : 'unknown') : 'no',
    verified_completed: s.verification_successes
      ? 'yes'
      : s.verification_failures
        ? 'no'
        : 'unknown',
    accepted: s.accepted_evidence ? 'yes' : 'unknown',
  }
  s.complexity_score = round(
    s.turn_ids.size * 2 +
      Math.min(s.tool_calls, 50) +
      s.patches * 4 +
      s.subagents * 6 +
      Math.min(s.duration_ms / 60000, 120) / 5,
    1,
  )
  s.work_area = 'general'
  let best = 0
  for (const [area, terms] of rules.WORK_AREA_RULES) {
    const score = terms.reduce(
      (n, t) => n + s.topic.toLowerCase().split(t).length - 1,
      0,
    )
    if (score > best) {
      best = score
      s.work_area = area
    }
  }
  s.session_type =
    s.turn_ids.size <= 1 && s.tool_calls <= 2 && s.duration_ms < 120000
      ? 'quick_check'
      : s.subagents
        ? 'multi_agent'
        : s.patches
          ? 'implementation'
          : s.web_searches || s.mcp_calls
            ? 'research'
            : s.tool_calls >= 10
              ? 'tool_driven'
              : 'conversation'
  s.meta_analysis ||=
    s.skill_mentions.has('dsh-session-insights') ||
    (/insights/i.test(s.first) &&
      /使用洞察|semantic_insights|analyze_dsh_sessions|\$dsh-session-insights/i.test(
        s.first,
      ))
  return s
}
function publicSession(s, opts) {
  // date/hour/weekday derive from the report timezone; the raw timestamp
  // remains the UTC instant on the row.
  const calendar = calendarInZone(s.time, opts.report_timezone),
    source =
      opts.privacy === 'metrics'
        ? 'omitted'
        : s.provider_title
          ? 'provider'
          : s.fallback_title
            ? 'fallback'
            : 'prompt'
  const [provider, model] = s.provider_models.size
    ? JSON.parse(ranked(s.provider_models)[0][0])
    : [null, null]
  return {
    ...Object.fromEntries(
      counters
        .filter(
          (k) =>
            ![
              'duration_ms',
              'task_started',
              'task_complete',
              'accepted_evidence',
              'assistant_attempts_with_usage',
              'verification_successes',
              'verification_failures',
            ].includes(k),
        )
        .map((k) => [k, s[k]]),
    ),
    rollout_id: identifier(s.rawId, opts, 'rollout'),
    task_family_id: identifier(s.family, opts, 'task'),
    rollout_file: identifier(
      `session-query/${s.rawId}/session.v4.jsonl`,
      opts,
      'file',
    ),
    role: s.role,
    classification_basis: 'structured',
    platform: s.platform,
    session_header_records: s.session_header_records,
    project: s.project,
    project_id: s.projectId,
    date: calendar.date,
    start_hour_local: calendar.hour,
    weekday: calendar.weekday,
    timezone: opts.report_timezone,
    observed_minutes: round((s.end - s.start) / 60000, 1),
    status: s.status,
    title:
      source === 'omitted'
        ? opts.locale === 'en'
          ? 'Content omitted'
          : opts.locale === 'ru'
            ? 'Содержимое скрыто'
            : '内容已省略'
        : sanitize(
            s.provider_title || s.fallback_title || s.first,
            opts.privacy,
            140,
          ) || (opts.locale === 'en' ? 'No usable title' : opts.locale === 'ru' ? 'Нет подходящего заголовка' : '未提供可用标题'),
    title_source: source,
    work_area: s.work_area,
    session_type: s.session_type,
    meta_analysis: s.meta_analysis,
    complexity_score: s.complexity_score,
    turns: s.turn_ids.size,
    active_minutes: round(s.duration_ms / 60000, 1),
    log_generation_version: s.generation,
    tool_activity: s.tool_activity,
    tool_execution: s.tool_execution,
    tool_recovery: { ...s.tool_recovery },
    child_sessions: s.children.size,
    jobs: {
      ...s.job_counts,
      by_kind: publicCounts(s.job_counts.by_kind, opts, 'kind'),
      by_cause: dict(s.job_counts.by_cause),
      items: [...s.jobs.values()].slice(0, 20).map(job => ({
        job_id: identifier(job.job_id, opts, 'job'),
        kind: publicCategory(job.kind, opts, 'kind'),
        status: job.status,
        cause: job.cause,
        settled: job.settled,
        producer_reported: job.producer_reported,
        inherited: job.inherited,
        duration_ms: job.finished_at === null ? null : Math.max(0, job.finished_at - job.started_at),
        label: opts.privacy === 'metrics' ? 'omitted' : publicCategory(job.label, opts, 'label'),
      })),
    },
    working_directory: {
      changes: s.cwd_changes,
      inherited_changes: s.cwd_changes_inherited,
      trajectory: s.cwd_segments.map(segment => segment.label),
      projects_visited: s.cwd_projects,
      cross_project: s.cwd_cross_project,
      origin_label: s.cwd_origin_label,
      effective_at_cut: s.cwd_effective_at_cut,
      own_labels: s.cwd_own_labels,
      inherited_labels: s.cwd_inherited_labels,
      platform_forms: dict(s.cwd_platform_forms),
      changes_same_as_previous: s.cwd_changes_same_as_previous,
      invalid_changes: s.cwd_invalid_changes,
      relative_changes: s.cwd_relative_changes,
      attribution: 'header-origin-with-change-trajectory',
    },
    delegation: {
      ...s.delegation,
      dispatches_by_tool: dict(s.delegation.dispatches_by_tool),
      measurement: 'recorded-source-kinds; delivery and turn end are not completion',
    },
    team: {
      ...s.team_summary,
      members_by_phase: publicCounts(s.team_summary.members_by_phase, opts, 'phase'),
      tasks_by_status: publicCounts(s.team_summary.tasks_by_status, opts, 'status'),
    },
    subagent: publicDescriptor(s.subagent_descriptor, opts),
    llm_retry_chains: s.llm_retry_chains.size,
    injected_source_kinds: publicCounts(s.injected_source_kinds, opts, 'source'),
    median_prompt_chars: Math.trunc(median(s.prompt_lengths)),
    failure_causes: dict(s.failure_causes),
    failure_rule_version: '5.2.0-native',
    repeated_retries: s.repeated_retries,
    completion: s.completion,
    verification: {
      successes: s.verification_successes,
      failures: s.verification_failures,
      kinds: dict(s.verification_kinds),
    },
    timing: {
      observed_wall_seconds: (s.end - s.start) / 1000,
      active_seconds: s.duration_ms / 1000,
      tool_run_seconds: round(s.tool_run_seconds),
      wait_seconds: round(s.wait_seconds),
      measurement: {
        observed_wall_seconds: 'measured',
        active_seconds: 'proxy',
        tool_run_seconds: 'proxy',
        wait_seconds: 'proxy',
      },
    },
    median_assistant_latency_seconds: round(median(s.assistant_latencies)),
    median_user_response_seconds: round(median(s.user_responses)),
    tokens: s.tokens,
    token_measurement: {...s.token_measurement},
    reasoning_efforts: publicCounts(s.reasoning_efforts, opts, 'effort'),
    tool_frequencies: ranked(s.tool_counts).slice(0, 5),
    tool_frequencies_omitted: Math.max(0, s.tool_counts.size - 5),
    top_tools: ranked(s.tool_counts)
      .slice(0, 5)
      .map(([n]) => n),
    file_extensions: ranked(s.file_extensions)
      .slice(0, 5)
      .map(([n]) => n),
    skill_mentions: ranked(s.skill_mentions)
      .slice(0, 5)
      .map(([n]) => n),
    provider: publicCategory(provider, opts, 'provider'),
    model: publicCategory(model, opts, 'model'),
  }
}
const groupBy = (rows, key) => {
  const groups = new Map()
  for (const row of rows) {
    const value = typeof key === 'function' ? key(row) : row[key]
    if (!groups.has(value)) groups.set(value, [])
    groups.get(value).push(row)
  }
  return groups
}
const mergeCounts = (rows, key) => {
  const map = new Map()
  for (const row of rows) for (const [k, v] of row[key]) count(map, k, v)
  return map
}
export function buildReport(snapshots, input = {}) {
  const opts = {
    days: 30,
    privacy: 'redacted',
    analysis_depth: 'evidence',
    locale: 'zh-CN',
    now: Date.now(),
    report_timezone: hostReportTimezone(),
    ...input,
  }
  const coverage = {
    files_scanned: snapshots.length,
    sessions_analyzed: 0,
    skipped_outside_window: 0,
    skipped_project: 0,
    missing_metadata: 0,
    unreadable_files: 0,
    malformed_lines: 0,
    partial_sessions: 0,
    unknown_record_types: Object.create(null),
    plugin_records: Object.create(null),
    deterministic_cache: {
      enabled: false,
      hits: 0,
      misses: 0,
      invalidations: 0,
      disabled: snapshots.length,
      write_errors: 0,
    },
    generation_diagnostics: {},
    surface_replacements: 0,
    since: new Date(opts.now - opts.days * 86400000).toISOString(),
    until: new Date(opts.now).toISOString(),
    heuristic_role_rollouts: 0,
    unknown_system_rollouts: 0,
  }
  // Count identical observations only once, including their coverage. An ID
  // collision between distinct snapshots must not silently select either.
  const seenSnapshots = new Map()
  const sessions = []
  for (const snapshot of snapshots) {
    const id = snapshot?.session?.id
    if (id && seenSnapshots.has(id)) {
      if (!isDeepStrictEqual(snapshot, seenSnapshots.get(id))) throw new Error('conflicting V4 session identity')
      continue
    }
    if (id) seenSnapshots.set(id, snapshot)
    const session = parseSnapshot(snapshot, opts, coverage)
    if (session) sessions.push(session)
  }
  // Display labels are basename-derived and can collide across distinct
  // projects; identity (projectId) is separate and drives every grouping.
  // Colliding labels get a short, stable, anonymous suffix.
  const projectLabels = new Map()
  for (const s of sessions)
    if (!projectLabels.has(s.projectId)) projectLabels.set(s.projectId, s.project)
  const labelCounts = new Map()
  for (const label of projectLabels.values())
    labelCounts.set(label, (labelCounts.get(label) || 0) + 1)
  for (const [id, label] of projectLabels)
    if (labelCounts.get(label) > 1)
      projectLabels.set(id, `${label}-${hash(id).slice(0, 8)}`)
  for (const s of sessions) s.project = projectLabels.get(s.projectId)
  const rows = sessions.map((s) => publicSession(s, opts))
  const rowFor = new Map(sessions.map((session, i) => [session, rows[i]]))
  coverage.sessions_analyzed = sessions.length
  const totals = {
    ...Object.fromEntries(counters.map((k) => [k, sum(sessions, k)])),
    sessions: sessions.length,
    turns: sessions.reduce((n, s) => n + s.turn_ids.size, 0),
    active_hours: round(sum(sessions, 'duration_ms') / 3600000),
    structured_failures: sum(sessions, 'tool_failures'),
    repeated_retries: sum(sessions, 'repeated_retries'),
    // Official recovery results are uncertainty records; neither status is a
    // structured failure, so they are reported outside tool_failures.
    tool_recovery: {
      outcome_unknown: sessions.reduce((n, s) => n + s.tool_recovery.outcome_unknown, 0),
      not_started: sessions.reduce((n, s) => n + s.tool_recovery.not_started, 0),
    },
    tokens: aggregateTokens(sessions),
  }
  const jobCount = (key) => sessions.reduce((n, s) => n + (s.job_counts?.[key] || 0), 0)
  const kindTotals = new Map(), causeTotals = new Map()
  for (const s of sessions) {
    for (const [k, v] of s.job_counts.by_kind) count(kindTotals, k, v)
    for (const [k, v] of s.job_counts.by_cause) count(causeTotals, k, v)
  }
  totals.jobs = {
    registered: jobCount('registered'), settled: jobCount('settled'),
    completed: jobCount('completed'), failed: jobCount('failed'),
    killed: jobCount('killed'), pending: jobCount('pending'),
    inherited: jobCount('inherited'), inherited_pending: jobCount('inherited_pending'),
    producer_reported: jobCount('producer_reported'), unreported: jobCount('unreported'),
    teardown: jobCount('teardown'), duration_negative: jobCount('duration_negative'),
    detail_present: jobCount('detail_present'), busy_turn_ends: jobCount('busy_turn_ends'),
    unpaired_settlement: jobCount('unpaired_settlement'),
    by_kind: publicCounts(kindTotals, opts, 'kind'), by_cause: dict(causeTotals),
    measurement: 'recorded',
    completion_scope: 'registry-or-producer-outcome; not user-task completion or resource release',
  }
  totals.working_directory_changes = sessions.reduce((n, s) => n + (s.cwd_changes || 0), 0)
  totals.working_directory_inherited_changes = sessions.reduce((n, s) => n + (s.cwd_changes_inherited || 0), 0)
  totals.cross_project_sessions = sessions.filter((s) => s.cwd_cross_project).length
  totals.cwd_invalid_changes = sessions.reduce((n, s) => n + (s.cwd_invalid_changes || 0), 0)
  totals.cwd_changes_same_as_previous = sessions.reduce((n, s) => n + (s.cwd_changes_same_as_previous || 0), 0)
  const formTotals = new Map()
  for (const s of sessions) for (const [k, v] of s.cwd_platform_forms) count(formTotals, k, v)
  totals.cwd_platform_forms = dict(formTotals)
  const delegationKeys = ['dispatches','settlements','completion_notices','relays_received','relays_sent',
    'workflow_runs_started','workflow_runs_ended','workflow_agents_started','workflow_agents_ended']
  totals.delegation = Object.fromEntries(delegationKeys.map((key) => [key, sessions.reduce((n, s) => n + (s.delegation[key] || 0), 0)]))
  const dispatchTotals = new Map()
  for (const s of sessions) for (const [k, v] of s.delegation.dispatches_by_tool) count(dispatchTotals, k, v)
  totals.delegation.dispatches_by_tool = dict(dispatchTotals)
  totals.delegation.measurement = 'recorded-source-kinds; delivery and turn end are not completion'
  const memberPhaseTotals = new Map(), taskStatusTotals = new Map()
  for (const s of sessions) {
    for (const [k, v] of s.team_summary.members_by_phase) count(memberPhaseTotals, k, v)
    for (const [k, v] of s.team_summary.tasks_by_status) count(taskStatusTotals, k, v)
  }
  totals.team = {
    members: sessions.reduce((n, s) => n + s.team_summary.members, 0),
    tasks: sessions.reduce((n, s) => n + s.team_summary.tasks, 0),
    task_transitions: sessions.reduce((n, s) => n + s.team_summary.task_transitions, 0),
    mailbox_legacy: sessions.reduce((n, s) => n + s.team_summary.mailbox_legacy, 0),
    mode_changes: sessions.reduce((n, s) => n + (s.team_summary.mode_changes || 0), 0),
    members_by_phase: publicCounts(memberPhaseTotals, opts, 'phase'),
    tasks_by_status: publicCounts(taskStatusTotals, opts, 'status'),
    measurement: 'last-wins roster/task snapshots; not Lead task completion',
  }
  totals.llm_retry_chains = new Set(sessions.flatMap((s) => [...s.llm_retry_chains])).size
  totals.plugin_records = {...coverage.plugin_records}
  const projects = [...groupBy(sessions, 'projectId')]
    .map(([projectId, ss]) => ({
      project: ss[0].project,
      project_id: projectId,
      sessions: ss.length,
      turns: ss.reduce((n, s) => n + s.turn_ids.size, 0),
      active_hours: round(sum(ss, 'duration_ms') / 3600000),
      tool_calls: sum(ss, 'tool_calls'),
      tool_failures: sum(ss, 'tool_failures'),
      total_tokens: aggregateTokens(ss).total_tokens,
      top_tools: ranked(mergeCounts(ss, 'tool_counts'))
        .slice(0, 5)
        .map(([n]) => n),
    }))
    .sort((a, b) => b.sessions - a.sessions || b.tool_calls - a.tool_calls)
  const families = [...groupBy(sessions, 'family')]
    .map(([id, ss]) => {
      // Order by the projected id that is actually emitted, so cached and
      // fresh parses (and both runtimes) share one total order.
      const sorted = [...ss].sort(
        (a, b) =>
          a.time - b.time ||
          identifier(a.rawId, opts, 'rollout').localeCompare(
            identifier(b.rawId, opts, 'rollout'),
          ),
      ),
        root = sorted.find((s) => s.role === 'root_task') || sorted[0],
        row = rowFor.get(root),
        latencies = sorted.flatMap((s) => s.assistant_latencies),
        roles = groupBy(sorted, 'role')
      return {
        task_family_id: identifier(id, opts, 'task'),
        root_rollout_id: root.role === 'root_task' ? row.rollout_id : null,
        date: row.date,
        project: row.project,
        project_id: root.projectId,
        platform: row.platform,
        title: row.title,
        work_area: root.work_area,
        meta_analysis: ss.some((s) => s.meta_analysis),
        user_messages: sum(ss, 'user_messages'),
        correction_messages: sum(ss, 'correction_messages'),
        complexity_score: round(sum(ss, 'complexity_score')),
        rollout_count: ss.length,
        rollout_ids: sorted.map((s) => identifier(s.rawId, opts, 'rollout')),
        role_counts: Object.fromEntries(
          [...roles].map(([r, ss]) => [r, ss.length]),
        ),
        role_token_totals: Object.fromEntries(
          [...roles].map(([r, ss]) => [r, aggregateTokens(ss)]),
        ),
        tokens: aggregateTokens(ss),
        tool_calls: sum(ss, 'tool_calls'),
        structured_failures: sum(ss, 'tool_failures'),
        text_error_signals: sum(ss, 'text_error_signals'),
        diagnostic_nonzero: sum(ss, 'diagnostic_nonzero'),
        failure_causes: dict(mergeCounts(ss, 'failure_causes')),
        retry_classification: {
          unchanged: sum(ss, 'unchanged_retries'),
          after_state_change: sum(ss, 'state_change_retries'),
          polling: sum(ss, 'polling_retries'),
        },
        completion: {
          log_completed:
            root.role === 'root_task'
              ? root.completion.log_completed
              : 'unknown',
          verified_completed: ss.some((s) => s.verification_successes)
            ? 'yes'
            : ss.some((s) => s.verification_failures)
              ? 'no'
              : 'unknown',
          accepted:
            root.role === 'root_task' ? root.completion.accepted : 'unknown',
        },
        timing: {
          first_response_seconds: round(latencies[0] || 0),
          median_response_seconds: round(median(latencies)),
          p90_response_seconds: round(percentile(latencies, 0.9)),
          observed_wall_seconds: round(
            (Math.max(...ss.map((s) => s.end)) -
              Math.min(...ss.map((s) => s.start))) /
              1000,
          ),
          active_seconds: round(sum(ss, 'duration_ms') / 1000),
          tool_run_seconds: round(sum(ss, 'tool_run_seconds')),
          wait_seconds: round(sum(ss, 'wait_seconds')),
          action_reviewer_active_seconds_proxy: 0,
          measurement: {
            first_response_seconds: 'measured',
            median_response_seconds: 'measured',
            p90_response_seconds: 'measured',
            observed_wall_seconds: 'measured',
            active_seconds: 'proxy',
            tool_run_seconds: 'proxy',
            wait_seconds: 'proxy',
            action_reviewer_active_seconds_proxy: 'proxy',
          },
        },
        classification_basis: 'structured',
      }
    })
    .sort(
      (a, b) =>
        b.date.localeCompare(a.date) ||
        b.task_family_id.localeCompare(a.task_family_id),
    )
  coverage.task_families_without_root = families.filter(
    (f) => !f.root_rollout_id,
  ).length
  const distribution = (key) =>
    [...groupBy(sessions, key)].map(([name, ss]) => ({
      [key]: name,
      rollouts: ss.length,
      task_families: new Set(ss.map((s) => s.family)).size,
      tokens: aggregateTokens(ss),
      total_token_share: round(
        aggregateTokens(ss).total_tokens /
          Math.max(1, totals.tokens.total_tokens),
        4,
      ),
      tool_calls: sum(ss, 'tool_calls'),
      structured_failures: sum(ss, 'tool_failures'),
    }))
  const top = (key, label, limit = 12) =>
    ranked(mergeCounts(sessions, key))
      .slice(0, limit)
      .map(([name, count]) => ({
        [label]: sanitize(name, 'redacted', 100),
        count,
      }))
  const usage = {
    session_types: [...groupBy(sessions, 'session_type')]
      .map(([type, ss]) => ({ type, count: ss.length }))
      .sort((a, b) => b.count - a.count),
    top_tools: top('tool_counts', 'tool'),
    file_types: top('file_extensions', 'extension'),
    skill_mentions: top('skill_mentions', 'skill'),
    skill_usage: top('skill_counts', 'skill', 10),
    plugin_usage: top('mcp_server_counts', 'name', 10),
    hours_local: Array.from({ length: 24 }, (_, hour) => ({
      hour,
      count: rows.filter((s) => s.start_hour_local === hour).length,
    })),
    weekdays: Array.from({ length: 7 }, (_, weekday) => ({
      weekday,
      count: rows.filter((s) => s.weekday === weekday).length,
    })),
  }
  const prompts = sessions.flatMap((s) => s.prompt_lengths),
    turns = rows.map((s) => s.turns),
    overlap = new Set()
  let pairs = 0,
    active = 0,
    maximum = 0
  const intervals = sessions.filter((s) => s.end > s.start)
  for (let i = 0; i < intervals.length; i++)
    for (let j = i + 1; j < intervals.length; j++)
      if (
        Math.max(intervals[i].start, intervals[j].start) <
        Math.min(intervals[i].end, intervals[j].end)
      ) {
        overlap.add(i)
        overlap.add(j)
        pairs++
      }
  for (const [, delta] of intervals
    .flatMap((s) => [
      [s.start, 1],
      [s.end, -1],
    ])
    .sort((a, b) => a[0] - b[0] || a[1] - b[1])) {
    active += delta
    maximum = Math.max(maximum, active)
  }
  const interaction = {
    average_turns_per_session: round(
      totals.turns / Math.max(1, sessions.length),
    ),
    median_turns_per_session: round(median(turns)),
    median_prompt_chars: Math.trunc(median(prompts)),
    p90_prompt_chars: Math.trunc(percentile(prompts, 0.9)),
    correction_like_messages: totals.correction_messages,
    correction_rate_per_user_message: round(
      totals.correction_messages / Math.max(1, totals.user_messages),
    ),
    clarification_requests: totals.clarification_requests,
    aborted_turn_rate: round(totals.aborted_turns / Math.max(1, totals.turns)),
    tool_calls_per_turn: round(totals.tool_calls / Math.max(1, totals.turns)),
    multi_agent_sessions: sessions.filter((s) => s.subagents > 0).length,
    long_running_sessions: sessions.filter((s) => s.duration_ms >= 1800000)
      .length,
    quick_check_sessions: sessions.filter(
      (s) => s.session_type === 'quick_check',
    ).length,
    median_assistant_latency_seconds: round(
      median(sessions.flatMap((s) => s.assistant_latencies)),
    ),
    median_user_response_seconds: round(
      median(sessions.flatMap((s) => s.user_responses)),
    ),
    overlapping_sessions: overlap.size,
    overlap_pairs: pairs,
    max_concurrent: maximum,
  }
  const frictions = [
    ['tool_failures', 'tool_failures'],
    ['aborted_turns', 'aborted_turns'],
    ['repeated_retries_after_failure', 'unchanged_retries'],
    ['retries_after_state_change', 'state_change_retries'],
    ['polling_retries', 'polling_retries'],
    ['permission_blocks', 'permission_blocks'],
    ['failed_patches', 'failed_patches'],
    ['llm_retries', 'llm_retries'],
    ['denied_approvals', 'denied_approvals'],
  ]
    .map(([signal, key]) => ({
      signal,
      count: totals[key],
      affected_sessions: sessions.filter((s) => s[key] > 0).length,
      ...(key === 'tool_failures'
        ? {
            top_tools: ranked(mergeCounts(sessions, 'failure_tools'))
              .slice(0, 5)
              .map(([n]) => n),
          }
        : {}),
    }))
    .filter((f) => f.count)
  const areas = [...groupBy(rows, 'work_area')]
    .map(([area, ss]) => ({
      area,
      sessions: ss.length,
      turns: sum(ss, 'turns'),
      active_hours: round(sum(ss, 'active_minutes') / 60),
      tool_calls: sum(ss, 'tool_calls'),
      examples: [
        ...new Set(
          [...ss]
            .sort((a, b) => b.complexity_score - a.complexity_score)
            .map((s) => s.title),
        ),
      ]
        .filter(
          (t) =>
            ![
              'Content omitted',
              '内容已省略',
              'No usable title',
              '未提供可用标题',
            ].includes(t),
        )
        .slice(0, 3),
    }))
    .sort((a, b) => b.sessions - a.sessions || b.tool_calls - a.tool_calls)
  const providerMap = new Map(),
    modelMap = new Map()
  for (const s of sessions)
    for (const key of s.provider_models.keys()) {
      const raw = JSON.parse(key), p = publicCategory(raw[0], opts, 'provider'), m = publicCategory(raw[1], opts, 'model')
      const publicKey = JSON.stringify([p, m])
      if (!providerMap.has(p)) providerMap.set(p, new Set())
      providerMap.get(p).add(s.rawId)
      if (!modelMap.has(publicKey)) modelMap.set(publicKey, new Set())
      modelMap.get(publicKey).add(s.rawId)
    }
  const provider_models = [...modelMap].map(([key, ids]) => {
    const [p, m] = JSON.parse(key)
    return {
      provider: p,
      model: m,
      sessions: ids.size,
    }
  })
  const providers = [...providerMap].map(([p, ids]) => ({
    provider: p,
    sessions: ids.size,
    models: provider_models
      .filter((m) => m.provider === p)
      .map(({ model, sessions }) => ({ model, sessions })),
  }))
  const en = opts.locale === 'en',
    ru = opts.locale === 'ru',
    warnings = []
  const locale = ru ? 'ru' : en ? 'en' : 'zh-CN'
  if (sessions.length > 0 && sessions.length < 5)
    warnings.push(t(locale, 'native.warning.few_sessions'))
  if (
    coverage.malformed_lines ||
    Object.keys(coverage.unknown_record_types).length
  )
    warnings.push(t(locale, 'native.warning.malformed'))
  if (coverage.partial_sessions)
    warnings.push(
      t(locale, 'native.warning.partial', {
        count: coverage.partial_sessions,
      }),
    )
  if (totals.assistant_attempts)
    warnings.push(
      t(locale, 'native.warning.attempts', {
        count: totals.assistant_attempts,
      }),
    )
  if (totals.semantic_shadowed_messages)
    warnings.push(t(locale, 'native.warning.shadowed'))
  const excerpts = [],
    seen = new Set(),
    perProject = new Map(),
    perSession = new Map(),
    complex = [...sessions].sort(
      (a, b) => b.complexity_score - a.complexity_score,
    )
  const add = (s, e) => {
    if (
      !e ||
      !e.text ||
      seen.has(e.text) ||
      excerpts.length >= 80 ||
      (perProject.get(s.projectId) || 0) >= 20 ||
      (perSession.get(s) || 0) >= 2
    )
      return
    seen.add(e.text)
    count(perProject, s.projectId)
    count(perSession, s)
    excerpts.push({
      ...e,
      rollout_id: identifier(s.rawId, opts, 'rollout'),
      project: s.project,
      project_id: s.projectId,
      date: calendarInZone(s.time, opts.report_timezone).date,
      status: s.status,
      work_area: s.work_area,
      role: s.role,
      platform: s.platform,
      task_family_id: identifier(s.family, opts, 'task'),
    })
  }
  for (const s of complex) {
    add(
      s,
      s.excerpts.find((e) => e.kind === 'prompt'),
    )
    if (excerpts.length >= 5) break
  }
  for (const s of [...sessions].sort(
    (a, b) =>
      Number(b.tool_failures + b.aborted_turns + b.permission_blocks > 0) -
        Number(a.tool_failures + a.aborted_turns + a.permission_blocks > 0) ||
      b.complexity_score - a.complexity_score ||
      b.time - a.time,
  ))
    for (const e of s.excerpts.filter((e) => e.kind === 'correction')) add(s, e)
  for (const s of complex) for (const e of s.excerpts) add(s, e)
  const recommendations = buildRecommendations(
    totals,
    interaction,
    coverage,
    projects,
    en,
    ru,
  )
  const completed = rows.filter((s) => s.status === 'completed')
  const dominant = projects[0]
  const strength = dominant
    ? t(locale, 'native.narrative.focus.text', {
        project: dominant.project,
        sessions: dominant.sessions,
        hours: dominant.active_hours,
        tools: dominant.tool_calls,
      })
    : t(locale, 'native.narrative.focus.empty')
  const narrative = {
    glance: [
      {
        label: t(locale, 'native.narrative.focus'),
        text: strength,
      },
      {
        label: t(locale, 'native.narrative.friction'),
        text: t(locale, 'native.narrative.friction.text', {
          failures: totals.tool_failures,
          retries: totals.unchanged_retries,
          blocks: totals.permission_blocks,
        }),
      },
      {
        label: t(locale, 'native.narrative.next_step'),
        text:
          recommendations[0]?.title ||
          t(locale, 'native.narrative.next_step.default'),
      },
    ],
    wins: [
      {
        title: t(locale, 'native.narrative.completed.title'),
        description: t(locale, 'native.narrative.completed.text', {
          completed: completed.length,
          rows: rows.length,
        }),
        evidence: t(locale, 'native.narrative.completed.evidence'),
      },
    ],
    horizon: [
      {
        title: t(locale, 'native.narrative.horizon.title'),
        possible: t(locale, 'native.narrative.horizon.possible'),
        starting_point: t(locale, 'native.narrative.horizon.starting_point'),
      },
    ],
  }
  const report = {
    schema: 'dsh-session-insights/1',
    schema_version: 1,
    analyzer_version: '0.11.1-v4-dsh030rc5.1',
    product: 'dsh-session-insights',
    runtime: 'dsh',
    generated_at: new Date(opts.now).toISOString(),
    scope: {
      runtime: 'dsh',
      project: opts.project ? projectLabel(opts.project) : null,
      privacy_mode:
        opts.privacy === 'metrics'
          ? 'metrics_only'
          : opts.privacy === 'redacted'
            ? 'redacted_sample'
            : 'local_content',
      analysis_privacy_mode:
        opts.privacy === 'metrics'
          ? 'metrics'
          : opts.analysis_privacy || opts.privacy,
      analysis_depth: opts.analysis_depth,
      locale: opts.locale,
      report_timezone: opts.report_timezone,
      max_excerpts: opts.privacy === 'metrics' ? 0 : 80,
    },
    coverage,
    totals,
    measurement_contract: {
      tokens:
        'Usage deduplicated per (turn,step); uncached+cacheRead+cacheWrite+output; reasoning is an output subdivision, not added twice. Not billing or quota.',
      attempts:
        'Attempts commit no visible reply. Attempts with usage samples are counted. Sample usage is excluded from token totals; missing usage is not estimated.',
      injected_context:
        'Only human user messages count as work. System and synthetic context are not evidence.',
      timing: 'Wall time measured; active/tool/wait time are proxies.',
      causality: 'Recommendations are inferred, not verified outcomes.',
      failure_rule_version: '5.2.0-native',
      patches: 'not_applicable',
    },
    task_family_totals: {
      task_families: families.length,
      rollouts: sessions.length,
      root_tasks: sessions.filter((s) => s.role === 'root_task').length,
      verified_completed: families.filter(
        (f) => f.completion.verified_completed === 'yes',
      ).length,
      accepted: families.filter((f) => f.completion.accepted === 'yes').length,
    },
    role_metrics: distribution('role'),
    platform_metrics: distribution('platform'),
    projects,
    work_areas: areas,
    usage_profile: usage,
    interaction_metrics: interaction,
    friction_signals: frictions,
    narrative,
    recommendations,
    visualization_capabilities: {
      time_comparison: 'selected_range_halves',
      work_area_drilldown: true,
      recommendation_tracking: 'browser_local_storage',
    },
    workflow_candidates: [...rows]
      .sort((a, b) => b.complexity_score - a.complexity_score)
      .slice(0, 5),
    rollout_summaries: rows,
    session_summaries: rows,
    task_families: families,
    excerpts,
    warnings,
    providers,
    provider_models,
  }
  return { report, sessions, options: opts }
}
function buildRecommendations(totals, metrics, coverage, projects, en, ru) {
  const locale = ru ? 'ru' : en ? 'en' : 'zh-CN'
  const rows = []
  const add = (id, key, priority, params) => {
    rows.push({
      id: 'rec-' + hash(id).slice(0, 12),
      feature: t(locale, `rec.${key}.feature`, params),
      title: t(locale, `rec.${key}.title`, params),
      why: t(locale, `rec.${key}.action`, params),
      evidence: t(locale, `rec.${key}.evidence`, params),
      action: t(locale, `rec.${key}.action`, params),
      copy_prompt: t(locale, `rec.${key}.action`, params),
      priority,
    })
  }
  if (totals.tool_failures || totals.unchanged_retries)
    add('verification', 'verification', 'high', {
      failures: totals.tool_failures,
      retries: totals.unchanged_retries,
    })
  if (totals.permission_blocks)
    add('permissions', 'permissions', 'high', {
      blocks: totals.permission_blocks,
    })
  if (metrics.correction_rate_per_user_message >= 0.12)
    add('task-contract', 'task_contract', 'high', {
      messages: metrics.correction_like_messages,
    })
  if (
    coverage.partial_sessions ||
    totals.aborted_turns ||
    metrics.long_running_sessions
  )
    add('checkpoints', 'checkpoints', 'medium', {
      partial_sessions: coverage.partial_sessions,
      aborted_turns: totals.aborted_turns,
    })
  if (projects[0]?.sessions >= 5)
    add('reusable-skill', 'reusable_skill', 'medium', {
      project: projects[0].project,
      sessions: projects[0].sessions,
    })
  return rows
}
export const analysisInternals = { identifier, canonical, regex, groupBy, truncate }
// Canonical selection-scope key for a project path: forward slashes, no
// trailing separator, case-folded for Windows drives (and on Windows itself),
// so a recorded run scope and a later resume request compare equal.
// Lexically collapse `.` and `..` segments without touching the filesystem:
// a historical project directory may not exist, so realpath is never part of
// identity. UNC anchors keep //server/share; `..` at an absolute anchor stays
// at the anchor. Mirrors the Python lexically_resolve_path.
export function lexicallyResolvePath(value) {
  const path = String(value).replace(/\\/g, '/')
  let prefix, rest
  if (/^[A-Za-z]:\//.test(path)) {
    prefix = path.slice(0, 3)
    rest = path.slice(3)
  } else if (path.startsWith('//')) {
    const parts = path.slice(2).split('/')
    const server = parts[0] || ''
    const share = parts[1] || ''
    prefix = share ? `//${server}/${share}` : `//${server}`
    rest = parts.slice(2).join('/')
  } else if (path.startsWith('/')) {
    prefix = '/'
    rest = path.slice(1)
  } else {
    prefix = ''
    rest = path
  }
  const segments = []
  for (const segment of rest.split('/')) {
    if (segment === '' || segment === '.') continue
    if (segment === '..') {
      if (segments.length && segments.at(-1) !== '..') segments.pop()
      else if (prefix) continue
      else segments.push(segment)
      continue
    }
    segments.push(segment)
  }
  if (!segments.length) return prefix || '/'
  return (prefix ? prefix.replace(/\/+$/, '') + '/' : '') + segments.join('/')
}

export function normalizeProjectKey(value, platform = process.platform) {
  const original = String(value).replace(/\\/g, '/')
  const collapsed = lexicallyResolvePath(original)
  const normalized = collapsed.replace(/\/+$/, '') || '/'
  if (/^[A-Za-z]:\//.test(original)) {
    // A bare drive root keeps its trailing slash (c:/); a drive path folds.
    return (/^[A-Za-z]:$/.test(normalized) ? normalized + '/' : normalized).toLowerCase()
  }
  return platform === 'win32' ? normalized.toLowerCase() : normalized
}
