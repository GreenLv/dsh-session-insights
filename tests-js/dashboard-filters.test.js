import test from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {runInNewContext} from 'node:vm'

// Exercise the shipped offline script with just the view state used by these operations.
const source = readFileSync(new URL('../src/dsh_session_insights/assets/dashboard.html', import.meta.url), 'utf8')
function section(start, end) {
  const from = source.indexOf('    function ' + start + '(')
  const to = source.indexOf('    function ' + end + '(', from)
  assert.ok(from >= 0 && to > from)
  return source.slice(from, to)
}

test('successive drill-downs intersect, preserve previous scope and do not duplicate a filter', () => {
  const state = {
    drills: [], go: view => assert.equal(view, 'sessions'),
    applyFilters() { state.updates++ }, updates: 0,
  }
  runInNewContext(section('matchesDrill', 'showScope'), state)
  const completed = {status: 'completed', tool_failures: 2}
  const partial = {status: 'partial', tool_failures: 0}
  const both = {...partial, tool_failures: 3, tool_activity: {read: {calls: 1}}}
  const rows = [completed, partial, both]
  state.inspect('partial', 'Incomplete')
  const previous = state.drills
  assert.deepEqual(rows.filter(state.matchesDrill), [partial, both])
  state.inspect('tool_failures', 'Failures')
  state.inspect('tool_failures', 'Failures')
  assert.equal(state.updates, 2)
  assert.equal(previous.length, 1)
  assert.deepEqual(rows.filter(state.matchesDrill), [both])
  state.inspect('calls', 'Read', 'read')
  assert.equal(state.matchesDrill({...both, tool_activity: {}}), false)
  assert.equal(state.matchesDrill(both), true)
})

test('empty reports exclude unscoped excerpts and model data, even when every row matches', () => {
  const state = {
    sessions: [], excerpts: [{text: 'unscoped'}], filteredSessions: () => [],
    byId: () => ({value: ''}), report: {scope: {}, semantic_analysis: {status: 'complete'},
      recommendations: [{id: 'global'}], semantic_workflows: [{}], semantic_facets: [{}]},
    drills: [], summarize: rows => ({sessions: rows.length}),
  }
  runInNewContext(section('selectedExcerpts', 'renderDrilldown') + section('filteredExport', 'markdownExport'), state)
  const exported = state.filteredExport()
  assert.equal(exported.semantic_analysis, null)
  for (const field of ['excerpts', 'full_scope_recommendations', 'semantic_workflows', 'semantic_facets']) {
    assert.equal(exported[field].length, 0, field)
  }
})
