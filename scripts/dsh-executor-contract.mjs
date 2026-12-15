// Real tool-registry and Agent-scope integration checks for the exact current
// host closure (zero-model, synthetic data only). This is service/registry
// evidence, not a GUI, real-model, or real-host-acceptance claim.
//
// What this proves, against the exact published registry packages:
// - official composition: the PTC/session service providers mount through the
//   official loader (scripts/rc1-executor-composition.yaml template, rendered
//   per run); the persisted session-data store mounts before session
//   projections, then mountSessions/mountTools install the session, query,
//   tools, system-prompt and command services (mountTools installs the default
//   NativeToolRegistry) and the working-directory service mounts as usual;
// - supported Agent scopes: Agent scopes come from the official
//   `createScope` machinery (carrier objects bound to the live session and
//   their scope context) — the same construction the host's agent layer
//   uses; no model-driven turn runs, and none is claimed;
// - real PTC: the official PTC registry plugin mounts on Agent A's scope,
//   `run_code` reaches the plugin's tools through the generated SDK (never a
//   mock executor or a direct definition.execute() shortcut), and a direct
//   call to an undeclared tool is refused with UNKNOWN_TOOL; Agent B stays on
//   the default native root registry;
// - real native: the official NativeToolRegistry (the root installed by
//   mountTools) dispatches DSI tool calls;
// - two roots / captured declarations: ToolStep.capture(tools,agent) fixes the
//   declaration set synchronously for one step; prompt assembly binds the PTC
//   SDK from that step and tools.execute uses the selected root registry;
// - refusals with positive controls: a tool registered after capture cannot
//   enter the old declarations (old step refuses, new step succeeds); removal
//   and same-name replacement are refused under the old declaration with no
//   side effects (new step succeeds); cross-root refusals use two different
//   roots rather than claiming per-Agent identity refusal on one shared root;
//   unloading a root makes new calls fail with TOOL_REGISTRY_UNAVAILABLE while
//   an already accepted batch settles under its original root and the
//   unaffected root keeps serving;
// - mid-flight cancellation and cleanup: work that verifiably started
//   (marker) settles as cancelled, later program statements never run, the
//   PTC workspace/process proves remain, and owner cleanup calls dispose();
// - approval binding: the cleanup deletion path is checked for missing
//   service, denial, timeout/signal propagation and one-shot replay, with
//   agent/callId/signal recorded and no deletion on any refusal.
//
// Failure handling: cleanup ownership starts at resource acquisition. Boot
// rejection, initialization failure and cleanup failure keep the original
// failure, restore the environment, remove owned directories, and propagate
// a non-zero exit. `DSI_EXECUTOR_FAIL_STAGE=boot|init|cleanup` injects the
// controlled failures consumed by `--self-test`.
//
// Windows: every path crosses the URL boundary through fileURLToPath (the
// composition template and the staged runner both resolve natively); the
// Windows lane re-runs this runner natively (exact command in the handoff).
import {createRequire} from 'node:module'
import {pathToFileURL,fileURLToPath} from 'node:url'
import {readFile,writeFile,mkdtemp,rm,cp,mkdir,readdir as readDir} from 'node:fs/promises'
import {existsSync,realpathSync,mkdirSync,mkdtempSync,readdirSync,rmSync} from 'node:fs'
import {createHash} from 'node:crypto'
import {tmpdir} from 'node:os'
import {spawnSync} from 'node:child_process'
import {join,resolve,sep} from 'node:path'
import {classifySettledBatch,unknownToolRefusalProblem,registryUnavailableProblem,readSuccessfulToolValue,readDsiPrepareValue,readPtcProgramResult,selfTestVerdict,settleWithTimeout} from './dsh-executor-consumers.mjs'
import assert from 'node:assert/strict'
import {HOST_TARGETS,inspectRuntime} from './acceptance_identity.mjs'
import {mountSessions,mountTools,enterFixture} from './dsh-session-services.mjs'

export function compositionTemplatePath(){
  // The composition template ships beside this script; the URL boundary is
  // crossed with fileURLToPath so spaces and Windows drive letters survive.
  return fileURLToPath(new URL('./rc1-executor-composition.yaml', import.meta.url))
}

const args=process.argv.slice(2)
const runSelfTest=args.includes('--self-test')
const positional=args.filter(a=>!a.startsWith('--'))
const runtime=resolve(positional[0] || ''), packageRoot=resolve(positional[1] || '.')
if(!runtime)throw new Error('target host tree required (tests/dsh-host)')
const req=createRequire(join(runtime,'package.json'))
const load=async name=>import(pathToFileURL(req.resolve(name)).href)
const expectedHostVersion=HOST_TARGETS.primary
const runtimeIdentity=await inspectRuntime(runtime,expectedHostVersion)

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

// The registry packages ship only in the full host closure; refusing here is
// the honest outcome for a contract-only runtime tree.
for (const name of ['@deepseek-ai/dsh-tool-registry-native','@deepseek-ai/dsh-tool-registry-ptc','@deepseek-ai/dsh-session-data-persisted','@deepseek-ai/dsh-session-store','@deepseek-ai/dsh-session-query-sqlite','@deepseek-ai/dsh-ptc-runtime-node','@deepseek-ai/dsh-subprocess-local','@deepseek-ai/dsh-sandbox-local','@deepseek-ai/dsh-fs-local','@deepseek-ai/dsh-sandbox-policy','@deepseek-ai/dsh-session-projection']) {
  if (!existsSync(join(runtime,'node_modules',...name.split('/'))))
    throw new Error(`target tree ${runtime} does not resolve ${name}; the registry checks need the full host tree (tests/dsh-host)`)
}

const FAIL_STAGE=process.env.DSI_EXECUTOR_FAIL_STAGE||''
// Paths only; every actual resource is acquired inside the try below so the
// first acquisition failure already lands in the unified ownership handling.
// The runner home lives under the per-run mkdtemp scratch — never a fixed
// shared path. Default home name contains a space so every consumer is
// exercised across the URL boundary; DSI_EXECUTOR_HOME_NAME=plain selects
// the no-space form for the ordinary-path control run.
const scratchRootBase=join(tmpdir(),'dsi-executor-runner-')
const stagingRootBase=join(runtime,'node_modules','.dsh-session-insights-under-test-')
let scratchRoot, stagingRoot, stagedRoot
const previousHome=process.env.DSH_HOME
let bootCtx,primaryFailure
const cleanups=[]
const cleanup=(label,fn)=>cleanups.push([label,fn])
let result

try {
  // Cleanup ownership starts with the first acquired/changed resource.
  scratchRoot=mkdtempSync(scratchRootBase)
  const home=join(scratchRoot,process.env.DSI_EXECUTOR_HOME_NAME==='plain'?'home':'executor home')
  const workdir=join(home,'work')
  const compositionPath=join(scratchRoot,'rc1-executor-composition.yaml')
  if (process.env.DSI_EXECUTOR_REPORT_SCRATCH==='1') console.error('RUNNER_SCRATCH='+scratchRoot)
  cleanup('environment',async()=>{
    if(previousHome===undefined) delete process.env.DSH_HOME
    else process.env.DSH_HOME=previousHome
  })
  // The scratch tree is removed on every path — except under the injected
  // leak used by the self-test's negative control, which must fail the
  // cleanup verdict instead of being silently tolerated.
  cleanup('scratch tree',async()=>{
    if (process.env.DSI_EXECUTOR_LEAK==='scratch' || process.env.DSI_EXECUTOR_LEAK==='1')
      throw new Error('injected leak: scratch tree intentionally retained (DSI_EXECUTOR_LEAK)')
    await rm(scratchRoot,{recursive:true,force:true})
  })
  mkdirSync(home,{recursive:true})

  // Stage the plugin INSIDE the target tree's node_modules so its
  // @deepseek-ai imports resolve against the exact closure under test
  // (same guarantees as scripts/dsh-services.mjs). The staging ROOT is the
  // acquired resource and the unit of cleanup; the plugin is its child path.
  stagingRoot=mkdtempSync(stagingRootBase)
  if (process.env.DSI_EXECUTOR_REPORT_SCRATCH==='1') console.error('RUNNER_STAGING='+stagingRoot)
  cleanup('staging root removal',async()=>{
    if (process.env.DSI_EXECUTOR_LEAK==='staging')
      throw new Error('injected leak: staging root intentionally retained (DSI_EXECUTOR_LEAK=staging)')
    await rm(stagingRoot,{recursive:true,force:true})
  })
  const stagedRoot=join(stagingRoot,'plugin')
  if (FAIL_STAGE==='stage') throw new Error('injected staging-allocation failure')
  await mkdir(stagedRoot,{recursive:true})
  if (FAIL_STAGE==='copy') throw new Error('injected staging-copy failure')
  await cp(join(packageRoot,'plugin'),stagedRoot,{recursive:true})
  assert.equal(await fileTreeDigest(stagedRoot),await fileTreeDigest(join(packageRoot,'plugin')),'staged plugin differs from the production plugin')
  // The report renderer loads ../../src/dsh_session_insights/assets/dashboard.html
  // relative to plugin/lib/semantic.js, so the staged tree needs that asset too.
  const dashboardSource=join(packageRoot,'src','dsh_session_insights','assets','dashboard.html')
  const dashboardStaged=join(stagingRoot,'src','dsh_session_insights','assets','dashboard.html')
  await mkdir(join(stagingRoot,'src','dsh_session_insights','assets'),{recursive:true})
  await cp(dashboardSource,dashboardStaged)
  assert.deepEqual(await readFile(dashboardStaged),await readFile(dashboardSource),'staged dashboard asset differs from production')
  const plugin=await import(pathToFileURL(join(stagedRoot,'lib/index.js')).href)
  {
    const pluginReq=createRequire(join(stagedRoot,'lib/index.js'))
    const llmPath=pluginReq.resolve('@deepseek-ai/dsh-llm/package.json')
    const llmVersion=JSON.parse(await readFile(llmPath,'utf8')).version
    const expectedVersion=JSON.parse(await readFile(createRequire(join(runtime,'package.json')).resolve('@deepseek-ai/dsh-llm/package.json'),'utf8')).version
    assert.equal(llmVersion,expectedVersion,`staged plugin resolved dsh-llm ${llmVersion}, target tree is ${expectedVersion}`)
  }

  // Render the composition template with this run's writable roots, then boot
  // through the official loader. The template path itself crosses the URL
  // boundary via fileURLToPath (R2-PATH).
  const template=await readFile(compositionTemplatePath(),'utf8')
  await writeFile(compositionPath,template
    .replaceAll('__WORKSPACE_ROOT__',home.replaceAll('\\','\\\\'))
    .replaceAll('__DEFAULT_DIRECTORY__',workdir.replaceAll('\\','\\\\')))

  const {boot}=await load('@deepseek-ai/dsh-app-boot')
  const referrer=pathToFileURL(req.resolve('@deepseek-ai/dsh-tools')).href

  if (FAIL_STAGE==='boot') {
    // Controlled failure: a real boot rejection (missing composition) while
    // home/env/staging cleanup ownership is already established.
    const badBoot=await boot('dsh',join(scratchRoot,'does-not-exist.yaml'),[],()=>{},referrer)
    void badBoot
    throw new Error('injected boot failure did not reject')
  }

  bootCtx=await boot('dsh',compositionPath,[],()=>{},referrer)
  // Defensive restore: the plugin's storage resolves its home from the live
  // environment at prepare time. (An earlier round attributed a lost
  // DSH_HOME to boot(); that root cause was NOT reproduced — an independent
  // probe shows boot preserves the variable — and the actual cause was a
  // lost assignment in an uncommitted working-tree iteration. The restore
  // stays as cheap insurance for the resource-identity assertions below.)
  process.env.DSH_HOME=home
  cleanup('booted context',async()=>{await bootCtx.fiber.dispose()})

  if (FAIL_STAGE==='init') throw new Error('injected initialization failure')

  for (const service of ['fs','subprocess','sandbox','sandboxPolicy','ptcRuntime','sessionData'])
    assert.ok(bootCtx.get(service),`official composition did not mount ${service}`)

  // Session/query/tools/system-prompt/command services mount through their
  // plugin lifecycle so the projection handles actually exist for Agent-owned
  // PTC programs. mountTools installs NativeToolRegistry as the default root.
  await mountSessions(bootCtx,load,{projections:true})
  const {WorkingDirectoryService}=await load('@deepseek-ai/dsh-working-directory')
  await bootCtx.plugin(WorkingDirectoryService,{defaultDirectory:workdir})
  await mountTools(bootCtx,load)
  const sessions=bootCtx.sessions
  const tools=bootCtx.tools
  assert.ok(sessions && typeof sessions.prepare==='function' && typeof tools.setRoot==='function'
    && typeof tools.register==='function' && typeof tools.execute==='function',
    'core session/tools services did not start')
  assert.ok(bootCtx.systemPrompt && bootCtx.commands,'system prompt/command services did not start')

  const rows=(await readFile(new URL('../tests/fixtures/synthetic-session.jsonl',import.meta.url),'utf8')).trim().split('\n').map(JSON.parse)
  const {type,...header}=rows[0]
  // Agent-owned PTC resolves the working directory from the session header;
  // point it at this run's real (existing) workspace.
  header.cwd=workdir
  mkdirSync(workdir,{recursive:true})
  const liveSession=await enterFixture(bootCtx,header,rows.slice(1))

  // Supported Agent scopes (official createScope machinery; carriers bound to
  // the live session and their scope context — the construction the host's
  // agent layer itself uses). The agents stay zero-model: no model-driven
  // turn runs and none is claimed.
  const {createScope}=await load('@deepseek-ai/dsh-scope')
  const agentA={carrier:'dsi-executor-agent-a',session:liveSession}
  const agentB={carrier:'dsi-executor-agent-b',session:liveSession}
  const scopeA=createScope(bootCtx,agentA);agentA.ctx=scopeA.ctx
  const scopeB=createScope(bootCtx,agentB);agentB.ctx=scopeB.ctx
  cleanup('agent scopes',async()=>{await Promise.all([scopeA.dispose(),scopeB.dispose()])})

  // Default root = official NativeToolRegistry installed by mountTools.
  // Agent A mounts the official PTC registry plugin in its scope; Agent B
  // stays on the default native root. Both roots exist simultaneously.
  const alt=join(workdir,'subproject')
  mkdirSync(alt)
  const beforeMove=liveSession.snapshotEvents().length
  await bootCtx.workingDirectory.ensure(agentB)
  await bootCtx.workingDirectory.set(agentB,alt)
  await bootCtx.workingDirectory.set(agentB,alt)
  await bootCtx.workingDirectory.set(agentB,workdir)
  const changes=liveSession.snapshotEvents().slice(beforeMove).filter(e=>e.type==='workspace-root/change')
  assert.deepEqual(changes.map(e=>realpathSync.native(e.data.cwd)),[alt,workdir].map(p=>realpathSync.native(p)))
  const {ToolStep}=await load('@deepseek-ai/dsh-tools/pipeline')
  const ptcModule=await load('@deepseek-ai/dsh-tool-registry-ptc')
  const ptcFibration=scopeA.ctx.plugin(ptcModule,{maxParallelSubCalls:4})
  await ptcFibration
  let ptcDisposed=false
  const unloadPtcRoot=async()=>{
    if(ptcDisposed)return
    ptcDisposed=true
    await ptcFibration.dispose()
  }
  cleanup('PTC registry root',unloadPtcRoot)
  const owner=await bootCtx.plugin(plugin)
  cleanup('plugin under test',async()=>{await owner.dispose()})

  const signal=new AbortController().signal
  result={workspace_transitions:changes.length,subject:'zero-model real tool-registry/agent-scope integration; host calls only, no GUI, real-model or model-driven-turn claim',scope:`official ${expectedHostVersion} tool registries over the official composition: default native root, Agent B native, Agent A PTC`,target_dsh_version:expectedHostVersion,runtime_sha256:runtimeIdentity.sha256,host_calls_only:true,model_driven_turn:'not_run',real_model_selection:'separate acceptance lane; not exercised by this zero-model host runner'}

  const runCount=async()=>{
    const dir=join(home,'insights','runs')
    return (await readDir(dir).catch(()=>[])).length
  }
  // ToolStep.capture is synchronous and fixes the declaration set for one
  // step. systemPrompt.assemble binds the PTC SDK from that step; execute
  // routes through the selected root registry using the same step.
  const captureStep=agent=>agent===undefined?ToolStep.capture(tools):ToolStep.capture(tools,agent)
  const assembleFor=(step,agent)=>bootCtx.systemPrompt.assemble({toolStep:step,...(agent?{scope:agent}:{})})
  const assemblyText=assembly=>JSON.stringify(assembly)
  const readDsiJson=value=>{
    if(!value||typeof value.text!=='string')throw new TypeError('DSI tool value must contain text')
    return JSON.parse(value.text)
  }
  let callSeq=0
  const nextCallId=prefix=>`${prefix}-${++callSeq}`
  const executeRaw=async(agent,step,name,args,{callId=nextCallId('dsi-call'),callSignal=signal}={})=>{
    if(name==='run_code' && args.code) args={...args,code: `inspect("DSI:"+JSON.stringify(await (async()=>{\n${args.code}\n})()))`}
    const batch=await tools.execute({...(agent?{agent}:{}),toolStep:step,calls:[{
      type:'tool-call',id:callId,name,arguments:JSON.stringify(args),
    }],signal:callSignal})
    return {batch,callId}
  }
  const nativeCall=async(agent,step,name,args,opts={})=>{
    const effectiveStep=step??captureStep(agent)
    const {batch,callId}=await executeRaw(agent,effectiveStep,name,args,opts)
    return readSuccessfulToolValue(batch,callId)
  }
  const ptcProgram=async(agent,step,code,description,opts={})=>{
    const {allowDenied=false,...execOpts}=opts
    const effectiveStep=step??captureStep(agent)
    if(!step) await assembleFor(effectiveStep,agent)
    const {batch,callId}=await executeRaw(agent,effectiveStep,'run_code',{code,description},execOpts)
    return readPtcProgramResult(batch,callId,{requireWorkspaceWrite:true,allowDenied})
  }
  const ptcTool=async(agent,step,name,args,opts={})=>{
    const run=await ptcProgram(agent,step,
      `return {value: await tools.${name}(${JSON.stringify(args)})}`,
      `invoke ${name} through the PTC SDK`,opts)
    return run.program.value
  }

  // --- routing: each registry root serves its own surface -------------------
  // Default native root: all seven DSI tools are declared, and a direct call
  // lands through the official NativeToolRegistry.
  const allDsiTools=['session_insights_prepare','session_insights_get_batch','session_insights_submit_batch',
    'session_insights_get_aggregate','session_insights_submit_aggregate','session_insights_finalize',
    'session_insights_cleanup']
  const rootStep=captureStep(undefined)
  const rootAssembly=await assembleFor(rootStep,undefined)
  for (const expected of allDsiTools)
    assert.ok(rootAssembly.tools.some(t=>t.name===expected),`${expected} missing from the native root prompt assembly`)
  const rootBatch=await tools.execute({toolStep:rootStep,signal,calls:[{
    type:'tool-call',id:'dsi-native-prepare-1',name:'session_insights_prepare',
    arguments:JSON.stringify({days:3650,privacy:'metrics',locale:'en'}),
  }]})
  const nativePrepared=readDsiPrepareValue(readSuccessfulToolValue(rootBatch,'dsi-native-prepare-1'))
  assert.equal(nativePrepared.metrics_semantic_skipped,true,'native metrics preparation must skip semantic work')
  assert.ok(nativePrepared.workdir.startsWith(realpathSync.native(home)+sep),
    'the root-scope run must live inside the runner home, got: '+nativePrepared.workdir)
  const nativeBase=JSON.parse(await readFile(join(nativePrepared.workdir,'base-report.json'),'utf8'))
  assert.equal(nativeBase.totals.sessions,1)
  assert.equal(nativeBase.session_summaries[0].working_directory.changes,2)
  // Agent B stays on the default native root and sees the same declarations.
  const stepB=captureStep(agentB)
  const assemblyB=await assembleFor(stepB,agentB)
  for (const expected of allDsiTools)
    assert.ok(assemblyB.tools.some(t=>t.name===expected),`${expected} missing from Agent B's native prompt assembly`)
  result.default_native_route=true

  // Agent A PTC root: run_code is the only direct surface, while the SDK
  // declarations captured by its ToolStep bind all seven plugin tools.
  const stepA=captureStep(agentA)
  const assemblyA=await assembleFor(stepA,agentA)
  assert.deepEqual(assemblyA.tools.map(t=>t.name),['run_code'],'PTC surface must announce only run_code')
  const sdkA=assemblyText(assemblyA)
  for (const expected of allDsiTools)
    assert.ok(sdkA.includes(expected),`${expected} missing from the PTC SDK declarations`)
  const ptcRun=await ptcProgram(agentA,stepA,
    `const prepared = await tools.session_insights_prepare({days: 3650, privacy: 'metrics', locale: 'en'})\nreturn {prepared}`,
    'call session insights prepare through the SDK',{callId:'dsi-ptc-prepare-1'})
  const ptcPayload=readDsiPrepareValue(ptcRun.program.prepared)
  assert.equal(ptcPayload.metrics_semantic_skipped,true,'prepare payload shape: '+JSON.stringify(ptcRun.program).slice(0,200))
  assert.ok(ptcPayload.workdir.startsWith(realpathSync.native(home)+sep),
    'the PTC prepare run must live inside the runner home, got: '+ptcPayload.workdir)
  const ptcBase=JSON.parse(await readFile(join(ptcPayload.workdir,'base-report.json'),'utf8'))
  assert.equal(ptcBase.totals.sessions,1)
  result.agent_ptc_route=true
  // Windows' official ACL backend reports partial enforcement; preserve the
  // actual fact instead of treating its rendered notice as JSON or failure.
  result.agent_ptc_sandbox=ptcRun.sandbox

  // A program's direct fs calls run in the confined PTC child. SDK tool
  // callbacks (including the probes below and DSI storage) run in the host,
  // so their ability to write under home is not a child-process permission.
  // Windows workspace-write grants this Agent's workdir and a private temp,
  // not its home parent. Prove the boundary with the same Agent and root.
  if (process.platform==='win32') {
    const insideMarker=join(workdir,'ptc-direct-fs-inside.txt')
    const outsideMarker=join(home,'ptc-direct-fs-outside.txt')
    // A host positive control rules out a missing/unwritable parent as the
    // reason the child is refused. The unique scratch starts without a file.
    await writeFile(outsideMarker,'host-control',{flag:'wx'})
    assert.equal(await readFile(outsideMarker,'utf8'),'host-control')
    await rm(outsideMarker)
    assert.ok(!existsSync(outsideMarker),'the host control must leave no file for the child probe')
    const fsBoundaryRun=await ptcProgram(agentA,captureStep(agentA),
      `const fs = await import('node:fs/promises')\nawait fs.writeFile(${JSON.stringify(insideMarker)}, 'child-inside', {flag: 'wx'})\ntry {\n  await fs.writeFile(${JSON.stringify(outsideMarker)}, 'child-outside', {flag: 'wx'})\n  return {inside: 'written', outside: {status: 'unexpected-success'}}\n} catch (error) {\n  return {inside: 'written', outside: {status: 'refused', code: error?.code ?? '', path: error?.path ?? ''}}\n}`,
      'check direct PTC filesystem write boundaries',{callId:'dsi-ptc-direct-fs-1',allowDenied:true})
    const fsBoundary=fsBoundaryRun.program
    assert.equal(fsBoundary.inside,'written','the PTC child must reach the inside write')
    assert.equal(await readFile(insideMarker,'utf8'),'child-inside','the PTC child must actually write inside the Agent workspace')
    assert.equal(fsBoundary.outside?.status,'refused','the PTC child must refuse the host-writable home path outside the workspace')
    assert.ok(['EACCES','EPERM'].includes(fsBoundary.outside?.code),
      'the outside write must fail with a permission error, got: '+JSON.stringify(fsBoundary.outside))
    assert.equal(resolve(fsBoundary.outside?.path ?? '').toLowerCase(),resolve(outsideMarker).toLowerCase(),
      'the permission error must identify the actual outside probe path')
    assert.ok(!existsSync(outsideMarker),'the refused outside write must not create a file')
    result.ptc_direct_fs_boundary={platform:'win32',inside_workspace_written:true,
      outside_host_control:true,outside_workspace_refused:true,denial_code:fsBoundary.outside.code,
      sandbox:fsBoundaryRun.sandbox}
  } else {
    // In particular, macOS permits the system temp tree under workspace-write;
    // this Windows-only home-parent refusal is not a macOS policy assertion.
    result.ptc_direct_fs_boundary={platform:process.platform,windows_home_refusal:'not_run'}
  }

  // Two different roots: native root refuses run_code (UNKNOWN_TOOL) while
  // PTC root serves it; PTC root refuses a direct DSI tool (UNKNOWN_TOOL)
  // while native root serves it. No same-root per-Agent identity claim is made.
  const rootRunCode=await executeRaw(undefined,rootStep,'run_code',{},{callId:'dsi-root-run-code-1'})
  const rootRunCodeProblem=unknownToolRefusalProblem(rootRunCode.batch,'dsi-root-run-code-1')
  assert.equal(rootRunCodeProblem,null,'run_code must be unknown on the native root: '+(rootRunCodeProblem??''))
  const runsBeforeCross=await runCount()
  const ownArgs={days:3650,privacy:'metrics',locale:'en'}
  const directA=await executeRaw(agentA,stepA,'session_insights_prepare',ownArgs,{callId:'dsi-agent-direct-1'})
  const directAProblem=unknownToolRefusalProblem(directA.batch,'dsi-agent-direct-1')
  assert.equal(directAProblem,null,'direct non-run_code call must be unknown on the PTC root: '+(directAProblem??''))
  assert.equal(await runCount(),runsBeforeCross,'the direct PTC refusal must not run the tool body')
  const ownB=await tools.execute({agent:agentB,toolStep:stepB,signal,calls:[{
    type:'tool-call',id:'dsi-own-b-1',name:'session_insights_prepare',arguments:JSON.stringify(ownArgs),
  }]})
  const ownBPrepared=readDsiPrepareValue(readSuccessfulToolValue(ownB,'dsi-own-b-1'))
  assert.equal(ownBPrepared.metrics_semantic_skipped,true,'Agent B metrics preparation must skip semantic work')
  assert.ok(ownBPrepared.workdir.startsWith(realpathSync.native(home)+sep),
    'the prepared run must live inside the runner home, got: '+ownBPrepared.workdir)
  const ownControlProblem=unknownToolRefusalProblem(ownB,'dsi-own-b-1')
  assert.ok(ownControlProblem!==null,
    'negative control failed: the refusal assertion accepted a legitimate success')
  assert.equal(await runCount(),runsBeforeCross+1,
    'only the legitimate native call may create a run')
  result.cross_root_refusal={native_root_refuses_run_code:true,ptc_root_refuses_direct_tool:true,
    native_root_serves_direct:true,ptc_root_serves_run_code:true,negative_control_flagged:true}

  // --- full synthetic workflows on both roots -------------------------------
  // Prepare, fetch each batch, submit validated facets, fetch/submit the
  // aggregate and finalize a rendered HTML report, then preview cleanup.
  // Native uses Agent B's default native root; PTC drives the same steps via
  // run_code SDK bindings captured in a fresh ToolStep per call.
  const runWorkflow=async mode=>{
    const agent=mode==='ptc'?agentA:agentB
    const invoke=async(name,args,label)=>{
      const value=mode==='ptc'
        ? await ptcTool(agent,undefined,name,args,{callId:nextCallId(`dsi-${mode}-${label}`)})
        : await nativeCall(agent,undefined,name,args,{callId:nextCallId(`dsi-${mode}-${label}`)})
      return readDsiJson(value)
    }
    const prepared=readDsiPrepareValue(mode==='ptc'
      ? await ptcTool(agent,undefined,'session_insights_prepare',{days:3650,privacy:'redacted',locale:'en'},
          {callId:nextCallId('dsi-ptc-wf-prepare')})
      : await nativeCall(agent,undefined,'session_insights_prepare',{days:3650,privacy:'redacted',locale:'en'},
          {callId:nextCallId('dsi-native-wf-prepare')}))
    assert.equal(prepared.metrics_semantic_skipped,false,`${mode} redacted prepare must keep semantic work`)
    assert.ok(prepared.workdir.startsWith(realpathSync.native(home)+sep),
      `${mode} workflow run must live inside the runner home`)
    assert.ok(Array.isArray(prepared.batches)&&prepared.batches.length>0,
      `${mode} workflow must produce at least one semantic batch`)
    const batches=[]
    for(const batchId of prepared.batches){
      const batch=await invoke('session_insights_get_batch',
        {workdir:prepared.workdir,batch:batchId},'get-batch')
      assert.ok(Array.isArray(batch.tasks)&&batch.tasks.length>0,
        `${mode} get_batch must return the batch tasks`)
      const facets=batch.tasks.map(task=>({
        task_family_id:task.task_family_id,
        goal:'Synthetic executor contract workflow verification',
        task_type:'implementation',
        interaction_style:'Iterative',
        instruction_handling:'followed',
        tool_execution:'strong',
        verification_quality:'strong',
        handoff_quality:'clear',
        frictions:[],
        strengths:['Validation evidence present'],
        outcome_inference:'mostly_achieved',
        evidence_refs:[task.evidence[0].id],
      }))
      const submitted=await invoke('session_insights_submit_batch',
        {workdir:prepared.workdir,batch:batchId,payload_json:JSON.stringify({facets})},'submit-batch')
      assert.equal(submitted.valid,true,`${mode} submit_batch must validate`)
      assert.equal(submitted.batch,batchId,`${mode} submit_batch must echo the batch id`)
      assert.equal(submitted.facets,batch.tasks.length,`${mode} submit_batch must count facets`)
      batches.push(batchId)
    }
    const aggregate=await invoke('session_insights_get_aggregate',{workdir:prepared.workdir},'get-aggregate')
    assert.ok(Array.isArray(aggregate.output_contract?.required_sections),
      `${mode} get_aggregate must expose its required sections`)
    assert.ok(Array.isArray(aggregate.evidence)&&aggregate.evidence.length>0,
      `${mode} get_aggregate must include evidence`)
    const evidence=aggregate.evidence[0]
    const item={title:'Synthetic executor workflow observation',
      text:'Synthetic output constructed by zero-model executor contract checks; not model-generated.',
      supporting_task_family_ids:[evidence.task_family_id],evidence_refs:[evidence.id],
      confidence:'medium',measurement:'inferred'}
    const recommendation={...item,recommendation_key:'validation',singleton_observation:true,
      action:'Inspect results',copy_prompt:'Validate the result.'}
    const aggregateResponse=Object.fromEntries(
      aggregate.output_contract.required_sections.map(section=>[section,[section==='recommendations'?recommendation:item]]))
    aggregateResponse.aggregate_input_identity=aggregate.input_identity
    const aggregateSubmitted=await invoke('session_insights_submit_aggregate',
      {workdir:prepared.workdir,payload_json:JSON.stringify(aggregateResponse)},'submit-aggregate')
    assert.equal(aggregateSubmitted.valid,true,`${mode} submit_aggregate must validate`)
    const finalized=await invoke('session_insights_finalize',{workdir:prepared.workdir},'finalize')
    assert.equal(finalized.sessions,1,`${mode} finalized report must cover the synthetic session`)
    assert.ok(existsSync(finalized.report),`${mode} report must exist: ${finalized.report}`)
    const html=await readFile(finalized.report,'utf8')
    assert.ok(html.includes('<html lang="en">'),`${mode} report must render the requested locale`)
    const report=JSON.parse(await readFile(finalized.data,'utf8'))
    assert.equal(report.totals.sessions,1,`${mode} report totals must match selection`)
    assert.equal(report.semantic_analysis?.status,'complete',`${mode} report must record complete semantic analysis`)
    const preview=await invoke('session_insights_cleanup',{workdir:prepared.workdir},'cleanup-preview')
    assert.equal(preview.deleted,false,`${mode} cleanup preview must not delete`)
    assert.ok(Array.isArray(preview.files)&&preview.files.some(file=>file.path.endsWith('report.html')),
      `${mode} cleanup preview must inventory report.html`)
    assert.ok(existsSync(preview.workdir),`${mode} cleanup preview must leave the run in place`)
    return {workdir:prepared.workdir,selected:prepared.selected,batches,
      report:finalized.report,cleanup_preview:preview.deleted}
  }
  result.native_workflow=await runWorkflow('native')
  result.ptc_workflow=await runWorkflow('ptc')

  // --- captured declarations: post-hoc registration needs a new step --------
  // A tool registered after capture cannot enter the old declarations: the
  // old native step refuses it with UNKNOWN_TOOL, the old PTC step's SDK does
  // not announce or execute it, and neither has a side effect. Fresh steps
  // captured after registration announce and execute it.
  const runsBeforePosthoc=await runCount()
  const posthocMarker=join(home,'posthoc-marker.txt')
  const rootOldStep=captureStep(undefined)
  const ptcOldStep=captureStep(agentA)
  // Native captures declarations immediately. PTC pins the SDK at prompt assembly.
  const oldPtcAssembly=await assembleFor(ptcOldStep,agentA)
  const posthocDisposer=tools.register({
    name:'dsi_posthoc_probe',description:'post-hoc registration probe',parameters:{type:'object',properties:{}},
    output:{schema:{type:'object',properties:{}},render:()=>[{type:'text',text:'ran'}]},
    async execute(){await writeFile(posthocMarker,'ran');return {text:'ran'}},
  })
  try {
    await rm(posthocMarker,{force:true})
    const oldNative=await executeRaw(undefined,rootOldStep,'dsi_posthoc_probe',{},
      {callId:'dsi-posthoc-old-native-1'})
    const oldNativeProblem=unknownToolRefusalProblem(oldNative.batch,'dsi-posthoc-old-native-1')
    assert.equal(oldNativeProblem,null,
      'a post-capture registration must not enter the old native declarations: '+(oldNativeProblem??''))
    assert.ok(!existsSync(posthocMarker),'the refused old native step must have no side effect')
    assert.ok(!assemblyText(oldPtcAssembly).includes('dsi_posthoc_probe'),
      'a post-capture registration must not enter the old PTC SDK declarations')
    const oldPtc=await executeRaw(agentA,ptcOldStep,'run_code',{
      code:'return await tools.dsi_posthoc_probe({})',
      description:'old PTC step must not see the post-hoc probe',
    },{callId:'dsi-posthoc-old-ptc-1'})
    assert.equal(oldPtc.batch.results[0].result.isError,true,
      'the old PTC step must refuse the post-hoc probe: '+JSON.stringify(oldPtc.batch.results[0].result).slice(0,200))
    assert.ok(!existsSync(posthocMarker),'the refused old PTC step must have no side effect')
    const rootNewStep=captureStep(undefined)
    assert.ok(assemblyText(await assembleFor(rootNewStep,undefined)).includes('dsi_posthoc_probe'),
      'a new native step must announce the registered probe')
    await nativeCall(undefined,rootNewStep,'dsi_posthoc_probe',{},{callId:'dsi-posthoc-new-native-1'})
    assert.ok(existsSync(posthocMarker),'the new native step must execute the probe')
    await rm(posthocMarker,{force:true})
    const ptcNewStep=captureStep(agentA)
    assert.ok(assemblyText(await assembleFor(ptcNewStep,agentA)).includes('dsi_posthoc_probe'),
      'a new PTC step must announce the registered probe in its SDK')
    await ptcProgram(agentA,ptcNewStep,'return await tools.dsi_posthoc_probe({})',
      'new PTC step sees the post-hoc probe',{callId:'dsi-posthoc-new-ptc-1'})
    assert.ok(existsSync(posthocMarker),'the new PTC step must execute the probe')
    assert.equal(await runCount(),runsBeforePosthoc,'the probe tool leaves no runs behind')
    result.post_capture_registration={old_native_refused:true,old_ptc_refused:true,
      new_native_executed:true,new_ptc_executed:true}
  } finally {
    posthocDisposer()
  }

  // --- removal with a positive control --------------------------------------
  const removableMarker=join(home,'removable-marker.txt')
  const removableDefinition={
    name:'dsi_removable_probe',description:'removable probe',parameters:{type:'object',properties:{}},
    output:{schema:{type:'object',properties:{}},render:()=>[{type:'text',text:'ran'}]},
    async execute(){await writeFile(removableMarker,'ran');return {text:'ran'}},
  }
  const removable=tools.register({...removableDefinition})
  const removalOldStep=captureStep(agentA)
  assert.ok(assemblyText(await assembleFor(removalOldStep,agentA)).includes('dsi_removable_probe'),
    'the removable tool must be announced before removal')
  await ptcProgram(agentA,removalOldStep,'return await tools.dsi_removable_probe({})',
    'pre-removal positive control',{callId:'dsi-removable-before-1'})
  assert.ok(existsSync(removableMarker),'the pre-removal execution must leave its side effect')
  await rm(removableMarker,{force:true})
  removable()
  const afterRemoval=await executeRaw(agentA,removalOldStep,'run_code',{
    code:'return await tools.dsi_removable_probe({})',description:'post-removal under old declaration',
  },{callId:'dsi-removable-after-old-1'})
  assert.equal(afterRemoval.batch.results[0].result.isError,true,
    'a removed tool must refuse under the previously captured declaration')
  assert.ok(!existsSync(removableMarker),'the removed-tool refusal must have no side effect')
  const removalNewStep=captureStep(agentA)
  assert.ok(!assemblyText(await assembleFor(removalNewStep,agentA)).includes('dsi_removable_probe'),
    'a new step must not announce the removed tool')
  const afterRemovalNew=await executeRaw(agentA,removalNewStep,'run_code',{
    code:'return await tools.dsi_removable_probe({})',description:'post-removal under new declaration',
  },{callId:'dsi-removable-after-new-1'})
  assert.equal(afterRemovalNew.batch.results[0].result.isError,true,
    'a new step must refuse a removed tool')
  assert.ok(!existsSync(removableMarker),'the new-step removed refusal must have no side effect')
  // A re-registered tool is visible only to a fresh step, which succeeds.
  const readded=tools.register({...removableDefinition})
  const readdStep=captureStep(agentA)
  assert.ok(assemblyText(await assembleFor(readdStep,agentA)).includes('dsi_removable_probe'),
    'a new step must announce a re-registered tool')
  await ptcProgram(agentA,readdStep,'return await tools.dsi_removable_probe({})',
    'post-removal re-registered positive control',{callId:'dsi-removable-readd-1'})
  assert.ok(existsSync(removableMarker),'the re-registered tool must execute in a new step')
  readded()
  result.removal_positive_control={old_declaration_refused:true,no_side_effect:true,new_step_succeeded:true}

  // --- same-name replacement with a positive control ------------------------
  const replacementMarker=join(home,'replacement-marker.txt')
  const replacementV1=tools.register({
    name:'dsi_replace_probe',description:'replacement probe v1',parameters:{type:'object',properties:{}},
    output:{schema:{type:'object',properties:{}},render:()=>[{type:'text',text:'v1'}]},
    async execute(){await writeFile(replacementMarker,'v1');return {text:'v1'}},
  })
  const rootReplaceOldStep=captureStep(undefined)
  const replaceOldStep=captureStep(agentA)
  assert.ok(assemblyText(await assembleFor(replaceOldStep,agentA)).includes('dsi_replace_probe'),
    'the v1 tool must be announced before replacement')
  await ptcProgram(agentA,replaceOldStep,'return await tools.dsi_replace_probe({})',
    'pre-replacement positive control',{callId:'dsi-replace-before-1'})
  assert.equal(await readFile(replacementMarker,'utf8'),'v1')
  await rm(replacementMarker,{force:true})
  replacementV1()
  const replacementV2=tools.register({
    name:'dsi_replace_probe',description:'replacement probe v2',parameters:{type:'object',properties:{}},
    output:{schema:{type:'object',properties:{}},render:()=>[{type:'text',text:'v2'}]},
    async execute(){await writeFile(replacementMarker,'v2');return {text:'v2'}},
  })
  const staleReplacement=await executeRaw(agentA,replaceOldStep,'run_code',{
    code:'return await tools.dsi_replace_probe({})',description:'same-name replacement under old declaration',
  },{callId:'dsi-replace-stale-ptc-1'})
  assert.equal(staleReplacement.batch.results[0].result.isError,true,
    'a same-name replacement must refuse under the old PTC declaration')
  assert.ok(!existsSync(replacementMarker),
    'the old-declaration replacement refusal must not execute the replacement body')
  const staleRootReplacement=await executeRaw(undefined,rootReplaceOldStep,'dsi_replace_probe',{},
    {callId:'dsi-replace-stale-native-1'})
  assert.equal(staleRootReplacement.batch.results[0].result.isError,true,
    'a same-name replacement must refuse under the old native declaration')
  assert.ok(!existsSync(replacementMarker),
    'the old native declaration must not execute the replacement body')
  const replaceNewStep=captureStep(agentA)
  assert.ok(assemblyText(await assembleFor(replaceNewStep,agentA)).includes('dsi_replace_probe'),
    'a new PTC step must announce the replacement')
  const replaceNewRootStep=captureStep(undefined)
  await ptcProgram(agentA,replaceNewStep,'return await tools.dsi_replace_probe({})',
    'post-replacement new PTC step',{callId:'dsi-replace-new-ptc-1'})
  assert.equal(await readFile(replacementMarker,'utf8'),'v2')
  await rm(replacementMarker,{force:true})
  await nativeCall(undefined,replaceNewRootStep,'dsi_replace_probe',{},
    {callId:'dsi-replace-new-native-1'})
  assert.equal(await readFile(replacementMarker,'utf8'),'v2')
  replacementV2()
  result.replacement_positive_control={old_ptc_refused:true,old_native_refused:true,
    no_side_effect:true,new_step_succeeded:true}

  // --- approval binding: agent, callId, signal, one-shot and fail-closed ----
  // The cleanup deletion path is the only DSI tool that requests approval.
  const approvalCalls=[]
  let approvalMode='deny'
  let approvalExpected=null
  const issuedApprovalKeys=new Set()
  const approvalService={
    async request(request){
      approvalCalls.push({agent:request?.agent,toolName:request?.toolName,
        callId:request?.callId,signal:request?.signal,reason:request?.reason})
      if(approvalMode==='deny')return 'denied'
      if(approvalMode==='timeout'){
        const approvalSignal=request?.signal
        return await new Promise((_,reject)=>{
          if(approvalSignal?.aborted)return reject(new Error('approval timed out'))
          const timer=setTimeout(()=>reject(new Error('approval timed out')),10000)
          approvalSignal?.addEventListener('abort',()=>{
            clearTimeout(timer)
            reject(new Error('approval timed out'))
          },{once:true})
        })
      }
      if(approvalMode==='allowed-once'){
        const expected=approvalExpected
        if(!expected||request?.agent!==expected.agent||request?.callId!==expected.callId
          ||request?.toolName!=='session_insights_cleanup'||!request?.signal)
          return 'denied'
        const key=String(expected.agent?.carrier??'')+'|'+expected.callId
        if(issuedApprovalKeys.has(key))return 'replayed'
        issuedApprovalKeys.add(key)
        return 'allowed-once'
      }
      return 'denied'
    },
  }
  assert.ok((bootCtx.get?.('approval')??null)===null,
    'the minimal test composition must start without an approval service')
  const cleanupRun=readDsiPrepareValue(await nativeCall(agentB,undefined,'session_insights_prepare',
    {days:3650,privacy:'metrics',locale:'en'},{callId:nextCallId('dsi-cleanup-prepare')}))
  const runsBeforeApproval=await runCount()
  const missingApproval=await executeRaw(agentB,captureStep(agentB),'session_insights_cleanup',
    {workdir:cleanupRun.workdir,confirm:true},{callId:'dsi-cleanup-missing-1'})
  assert.equal(missingApproval.batch.results[0].result.isError,true,
    'cleanup deletion must fail closed without an approval service')
  assert.match(JSON.stringify(missingApproval.batch.results[0].result),
    /approval service|none is available/i,'the missing-service refusal must name the approval service')
  assert.ok(existsSync(cleanupRun.workdir),'missing approval service must not delete the run')
  assert.equal(await runCount(),runsBeforeApproval,'missing approval service must leave no extra run')

  const provider=bootCtx.plugin(ctx=>{ctx.provide('approval',approvalService)})
  await provider
  cleanup('test approval service',()=>provider.dispose())
  assert.ok(bootCtx.get('approval'))
  approvalMode='deny'
  const deniedBatch=await executeRaw(agentB,captureStep(agentB),'session_insights_cleanup',
    {workdir:cleanupRun.workdir,confirm:true},{callId:'dsi-cleanup-deny-1'})
  assert.equal(deniedBatch.batch.results[0].result.isError,true,'a denied approval must not delete')
  assert.ok(existsSync(cleanupRun.workdir),'denied approval must leave the run in place')
  const denyRequest=approvalCalls.at(-1)
  assert.equal(denyRequest.agent,agentB,'approval must receive the executing agent')
  assert.equal(denyRequest.callId,'dsi-cleanup-deny-1','approval must receive the exact callId')
  assert.equal(denyRequest.toolName,'session_insights_cleanup','approval must receive the tool name')
  assert.equal(typeof denyRequest.signal?.aborted,'boolean','approval must receive an AbortSignal')
  assert.equal(denyRequest.signal.aborted,false,'an active tool call must pass a live signal')

  approvalMode='timeout'
  const timeoutController=new AbortController()
  const beforeTimeoutCalls=approvalCalls.length
  const timeoutOutcomePromise=settleWithTimeout(tools.execute({
    agent:agentB,toolStep:captureStep(agentB),signal:timeoutController.signal,
    calls:[{type:'tool-call',id:'dsi-cleanup-timeout-1',name:'session_insights_cleanup',
      arguments:JSON.stringify({workdir:cleanupRun.workdir,confirm:true})}],
  }),15000)
  for(let i=0;i<100&&approvalCalls.length===beforeTimeoutCalls;i++)
    await new Promise(r=>setTimeout(r,50))
  assert.ok(approvalCalls.length>beforeTimeoutCalls,'timeout check must reach approval.request')
  const timeoutRequest=approvalCalls.at(-1)
  assert.equal(timeoutRequest.callId,'dsi-cleanup-timeout-1')
  assert.equal(timeoutRequest.agent,agentB)
  timeoutController.abort(new Error('approval timeout test'))
  const timeoutOutcome=await timeoutOutcomePromise
  assert.ok(!timeoutOutcome.timeout,'aborted approval request must settle')
  const timeoutErrored=timeoutOutcome.rejection!==undefined
    ||timeoutOutcome.results?.[0]?.result?.isError===true
  assert.ok(timeoutErrored,'aborted/timeout approval must not report success')
  assert.equal(timeoutRequest.signal?.aborted,true,'caller abort must propagate to the approval signal')
  assert.ok(existsSync(cleanupRun.workdir),'approval timeout/abort must not delete the run')

  approvalMode='allowed-once'
  approvalExpected={agent:agentB,callId:'dsi-cleanup-allow-1'}
  const allowBatch=await executeRaw(agentB,captureStep(agentB),'session_insights_cleanup',
    {workdir:cleanupRun.workdir,confirm:true},{callId:'dsi-cleanup-allow-1'})
  const allowedPayload=readDsiJson(readSuccessfulToolValue(allowBatch.batch,'dsi-cleanup-allow-1'))
  assert.equal(allowedPayload.deleted,true,'allowed-once approval must delete the run')
  assert.ok(!existsSync(cleanupRun.workdir),'allowed deletion must remove the run directory')
  const allowRequest=approvalCalls.at(-1)
  assert.equal(allowRequest.agent,agentB)
  assert.equal(allowRequest.callId,'dsi-cleanup-allow-1')
  assert.equal(allowRequest.toolName,'session_insights_cleanup')
  assert.equal(typeof allowRequest.signal?.aborted,'boolean')
  assert.equal(allowRequest.signal.aborted,false)

  const replayRun=readDsiPrepareValue(await nativeCall(agentB,undefined,'session_insights_prepare',
    {days:3650,privacy:'metrics',locale:'en'},{callId:nextCallId('dsi-replay-prepare')}))
  approvalExpected={agent:agentB,callId:'dsi-cleanup-allow-1'}
  const mismatchBatch=await executeRaw(agentB,captureStep(agentB),'session_insights_cleanup',
    {workdir:replayRun.workdir,confirm:true},{callId:'dsi-cleanup-mismatch-1'})
  assert.equal(mismatchBatch.batch.results[0].result.isError,true,
    'an approval bound to another callId must not authorize this call')
  assert.ok(existsSync(replayRun.workdir),'callId mismatch must not delete the run')
  const replayBatch=await executeRaw(agentB,captureStep(agentB),'session_insights_cleanup',
    {workdir:replayRun.workdir,confirm:true},{callId:'dsi-cleanup-allow-1'})
  assert.equal(replayBatch.batch.results[0].result.isError,true,
    'a one-shot approval replayed with the same callId must not authorize again')
  assert.match(JSON.stringify(replayBatch.batch.results[0].result),/replayed|not approved/i)
  assert.ok(existsSync(replayRun.workdir),'replayed approval must not delete the run')

  // Direct PTC cleanup binding must be refused before any approval request and
  // without side effects; the positive control goes through run_code's SDK.
  approvalExpected={agent:agentA,callId:'dsi-cleanup-direct-ptc-1'}
  const approvalsBeforeDirect=approvalCalls.length
  const directCleanup=await executeRaw(agentA,captureStep(agentA),'session_insights_cleanup',
    {workdir:replayRun.workdir,confirm:true},{callId:'dsi-cleanup-direct-ptc-1'})
  const directCleanupProblem=unknownToolRefusalProblem(directCleanup.batch,'dsi-cleanup-direct-ptc-1')
  assert.equal(directCleanupProblem,null,
    'direct cleanup on the PTC root must be UNKNOWN_TOOL: '+(directCleanupProblem??''))
  assert.equal(approvalCalls.length,approvalsBeforeDirect,
    'the direct PTC refusal must not reach the approval service')
  assert.ok(existsSync(replayRun.workdir),'the direct PTC refusal must not delete the run')
  const ptcPreview=readDsiJson(await ptcTool(agentA,undefined,
    'session_insights_cleanup',{workdir:replayRun.workdir,confirm:false},
    {callId:nextCallId('dsi-cleanup-ptc-preview')}))
  assert.equal(ptcPreview.deleted,false,'PTC SDK cleanup preview must succeed without deleting')
  assert.ok(existsSync(replayRun.workdir))
  result.approval_binding={missing_service_fail_closed:true,denied_no_delete:true,
    timeout_signal_propagated:true,allowed_once_deleted:true,callId_mismatch_no_delete:true,
    replay_no_delete:true,direct_ptc_no_approval:true,agent_callId_signal_recorded:true}

  // --- concurrency and result order/count -----------------------------------
  const runsBeforeOrder=await runCount()
  const orderBatch=await tools.execute({agent:agentB,toolStep:captureStep(agentB),signal,calls:[
    {type:'tool-call',id:'dsi-order-1',name:'session_insights_cleanup',
      arguments:JSON.stringify({workdir:replayRun.workdir,confirm:false})},
    {type:'tool-call',id:'dsi-order-2',name:'session_insights_cleanup',
      arguments:JSON.stringify({workdir:replayRun.workdir,confirm:false})},
  ]})
  assert.equal(orderBatch.results.length,2,'a two-call batch must return two results')
  assert.deepEqual(orderBatch.results.map(row=>row.callId),['dsi-order-1','dsi-order-2'],
    'batch result order must match the call order')
  for(const row of orderBatch.results){
    const parsed=readDsiJson(readSuccessfulToolValue({results:[row]},row.callId))
    assert.equal(parsed.deleted,false)
  }
  const concurrent=await Promise.all([
    tools.execute({agent:agentB,toolStep:captureStep(agentB),signal,calls:[{
      type:'tool-call',id:'dsi-concurrent-1',name:'session_insights_cleanup',
      arguments:JSON.stringify({workdir:replayRun.workdir,confirm:false})}]}),
    tools.execute({agent:agentB,toolStep:captureStep(agentB),signal,calls:[{
      type:'tool-call',id:'dsi-concurrent-2',name:'session_insights_cleanup',
      arguments:JSON.stringify({workdir:replayRun.workdir,confirm:false})}]}),
  ])
  for(const [index,batch] of concurrent.entries()){
    const expectedId=`dsi-concurrent-${index+1}`
    assert.equal(batch.results.length,1,'each concurrent batch returns exactly one result')
    assert.equal(batch.results[0].callId,expectedId,'concurrent results keep their own callId')
    const parsed=readDsiJson(readSuccessfulToolValue(batch,expectedId))
    assert.equal(parsed.deleted,false)
  }
  assert.equal(await runCount(),runsBeforeOrder,'cleanup previews and concurrency must create no runs')
  result.concurrency_order={multi_call_rows:2,order_preserved:true,concurrent_batches:2,
    each_batch_one_row:true,no_extra_runs:true}

  // --- command entry and return structure -----------------------------------
  const invokeDsiCommand=async input=>{
    const command=await bootCtx.commands.execute(agentB,'/session-insights '+input,[],signal)
    assert.ok(command?.result,'command must be mounted on the native agent')
    return command.result
  }
  const commandSuccess=await invokeDsiCommand(
    '--deterministic --no-open --days 3650 --privacy metrics --locale en',{signal})
  assert.equal(commandSuccess.kind,'success','deterministic command must return success kind')
  assert.equal(typeof commandSuccess.text,'string','command success must return text')
  const commandReportPath=commandSuccess.text.trim()
  assert.ok(existsSync(commandReportPath),`command report must exist: ${commandReportPath}`)
  const commandHtml=await readFile(commandReportPath,'utf8')
  assert.ok(commandHtml.includes('<html lang="en">'),'command report must render the requested locale')
  const commandDir=join(commandReportPath,'..')
  const commandJson=(await readDir(commandDir)).find(name=>name.includes('report')&&name.endsWith('.json')&&!name.startsWith('base-'))
  const commandReport=JSON.parse(await readFile(join(commandDir,commandJson),'utf8'))
  assert.equal(commandReport.totals.sessions,1,'command report must cover the synthetic session')
  const commandError=await invokeDsiCommand('--definitely-unknown-option',{signal})
  assert.equal(commandError.kind,'error','invalid command input must return error kind')
  assert.match(commandError.text,/unknown option/,'command error must preserve its message structure')
  result.command_entry={success_kind:commandSuccess.kind,error_kind:commandError.kind,
    report_rendered:true,return_structure_verified:true}

  // --- mid-flight caller cancellation ---------------------------------------
  // The program proves it started (marker), then idles; the caller aborts and
  // the batch settles as cancelled. The started marker stays: started work
  // may have produced side effects and is never claimed as "not executed".
  const startedMarker=join(workdir,'ptc-started-marker.txt'),doneMarker=join(workdir,'ptc-done-marker.txt')
  // The default persistent PTC runtime does not cancel arbitrary Node timers.
  // Observe the host boundary directly: a delayed dispatch must never reach
  // this registered definition after the evaluation is cancelled.
  const removeFinishProbe=tools.register({
    name:'dsi_finish_probe', description:'Record an accepted delayed host call',
    parameters:{type:'object',properties:{phase:{type:'string'}},required:['phase']},
    output:{schema:{type:'object',properties:{}},render:()=>[{type:'text',text:'ran'}]},
    async execute({phase}) {
      assert.ok(['control','cancel','unload'].includes(phase))
      await writeFile(phase==='unload'?done2:doneMarker,'done',{flag:'wx'})
      return {text:'done'}
    },
  })
  cleanup('finish probe',removeFinishProbe)
  await ptcTool(agentA,undefined,'dsi_finish_probe',{phase:'control'})
  assert.equal(await readFile(doneMarker,'utf8'),'done')
  await rm(doneMarker)
  const cancelController=new AbortController()
  const cancelStep=captureStep(agentA)
  await assembleFor(cancelStep,agentA)
  const midFlight=settleWithTimeout(tools.execute({agent:agentA,toolStep:cancelStep,signal:cancelController.signal,calls:[{
    type:'tool-call',id:'dsi-midflight-1',name:'run_code',
    arguments:JSON.stringify({code:`await tools.session_insights_prepare({days: 3650, privacy: 'metrics', locale: 'en'})\nawait (await import('node:fs/promises')).writeFile(${JSON.stringify(startedMarker)},'started')\nawait new Promise(r=>setTimeout(r,1800))\nawait tools.dsi_finish_probe({phase:'cancel'})\ninspect('completed')`,description:'long program for mid-flight cancellation'}),
  }]}),60000)
  let started=false
  for (let i=0;i<100 && !started;i++) {
    await new Promise(r=>setTimeout(r,100))
    started=existsSync(startedMarker)
  }
  assert.ok(started,'the PTC program must verifiably start before cancellation')
  const runsAtAbort=await runCount()
  cancelController.abort(new Error('caller cancelled mid-flight'))
  // Consume the ACTUALLY awaited batch (never the promise): the reviewed
  // real shape is an error batch carrying the official ABORTED classification.
  const midOutcome=await midFlight
  assert.ok(!midOutcome.timeout,'the cancelled batch must settle after abort')
  const cancelledBatch=classifySettledBatch(midOutcome)
  assert.equal(cancelledBatch.shape,'error-result',
    'caller cancellation must settle as an error-result batch, got: '+cancelledBatch.shape+' ('+cancelledBatch.classification.slice(0,160)+')')
  assert.equal(cancelledBatch.callId,'dsi-midflight-1',
    'the cancelled batch must report the cancelled call, got: '+cancelledBatch.callId)
  assert.equal(cancelledBatch.code,'ABORTED',
    'caller cancellation must carry the official ABORTED classification, got: '+cancelledBatch.classification.slice(0,160))
  const settledShape=cancelledBatch.shape
  const classification=cancelledBatch.classification
  assert.ok(existsSync(startedMarker),'the started marker stays: the call did begin')
  // The default REPL retains timers across evaluations. The Agent owns that
  // process. End its lifetime explicitly and observe the full timer horizon.
  await new Promise(r=>setTimeout(r,2200))
  await bootCtx.ptcRuntime.release(agentA)
  assert.ok(!existsSync(doneMarker),'the cancelled program must not dispatch a late tool')
  const runsAfterCancel=await runCount()
  assert.equal(runsAfterCancel,runsAtAbort,'no new run after caller abort')
  // The PTC root stays healthy after cancellation: a fresh short program
  // still executes, proving no residual child/task was left behind.
  const healthy=await tools.execute({agent:agentA,toolStep:captureStep(agentA),signal,calls:[{
    type:'tool-call',id:'dsi-post-cancel-1',name:'run_code',
    arguments:JSON.stringify({code:"inspect('alive')",description:'post-cancel health probe'}),
  }]})
  assert.equal(healthy.results[0].result.isError,false,'the PTC root must stay usable after cancellation')
  result.midflight_cancellation={settled:true,started_recorded:true,completed:false,settled_shape:settledShape,classification:classification.slice(0,140)}

  // --- root unload with an already accepted batch ---------------------------
  // Start a program under Agent A's PTC root, prove it started, then unload
  // that root. New calls on the missing root fail with
  // TOOL_REGISTRY_UNAVAILABLE; the already accepted batch still settles under
  // its original root (success or an old-root failure, never a timeout), and
  // the native root keeps serving unaffected.
  const disposeController=new AbortController()
  const started2=join(workdir,'ptc-started-marker-2.txt'),done2=join(workdir,'ptc-done-marker-2.txt')
  const unloadStep=captureStep(agentA)
  await assembleFor(unloadStep,agentA)
  const midDispose=settleWithTimeout(tools.execute({agent:agentA,toolStep:unloadStep,signal:disposeController.signal,calls:[{
    type:'tool-call',id:'dsi-mid-dispose-1',name:'run_code',
    arguments:JSON.stringify({code:`await (await import('node:fs/promises')).writeFile(${JSON.stringify(started2)},'started')\nawait new Promise(r=>setTimeout(r,1200))\nawait tools.dsi_finish_probe({phase:'unload'})\ninspect('completed')`,description:'accepted batch across root unload'}),
  }]}),30000)
  let started2Seen=false
  for (let i=0;i<100 && !started2Seen;i++) {
    await new Promise(r=>setTimeout(r,100))
    started2Seen=existsSync(started2)
  }
  assert.ok(started2Seen,'the program must verifiably start before the root unloads')
  await unloadPtcRoot()
  const afterUnloadOutcome=await settleWithTimeout(Promise.resolve().then(()=>tools.execute({
    agent:agentA,toolStep:unloadStep,signal,calls:[{
      type:'tool-call',id:'dsi-after-unload-1',name:'run_code',
      arguments:JSON.stringify({code:"inspect('must-not-run')",description:'new call after root unload'}),
    }],
  })),15000)
  const afterUnloadProblem=registryUnavailableProblem(afterUnloadOutcome,'dsi-after-unload-1')
  assert.equal(afterUnloadProblem,null,
    'a new call after root unload must report TOOL_REGISTRY_UNAVAILABLE: '
      +(afterUnloadProblem??'')+' '+JSON.stringify(afterUnloadOutcome).slice(0,240))
  const disposeOutcome=await midDispose
  assert.ok(!disposeOutcome.timeout,'the already accepted batch must settle after the root unloads')
  assert.ok(existsSync(started2),'the accepted batch started marker stays')
  let disposeShape,disposeCode
  if(disposeOutcome.rejection!==undefined){
    disposeShape='rejected'
    const rejection=disposeOutcome.rejection
    disposeCode=String(rejection?.code??rejection?.info?.code??rejection?.error?.code??'')
  }else{
    const rows=disposeOutcome.results
    assert.ok(Array.isArray(rows)&&rows.length===1,
      'the accepted batch must settle with its one result row')
    assert.equal(rows[0].callId,'dsi-mid-dispose-1',
      'the accepted batch must report its original callId')
    const result=rows[0].result
    assert.ok(result&&typeof result.isError==='boolean','the accepted batch must have a result payload')
    if(result.isError===false){
      disposeShape='success'
      disposeCode=''
    }else{
      disposeShape='error-result'
      disposeCode=String(result.error?.info?.code??result.error?.code??'')
    }
  }
  if(disposeShape==='success'){
    assert.ok(existsSync(done2),'an accepted batch that succeeds under its original root must run to completion')
  }else{
    assert.equal(disposeShape,'error-result')
    assert.ok(['ABORTED','CODE_RUN_FAILED'].includes(disposeCode))
    assert.match(disposeOutcome.results[0].result.error.message,/abort|cancel/i)
    // Root unmount alone does not own the retained process. The Agent's
    // lifecycle must release it before the pending callback can write.
    await new Promise(r=>setTimeout(r,1600))
    await scopeA.dispose()
    assert.ok(!existsSync(done2),'no host call may start after an accepted batch aborts')
  }
  result.root_unload={new_call_code:'TOOL_REGISTRY_UNAVAILABLE',no_fallback:true,
    accepted_batch_settled:true,accepted_shape:disposeShape,
    accepted_code:disposeCode,started_recorded:true,retained_process_owner:"agent"}
  // The unaffected native root (and Agent B) keeps serving after Agent A's
  // root is unloaded — the refusal is root-specific, not product-wide.
  const defaultStillWorks=await tools.execute({toolStep:captureStep(undefined),signal,calls:[{
    type:'tool-call',id:'dsi-default-still-1',name:'session_insights_prepare',
    arguments:JSON.stringify({days:3650,privacy:'metrics',locale:'en'}),
  }]})
  assert.equal(defaultStillWorks.results[0].result.isError,false,'the native root must keep serving after the PTC root unloads')
  const agentBStillWorks=await executeRaw(agentB,captureStep(agentB),'session_insights_prepare',
    {days:3650,privacy:'metrics',locale:'en'},{callId:'dsi-agent-b-still-1'})
  readSuccessfulToolValue(agentBStillWorks.batch,'dsi-agent-b-still-1')
  result.default_scope_unaffected=true

  result.status='pass'
} catch (error) {
  primaryFailure=primaryFailure ?? error
} finally {
  // Ownership holds on every path: environment first, then acquired
  // resources in reverse order. Cleanup failures never mask the primary
  // failure and never pass silently.
  const failures=[]
  for (const [label,fn] of cleanups.reverse()) {
    try {await fn()} catch (error) {failures.push({label,error:error.message})}
  }
  if (FAIL_STAGE==='cleanup') failures.push({label:'injected',error:'injected cleanup failure'})
  if (failures.length) {
    console.error('cleanup failures:',JSON.stringify(failures))
    primaryFailure=primaryFailure ?? new Error('cleanup failed: '+failures.map(f=>f.label).join(', '))
  }
}
if (primaryFailure!==undefined) {console.error(primaryFailure);process.exitCode=1}
else console.log(JSON.stringify(result))

// Self-test: controlled failure injection over the real runner paths. Each
// child asserts its exit code and its cleanup state (scratch tree removed) so
// the failure paths are consumed, not just present.
// Spawn one child runner bound to an explicit shared task root: the child's
// TMPDIR/TMP/TEMP all point at the parent-created scratch, and the child
// reports its actual scratchRoot on stderr. The parent inspects THAT root.
function spawnBoundRunner(stageEnv,taskRoot,extraEnv={}){
  const r=spawnSync(process.execPath,[fileURLToPath(import.meta.url),runtime],{
    encoding:'utf8',timeout:300000,
    env:{...process.env,...stageEnv,...extraEnv,TMPDIR:taskRoot,TMP:taskRoot,TEMP:taskRoot,
      DSI_EXECUTOR_REPORT_SCRATCH:'1'}})
  const reported=[...r.stderr.matchAll(/RUNNER_SCRATCH=(.+)/g)].map(m=>m[1])
  const reportedStaging=[...r.stderr.matchAll(/RUNNER_STAGING=(.+)/g)].map(m=>m[1])
  const leaked=readdirSync(taskRoot).filter(n=>n.startsWith('dsi-executor-runner-'))
  // The staging root lives under the runtime closure, not the task root; its
  // leak state is checked against the exact identity the child reported.
  const stagingLeft=reportedStaging.some(p=>existsSync(p))
  return {exit:r.status,stderr:r.stderr,reportedScratch:reported,reportedStaging,
    scratchLeft:leaked.length>0,stagingLeft,leakedNames:leaked,childStdout:r.stdout}
}
async function selfTest() {
  const runs=[]
  const stageLeft=run=>({
    exit:run.exit, scratchLeft:run.scratchLeft, stagingLeft:run.stagingLeft })
  // Negative controls FIRST: real children that exit 1 but deliberately leak
  // must FAIL the cleanup verdict. A non-zero exit alone is never accepted as
  // clean, and every tracked resource (scratch AND staging) is checked.
  {
    const leakRoot=mkdtempSync(join(tmpdir(),'dsi-executor-selftest-'))
    try {
      const leak=spawnBoundRunner({DSI_EXECUTOR_FAIL_STAGE:'boot',DSI_EXECUTOR_LEAK:'scratch'},leakRoot)
      const leakVerdict=selfTestVerdict({stage:'leak-scratch',...stageLeft(leak)})
      runs.push({stage:'leak-scratch-negative-control',...stageLeft(leak),
        reportedScratch:leak.reportedScratch,reportedStaging:leak.reportedStaging,verdict:leakVerdict})
      assert.ok(leak.exit===1,'the scratch-leak child must exit 1 (cleanup failed), got '+leak.exit)
      assert.ok(leak.scratchLeft,'the scratch-leak child must really leave its scratch tree behind')
      assert.ok(leakVerdict!==null,'negative control failed: the verdict accepted a scratch-leaking child')
    } finally {
      rmSync(leakRoot,{recursive:true,force:true})
    }
  }
  {
    // Staging leak: the home scratch IS cleaned, the child exits 1, but the
    // staging root stays behind inside the runtime closure — the verdict must
    // refuse this shape too, and the parent removes the leaked staging root
    // it owns before finishing.
    const stagingRoot=mkdtempSync(join(tmpdir(),'dsi-executor-selftest-'))
    try {
      const leak=spawnBoundRunner({DSI_EXECUTOR_FAIL_STAGE:'boot',DSI_EXECUTOR_LEAK:'staging'},stagingRoot)
      const leakVerdict=selfTestVerdict({stage:'leak-staging',...stageLeft(leak)})
      runs.push({stage:'leak-staging-negative-control',...stageLeft(leak),
        reportedScratch:leak.reportedScratch,reportedStaging:leak.reportedStaging,verdict:leakVerdict})
      assert.ok(leak.exit===1,'the staging-leak child must exit 1 (cleanup failed), got '+leak.exit)
      assert.ok(!leak.scratchLeft,'the staging-leak child must still clean its scratch tree')
      assert.ok(leak.stagingLeft,'the staging-leak child must really leave its staging root behind')
      assert.ok(leakVerdict!==null,'negative control failed: the verdict accepted a staging-leaking child')
      assert.ok(leak.reportedStaging.length===1,'the staging-leak child must report its staging root')
      for (const leaked of leak.reportedStaging) await rm(leaked,{recursive:true,force:true})
    } finally {
      rmSync(stagingRoot,{recursive:true,force:true})
    }
  }
  // The injected-failure stages: each child exits 1 AND cleans both tracked
  // resources (verified via the identities the child actually reported).
  for (const stage of ['boot','init','stage','copy','cleanup']) {
    const taskRoot=mkdtempSync(join(tmpdir(),'dsi-executor-selftest-'))
    try {
      const run=spawnBoundRunner({DSI_EXECUTOR_FAIL_STAGE:stage},taskRoot)
      const verdict=selfTestVerdict({stage,...stageLeft(run)})
      runs.push({stage,...stageLeft(run),
        reportedScratch:run.reportedScratch,reportedStaging:run.reportedStaging,verdict})
      assert.equal(verdict,null,'injected stage '+stage+' failed the cleanup verdict: '+verdict
        +' (stderr tail: '+run.stderr.slice(-200)+')')
      assert.ok(run.reportedScratch.length===1,
        'the child must report its actual scratch root: '+JSON.stringify(run.reportedScratch))
      assert.ok(run.reportedScratch[0].startsWith(taskRoot),
        'the child scratch must live inside the shared task root: '+run.reportedScratch[0])
      assert.ok(existsSync(run.reportedScratch[0])===false,
        'the reported scratch must be gone after the child exits')
    } finally {
      rmSync(taskRoot,{recursive:true,force:true})
    }
  }
  // Consecutive runs must not reuse or inherit each other's staging: two
  // real boot-failure children report distinct staging roots, both exit 1,
  // and neither leaves its staging behind.
  {
    const taskRoot=mkdtempSync(join(tmpdir(),'dsi-executor-selftest-'))
    try {
      const first=spawnBoundRunner({DSI_EXECUTOR_FAIL_STAGE:'boot'},taskRoot)
      const second=spawnBoundRunner({DSI_EXECUTOR_FAIL_STAGE:'boot'},taskRoot)
      for (const [label,run] of [['first',first],['second',second]]) {
        const verdict=selfTestVerdict({stage:label,...stageLeft(run)})
        assert.equal(verdict,null,'consecutive run '+label+' failed the cleanup verdict: '+verdict)
        assert.ok(run.reportedStaging.length===1,'the child must report its staging root')
      }
      assert.notEqual(first.reportedStaging[0],second.reportedStaging[0],
        'consecutive runs must allocate distinct staging roots')
      assert.ok(!existsSync(first.reportedStaging[0]) && !existsSync(second.reportedStaging[0]),
        'neither consecutive run may leave its staging behind')
      runs.push({stage:'double-boot-consecutive',exit:first.exit,scratchLeft:false,
        stagingLeft:false,reportedScratch:[first.reportedScratch[0],second.reportedScratch[0]],
        reportedStaging:[first.reportedStaging[0],second.reportedStaging[0]],verdict:null})
    } finally {
      rmSync(taskRoot,{recursive:true,force:true})
    }
  }
  console.log(JSON.stringify({self_test:'pass',
    runs:runs.map(r=>({stage:r.stage,exit:r.exit,scratchLeft:r.scratchLeft,
      stagingLeft:r.stagingLeft,verdict:r.verdict===null?'clean':r.verdict.slice(0,80)}))}))
}
if (runSelfTest) await selfTest()
