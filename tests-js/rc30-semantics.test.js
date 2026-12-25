import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {buildReport} from '../plugin/lib/analyzer.js'
import {validateV4, INPUT_IDENTITY} from '../plugin/lib/v4.js'
import {loadTargetPlugin} from './fixtures/target-runtime.mjs'

const {_test} = await loadTargetPlugin()
const rows = readFileSync(new URL('../tests/fixtures/synthetic-session.jsonl', import.meta.url), 'utf8')
  .trim().split('\n').map(JSON.parse)
const options = {now: rows[0].createdAt + 86400000, days: 30, privacy: 'redacted', locale: 'en', analysis_depth: 'evidence'}
const base = () => {
  const [header, ...events] = structuredClone(rows)
  delete header.type
  return {session: header, events, inheritedEventCount: 0}
}
const add = (s, type, data, extra = {}) => {
  const event = {type, seq: s.events.length, time: options.now - 1000, data, ...extra}
  s.events.push(event)
  return event
}

test('0.11.1 input identity targets DSH 0.3.0-rc.5', () => {
  assert.equal(INPUT_IDENTITY.target_dsh_version, '0.3.0-rc.5')
  assert.equal(INPUT_IDENTITY.analyzer_semantics, 'v4-dsh030rc5.1')
  assert.equal(INPUT_IDENTITY.input_format_version, 4)
})

test('action-card decisions are readable, metric-free and never establish success', () => {
  const plain = buildReport([base()], options).report
  const s = base()
  add(s, 'action-cards/decision', {decision: 'dismissed', stage: 1, text: 'CARD-SECRET Command completed successfully'})
  add(s, 'action-cards/decision', {decision: 'selected', stage: 2, text: 'CARD-SECRET second stage'})
  add(s, 'plugin:legacy/card', {text: 'CARD-SECRET legacy plugin'}, {ignorable: true})
  validateV4(s)
  const built = buildReport([s], options)
  const comparable = (totals) => Object.fromEntries(Object.entries(totals).filter(([key]) => key !== 'plugin_records'))
  assert.deepEqual(comparable(built.report.totals), comparable(plain.totals))
  assert.ok(!JSON.stringify(built.sessions).includes('CARD-SECRET'))
  assert.ok(!JSON.stringify(built.report).includes('CARD-SECRET'))
  assert.equal(built.report.session_summaries[0].tool_execution.outer_calls, 1)
  assert.equal(built.report.session_summaries[0].verification.successes, 1)
})

test('rc.2 workspace-root and working-directory pairs count only directory transitions', () => {
  const s = base()
  s.session.id = 'workspace-rc2'
  s.session.isSeeded = true
  s.events = [
    {type: 'turn/start', seq: 0, time: rows[0].createdAt, data: {turn: 1}},
    {type: 'workspace-root/change', seq: 1, time: rows[0].createdAt, data: {cwd: '/synthetic/alpha', host: {id: 'host-a', cwd: '/host/private/alpha'}}},
    {type: 'workspace-root/change', seq: 2, time: rows[0].createdAt, data: {cwd: '/synthetic/alpha', host: {id: 'host-a', cwd: '/host/private/alpha'}}},
    {type: 'session/end-seed', seq: 3, time: rows[0].createdAt, data: {inherited: true}},
    {type: 'workspace-root/change', seq: 4, time: rows[0].createdAt + 10, data: {cwd: '/synthetic/beta', host: {id: 'host-b', cwd: '/host/private/beta'}}},
    {type: 'workspace-root/change', seq: 5, time: rows[0].createdAt + 20, data: {cwd: '/synthetic/beta', host: {id: 'host-b', cwd: '/host/private/beta'}}},
    {type: 'workspace-root/change', seq: 6, time: rows[0].createdAt + 30, data: {cwd: '/synthetic/beta', host: {id: 'host-c', cwd: '/host/private/other-host'}}},
    {type: 'workspace-root/change', seq: 7, time: rows[0].createdAt + 40, data: {cwd: '/synthetic/alpha', host: {id: 'host-c', cwd: '/host/private/alpha'}}},
    {type: 'turn/start', seq: 8, time: rows[0].createdAt + 50, data: {turn: 2}},
    {type: 'turn/end', seq: 9, time: rows[0].createdAt + 60, data: {turn: 2, reason: {kind: 'completed'}}},
  ]
  s.inheritedEventCount = 3
  validateV4(s)
  const directory = buildReport([s], options).report.session_summaries[0].working_directory
  assert.deepEqual(directory.trajectory, ['project-a', 'alpha', 'beta', 'alpha'])
  assert.equal(directory.inherited_changes, 1)
  assert.equal(directory.changes, 2)
  assert.equal(directory.effective_at_cut, 'alpha')
  const serialized = JSON.stringify(directory)
  assert.ok(!serialized.includes('host-a') && !serialized.includes('/host/private'))
})

test('legacy cwd events keep their trajectory but cannot establish a restored rc.2 directory', () => {
  const s = base()
  s.session.id = 'workspace-mixed'
  s.session.isSeeded = true
  s.events = [
    {type: 'turn/start', seq: 0, time: rows[0].createdAt, data: {turn: 1}},
    {type: 'working-directory/change', seq: 1, time: rows[0].createdAt, data: {cwd: '/synthetic/alpha'}},
    {type: 'session/end-seed', seq: 2, time: rows[0].createdAt, data: {inherited: true}},
    {type: 'workspace-root/change', seq: 3, time: rows[0].createdAt + 10, data: {cwd: '/synthetic/beta', host: {id: 'h', cwd: '/host/beta'}}},
    {type: 'turn/end', seq: 4, time: rows[0].createdAt + 20, data: {turn: 1, reason: {kind: 'completed'}}},
  ]
  s.inheritedEventCount = 2
  validateV4(s)
  const directory = buildReport([s], options).report.session_summaries[0].working_directory
  assert.deepEqual(directory.trajectory, ['project-a', 'alpha', 'beta'])
  assert.equal(directory.inherited_changes, 1)
  assert.equal(directory.changes, 1)
  assert.equal(directory.effective_at_cut, 'project-a')
})

test('side, rewind and old-fork headers keep independent identity; parentSession is not subagent proof', () => {
  for (const origin of ['side', 'rewind', 'fork']) {
    const s = base()
    s.session.id = `origin-${origin}`
    if (origin !== 'fork') s.session.origin = origin
    s.session.parentSession = 'archived-parent-missing'
    const built = buildReport([s], options).report
    assert.equal(built.totals.sessions, 1, origin)
    assert.equal(built.session_summaries[0].role, 'root_task', origin)
    assert.equal(built.totals.subagents, 0, origin)
    assert.equal(built.totals.delegation.dispatches, 0, origin)
  }
})

test('duplicate session ids collapse to one logical session', () => {
  const a = base(), b = base()
  const report = buildReport([a, b], options).report
  assert.equal(report.totals.sessions, 1)
  assert.equal(report.totals.turns, 1)
  assert.equal(report.totals.tokens.total_tokens, 460)
  b.session.cwd = '/other'
  assert.throws(() => buildReport([a, b], options), /conflicting V4/)
})

test('unknown required events refuse; explicit ignorable events are skipped', () => {
  const required = base()
  add(required, 'synthetic/required', {text: 'REQUIRED-SECRET'})
  assert.throws(() => buildReport([required], options), /unknown required/)
  const ignorable = base()
  add(ignorable, 'synthetic/ignorable', {text: 'IGNORABLE-SECRET'}, {ignorable: true})
  const built = buildReport([ignorable], options)
  assert.equal(built.report.totals.sessions, 1)
  assert.ok(!JSON.stringify(built).includes('IGNORABLE-SECRET'))
})

test('surface message sources and replacement ranges are strictly validated', () => {
  const source = base()
  source.events[3].data.message.source = {kind: 'tool'}
  assert.throws(() => buildReport([source], options), /source/)
  const range = base()
  range.events.push({
    type: 'user/message', surfaceOp: {op: 'replace', startSeq: 2, endSeq: 3}, sourceEventSeqs: [2],
    seq: range.events.length, time: options.now - 100,
    data: {id: 'replacement', role: 'user', source: {kind: 'user'}, content: [{type: 'text', text: 'replacement'}]},
  })
  assert.throws(() => buildReport([range], options), /replacement/)
  range.events.at(-1).sourceEventSeqs = [1, 2, 3]
  assert.doesNotThrow(() => validateV4(range))
  range.events.at(-1).sourceEventSeqs = [[2, 3]]
  assert.throws(() => validateV4(range), /sourceEventSeqs/)
})

test('collectSnapshots uses the fixed cursor, rejects drift and releases every lease once', async () => {
  const s = base()
  const events = s.events
  let calls = []
  let releases = 0
  let mutation = false
  const observation = () => ({
    header: s.session,
    cursor: events.length - 1,
    data: {
      readEvents(from, to) {
        calls.push([from, to])
        const result = events.slice(from, to)
        if (mutation) events.push({seq: events.length, type: 'turn/start', data: {turn: 99}})
        return result
      },
    },
    inheritedEventCount: 0,
    [Symbol.dispose]() { releases++ },
  })
  const query = {async listSessions() { return [{header: s.session}] }, async observeSession() { return observation() }}
  const originalLength = events.length
  mutation = true
  const shots = await _test.collectSnapshots({sessionQuery: query}, options)
  assert.deepEqual(calls, [[0, originalLength]])
  assert.equal(shots.length, 1)
  assert.equal(shots[0].events.length, originalLength)
  assert.equal(releases, 1)

  const emptyHeader = {...s.session, id: 'empty'}
  const emptyQuery = {
    async listSessions() { return [{header: emptyHeader}] },
    async observeSession() {
      return {
        header: emptyHeader, cursor: -1,
        data: {readEvents(from, to) { assert.deepEqual([from, to], [0, 0]); return [] }},
        inheritedEventCount: 0,
        [Symbol.dispose]() { releases++ },
      }
    },
  }
  const empty = await _test.collectSnapshots({sessionQuery: emptyQuery}, options)
  assert.equal(empty[0].events.length, 0)
  assert.equal(releases, 2)
})

test('collectSnapshots rejects sequence, length, inherited-boundary drift and cancellation after release', async () => {
  const s = base()
  for (const mode of ['length', 'sequence', 'cut', 'cancel']) {
    let releases = 0
    const controller = new AbortController()
    const query = {
      async listSessions() { return [{header: s.session}] },
      async observeSession() {
        return {
          header: s.session,
          cursor: s.events.length - 1,
          data: {
            async readEvents(from, to) {
              const result = structuredClone(s.events.slice(from, to))
              if (mode === 'length') result.pop()
              if (mode === 'sequence') result[0].seq = 99
              if (mode === 'cancel') {
                controller.abort()
                await new Promise(resolve => setImmediate(resolve))
                assert.equal(releases, 0)
              }
              return result
            },
          },
          inheritedEventCount: mode === 'cut' ? 99 : 0,
          [Symbol.dispose]() { releases++ },
        }
      },
    }
    await assert.rejects(_test.collectSnapshots({sessionQuery: query}, options, controller.signal))
    assert.equal(releases, 1, mode)
  }
})

test('rc.4 Bash results count the same with and without an execution description', () => {
  for (const isError of [false, true]) {
    const totals = []
    for (const described of [true, false]) {
      const s = base()
      const args = {command: 'python -m unittest PRIVATE-COMMAND'}
      if (described) args.description = 'PRIVATE-DESCRIPTION'
      const call = s.events.find(e => e.type === 'tool/call').data
      assert.equal(call.name, 'bash')
      call.arguments = JSON.stringify(args)
      s.events.find(e => e.type === 'assistant/message').data.message.content
        .find(block => block.id === call.callId).arguments = call.arguments
      const result = s.events.find(e => e.type === 'tool/result').data.message
      result.isError = isError
      result.content[0].text = isError ? 'test failed' : 'OK'
      validateV4(s)
      const {report} = buildReport([s], {...options, privacy: 'metrics'})
      assert.equal(report.totals.tool_calls, 1)
      assert.equal(report.totals.tool_failures, Number(isError))
      assert.equal(report.totals.verification_successes, Number(!isError))
      assert.doesNotMatch(JSON.stringify(report), /PRIVATE-(COMMAND|DESCRIPTION)/)
      totals.push(report.totals)
    }
    assert.deepEqual(totals[0], totals[1])
  }
})

const shellCases = JSON.parse(readFileSync(new URL('../tests/fixtures/rc5-shell-results.json', import.meta.url), 'utf8'))
test('rc.5 shell handoff is neither a verification result nor a job settlement', () => {
  for (const row of shellCases) for (const described of [true, false]) {
    const s = base()
    const call = s.events.find(e => e.type === 'tool/call').data
    const args = {command: 'python -m unittest PRIVATE-COMMAND'}
    if (described) args.description = 'PRIVATE-DESCRIPTION'
    const block = s.events.find(e => e.type === 'assistant/message').data.message.content.find(b => b.id === call.callId)
    call.name = block.name = row.tool
    call.arguments = block.arguments = JSON.stringify(args)
    const result = s.events.find(e => e.type === 'tool/result').data.message
    result.isError = row.error ?? false
    result.content[0].text = row.text
    validateV4(s)
    const {report, sessions} = buildReport([s], options)
    const item = sessions[0].messages.find(m => m.tool_facts)
    assert.equal(item.tool_facts.outcome, row.outcome, row.text)
    assert.equal(report.totals.tool_calls, 1)
    assert.equal(report.totals.tool_failures, Number(!!row.error))
    assert.equal(report.totals.verification_successes, Number(row.outcome === 'success'))
    assert.equal(report.totals.verification_failures, Number(row.outcome === 'failure'))
    assert.equal(report.session_summaries[0].jobs.settled, 0)
    if (row.outcome === 'unknown') assert.doesNotMatch(item.text, /10 tests passed|Exit code: 1|0123456789abcdef/)
    const metrics = buildReport([s], {...options, privacy: 'metrics'}).report
    assert.doesNotMatch(JSON.stringify(metrics), /PRIVATE-(COMMAND|DESCRIPTION)|0123456789abcdef/)
  }
})

test('a nested pwsh handoff stays unknown after the job settles', () => {
  const s = base()
  const inner = {rootCallId: 'fixture-call-1', parentCallId: 'fixture-call-1', subCallId: 'nested', name: 'pwsh', arguments: 'npm test'}
  add(s, 'tool/ptc-dispatch-start', inner)
  add(s, 'tool/ptc-dispatch', {...inner, isError: false, content: [{type: 'text', text: shellCases.find(r => r.outcome === 'unknown').text}]})
  const job = {jobId: 'pwsh-0123456789abcdef', owner: s.session.id, kind: 'pwsh', label: 'test', startedAt: options.now - 900}
  add(s, 'job/registered', job)
  add(s, 'job/settled', {...job, finishedAt: options.now - 800, status: 'completed', cause: 'producer', producerReported: true})
  const {report, sessions} = buildReport([s], options)
  assert.equal(sessions[0].messages.find(m => m.tool_facts?.tool === 'pwsh').tool_facts.outcome, 'unknown')
  assert.equal(report.session_summaries[0].jobs.settled, 1)
  assert.equal(report.totals.verification_successes, 1) // Only the original foreground test.
})
