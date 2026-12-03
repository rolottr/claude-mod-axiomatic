/** The verdict analyze.py gives a matrix. */
export type Verdict = 'diagonal' | 'lower-triangular' | 'coupled'

/** One file/line reference behind a dependency. */
export type Evidence = { file: string; line: number; symbol: string; kind: string }

/** One off-diagonal cell: `from` (the row) depends on `to` (the column). */
export type MatrixEdge = {
  from: string
  to: string
  kind: 'lower' | 'upper'
  count: number
  files: number
  evidence: Evidence[]
}

export type ModuleRow = {
  id: string
  files: number
  loc: number
  languages: string[]
  fan_in: number
  fan_out: number
  layer: number
  scc: number | null
  role: string
  upward: number
}

export type Scc = {
  id: number
  members: string[]
  size: number
  internal_edges: number
  upper_cells: number
  method: string
  layer: number
}

export type CutStep = {
  step: number
  from: string
  to: string
  count: number
  files: number
  cyclic_after: number
  acyclic_after: number
  sccs_after: number
  largest_after: number
}

export type Hub = {
  module: string
  action: 'invert-dependencies' | 'extract-dependents'
  edges: number
  files: number
  fan_in_cycle: number
  fan_out_cycle: number
  cyclic_after: number
  acyclic_after: number
  largest_after: number
}

export type Summary = {
  verdict: Verdict
  label: string
  nodes: number
  edges: number
  references: number
  sccs: number
  largest_cycle: number
  upper_cells: number
  cyclic_nodes: number
  acyclic_nodes: number
  density: number
}

export type CompareSide = {
  verdict: Verdict
  label: string
  nodes: number
  edges: number
  sccs: number
  largest_cycle: number
  upper_cells: number
  cyclic_nodes: number
}

export type Compare = {
  status: 'improved' | 'regressed' | 'unchanged'
  before: CompareSide
  after: CompareSide
  delta: Record<string, number>
  upper_fixed: [string, string][]
  upper_new: [string, string][]
}

/** What analyze.py --json prints (the parts the mod reads). */
export type Report = {
  schema: string
  name: string
  repo: string
  commit: string | null
  root: string
  depth: number
  files: number
  loc: number
  engines: Record<string, string>
  summary: Summary
  order: string[]
  modules: ModuleRow[]
  edges: MatrixEdge[]
  sccs: Scc[]
  cuts: { edges: CutStep[]; hubs: Hub[]; remaining: number }
  diagonal: { isolated: string[]; hot_swappable: string[]; foundations: string[] }
  compare: Compare | null
  warnings: string[]
}

/** Where render_html.py --json-result says the page went. */
export type HtmlResult = {
  path: string
  file: string
  url: string
  bytes: number
  orca: boolean
  directive: string | null
  opened?: boolean
}

/** What a scan runs on, as /axiomatic's arguments set it. */
export type ScanRequest = {
  /** The repository analyze.py reads (absolute). */
  repo: string
  /** The module root inside it, relative; null lets analyze.py detect it. */
  root: string | null
  depth: number
  /** An earlier report to compare against (absolute), or null. */
  before: string | null
}

export type Phase = 'idle' | 'scanning' | 'ready' | 'error'

export type Tab = 'matrix' | 'cycles' | 'cuts'

declare module 'claude-code' {
  interface PluginState {
    axiomatic: {
      phase: Phase
      tab: Tab
      /** The last scan's report; null before the first. */
      report: Shaped<Report | null>
      /** What the last scan ran on, for Re-scan. */
      request: Shaped<ScanRequest | null>
      /** The last HTML page written. */
      html: Shaped<HtmlResult | null>
      notice: string | null
      error: string | null
    }
  }
}
