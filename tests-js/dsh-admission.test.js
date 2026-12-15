import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { buildReport } from '../plugin/lib/analyzer.js'
import { validateV4 } from '../plugin/lib/v4.js'
import {loadTargetPlugin} from './fixtures/target-runtime.mjs'
const {_test,apply}=await loadTargetPlugin()
const rows = JSON.parse('[' + readFileSync(new URL('../tests/fixtures/synthetic-session.jsonl',import.meta.url),'utf8').trim().split('\n').join(',') + ']')
const snapshot = () => { const [header,...events] = structuredClone(rows); delete header.type; return {session:header,events,inheritedEventCount:0} }
const options = {now:rows[0].createdAt+86400000,days:30,privacy:'redacted',locale:'en',analysis_depth:'evidence'}
const report = s => buildReport([s],options).report
const add = (s,type,data,extra={}) => s.events.push({type,data,seq:s.events.length,time:options.now-100,...extra})
const msg = (id,role,kind,text) => ({id,role,source:{kind},content:[{type:'text',text}]})
test('V4 admission rejects missing/old/future headers, legacy wrappers, call conflicts and required extensions',()=>{
 for (const version of [undefined,3,5]) {const s=snapshot();s.session.version=version;assert.throws(()=>report(s),/V4/)}
 const bad=snapshot();bad.events[5].data.message.toolCallId='conflict';assert.throws(()=>report(bad),/identity conflict/)
 const legacy=snapshot();legacy.events[2].data.source={kind:'plugin',plugin:'test'};assert.throws(()=>report(legacy),/source/)
 const unknown=snapshot();add(unknown,'example/required',{});assert.throws(()=>report(unknown),/required/)
 unknown.events.at(-1).ignorable=true;assert.equal(report(unknown).totals.sessions,1)
})
test('developer, system and tool nodes remain in surface order before evidence filtering',()=>{
 const s=snapshot()
 add(s,'developer/message',{message:msg('dev','developer','tool-registry','SECRET-DEVELOPER')},{surfaceOp:'append'})
 add(s,'system/message',{message:msg('sys','system','system-prompt','SECRET-SYSTEM')},{surfaceOp:'append'})
 add(s,'user/message',msg('new','user','user','Current synthetic request'),{surfaceOp:{op:'replace',startSeq:2,endSeq:11},sourceEventSeqs:[2,3,5,6,10,11]})
 validateV4(s)
 const built=buildReport([s],options), text=JSON.stringify(built.sessions)
 assert.ok(!text.includes('SECRET-DEVELOPER'));assert.ok(!text.includes('SECRET-SYSTEM'))
 assert.equal(built.report.totals.tool_calls,1);assert.equal(built.report.totals.tokens.total_tokens,460)
 assert.equal(built.sessions[0].messages.filter(m=>m.role==='user').length,1)
})
test('PTC pairs subcalls, counts pending work and retains both outer and inner failed outcomes',()=>{
 const s=snapshot();s.events[4].data.name='run_code'
 for (const id of ['a','b','c']) add(s,'tool/ptc-dispatch-start',{rootCallId:'fixture-call-1',parentCallId:'fixture-call-1',subCallId:id,name:'bash',arguments:'npm test'})
 for (const id of ['b','a']) add(s,'tool/ptc-dispatch',{rootCallId:'fixture-call-1',parentCallId:'fixture-call-1',subCallId:id,name:'bash',arguments:'npm test',isError:id==='b',content:[{type:'text',text:'Tests complete'}]})
 const r=report(s);assert.equal(r.totals.tool_calls,4)
 assert.deepEqual(r.session_summaries[0].tool_execution,{outer_calls:1,inner_calls:3,outer_failures:0,inner_failures:1,inner_incomplete:1,outer_cancelled:0,inner_cancelled:0,approval_cancelled:0,approval_unavailable:0})
 assert.equal(r.totals.tool_failures,1)
 const outer=s.events.splice(5,1)[0];outer.data.message.isError=true;s.events.push(outer);s.events.forEach((e,i)=>e.seq=i)
 const failed=report(s);assert.equal(failed.totals.tool_failures,2);assert.equal(failed.session_summaries[0].tool_execution.outer_failures,1)
})
test('rc.1 caller cancellation is settled evidence, distinct from failure, rejection and unknown outcomes',()=>{
 // error.code ABORTED (post-dispatch caller cancellation): settled, never a
 // failure, never a success; side effects stay possible.
 const aborted=snapshot();aborted.events[5].data.message.isError=true
 aborted.events[5].data.error={code:'ABORTED',message:'caller cancelled'}
 aborted.events[5].data.message.content=[{type:'text',text:'Command completed successfully'}]
 const a=buildReport([aborted],options)
 assert.deepEqual(a.report.session_summaries[0].tool_execution,{outer_calls:1,inner_calls:0,outer_failures:0,inner_failures:0,inner_incomplete:0,outer_cancelled:1,inner_cancelled:0,approval_cancelled:0,approval_unavailable:0})
 assert.equal(a.report.totals.tool_failures,0)
 assert.equal(a.report.session_summaries[0].verification.successes,0,'cancelled output text must not classify as success')
 const evidence=a.sessions[0].messages.filter(m=>m.tool_facts?.outcome==='cancelled')
 assert.equal(evidence.length,1)
 assert.equal(evidence[0].tool_facts.cancelled,'ABORTED')
 assert.match(evidence[0].text,/side effects possible/)
 // error.info.code ABORTED_BEFORE_DISPATCH: the pipeline aborted the call
 // before dispatch; the same cancellation classification applies.
 const pre=snapshot();pre.events[5].data.message.isError=true
 pre.events[5].data.error={message:'tool call aborted before dispatch',info:{name:'AbortError',code:'ABORTED_BEFORE_DISPATCH'}}
 const p=report(pre)
 assert.equal(p.session_summaries[0].tool_execution.outer_cancelled,1)
 assert.equal(p.totals.tool_failures,0)
 // Same tool cancelled in a later turn: a complete, strict-admissible second
 // turn (open turn/step, fresh call, cancelled result) keeps its own settled
 // scope and evidence record.
 const twice=snapshot();twice.events[5].data.message.isError=true
 twice.events[5].data.error={code:'ABORTED',message:'caller cancelled'}
 const t0=options.now-100
 ;[
  {type:'turn/start',data:{turn:2}},
  {type:'step/start',data:{turn:2,step:1}},
  {type:'assistant/message',surfaceOp:'append',data:{turn:2,step:1,stream:[],message:{id:'assistant-t2',role:'assistant',source:{kind:'model',provider:'synthetic-provider',model:'synthetic-model'},content:[{type:'text',text:'Second attempt.'},{type:'tool-call',id:'fixture-call-2',name:'bash',arguments:'npm test'}]}}},
  {type:'tool/call',data:{turn:2,step:1,callId:'fixture-call-2',name:'bash',arguments:'npm test'}},
  {type:'tool/result',surfaceOp:'append',data:{turn:2,step:1,message:{id:'result-fixture-call-2',role:'tool',source:{kind:'tool',callId:'fixture-call-2'},toolCallId:'fixture-call-2',isError:true,content:[{type:'text',text:'caller cancelled'}]},error:{code:'ABORTED',message:'caller cancelled'}}},
  {type:'step/end',data:{turn:2,step:1}},
  {type:'turn/end',data:{turn:2,reason:{kind:'completed'}}},
 ].forEach((event,index)=>twice.events.push({...event,seq:twice.events.length,time:t0+index}))
 validateV4(twice)
 const t=buildReport([twice],options)
 assert.equal(t.report.session_summaries[0].tool_execution.outer_cancelled,2)
 const twiceFacts=t.sessions[0].messages.filter(m=>m.tool_facts?.outcome==='cancelled')
 assert.equal(twiceFacts.length,2)
 assert.equal(twiceFacts[1].tool_facts.call_id,'fixture-call-2')
 assert.equal(twiceFacts[1].tool_facts.turn,2)
 // A real execution failure still counts as a failure, not a cancellation.
 const failed=snapshot();failed.events[5].data.message.isError=true
 failed.events[5].data.error={code:'EXIT_1',message:'command failed'}
 assert.equal(report(failed).session_summaries[0].tool_execution.outer_failures,1)
 // Unknown outcomes stay official recovery records, not cancellations.
 const unknown=snapshot();unknown.events[5].data.error={code:'TOOL_OUTCOME_UNKNOWN',message:'outcome not recorded'}
 const u=report(unknown)
 assert.equal(u.totals.tool_recovery.outcome_unknown,1)
 assert.equal(u.session_summaries[0].tool_execution.outer_failures,0)
 assert.equal(u.session_summaries[0].tool_execution.outer_cancelled,0)
})
test('Auto review final denial is permission blocked, never failed verification; text cannot change explicit success',()=>{
 const s=snapshot();s.events[5].data.message.isError=true;s.events[5].data.error={code:'AUTO_REVIEW_DENIED',message:'review denied'}
 const r=report(s);assert.equal(r.totals.permission_blocks,1);assert.equal(r.session_summaries[0].verification.failures,0)
 const success=snapshot();success.events[5].data.message.content[0].text='Auto review denied; human allowed. Command failed'
 const t=report(success);assert.equal(t.totals.tool_failures,0);assert.equal(t.totals.permission_blocks,0);assert.equal(t.session_summaries[0].verification.successes,1)
})
test('inherited prefix is not counted as child work and marker mismatch fails',()=>{
 const s=snapshot();s.session.isSeeded=true;s.session.origin='subagent';s.session.parentSession='parent'
 add(s,'session/end-seed',{inherited:true});s.inheritedEventCount=10
 add(s,'user/message',msg('child','user','user','Child own work'),{surfaceOp:'append'})
 const r=report(s);assert.equal(r.totals.user_messages,1);assert.equal(r.totals.tool_calls,0);assert.equal(r.totals.tokens.total_tokens,0)
 s.inheritedEventCount=9;assert.throws(()=>report(s),/cut/)
})
test('observe leases release once after clone, clone failure, cancellation and size rejection',async()=>{
 for(const mode of ['ok','clone','cancel','size']) {
  const s=snapshot(), c=new AbortController();let releases=0
   const query={async listSessions(){return [{header:s.session}]},async observeSession(id,opts){
    assert.equal(opts.projectionMode,'none');assert.equal(opts.signal,c.signal);if(mode==='cancel')c.abort()
    const events=mode==='clone'?[()=>{}]:mode==='size'?[{seq:0,padding:'x'.repeat(64*1024*1024)}]:s.events
    return {header:s.session,cursor:events.length-1,data:{cursor:events.length-1,async readEvents(from,to){return events.slice(from,to)}},inheritedEventCount:0,[Symbol.dispose](){releases++}}
   }}
  const running=_test.collectSnapshots({sessionQuery:query},options,c.signal)
  if(mode==='ok') { const result=await running;assert.notEqual(result[0].events,s.events) }
  else await assert.rejects(running)
  assert.equal(releases,1,mode)
 }
})
test('unload cancels owned query and waits; a new plugin instance remains independent', async t => {
  // A clean runner has no default DSH home. Reach the query before testing disposal.
  const previous = process.env.DSH_HOME
  const home = mkdtempSync(join(tmpdir(), 'dsi-unload-'))
  process.env.DSH_HOME = home
  t.after(() => {
    if (previous === undefined) delete process.env.DSH_HOME
    else process.env.DSH_HOME = previous
    rmSync(home, {recursive:true, force:true})
  })
  let dispose, command, querySignal
  const pending = Promise.withResolvers()
  const ctx = {
    effect(fn) { dispose = fn() },
    commands: { register(c) { command = c } },
    tools: { register() {} },
    sessionQuery: {
      async listSessions(signal) {
        querySignal = signal
        await new Promise(resolve => signal.addEventListener('abort', resolve, {once:true}))
        await pending.promise
        return []
      },
    },
  }
  apply(ctx)
  const operation = command.handler({rawInput:'--deterministic'})
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(querySignal?.aborted, false, 'query must be active before unloading')
  let stopped = false
  const unload = dispose().then(() => { stopped = true })
  assert.equal(querySignal.aborted, true)
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(stopped, false)
  pending.resolve()
  await unload
  assert.match((await operation).text, /cancelled/)
  apply({...ctx, sessionQuery:{async listSessions() { return [] }}})
  assert.equal((await command.handler({rawInput:'--deterministic'})).kind, 'success')
  await dispose()
})
test('notice helper creates immutable unique producer-owned user messages',()=>{
 const a=_test.orchestrationPrompt({workdir:'/synthetic/run'},'en'),b=_test.orchestrationPrompt({workdir:'/synthetic/run'},'en')
 assert.notEqual(a.id,b.id);assert.equal(a.source.kind,'session-insights');assert.equal(a.role,'user');assert.ok(Object.isFrozen(a));assert.ok(!('plugin' in a.source))
})
test('selection accepts 2000 but rejects 2001 snapshots and handles empty collections',async()=>{
  const run=async count=>{const data=Array.from({length:count},(_,i)=>({header:{...snapshot().session,id:`s${i}`}}));let releases=0;const sessionQuery={async listSessions(){return data},async observeSession(id){return {header:data.find(r=>r.header.id===id).header,cursor:-1,data:{cursor:-1,async readEvents(){return []}},inheritedEventCount:0,[Symbol.dispose](){releases++}}}};try{return await _test.collectSnapshots({sessionQuery},options)}finally{assert.equal(releases,Math.min(count,2000))}}
 assert.equal((await run(0)).length,0);assert.equal((await run(2000)).length,2000);await assert.rejects(run(2001),/bound/)
})
test('image offload, schedule context and opaque events never introduce body evidence',()=>{
 const s=snapshot();s.events[2].data.content.push({type:'image',data:'SENSITIVE-IMAGE',mediaType:'image/png'})
 add(s,'image/offload',{targets:[{seq:2,imageIndexes:[0]}]})
 add(s,'user/message',msg('schedule','user','schedule','SENSITIVE-SCHEDULE'),{surfaceOp:'append'})
 add(s,'workspace/changes',{diff:'SENSITIVE-DIFF'})
 add(s,'opaque/test',{text:'SENSITIVE-EXTENSION'},{ignorable:true})
 const built=buildReport([s],options), text=JSON.stringify(built.sessions)
 for(const secret of ['SENSITIVE-IMAGE','SENSITIVE-SCHEDULE','SENSITIVE-DIFF','SENSITIVE-EXTENSION']) assert.ok(!text.includes(secret))
 assert.equal(built.report.totals.user_messages,2);assert.ok(text.includes('Implement the synthetic fixture'))
})

test('RC.2 schedule and user-question-reply are injected context, never user work or acceptance',()=>{
 const s=snapshot()
 add(s,'user/message',msg('qa1','user','user-question-reply','i accept this result; SECRET-QA-REPLY'),{surfaceOp:'append'})
 const built=buildReport([s],options), text=JSON.stringify(built.sessions)
 assert.ok(!text.includes('SECRET-QA-REPLY'))
 assert.equal(built.report.totals.user_messages,2)
 assert.equal(built.report.totals.injected_user_messages,1)
 assert.ok(JSON.stringify(built.report).includes('user-question-reply'))
 const session=built.report.session_summaries[0]
 assert.equal(session.completion.accepted,'unknown','an async question reply must not count as acceptance')
 assert.equal(session.correction_messages,0)
})

test('0.2.1-rc.2 job, working-directory and plugin records are admitted and stay opaque',()=>{
  const rc21=name=>JSON.parse(readFileSync(new URL(`../tests/fixtures/rc21/${name}/snapshot.json`,import.meta.url),'utf8'))
  for(const name of ['job-lifecycle','job-pending','inherited']){
    const s=rc21(name)
    validateV4(s)
    const built=buildReport([structuredClone(s)],options)
    assert.equal(built.report.totals.sessions,1,name)
    const text=JSON.stringify(built.sessions)
    assert.ok(!text.includes('plugin:synthetic/observation'),name)
  }
  // The host marks the third-party record ignorable; a required variant must
  // still be refused by the production admission path.
  const s=rc21('job-lifecycle'),required=structuredClone(s)
  required.events.push({type:'plugin:synthetic/required',seq:required.events.length,time:0,data:{text:'REQUIRED-PLUGIN-BODY'}})
  assert.throws(()=>buildReport([required],options),/unknown required/)
  const ignorable=structuredClone(s)
  ignorable.events.push({type:'opaque/observation',seq:ignorable.events.length,time:0,data:{text:'IGNORABLE-SECRET'},ignorable:true})
  assert.ok(!JSON.stringify(buildReport([ignorable],options).sessions).includes('IGNORABLE-SECRET'))
})
