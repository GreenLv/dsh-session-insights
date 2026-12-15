import test from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, mkdtempSync, readFileSync, rmSync, statSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, dirname } from 'node:path'
import { loadTargetPlugin } from './fixtures/target-runtime.mjs'
import { Store, checkSize } from '../plugin/lib/storage.js'
import { renderReport, prepareSemantic, getBatch } from '../plugin/lib/semantic.js'
import { buildReport, toolGroup } from '../plugin/lib/analyzer.js'

const { apply, _test } = await loadTargetPlugin()
const MiB = 1024 * 1024
const [{ type, ...header }, ...events] = readFileSync('tests/fixtures/synthetic-session.jsonl', 'utf8')
  .trim().split('\n').map(JSON.parse)
const options = { ..._test.normalizeOptions({days: 7}), now: header.createdAt + 5000 }

function fixture(size, padding = 0) {
  let released = 0
  const entries = Array.from({length: size}, (_, i) => ({
    header: {...header, id: 'synthetic-' + i, createdAt: Date.now() - 60000},
  }))
  const rows = padding ? [...events, {type:'plugin:example', seq:10, time:header.createdAt+4000,
    ignorable:true, data:{text:'界' + 'x'.repeat(padding)}}] : events
  const sessionQuery = {
    listSessions:async () => entries,
    observeSession:async id => ({
      header:entries[Number(id.split('-')[1])].header,
      cursor:rows.length - 1,
      data:{cursor:rows.length - 1, async readEvents(from, to) { return rows.slice(from, to) }},
      inheritedEventCount:0,
      [Symbol.dispose]() { released++ },
    }),
  }
  return {sessionQuery, entries, rows, released: () => released}
}

function mount(t, ctx, config) {
  const home = mkdtempSync(join(tmpdir(), 'dsi-profile-')), old = process.env.DSH_HOME
  process.env.DSH_HOME = home
  let command, prepare, dispose
  apply({...ctx, effect(fn) { dispose = fn() },
    commands:{register(spec) { command = spec.handler }},
    tools:{register(spec) { if (spec.name === 'session_insights_prepare') prepare = spec.execute }},
  }, config)
  t.after(async () => {
    await dispose()
    if (old === undefined) delete process.env.DSH_HOME
    else process.env.DSH_HOME = old
    rmSync(home, {recursive:true, force:true})
  })
  return {command: rawInput => command({rawInput}), prepare, store: new Store()}
}

test('profile owns capacity, requests only narrow limits, oversized profiles are serialized', async t => {
  assert.deepEqual(_test.profileLimits(), {maxSessions:2000,maxInputMiB:64,workerHeapMiB:256,concurrency:2,queueLimit:8})
  const limits = _test.profileLimits({maxInputMiB:128,concurrency:4})
  assert.equal(limits.workerHeapMiB,512)
  assert.equal(limits.concurrency,1)
  for (const config of [{maxSessions:0},{maxSessions:20001},{maxInputMiB:513},{maxInputMiB:1.5},
    {workerHeapMiB:4097},{workerHeapMiB:511,maxInputMiB:128},{concurrency:5},{queueLimit:33}])
    assert.throws(() => _test.profileLimits(config), /integer/)
  const ctx = fixture(2)
  const {command,prepare} = mount(t,ctx,{maxSessions:2})
  await assert.rejects(prepare({max_sessions:3}),/max_sessions/)
  await assert.rejects(prepare({max_input_mib:65}),/max_input_mib/)
  await assert.rejects(prepare({resume:true,max_sessions:1}),/stored data/)
  assert.match((await command('--max-input-mib 2.5')).text,/integer/)
  assert.match((await command('--max-sessions 1 --deterministic')).text,/maxSessions=1/)
  assert.equal(ctx.released(),1)
})

test('cumulative UTF-8 budget accepts equality, rejects one extra byte and releases every lease', async () => {
  const ctx = fixture(2,1)
  const size = () => ctx.entries.reduce((n, {header:session}) =>
    n + Buffer.byteLength(JSON.stringify({session,events:ctx.rows,inheritedEventCount:0})),0)
  ctx.rows.at(-1).data.text += 'x'.repeat((MiB - size()) / 2)
  assert.equal(size(), MiB)
  const collect = () => _test.collectSnapshots(ctx,{...options,now:Date.now()},undefined,{maxInputMiB:1,maxSessions:2})
  assert.equal((await collect()).length,2)
  ctx.entries[1].header.cwd += 'x'
  await assert.rejects(collect(),/session 2: at least 1048577 bytes/)
  assert.equal(ctx.released(),4)
})

test('seven-day selection above 64 MiB fails by default and completes with a profile override', async t => {
  const ctx = fixture(4,16*MiB)
  await assert.rejects(_test.collectSnapshots(ctx,{...options,now:Date.now()}),/Cumulative input bound.*maxInputMiB=64/)
  const {command} = mount(t,ctx,{maxInputMiB:128})
  const result = await command('--days 7 --max-input-mib 65 --deterministic --no-open')
  assert.equal(result.kind,'success',result.text)
  assert.equal(JSON.parse(readFileSync(join(dirname(result.text),'report.json'))).totals.sessions,4)
  assert.ok(statSync(result.text).size < MiB)
  assert.equal(ctx.released(),8)
})

test('2000 sessions survive semantic prepare, resume and large compact report round trip', async t => {
  const ctx = fixture(2000)
  const {store,prepare} = mount(t,ctx)
  const run = JSON.parse((await prepare({days:7})).text).workdir
  assert.equal(ctx.released(),2000)
  assert.ok(statSync(join(run,'base-report.json')).size > 16*MiB)
  assert.equal(JSON.parse((await prepare({days:7,resume:true,workdir:run})).text).workdir,run)
  const report = store.read(run,'base-report.json')
  const output = renderReport(store,run,report)
  assert.equal(store.read(run,'report.json').totals.sessions,2000)
  assert.ok(statSync(output.report).size > 16*MiB)
  assert.throws(() => checkSize('manifest.json',Buffer.alloc(16*MiB+1)),/oversized artifact/)
  const other = store.create()
  assert.throws(() => renderReport(store,other,{scope:report.scope,text:'<'.repeat(6*MiB)}),/report.html/)
  assert.ok(!existsSync(join(other,'report.json')))
})

test('identical failed calls remain separately citable without exposing MCP namespace or arguments', t => {
  const {store} = mount(t,fixture(0))
  const rows = structuredClone(events)
  rows[4].data.name = 'mcp__private_server__query'
  rows[4].data.arguments = '{"key":"private-argument"}'
  rows[5].data.message.isError = true
  const [call,result] = structuredClone(rows.slice(4,6))
  call.data.callId = result.data.message.toolCallId = result.data.message.source.callId = 'next-call'
  result.data.message.id += '-2'
  rows.splice(6,0,call,result)
  rows.forEach((r,i) => { r.seq=i })
  const shots = [{session:header,events:rows,inheritedEventCount:0}]
  const built = buildReport(shots,options)
  assert.deepEqual(built.report.session_summaries[0].tool_activity.mcp,{calls:2,failures:2})
  const run = store.create()
  const prepared = prepareSemantic(store,run,built)
  const batch = getBatch(store,run,prepared.batches[0])
  const facts = batch.tasks[0].evidence.filter(e => e.tool_facts)
  assert.equal(new Set(facts.map(e => e.id)).size,2)
  assert.ok(facts.every(e => e.tool_facts.origin_hint === 'possible_mcp'))
  assert.doesNotMatch(JSON.stringify(facts),/private_server|private-argument/)
  assert.equal(toolGroup('fake_mcp__provider__tool'),'other')
  assert.equal(toolGroup('mcp__provider__'+'a'.repeat(64)),'other')
  for (const overrides of [{analysis_depth:'conversation'},{privacy:'metrics'}])
    assert.ok(!buildReport(shots,{...options,...overrides}).sessions[0].messages.some(m=>m.tool_facts))
})
