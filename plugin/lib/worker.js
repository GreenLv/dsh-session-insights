import { parentPort, workerData } from 'node:worker_threads'
import { buildReport } from './analyzer.js'

const { report, sessions, options } = buildReport(workerData.snapshots, workerData.options)
// Semantic selection only joins these fields. Keep call maps, fingerprints
// and other parser state in the Worker instead of cloning them to the host.
parentPort.postMessage({
  report,
  options,
  sessions: sessions.map(({ family, time, rawId, role, messages }) =>
    ({ family, time, rawId, role, messages })),
})
