// Verify the real official app-boot consumer, rather than a semver facsimile.
import assert from 'node:assert/strict'
import {createRequire} from 'node:module'
import {readFile,realpath} from 'node:fs/promises'
import {join,resolve} from 'node:path'
import {pathToFileURL} from 'node:url'
import {HOST_TARGETS,MINIMUM_DSH_RANGE} from './acceptance_identity.mjs'
const root=resolve(process.argv[2] || '')
if(!process.argv[2])throw new Error('official DSH runtime root required')
const req=createRequire(join(root,'package.json'))
const hostReq=createRequire(await realpath(join(root,'node_modules/@deepseek-ai/dsh/package.json')))
const bootPath=hostReq.resolve('@deepseek-ai/dsh-app-boot')
const {evaluatePluginCompatibility,getDshRuntimeVersion}=await import(pathToFileURL(bootPath).href)
// The runtime's own published identity is read from its installed packages and
// compared against the caller-provided expectation, so a wrong or mixed
// runtime fails here instead of silently validating against the wrong host.
const runtimeVersion=getDshRuntimeVersion()
const expectedVersion=process.argv[3]
if(!expectedVersion)throw new Error('expected runtime version required (from HOST_TARGETS)')
assert.equal(expectedVersion,HOST_TARGETS.primary,`expected version must be the single acceptance target ${HOST_TARGETS.primary}`)
assert.equal(runtimeVersion,expectedVersion,`actual runtime ${runtimeVersion} != expected ${expectedVersion}`)
// Optionally also prove the contract runtime tree resolves to the same version
// (its packages are read directly), so CI cannot mix a mismatched host with the
// contract runtime or vice versa.
const runtimeFlagIndex=process.argv.indexOf('--runtime')
if(runtimeFlagIndex>=0){
  const runtimeRoot=resolve(process.argv[runtimeFlagIndex+1]||'')
  const {inspectRuntime}=await import(new URL('./acceptance_identity.mjs',import.meta.url).href)
  await inspectRuntime(runtimeRoot,expectedVersion)
}
const manifest=JSON.parse(await readFile(new URL('../package.json',import.meta.url),'utf8'))
// Floor 0.4.0-rc.2, later RCs, stable, future minor/major and build metadata
// are admitted by the declared range (forward compatibility, never a
// whitelist). Older releases, including the 0.4 alphas, are refused.
// Range admission does not claim a future host has been executed or that
// unknown required events are accepted.
const admitted=['0.4.0-rc.2','0.4.0-rc.2+build.7','0.4.0-rc.3','0.4.0-rc.10','0.4.0','0.4.1-rc.1','0.5.0-rc.1','1.0.0']
for(const version of admitted)assert.equal(evaluatePluginCompatibility(manifest,{},version),undefined,version)
const belowFloor=[
  '0.2.0','0.2.0-rc.1','0.2.0-rc.2','0.2.1-rc.1','0.2.1-rc.2','0.2.1-rc.5','0.2.1',
  '0.2.2-alpha.2','0.2.2-beta.1','0.2.2-rc.0','0.2.2-rc.1','0.2.2-rc.1+build.7','0.2.2-rc.2',
  '0.2.2-rc.2+build.7','0.2.2-rc.3','0.2.2-rc.4','0.2.2-rc.5','0.2.2-rc.6','0.2.2','0.2.3-rc.1',
  '0.3.0-alpha.1','0.3.0-rc.1','0.3.0-rc.1+build.7',
  '0.3.0-rc.2','0.3.0-rc.2+build.7','0.3.0-rc.3','0.3.0-rc.3+build.7',
  '0.3.0-rc.4','0.3.0-rc.4+build.7',
  '0.3.0-rc.5','0.3.0-rc.5+build.7','0.3.0','0.3.1-rc.1','0.3.99',
  '0.4.0-alpha.1','0.4.0-alpha.3','0.4.0-beta.1','0.4.0-rc.0','0.4.0-rc.0+build.7',
  '0.4.0-rc.1','0.4.0-rc.1+build.7',
]
for(const version of belowFloor)assert.ok(evaluatePluginCompatibility(manifest,{},version),version)
for(const version of ['not-a-version','0.2'])assert.throws(()=>evaluatePluginCompatibility(manifest,{},version))
// Product metadata must name the same single range in every admission field.
assert.equal(manifest.engines?.dsh,MINIMUM_DSH_RANGE)
assert.equal(manifest.dsh?.engines?.dsh,MINIMUM_DSH_RANGE)
for (const suffix of ['agent','commands','session-query','tools','llm'])
  assert.equal(manifest.peerDependencies?.['@deepseek-ai/dsh-' + suffix], MINIMUM_DSH_RANGE, suffix)
for(const [name,range] of Object.entries(manifest.peerDependencies||{}))
  if(name.startsWith('@deepseek-ai/dsh-'))assert.equal(range,MINIMUM_DSH_RANGE,name)
// Check the actual app-boot peer fallback and engines precedence separately.
const peersOnly={...manifest,engines:{}}
for(const version of admitted)assert.equal(evaluatePluginCompatibility(peersOnly,{},version),undefined,version)
for(const version of belowFloor)assert.ok(evaluatePluginCompatibility(peersOnly,{},version),version)
// Explicit precedence conflicts: engines.dsh decides even when dsh metadata
// and peers disagree; without engines.dsh, an incompatible peer refuses.
const incompatiblePeer={...manifest,peerDependencies:{...manifest.peerDependencies,'@deepseek-ai/dsh-agent':'<0.0.1'}}
assert.equal(evaluatePluginCompatibility(incompatiblePeer,{},expectedVersion),undefined,'engines.dsh must take precedence')
assert.ok(evaluatePluginCompatibility({...incompatiblePeer,engines:{}},{},expectedVersion),'peer fallback must detect an incompatible peer')
const conflictingMetadata={...manifest,engines:{dsh:'<0.0.1'},dsh:{engines:{dsh:MINIMUM_DSH_RANGE}}}
assert.ok(evaluatePluginCompatibility(conflictingMetadata,{},expectedVersion),'engines.dsh conflicts must refuse')
assert.equal(evaluatePluginCompatibility({}, {}, expectedVersion), undefined)
for (const field of ['name','version']) {
  const invalid = {...conflictingMetadata}
  delete invalid[field]
  assert.throws(() => evaluatePluginCompatibility(invalid, {}, expectedVersion))
}
console.log(JSON.stringify({status:'pass',consumer:'official dsh-app-boot',consumer_version:runtimeVersion,expected_version:expectedVersion,admitted,rejected:[...belowFloor,'not-a-version','0.2'],scope:'version admission with constructed metadata; future host execution not claimed'}))
