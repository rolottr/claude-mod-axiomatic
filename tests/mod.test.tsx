import { expect, mock, test } from 'claude-code/testing'
import type { TestBody } from 'claude-code/testing'

import type { Report } from '../types'

type On = Parameters<TestBody>[1]

const ROOT = '/work/app'
const HOME = '/Users/me'

const PANE = {
  plugin: 'axiomatic',
  component: 'Pane',
  requestId: 'axiomatic-matrix',
  props: {
    title: 'Axiomatic Design',
    isFocused: true,
    bodyColumns: 80,
    placement: 'dock',
    scroll: { offset: 0, bodyRows: 40 },
    view: {},
  },
} as const

const EVIDENCE = [{ file: 'Sources/Core/Use.swift', line: 12, symbol: 'FeatureView', kind: 'type-ref' }]

// A coupled report: Core and Feature depend on each other; App sits on top.
const COUPLED: Report = {
  schema: 'axiomatic-design/1',
  name: 'app',
  repo: ROOT,
  commit: 'abc1234',
  root: 'Sources',
  depth: 1,
  files: 4,
  loc: 120,
  engines: { swift: 'declared-symbols' },
  summary: {
    verdict: 'coupled', label: 'Coupled', nodes: 3, edges: 4, references: 6, sccs: 1, largest_cycle: 2,
    upper_cells: 1, cyclic_nodes: 2, acyclic_nodes: 1, density: 0.67,
  },
  order: ['Core', 'Feature', 'App'],
  modules: [
    { id: 'Core', files: 2, loc: 60, languages: ['swift'], fan_in: 2, fan_out: 1, layer: 0, scc: 0, role: 'cyclic', upward: 1 },
    { id: 'Feature', files: 1, loc: 30, languages: ['swift'], fan_in: 2, fan_out: 1, layer: 0, scc: 0, role: 'cyclic', upward: 0 },
    { id: 'App', files: 1, loc: 30, languages: ['swift'], fan_in: 0, fan_out: 2, layer: 1, scc: null, role: 'top', upward: 0 },
  ],
  edges: [
    { from: 'Core', to: 'Feature', kind: 'upper', count: 1, files: 1, evidence: EVIDENCE },
    { from: 'Feature', to: 'Core', kind: 'lower', count: 2, files: 1, evidence: [] },
    { from: 'App', to: 'Core', kind: 'lower', count: 1, files: 1, evidence: [] },
    { from: 'App', to: 'Feature', kind: 'lower', count: 2, files: 1, evidence: [] },
  ],
  sccs: [{ id: 0, members: ['Core', 'Feature'], size: 2, internal_edges: 2, upper_cells: 1, method: 'exact', layer: 0 }],
  cuts: {
    edges: [{ step: 1, from: 'Core', to: 'Feature', count: 1, files: 1, cyclic_after: 0, acyclic_after: 3, sccs_after: 0, largest_after: 0 }],
    hubs: [{ module: 'Core', action: 'invert-dependencies', edges: 1, files: 1, fan_in_cycle: 1, fan_out_cycle: 1, cyclic_after: 0, acyclic_after: 3, largest_after: 0 }],
    remaining: 0,
  },
  diagonal: { isolated: [], hot_swappable: ['App'], foundations: [] },
  compare: null,
  warnings: [],
}

const DECOUPLED: Report = {
  ...COUPLED,
  summary: { ...COUPLED.summary, verdict: 'lower-triangular', label: 'Decoupled', edges: 3, sccs: 0, largest_cycle: 0, upper_cells: 0, cyclic_nodes: 0, acyclic_nodes: 3 },
  order: ['Core', 'Feature', 'App'],
  edges: COUPLED.edges.filter(e => e.kind === 'lower'),
  sccs: [],
  cuts: { edges: [], hubs: [], remaining: 0 },
  compare: {
    status: 'improved',
    before: { verdict: 'coupled', label: 'Coupled', nodes: 3, edges: 4, sccs: 1, largest_cycle: 2, upper_cells: 1, cyclic_nodes: 2 },
    after: { verdict: 'lower-triangular', label: 'Decoupled', nodes: 3, edges: 3, sccs: 0, largest_cycle: 0, upper_cells: 0, cyclic_nodes: 0 },
    delta: { upper_cells: -1, sccs: -1 },
    upper_fixed: [['Core', 'Feature']],
    upper_new: [],
  },
}

type Run = { argv: readonly string[]; cwd?: string; stdin?: string }

// The engine beneath the mod: a session in ROOT whose python3 answers
// `analysis` for analyze.py and writes a page for render_html.py.
function engine(on: On, { analysis = COUPLED as Report | string, placed = true } = {}) {
  const runs: Run[] = []
  const submitted: string[] = []
  const closed: string[] = []
  on('command.register', () => ({ value: { command: 'axiomatic' } }))
  on('ui.open', () => ({ value: placed ? { isPlaced: true } : { isPlaced: false, reason: 'no-surface' } }) as never)
  on('ui.close', (_, e) => {
    closed.push(e.id)
    return { value: undefined }
  })
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('session.cwd', () => ({ value: ROOT }))
  on('env.get', (_, e) => ({ value: e.name === 'HOME' ? HOME : undefined }))
  const clock = mock.clock(on)
  on('process.run', (_, e) => {
    runs.push({ argv: e.argv, cwd: e.init?.cwd, stdin: e.init?.stdin })
    const script = e.argv[1] ?? ''
    if (script.endsWith('analyze.py')) {
      if (typeof analysis === 'string') {
        return { value: { exitCode: 1, stdout: '', stderr: `Traceback\n${analysis}\n`, isStdoutTruncated: false, isStderrTruncated: false } }
      }
      return { value: { exitCode: 0, stdout: JSON.stringify(analysis), stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
    }
    const page = { path: '/tmp/app-axiomatic-1.html', file: 'app-axiomatic-1.html', url: 'file:///tmp/app-axiomatic-1.html', bytes: 40000, orca: false, directive: null, opened: true }
    return { value: { exitCode: 0, stdout: `${JSON.stringify(page)}\n`, stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
  })
  on('prompt.submit', (_, e) => {
    submitted.push(e.text)
    return { text: e.text }
  })
  // The scan runs in the background: let it settle.
  const settle = () => clock.advance(1)
  return { runs, submitted, closed, settle }
}

const start = ($: Parameters<TestBody>[0]) => $.session.start({ cwd: ROOT, surface: 'terminal', isInteractive: true })

const command = (args: string) => ({ command: 'axiomatic', args, origin: { kind: 'composer' as const }, presentation: { isFullscreen: true, columns: 180 } })

for (const surface of ['terminal', 'desktop'] as const) {
  test(`/axiomatic scans the session's folder and draws the coupled matrix (${surface})`, async ($, on) => {
    const { runs, settle } = engine(on)
    await start($)
    await $.command.run(command(''))
    await settle()

    const analyze = runs.find(r => (r.argv[1] ?? '').endsWith('skills/axiomatic-design/scripts/analyze.py'))
    expect(analyze?.argv[0]).toBe('python3')
    expect(analyze?.argv[2]).toBe(ROOT)
    expect(analyze?.argv).toContain('--json')
    expect(analyze?.argv).not.toContain('--root')

    const ui = await $.ui.mount({ ...PANE, surface })
    expect((await ui.find({ type: 'Text', text: /COUPLED/ }))?.text).toContain('COUPLED')
    expect((await ui.find({ type: 'Text', text: /3 modules · 4 edges · 1 SCC · largest cycle 2 · 1 ⚠ upper/ }))).toBeDefined()
    // The grid: Core's row holds the upper-triangular cell to Feature.
    expect((await ui.find({ type: 'Text', text: /1 Core/ }))?.text).toContain('⚠')

    await ui.press({ key: 'tab-cycles' })
    expect((await ui.find({ type: 'Text', text: /Core → Feature/ }))?.text).toContain('⚠ Core → Feature')
    expect((await ui.find({ type: 'Text', text: /Use\.swift:12/ }))?.text).toContain('FeatureView')

    await ui.press({ key: 'tab-cuts' })
    expect((await ui.find({ type: 'Text', text: /1\. Cut Core → Feature/ }))?.text).toContain('3/3 free')
    expect((await ui.find({ type: 'Text', text: /invert its/ }))?.text).toContain('Core')
    await ui.unmount()
  })
}

test('a subfolder becomes the module root; before and html render the scorecard page', async ($, on) => {
  const { runs, settle } = engine(on, { analysis: DECOUPLED })
  await start($)
  await $.command.run(command('Sources/Core before ~/base.json html depth 2'))
  await settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.press({ key: 'html' })

  const analyze = runs.find(r => (r.argv[1] ?? '').endsWith('analyze.py'))
  expect(analyze?.argv).toContain('--root')
  expect(analyze?.argv).toContain('Sources/Core')
  expect(analyze?.argv).toContain(`${HOME}/base.json`)
  expect(analyze?.argv.join(' ')).toContain('--depth 2')
  const render = runs.find(r => (r.argv[1] ?? '').endsWith('render_html.py'))
  expect(render?.argv).toContain('--orca-scratch')
  expect(render?.argv).toContain('--before')
  expect(JSON.parse(render?.stdin ?? '{}').summary.verdict).toBe('lower-triangular')

  expect((await ui.find({ type: 'Text', text: /LOWER-TRIANGULAR/ }))).toBeDefined()
  expect((await ui.find({ type: 'Text', text: /Before → After: IMPROVED/ }))?.text).toContain('upper 1 → 0')
  expect(await ui.find({ key: 'fix' })).toBeUndefined()
  expect((await ui.find({ type: 'Text', text: /Opened app-axiomatic-1\.html/ }))).toBeDefined()
  await ui.unmount()
})

test('Ask Claude to fix sends a prompt grounded in the top violation', async ($, on) => {
  const { submitted, settle } = engine(on)
  await start($)
  await $.command.run(command(''))
  await settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.press({ key: 'fix' })

  expect(submitted.length).toBe(1)
  expect(submitted[0]).toContain('`Core` depends on `Feature`')
  expect(submitted[0]).toContain('Sources/Core/Use.swift:12 — FeatureView')
  expect(submitted[0]).toContain('analyze.py /work/app --depth 1 --markdown')
  await ui.unmount()
})

test('Re-scan compares with the last report: Before → After', async ($, on) => {
  const { runs, settle } = engine(on)
  await start($)
  await $.command.run(command(''))
  await settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  await ui.press({ key: 'rescan' })
  await settle()

  const rescan = runs.filter(r => (r.argv[1] ?? '').endsWith('analyze.py'))[1]
  expect(rescan?.argv.slice(-2)).toEqual(['--compare', '-'])
  const baseline = JSON.parse(rescan?.stdin ?? '{}') as Report
  expect(baseline.summary.verdict).toBe('coupled')
  expect(baseline.compare).toBe(null)
  await ui.unmount()
})

test('a failed scan shows why and offers Re-scan', async ($, on) => {
  const { settle } = engine(on, { analysis: 'SystemExit: analyze.py: not a folder: /nope' })
  await start($)
  await $.command.run(command('/nope'))
  await settle()
  const ui = await $.ui.mount({ ...PANE, surface: 'terminal' })
  expect((await ui.find({ type: 'Text', text: /The scan failed/ }))?.text).toContain('not a folder: /nope')
  expect(await ui.find({ key: 'rescan' })).toBeDefined()
  await ui.unmount()
})

test('with no surface to draw the pane, /axiomatic answers in text', async ($, on) => {
  engine(on, { placed: false })
  await start($)
  const result = await $.command.run(command(''))
  expect(JSON.stringify(result)).toContain('COUPLED')
  expect(JSON.stringify(result)).toContain('Core → Feature')
})

test('/axiomatic close closes the pane; a bad argument says how to use it', async ($, on) => {
  const { closed, runs } = engine(on)
  await start($)
  await $.command.run(command('close'))
  expect(closed).toEqual(['axiomatic-matrix'])
  const result = await $.command.run(command('before'))
  expect(JSON.stringify(result)).toContain('Give the earlier report')
  expect(runs.length).toBe(0)
})
