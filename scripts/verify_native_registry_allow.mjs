// Synthetic calls through the installed DSH native registry and ToolsService.
// No Agent, model, subprocess, or user profile is used.
import assert from 'node:assert/strict'
import { readFile, realpath } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { dirname, join, resolve } from 'node:path'
import { pathToFileURL } from 'node:url'

const [runtime, expectedVersion] = process.argv.slice(2)
if (!runtime || !expectedVersion)
  throw new Error('Usage: node scripts/verify_native_registry_allow.mjs <full-host-tree> <expected-dsh-version>')

const hostManifest = await realpath(join(resolve(runtime), 'node_modules/@deepseek-ai/dsh/package.json'))
const host = JSON.parse(await readFile(hostManifest, 'utf8'))
assert.equal(host.version, expectedVersion, 'DSH package version')
const require = createRequire(hostManifest)
const load = async name => import(pathToFileURL(require.resolve(name)).href)

const nativeRegistryPackage = '@deepseek-ai/dsh-tool-registry-native'
const nativeRegistryEntry = await realpath(require.resolve(nativeRegistryPackage))
const nativeManifest = JSON.parse(await readFile(join(dirname(nativeRegistryEntry), '..', 'package.json'), 'utf8'))
assert.equal(nativeManifest.name, nativeRegistryPackage)
assert.equal(nativeManifest.version, expectedVersion, 'native registry package version')

const { Context } = await load('@deepseek-ai/cordis')
const { default: SessionData } = await load('@deepseek-ai/dsh-session-data-persisted')
const { default: SessionProjections } = await load('@deepseek-ai/dsh-session-projection')
const { SystemPrompt } = await load('@deepseek-ai/dsh-system-prompt')
const { ToolsService } = await load('@deepseek-ai/dsh-tools')
const { ToolStep } = await load('@deepseek-ai/dsh-tools/pipeline')
const nativeRegistry = await load(nativeRegistryPackage)

const names = ['dsi_registry_probe_a', 'dsi_registry_probe_b']
const cases = [
  ['default', {}, names],
  ['restricted', { allow: [names[0]] }, [names[0]]],
  ['empty', { allow: [] }, []],
]

for (const [label, config, expected] of cases) {
  const ctx = new Context()
  try {
    await ctx.plugin(SessionData, {})
    await ctx.plugin(SessionProjections, {})
    await ctx.plugin(SystemPrompt, {})
    await ctx.plugin(ToolsService, {})
    await ctx.plugin(nativeRegistry, config)
    const tools = ctx.tools
    const executed = []
    for (const name of names) {
      tools.register({
        name,
        description: 'Synthetic native registry probe',
        parameters: { type: 'object', properties: {} },
        output: { schema: { type: 'object', properties: {} }, render: () => [{ type: 'text', text: 'ran' }] },
        async execute() {
          executed.push(name)
          return { text: name }
        },
      })
    }

    assert.deepEqual(tools.getAll().map(tool => tool.name).sort(), expected, label)
    const toolStep = ToolStep.capture(tools)
    assert.deepEqual(toolStep.declarations.map(tool => tool.name).sort(), expected, label)
    const assembly = await ctx.systemPrompt.assemble({ toolStep })
    assert.deepEqual(assembly.tools.map(tool => tool.name).sort(), expected, label)

    const expectedExecutions = []
    for (const name of names) {
      const allowed = expected.includes(name)
      assert.equal(tools.get(name)?.name, allowed ? name : undefined, label)
      // Exercise direct host dispatch and dispatch constrained by captured declarations.
      for (const step of [undefined, toolStep]) {
        const id = `${label}-${name}-${step ? 'step' : 'direct'}`
        const batch = await tools.execute({
          toolStep: step,
          calls: [{ type: 'tool-call', id, name, arguments: '{}' }],
          signal: new AbortController().signal,
        })
        assert.equal(batch.results.length, 1, id)
        const [{ callId, result }] = batch.results
        assert.equal(callId, id)
        assert.equal(result.isError, !allowed, id)
        if (allowed) {
          assert.deepEqual(result.value, { text: name }, id)
          expectedExecutions.push(name)
        } else {
          assert.equal(result.error?.info?.code ?? result.error?.code, 'UNKNOWN_TOOL', id)
        }
        assert.deepEqual(executed, expectedExecutions, id)
      }
    }
  } finally {
    await ctx.fiber.dispose()
  }
}

console.log(JSON.stringify({ status: 'pass', host: expectedVersion, cases: cases.map(([label]) => label) }))
