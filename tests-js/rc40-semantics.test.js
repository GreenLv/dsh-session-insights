import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import test from 'node:test'
import {buildReport} from '../plugin/lib/analyzer.js'

const rows = readFileSync(new URL('../tests/fixtures/synthetic-session.jsonl', import.meta.url), 'utf8')
  .trim().split('\n').map(JSON.parse)
const stamp = rows[0].createdAt
const options = {now: stamp + 86400000, locale: 'en', report_timezone: 'UTC'}
const environmentId = '45a5d531-bc63-4bc7-8862-29b73ad66c39'

function snapshot() {
  const [session, ...events] = structuredClone(rows)
  delete session.type
  return {session, events, inheritedEventCount: 0}
}

function append(value, type, data, fields = {}) {
  const event = {type, seq: value.events.length, time: value.events.at(-1).time, data, ...fields}
  value.events.push(event)
  return event
}

test('environment references preserve reports and other required events still fail', () => {
  const original = snapshot()
  const followed = structuredClone(original)
  append(followed, 'environment/change', {id: environmentId})
  for (const privacy of ['metrics', 'redacted', 'local']) {
    const runOptions = {...options, privacy}
    const built = buildReport([followed], runOptions)
    assert.deepEqual(built.report, buildReport([original], runOptions).report, privacy)
    assert.ok(!JSON.stringify(built).includes(environmentId), privacy)
  }

  append(followed, 'example/required', {})
  assert.throws(() => buildReport([followed], options), /unknown required V4 event/)
})

test('a fork during the first turn counts only the child work', () => {
  const child = snapshot()
  Object.assign(child.session, {
    id: 'synthetic-first-turn-child',
    isSeeded: true,
    origin: 'subagent',
    parentSession: rows[0].id,
    delegationDepth: 1,
  })
  child.events = child.events.slice(0, 1) // The parent's active turn, before its first step.
  append(child, 'environment/change', {id: environmentId})
  const queued = structuredClone(rows[3].data)
  queued.content[0].text = 'Parent input still queued.'
  append(child, 'user/message', queued, {surfaceOp: 'append'})
  child.inheritedEventCount = child.events.length
  append(child, 'session/end-seed', {inherited: true})
  append(child, 'turn/end', {turn: 1, reason: {kind: 'forked'}})
  append(child, 'turn/start', {turn: 2})
  append(child, 'step/start', {turn: 2, step: 1})
  append(child, 'user/message', structuredClone(rows[7].data), {surfaceOp: 'append'})
  append(child, 'step/end', {turn: 2, step: 1})
  append(child, 'turn/end', {turn: 2, reason: {kind: 'completed'}})

  const {report, sessions: [session]} = buildReport([child], options)
  assert.equal(report.session_summaries[0].turns, 1)
  assert.equal(session.task_complete, 1)
  assert.equal(session.user_messages, 1)
  assert.deepEqual(session.messages.map(item => item.text), ['Keep the change narrow.'])

  child.inheritedEventCount--
  assert.throws(() => buildReport([child], options), /inherited cut/)
})

test('compaction and attempt diagnostics preserve the surface and delivered usage', () => {
  const value = snapshot()
  const baseline = buildReport([value], options).report
  const compaction = {compactionId: 'synthetic-compaction', turn: null}
  const start = append(value, 'compaction/start', compaction)
  const summary = [{type: 'text', text: 'Synthetic compaction checkpoint.'}]
  const summaryEvent = append(value, 'compaction/summary', {
    compactionId: compaction.compactionId,
    provider: 'synthetic-provider',
    model: 'synthetic-model',
    summary,
    shadowedRange: {start: 2, end: 5},
    shadowedSeqs: [2, 3, 5],
    omittedSeqs: [2],
    toolResultLimits: {thresholdChars: 10, headChars: 2, tailChars: 2},
    shadowedTokenCount: 30,
  })
  append(value, 'user/message', {
    id: 'synthetic-checkpoint',
    role: 'user',
    source: {kind: 'compact-checkpoint', compactionId: compaction.compactionId},
    content: summary,
  }, {
    surfaceOp: {op: 'replace', startSeq: 2, endSeq: 5},
    sourceEventSeqs: [start.seq, summaryEvent.seq, ...summaryEvent.data.shadowedSeqs],
  })
  append(value, 'compaction/end', compaction)
  append(value, 'turn/start', {turn: 2})
  append(value, 'step/start', {turn: 2, step: 1})
  const attemptTime = value.events.at(-1).time
  append(value, 'assistant/attempt', {turn: 2, step: 1, stream: [
    {type: 'text-chunks', time0: attemptTime, index: 0, dt: [0], texts: ['Undelivered attempt text.']},
    {type: 'chunk', time: attemptTime, chunk: {type: 'usage', usage: {inputTokens: 999}}},
    {type: 'chunk', time: attemptTime, chunk: {type: 'finish', reason: {kind: 'error', failure: {
      code: 'SYNTHETIC', message: 'Synthetic failure', traceId: 'synthetic-provider-trace',
    }}}},
  ]})
  append(value, 'step/end', {turn: 2, step: 1})
  append(value, 'turn/end', {turn: 2, reason: {kind: 'error'}})

  const {report, sessions: [session]} = buildReport([value], options)
  assert.equal(report.coverage.surface_replacements, 1)
  assert.equal(session.compaction_shadowed_events, 3)
  assert.equal(report.totals.assistant_attempts_with_usage, 1)
  for (const metric of ['assistant_messages', 'tokens', 'tool_calls'])
    assert.deepEqual(report.totals[metric], baseline.totals[metric], metric)
  assert.deepEqual(session.messages.map(item => item.text), ['Keep the change narrow.'])
  assert.ok(!JSON.stringify({report, session}).includes('synthetic-provider-trace'))
})
