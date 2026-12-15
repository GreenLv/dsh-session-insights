// Test-only official services. The caller resolves every module from its
// selected runtime, and owns the enclosing Cordis context even on failure.
export async function mountSessions(ctx, load, {projections = false, cacheSize = 1} = {}) {
  const use = async (suffix, config = {}) => ctx.plugin((await load('@deepseek-ai/dsh-' + suffix)).default, config)
  if (!ctx.get('sessionData')) await use('session-data-persisted')
  if (!projections) await use('session-projection')
  const {SessionStore} = await load('@deepseek-ai/dsh-session-store')
  await ctx.plugin(SessionStore, {})
  await use('session-query-sqlite', {path: ':memory:', openAt: 'never', preparedSessionCacheSize: cacheSize})
  if (!ctx.sessions || !ctx.sessionQuery) throw new Error('session services failed to mount')
}

export async function mountTools(ctx, load) {
  const {SystemPrompt} = await load('@deepseek-ai/dsh-system-prompt')
  const {CommandRuntime} = await load('@deepseek-ai/dsh-commands')
  const {ToolsService} = await load('@deepseek-ai/dsh-tools')
  const {NativeToolRegistry} = await load('@deepseek-ai/dsh-tool-registry-native')
  for (const service of [SystemPrompt, CommandRuntime, ToolsService]) await ctx.plugin(service, {})
  ctx.tools.setRoot(new NativeToolRegistry())
}

export async function enterFixture(ctx, header, events = [], inheritedEventCount = 0) {
  const data = await ctx.sessionData.create(header, {seed: events, inheritedEventCount})
  let detach
  try {
    const session = ctx.sessions.prepare(data, {mode: 'create'})
    detach = ctx.sessions.enter(session)
    ctx.sessions.announce(session)
    ctx.effect(() => async () => {
      try { detach() } finally { await data.close() }
    }, 'DSI synthetic session')
    return session
  } catch (error) {
    try { detach?.() } finally { await data.close() }
    throw error
  }
}
