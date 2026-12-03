// Formatting helpers for the pane: the verdict, the KPIs, the compact
// color-coded grid, the cycle and cut lines, and the refactoring prompt.
// Pure functions over analyze.py's JSON report: nothing here touches `$`.

import type { CutStep, Evidence, MatrixEdge, Report, Verdict } from '../types'

export type CellKind = 'diag' | 'lower' | 'upper' | 'empty' | 'block'

/** Theme colors every surface knows, so the grid follows the person's theme. */
export const COLORS: Record<CellKind, string> = {
  diag: 'success',
  lower: 'suggestion',
  upper: 'error',
  empty: 'inactive',
  block: 'warning',
}

export const MARKS: Record<CellKind, string> = {
  diag: '■',
  lower: 'x',
  upper: '⚠',
  empty: '·',
  block: '·',
}

export const VERDICTS: Record<Verdict, { badge: string; color: string; meaning: string }> = {
  diagonal: { badge: 'DIAGONAL', color: 'success', meaning: 'Uncoupled: no module depends on another.' },
  'lower-triangular': { badge: 'LOWER-TRIANGULAR', color: 'success', meaning: 'Decoupled: no cycles, every dependency points down.' },
  coupled: { badge: 'COUPLED', color: 'error', meaning: 'Coupled: modules depend on each other in cycles.' },
}

export function plural(n: number, word: string, many = `${word}s`): string {
  return `${n.toLocaleString('en-US')} ${n === 1 ? word : many}`
}

/** One line of the headline numbers. */
export function kpis(report: Report): string {
  const s = report.summary
  return [
    plural(s.nodes, 'module'),
    plural(s.edges, 'edge'),
    plural(s.sccs, 'SCC'),
    `largest cycle ${s.largest_cycle}`,
    `${s.upper_cells} ⚠ upper`,
  ].join(' · ')
}

/** Where the numbers came from: the root, depth, size and commit. */
export function scope(report: Report): string {
  const parts = [`root ${report.root}`, `depth ${report.depth}`, plural(report.files, 'file'), `${report.loc.toLocaleString('en-US')} LOC`]
  if (report.commit !== null) {
    parts.push(`commit ${report.commit}`)
  }
  return parts.join(' · ')
}

export function edgeKey(from: string, to: string): string {
  return `${from}\u0000${to}`
}

export function edgeMap(report: Report): Map<string, MatrixEdge> {
  return new Map(report.edges.map(e => [edgeKey(e.from, e.to), e]))
}

export type GridRun = { kind: CellKind; text: string }
export type GridRow = { index: number; module: string; label: string; runs: GridRun[] }
export type Grid = { header: string; rows: GridRow[]; shown: number; total: number }

/**
 * The matrix as text rows that fit `columns`: each row its number, its
 * module's name and one two-character cell per column, consecutive cells of
 * one kind joined into a run so a row draws as a handful of colored pieces.
 */
export function grid(report: Report, columns: number): Grid {
  const order = report.order
  const total = order.length
  const width = String(Math.max(1, total)).length
  const longest = Math.max(4, ...order.map(m => m.length))
  const name = Math.min(22, longest)
  const room = Math.max(1, Math.floor((columns - width - name - 2) / 2))
  const shown = Math.min(total, room)
  const edges = edgeMap(report)
  const sccOf = new Map<string, number>()
  for (const scc of report.sccs) {
    for (const m of scc.members) {
      sccOf.set(m, scc.id)
    }
  }
  const pad = width + name + 2
  let header = ' '.repeat(pad)
  for (let j = 0; j < shown; j++) {
    header += String((j + 1) % 100).padStart(2, ' ')
  }
  const rows: GridRow[] = []
  for (let i = 0; i < shown; i++) {
    const row = order[i] ?? ''
    const runs: GridRun[] = []
    for (let j = 0; j < shown; j++) {
      const col = order[j] ?? ''
      let kind: CellKind
      if (i === j) {
        kind = 'diag'
      } else {
        const edge = edges.get(edgeKey(row, col))
        if (edge !== undefined) {
          kind = edge.kind
        } else {
          const a = sccOf.get(row)
          kind = a !== undefined && a === sccOf.get(col) ? 'block' : 'empty'
        }
      }
      const cell = ` ${MARKS[kind]}`
      const last = runs[runs.length - 1]
      if (last !== undefined && last.kind === kind) {
        last.text += cell
      } else {
        runs.push({ kind, text: cell })
      }
    }
    const label = row.length > name ? `${row.slice(0, name - 1)}…` : row
    rows.push({ index: i + 1, module: row, label: `${String(i + 1).padStart(width, ' ')} ${label.padEnd(name, ' ')} `, runs })
  }
  return { header, rows, shown, total }
}

export function evidenceLine(e: Evidence): string {
  return `${e.file}:${e.line}  ${e.symbol}`
}

export function edgeLine(e: MatrixEdge): string {
  return `${e.kind === 'upper' ? '⚠ ' : ''}${e.from} → ${e.to} · ${plural(e.count, 'ref')} in ${plural(e.files, 'file')}`
}

/** The upper-triangular cells, the heaviest first. */
export function upperCells(report: Report): MatrixEdge[] {
  return report.edges.filter(e => e.kind === 'upper').sort((a, b) => b.count - a.count || a.from.localeCompare(b.from))
}

/** A text bar of `width` cells: acyclic modules, then those still in cycles. */
export function bar(acyclic: number, cyclic: number, width: number): { free: string; stuck: string } {
  const total = Math.max(1, acyclic + cyclic)
  const free = Math.round((acyclic / total) * width)
  return { free: '█'.repeat(free), stuck: '█'.repeat(Math.max(0, width - free)) }
}

export function cutLine(step: CutStep, total: number): string {
  return `${step.step}. Cut ${step.from} → ${step.to} (${plural(step.count, 'ref')}, ${plural(step.files, 'file')}) → ${step.acyclic_after}/${total} free`
}

/** The cycle to fix first: the first progressive cut, else the heaviest upper cell. */
export function topViolation(report: Report): { edge: MatrixEdge; step: CutStep | null } | null {
  const step = report.cuts.edges[0]
  if (step !== undefined) {
    const edge = edgeMap(report).get(edgeKey(step.from, step.to))
    if (edge !== undefined) {
      return { edge, step }
    }
  }
  const heaviest = upperCells(report)[0]
  return heaviest === undefined ? null : { edge: heaviest, step: null }
}

/** The prompt Fix sends: grounded in the top violation's files and lines. */
export function fixPrompt(report: Report, analyzeCommand: string): string | null {
  const top = topViolation(report)
  if (top === null) {
    return null
  }
  const { edge, step } = top
  const s = report.summary
  const scc = report.sccs.find(c => c.members.includes(edge.from) && c.members.includes(edge.to))
  const lines = [
    `Break the top dependency cycle that /axiomatic found (MIT Axiomatic Design Structure Matrix).`,
    ``,
    `Scope: \`${report.root}\` in ${report.repo}, modules at depth ${report.depth}. Verdict: ${VERDICTS[s.verdict].badge}, ${plural(s.sccs, 'SCC')}, largest cycle ${s.largest_cycle}, ${plural(s.upper_cells, 'upper-triangular cell')}.`,
    ``,
    `Top violation: \`${edge.from}\` depends on \`${edge.to}\` (${plural(edge.count, 'reference')} in ${plural(edge.files, 'file')}), while \`${edge.to}\` already depends on \`${edge.from}\` through the cycle${scc === undefined ? '' : ` ${scc.members.map(m => `\`${m}\``).join(', ')}`}.`,
  ]
  if (step !== null) {
    lines.push(`Removing it leaves ${step.cyclic_after} of ${s.nodes} modules in cycles (${plural(step.sccs_after, 'SCC')} left).`)
  }
  if (edge.evidence.length > 0) {
    lines.push('', 'Where the dependency is made:')
    for (const e of edge.evidence) {
      lines.push(`- ${e.file}:${e.line} — ${e.symbol} (${e.kind})`)
    }
    if (edge.count > edge.evidence.length) {
      lines.push(`- … ${edge.count - edge.evidence.length} more: run the analyzer with --json to list them all.`)
    }
  }
  lines.push(
    '',
    `Remove the \`${edge.from} → ${edge.to}\` dependency without changing behaviour: move the referenced code down into \`${edge.from}\` or a lower module both can use, or invert it so \`${edge.to}\` owns an interface/protocol that \`${edge.from}\` is handed. Keep the change small and run the tests.`,
    `Then verify with: ${analyzeCommand}`,
    `It should no longer list \`${edge.from} → ${edge.to}\` as an upper-triangular cell, and add no new one.`,
  )
  return lines.join('\n')
}

/** A short text summary, for a session with no pane. */
export function summaryText(report: Report): string {
  const s = report.summary
  const lines = [`Axiomatic Design: ${VERDICTS[s.verdict].badge} · ${kpis(report)}`, scope(report)]
  for (const e of upperCells(report).slice(0, 5)) {
    lines.push(edgeLine(e))
    const first = e.evidence[0]
    if (first !== undefined) {
      lines.push(`  ${evidenceLine(first)}`)
    }
  }
  if (report.compare !== null) {
    const c = report.compare
    lines.push(`Before → After: ${c.status} · upper ${c.before.upper_cells} → ${c.after.upper_cells} · SCCs ${c.before.sccs} → ${c.after.sccs}`)
  }
  return lines.join('\n')
}
