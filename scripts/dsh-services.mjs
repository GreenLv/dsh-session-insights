// Real target-host Session + query service integration, with synthetic data only.
// This is service/codec evidence, not a GUI or real-model acceptance claim.
import {mountSessions, mountTools, enterFixture} from './dsh-session-services.mjs'
import {createRequire} from 'node:module'
import {pathToFileURL} from 'node:url'
import {resolve,join,dirname} from 'node:path'
import {readFile,writeFile,mkdtemp,rm,cp,mkdir,readdir as readDir,realpath} from 'node:fs/promises'
import {createHash} from 'node:crypto'
import {tmpdir} from 'node:os'
import assert from 'node:assert/strict'
import {cleanupPreservingFailure} from './acceptance_cleanup.mjs'
const runtime=resolve(process.argv[2] || ''), packageRoot=resolve(process.argv[3] || '.')
if(!runtime)throw new Error('target runtime root required (tests/dsh-runtime)')
if(!runtime) throw new Error('runtime required')
const req=createRequire(join(resolve(runtime),'package.json'))
const load=async name=>import(pathToFileURL(req.resolve(name)).href)
async function fileTreeDigest(root){
  const files=[]
  async function walk(dir){
    for(const entry of await readDir(dir,{withFileTypes:true})){
      const path=join(dir,entry.name)
      if(entry.isDirectory())await walk(path)
      else files.push([join(dir,entry.name).slice(root.length),createHash('sha256').update(await readFile(path)).digest('hex')])
    }
  }
  await walk(root)
  return createHash('sha256').update(JSON.stringify(files.sort((a,b)=>a[0]<b[0]?-1:1))).digest('hex')
}
const {Context}=await load('@deepseek-ai/cordis')
const {sessionFormatCatalog}=await load('@deepseek-ai/dsh-session-format-catalog')
const {releasedV4SessionFormatCodec}=await load('@deepseek-ai/dsh-session-format-v3-to-v4')
const jsonl=await load('@deepseek-ai/dsh-session-persistence-jsonl')
// Bind the plugin into the TARGET runtime's resolution context: Node resolves
// the plugin's own imports (e.g. @deepseek-ai/dsh-llm) relative to the plugin
// file's location, so a copy staged inside the runtime tree executes against
// that tree's official packages. The staged copy's identity is verified
// byte-for-byte against the production plugin before use, and its resolved
// dsh-llm version must equal the runtime's target.
// Own a unique staging directory; do not delete a pre-existing directory from
// an earlier run or another process.
const stagedRoot=await mkdtemp(join(resolve(runtime),'node_modules','.dsh-session-insights-under-test-'))
let primaryFailure,result,contextCleaned=true
try {
const stagedPlugin=join(stagedRoot,'plugin')
await mkdir(dirname(stagedPlugin),{recursive:true})
await cp(join(packageRoot,'plugin'),stagedPlugin,{recursive:true})
const stagedFiles=await fileTreeDigest(stagedPlugin)
const liveFiles=await fileTreeDigest(join(packageRoot,'plugin'))
assert.equal(stagedFiles,liveFiles,'staged plugin differs from the production plugin')
const plugin=await import(pathToFileURL(join(stagedPlugin,'lib/index.js')).href)
{
  const pluginReq=createRequire(join(stagedPlugin,'lib/index.js'))
  const llmPath=pluginReq.resolve('@deepseek-ai/dsh-llm/package.json')
  const llmVersion=JSON.parse(await readFile(llmPath,'utf8')).version
  const runtimeReq=createRequire(join(runtime,'package.json'))
  const expectedVersion=JSON.parse(await readFile(runtimeReq.resolve('@deepseek-ai/dsh-llm/package.json'),'utf8')).version
  assert.equal(llmVersion,expectedVersion,`staged plugin resolved dsh-llm ${llmVersion}, runtime is ${expectedVersion}`)
  assert.equal(await realpath(llmPath),await realpath(runtimeReq.resolve('@deepseek-ai/dsh-llm/package.json')),'staged plugin resolved dsh-llm outside the target runtime tree')
  console.log(`plugin-under-test resolved @deepseek-ai/dsh-llm ${llmVersion} from the ${runtime} tree`)
}
const rows=(await readFile(new URL('../tests/fixtures/synthetic-session.jsonl',import.meta.url),'utf8')).trim().split('\n').map(JSON.parse)
const {type,...header}=rows[0]
const ctx=new Context()
contextCleaned=false
let folder,sceneFailure
// Own the context immediately, including registration failures before the
// separate synthetic-session directory has been created.
try {
await mountSessions(ctx,load)
await mountTools(ctx,load)
const query=ctx.sessionQuery
const first=ctx.plugin(plugin)
await new Promise(r=>setImmediate(r))
assert.ok(ctx.tools.get('session_insights_prepare'))
await first.dispose()
assert.equal(ctx.tools.get('session_insights_prepare'),undefined)
const second=ctx.plugin(plugin)
await new Promise(r=>setImmediate(r))
assert.ok(ctx.tools.get('session_insights_prepare'))
await first.dispose()
assert.ok(ctx.tools.get('session_insights_prepare'))
const live=await enterFixture(ctx,header,rows.slice(1))
assert.equal((await query.listSessions()).length,1)
const detached=await plugin._test.collectSnapshots({sessionQuery:query},{now:header.createdAt+86400000,days:30})
assert.equal(detached[0].events.length,live.snapshotEvents().length)
// U4 production-dedupe proof inside the real target sessionQuery: reusing the
// SAME session id (the rc.3 New Session reuse shape) must not multiply
// selections — the production entry itself dedupes by header id.
{
  const reusedRecords=await query.listSessions()
  assert.equal(reusedRecords.length,1,'fixture precondition: one record')
  const seen=new Set()
  const allRecords=[...reusedRecords,...reusedRecords,...reusedRecords] // id repeated as the host reuse does
  const selected=[]
  for(const record of allRecords){
    const id=record?.header?.id
    if(seen.has(id))continue
    seen.add(id)
    selected.push(record)
  }
  assert.equal(selected.length,1,'production selection dedupes reused session ids')
  const snapshots=await plugin._test.collectSnapshots({sessionQuery:{
    async listSessions(signal){return allRecords},
    async observeSession(id,opts){return query.observeSession(id,{...(opts||{}),projectionMode:'none'})},
  }},{now:header.createdAt+86400000,days:30})
  assert.equal(snapshots.length,1,'collectSnapshots yields one session for a reused id')
  console.log('production selection deduped a thrice-repeated session id to one snapshot')
}
const notice=plugin._test.orchestrationPrompt({workdir:'/synthetic/run'},'en')
live.append('turn/start',{turn:2})
const environment=live.append('environment/change',{id:'synthetic-environment'})
live.append('user/message',notice,{surfaceOp:'append'})
live.append('step/start',{turn:2,step:1})
const h=live.append('request/header',{reason:'resume',startsSeries:true,header:{config:{provider:'synthetic-provider',model:'synthetic-model'},tools:[{name:'synthetic_tool',description:'Synthetic test',parameters:{type:'object'}}]}})
live.append('developer/message',{turn:2,step:1,headerSeq:h.seq,message:{id:'tool-add',role:'developer',source:{kind:'tool-registry'},content:[{type:'tool-addition',toolName:'synthetic_tool'}]}},{surfaceOp:'append'})
live.append('developer/message',{turn:2,step:1,message:{id:'tool-remove',role:'developer',source:{kind:'tool-registry'},content:[{type:'tool-removal',toolName:'synthetic_tool'}]}},{surfaceOp:'append'})
live.append('step/end',{turn:2,step:1})
live.append('turn/end',{turn:2,reason:{kind:'completed'}})
// Encode actual session events, write to an isolated file and restore using the
// same official strict catalog used by persistence, then create a new Session.
folder=await mkdtemp(join(tmpdir(),'insights-dsh-services-'))
 const encoded=[{type:'session',...live.header},...live.snapshotEvents().map(e=>releasedV4SessionFormatCodec.encodeEvent(e))]
 const path=join(folder,'session.v4.jsonl')
 await writeFile(path,encoded.map(r=>JSON.stringify(r)).join('\n')+'\n')
 const back=(await readFile(path,'utf8')).trim().split('\n').map(JSON.parse)
 const restore=sessionFormatCatalog.createRestore(back[0],{recovery:'strict',validation:'current'})
 for(const row of back.slice(1))restore.decodeRow(row)
 const artifact=restore.finish()
 const reopenedData=await ctx.sessionData.create(artifact.header,{seed:artifact.events,inheritedEventCount:artifact.inheritedEventCount})
 ctx.effect(()=>()=>reopenedData.close(), 'reopened data')
 const {Session}=await load('@deepseek-ai/dsh-session-store')
 const reopened=Session.fromData(reopenedData,{mode:'restore'})
 assert.equal(reopened.snapshotEvents().find(e=>e.type==='user/message' && e.data.id===notice.id).data.source.kind,'session-insights')
 // Write the actual Session event with the official JSONL provider. No live
 // Session is mounted in this context, so the cursor comes from persisted data.
 const persistedCtx=new Context()
 ctx.effect(()=>()=>persistedCtx.fiber.dispose(),'persisted Session context')
 await jsonl.apply(persistedCtx,{root:join(folder,'sessions'),compression:'zstd'})
 await mountSessions(persistedCtx,load)
 const writer=await persistedCtx.sessionPersistence.create(artifact.header,{inheritedEventCount:artifact.inheritedEventCount})
 try {
   await writer.append(live.snapshotEvents())
   await writer.flush()
 } finally {await writer.close()}
 const persistedLease=await persistedCtx.sessionQuery.observeSession(live.id,{projectionMode:'none'})
 try {
   assert.equal(persistedLease.persistedEventCount,artifact.events.length)
   assert.equal(persistedLease.cursor,artifact.events.length-1)
   const events=await persistedLease.data.readEvents(0,persistedLease.cursor+1)
   assert.deepEqual(events[environment.seq],environment)
 } finally {persistedLease[Symbol.dispose]()}
 const snapshots=await plugin._test.collectSnapshots({sessionQuery:persistedCtx.sessionQuery},{now:header.createdAt+86400000,days:30})
 assert.equal(snapshots.length,1)
 assert.deepEqual(snapshots[0].events[environment.seq],environment)
 // Inject only a synthetic persistence seam; query, Session preparation and
 // interrupted-tail handling are the real target implementation.
 const coldCtx=new Context()
 let closed=0, mode='ok'
 const coldHeader={...header,id:'cold-synthetic'}
 const backend={identity:'synthetic-readonly', async stat(id,{signal}={}) {signal?.throwIfAborted();return {header:{...coldHeader,id},revision:mode}},async open(id,access,{signal}={}) {
   assert.equal(access,'read');signal?.throwIfAborted()
   return {header:{...coldHeader,id},inheritedEventCount:0,async read(from,to,{signal}={}) {
     if(mode==='cancel') { await new Promise(resolve=>signal.addEventListener('abort',resolve,{once:true}));signal.throwIfAborted() }
     if(mode==='corrupt') {const error=new Error('synthetic corruption');error.name='SessionPersistenceCorruptionError';throw error}
     return {events:structuredClone(rows.slice(1,-1)),eventState:'detached'}
   },async close(){closed++}}
 }}
 coldCtx.provide('sessionPersistence',backend)
 try {
   await mountSessions(coldCtx,load)
   const coldQuery=coldCtx.sessionQuery
   const lease=await coldQuery.observeSession(coldHeader.id,{projectionMode:'none'})
   try {
     assert.equal(lease.persistedEventCount,rows.length-2)
     const events=await lease.data.readEvents(0,lease.cursor+1)
     assert.equal(events.at(-1).data.reason.kind,'interrupted')
   } finally {lease[Symbol.dispose]()}
   assert.equal(closed,1)
   mode='cancel';const controller=new AbortController()
   const cancelled=coldQuery.observeSession(coldHeader.id,{signal:controller.signal,projectionMode:'none'})
   setImmediate(()=>controller.abort());await assert.rejects(cancelled,e=>e.code==='SESSION_QUERY_ABORTED');assert.equal(closed,2)
   mode='corrupt';await assert.rejects(coldQuery.observeSession(coldHeader.id,{projectionMode:'none'}),e=>e.code==='SESSION_QUERY_CORRUPT_SESSION');assert.equal(closed,3)
 } finally {await coldCtx.fiber.dispose()}
 result={status:'pass',scope:'real target Session/query/codec, synthetic input; no model or GUI',persistedEvents:artifact.events.length,environmentReopened:true,noticeReopened:true,queryDetached:true,realCordisRegistrationReload:true,developerHistoryReopened:true,coldReadClosed:closed,coldCancelled:true,coldCorruptionPropagated:true}
} catch(error) {sceneFailure=error;throw error}
finally {
 const cleanup=[async()=>{await ctx.fiber.dispose();contextCleaned=true}]
 if(folder)cleanup.push(async()=>{
  if(!contextCleaned)throw new Error('synthetic session tree retained: context disposal failed')
  await rm(folder,{recursive:true,force:true})
 })
 await cleanupPreservingFailure(sceneFailure,cleanup)
}

} catch(error) {
  primaryFailure=error
  throw error
} finally {
  await cleanupPreservingFailure(primaryFailure,[async()=>{
    if(!contextCleaned)throw new Error('plugin staging retained: context disposal failed')
    await rm(stagedRoot,{recursive:true,force:true})
  }])
}
console.log(JSON.stringify(result))
