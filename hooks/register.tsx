import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register, RenderSurface } from 'claude-code'

import type { HtmlResult, Phase, Report, ScanRequest, Tab } from '../types'
import { bar, COLORS, cutLine, edgeLine, evidenceLine, fixPrompt, grid, kpis, plural, scope, summaryText, upperCells, VERDICTS } from './matrix'
import { analyzeCommand, label, parseArgs, runAnalyze, runRender, toRequest } from './runner'

const PANE = 'axiomatic-matrix'
const TITLE = 'Axiomatic Design'
const WIDTH = 96
const MIN_WIDTH = 56

const phase = atom({ plugin: 'axiomatic', key: 'phase' } as const, 'idle' as Phase)
const tab = atom({ plugin: 'axiomatic', key: 'tab' } as const, 'matrix' as Tab)
const report = atom({ plugin: 'axiomatic', key: 'report' } as const, null as Report | null, { shape: 'report-1' })
const request = atom({ plugin: 'axiomatic', key: 'request' } as const, null as ScanRequest | null, { shape: 'request-1' })
const html = atom({ plugin: 'axiomatic', key: 'html' } as const, null as HtmlResult | null, { shape: 'html-1' })
const notice = atom({ plugin: 'axiomatic', key: 'notice' } as const, null as string | null)
const error = atom({ plugin: 'axiomatic', key: 'error' } as const, null as string | null)

// Each scan's number: a result that comes back after a newer scan started is dropped.
let generation = 0
let terminalColumns: number | undefined

async function say($: EngineInterface, line: string) {
  await update($, notice, () => line)
  $.clock.after(8000, () => {
    void update($, notice, now => (now === line ? null : now))
  })
}

/** Runs analyze.py on `req` and keeps the report; then the HTML page when asked.
 * `baseline`, on a re-scan: the report to show Before → After against. */
async function scan($: EngineInterface, req: ScanRequest, andHtml: boolean, baseline: Report | null = null): Promise<Report | null> {
  const mine = ++generation
  await update($, request, () => req)
  await update($, phase, () => 'scanning')
  await update($, error, () => null)
  const ran = await runAnalyze($, req, baseline)
  if (mine !== generation) {
    return null
  }
  if (!ran.ok) {
    await update($, error, () => ran.error)
    await update($, phase, () => 'error')
    return null
  }
  await update($, report, () => ran.value)
  await update($, phase, () => 'ready')
  if (andHtml) {
    await openHtml($)
  }
  return ran.value
}

async function rescan($: EngineInterface) {
  const req = await read($, request)
  if (req === null) {
    await say($, 'Nothing scanned yet: run /axiomatic.')
    return
  }
  await scan($, req, false, await read($, report))
}

/** Writes the interactive HTML matrix: into the Orca chat's folder, else /tmp, opened in the browser. */
async function openHtml($: EngineInterface) {
  const r = await read($, report)
  const req = await read($, request)
  if (r === null || req === null) {
    await say($, 'Scan first: run /axiomatic.')
    return
  }
  await say($, 'Writing the interactive HTML matrix…')
  const ran = await runRender($, req, r)
  if (!ran.ok) {
    await say($, `Could not write the HTML: ${ran.error}`)
    return
  }
  await update($, html, () => ran.value)
  const page = ran.value
  await say(
    $,
    page.orca
      ? `Wrote ${page.file} to this Orca chat's folder. Copy the directive (y) into a reply to show it inline.`
      : page.opened === true
        ? `Opened ${page.file} in your browser.`
        : `Wrote ${page.path}.`,
  )
}

/** Sends Claude a refactoring prompt grounded in the top violation. */
async function askFix($: EngineInterface) {
  const r = await read($, report)
  const req = await read($, request)
  if (r === null || req === null) {
    await say($, 'Scan first: run /axiomatic.')
    return
  }
  const text = fixPrompt(r, analyzeCommand($.plugin.root, req))
  if (text === null) {
    await say($, `No cycle to fix: the matrix is ${VERDICTS[r.summary.verdict].badge.toLowerCase()}.`)
    return
  }
  const sent = await $.prompt.submit({ text })
  await say($, sent.drop === undefined ? 'Asked Claude to break the top cycle. Re-scan (r) when it is done.' : 'Could not send the prompt.')
}

async function copy($: EngineInterface, text: string, surface?: RenderSurface) {
  const done = await $.ui.copy({ text, surface })
  await say($, done.isCopied ? 'Copied.' : `Could not copy: ${done.reason}`)
}

async function openPane($: EngineInterface) {
  const columns = terminalColumns === undefined ? WIDTH : Math.max(MIN_WIDTH, Math.min(WIDTH, Math.floor(terminalColumns * 0.5)))
  return $.ui.open({ id: PANE, title: TITLE, columns, focus: true, closeOnEscape: true })
}

const USAGE = 'Use /axiomatic [path] [html] [before <file>] [depth <n>] [close].'

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    await $.command.register({
      name: 'axiomatic',
      description: 'Scan this repo into an MIT Axiomatic Design Matrix: cycles, upper-triangular couplings and the cuts that break them',
      argumentHint: '[path] [html] [before <file>] [depth <n>] [close]',
    })
    return next(e)
  })

  on('command.run', { command: 'axiomatic' }, async ($, e) => {
    terminalColumns = e.presentation.columns
    const args = parseArgs(e.args)
    if ('error' in args) {
      return { text: args.error }
    }
    if (args.close) {
      await $.ui.close({ id: PANE })
      return { text: 'Closed the Axiomatic Design pane.' }
    }
    const req = toRequest(await $.session.cwd(), args, await $.env.get('HOME'))
    await update($, tab, () => 'matrix')
    const job = scan($, req, args.html)
    const opened = await openPane($)
    if (opened.isPlaced) {
      return { text: `Scanning ${label(req)} for its Design Matrix… The pane shows it when the analyzer is done.` }
    }
    // No surface draws the pane (a -p run, a narrow terminal): answer in text.
    const done = await job
    if (done === null) {
      return { text: `The Axiomatic Design scan failed: ${(await read($, error)) ?? 'no report'}` }
    }
    return { text: summaryText(done) }
  })

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    terminalColumns = e.viewport?.columns ?? terminalColumns
    const { Box, Button, Link, Progress, Text } = $.ui.resolve(e)
    const columns = Math.max(20, e.props.bodyColumns)
    const now = await read($, phase)
    const r = await read($, report)
    const req = await read($, request)
    const line = await read($, notice)
    const rule = <Text dimColor>{'─'.repeat(columns)}</Text>
    const noticeRow = line === null ? null : <Text color={line.startsWith('Could not') ? 'error' : 'success'}>{line}</Text>
    const run = (job: () => Promise<unknown>) => () => {
      void job()
    }
    const close = <Button key="close" hotkey="x" plain dimColor label="Close" onPress={run(() => $.ui.close({ id: PANE }))} />

    if (now === 'scanning') {
      return (
        <Box flexDirection="column" gap={1}>
          <Progress key="scanning" label={`Scanning ${req === null ? 'the repository' : label(req)}…`} />
          <Text dimColor>Tarjan SCCs and the minimum feedback arc set ordering run locally; no model turn is used.</Text>
          {close}
        </Box>
      )
    }

    if (now === 'error' || r === null) {
      const why = await read($, error)
      return (
        <Box flexDirection="column" gap={1}>
          {why === null ? <Text dimColor>Run /axiomatic to scan this repository.</Text> : <Text color="error">The scan failed: {why}</Text>}
          <Box flexDirection="row" flexWrap="wrap" columnGap={2}>
            {req !== null && <Button key="rescan" hotkey="r" plain variant="primary" label="Re-scan" onPress={run(() => rescan($))} />}
            {close}
          </Box>
          {noticeRow}
        </Box>
      )
    }

    const s = r.summary
    const verdict = VERDICTS[s.verdict]
    const current = await read($, tab)
    const page = await read($, html)
    const hasCycle = s.upper_cells > 0
    const tabButton = (id: Tab, hotkey: string, text: string) => (
      <Button key={`tab-${id}`} hotkey={hotkey} plain variant={current === id ? 'primary' : undefined} dimColor={current !== id} label={text} onPress={() => update($, tab, () => id)} />
    )

    let body
    if (current === 'matrix') {
      const g = grid(r, columns)
      body = (
        <Box flexDirection="column">
          <Text dimColor>{g.header}</Text>
          {g.rows.map(row => (
            <Text>
              {row.label}
              {row.runs.map(run => (
                <Text color={COLORS[run.kind]} dimColor={run.kind === 'empty'}>
                  {run.text}
                </Text>
              ))}
            </Text>
          ))}
          {g.shown < g.total && <Text dimColor>Showing {g.shown} of {g.total} modules: Open HTML (o) for the full matrix.</Text>}
          <Text dimColor>■ diagonal · x lower (valid) · ⚠ upper (coupling) · · none · rows depend on columns</Text>
        </Box>
      )
    } else if (current === 'cycles') {
      const upper = upperCells(r)
      const room = Math.max(3, Math.floor(((e.viewport?.rows ?? 40) - 14) / 3))
      body = !hasCycle ? (
        <Text color="success">No cycles: every strongly connected component is a single module.</Text>
      ) : (
        <Box flexDirection="column">
          {r.sccs.slice(0, 4).map(scc => (
            <Text>
              <Text color="error" bold>
                SCC {scc.id + 1}
              </Text>
              {` · ${plural(scc.size, 'module')} · ${scc.upper_cells} ⚠ (${scc.method}): ${scc.members.join(', ')}`}
            </Text>
          ))}
          {r.sccs.length > 4 && <Text dimColor>… {r.sccs.length - 4} more SCCs</Text>}
          <Text> </Text>
          {upper.slice(0, room).map(cell => (
            <Box flexDirection="column">
              <Text color="error">{edgeLine(cell)}</Text>
              {cell.evidence.map(ev => (
                <Text dimColor>{`   ${evidenceLine(ev)}`}</Text>
              ))}
            </Box>
          ))}
          {upper.length > room && <Text dimColor>… {upper.length - room} more upper-triangular cells: Open HTML (o).</Text>}
        </Box>
      )
    } else {
      const width = Math.max(8, Math.min(24, columns - 52))
      const base = { acyclic: s.acyclic_nodes, cyclic: s.cyclic_nodes }
      body = !hasCycle ? (
        <Text color="success">Nothing to cut: the matrix is already {verdict.badge.toLowerCase()}.</Text>
      ) : (
        <Box flexDirection="column">
          <Text dimColor>Each step removes the upper-triangular edge that frees the most modules from cycles.</Text>
          <Text>
            <Text color="success">{bar(base.acyclic, base.cyclic, width).free}</Text>
            <Text color="error">{bar(base.acyclic, base.cyclic, width).stuck}</Text>
            {` 0. Baseline: ${base.acyclic}/${s.nodes} free`}
          </Text>
          {r.cuts.edges.slice(0, 10).map(step => {
            const b = bar(step.acyclic_after, step.cyclic_after, width)
            return (
              <Text>
                <Text color="success">{b.free}</Text>
                <Text color="error">{b.stuck}</Text> {cutLine(step, s.nodes)}
              </Text>
            )
          })}
          {r.cuts.remaining > 0 && <Text dimColor>… {plural(r.cuts.remaining, 'more cut')} to reach zero cycles.</Text>}
          {r.cuts.hubs.length > 0 && <Text> </Text>}
          {r.cuts.hubs.length > 0 && <Text bold>Hubs</Text>}
          {r.cuts.hubs.slice(0, 5).map(hub => (
            <Text>
              {`${hub.module}: ${hub.action === 'invert-dependencies' ? 'invert its' : 'extract its'} ${plural(hub.edges, 'in-cycle edge')} (${plural(hub.files, 'file')}) → ${hub.cyclic_after} left in cycles`}
            </Text>
          ))}
        </Box>
      )
    }

    const c = r.compare
    return (
      <Box flexDirection="column" gap={1}>
        <Box flexDirection="column">
          <Text>
            <Text bold color={verdict.color} inverse>
              {` ${verdict.badge} `}
            </Text>
            {`  ${r.name} · ${kpis(r)}`}
          </Text>
          <Text dimColor>{scope(r)}</Text>
          {c !== null && (
            <Text color={c.status === 'improved' ? 'success' : c.status === 'regressed' ? 'error' : 'warning'}>
              {`Before → After: ${c.status.toUpperCase()} · upper ${c.before.upper_cells} → ${c.after.upper_cells} · SCCs ${c.before.sccs} → ${c.after.sccs} · largest ${c.before.largest_cycle} → ${c.after.largest_cycle}`}
            </Text>
          )}
          <Box flexDirection="row" flexWrap="wrap" columnGap={2}>
            {tabButton('matrix', 'm', 'Matrix')}
            {tabButton('cycles', 'c', `Cycles${hasCycle ? ` (${s.sccs})` : ''}`)}
            {tabButton('cuts', 'u', 'Cuts')}
          </Box>
          {rule}
        </Box>
        {body}
        <Box flexDirection="column">
          {rule}
          <Box flexDirection="row" flexWrap="wrap" columnGap={2}>
            <Button key="rescan" hotkey="r" plain label="Re-scan" onPress={run(() => rescan($))} />
            <Button key="html" hotkey="o" plain label="Open HTML" onPress={run(() => openHtml($))} />
            {hasCycle && <Button key="fix" hotkey="f" plain variant="primary" label="Ask Claude to fix top cycle" onPress={run(() => askFix($))} />}
            {close}
          </Box>
          {page !== null && (
            <Text dimColor>
              HTML: <Link href={page.url} label={page.file} />
            </Text>
          )}
          {page?.directive != null && (
            <Box flexDirection="row" flexWrap="wrap" columnGap={2}>
              <Text dimColor>{page.directive}</Text>
              <Button key="copy-directive" hotkey="y" plain dimColor label="Copy directive" onPress={p => void copy($, page.directive ?? '', p.surface)} />
            </Box>
          )}
          {noticeRow}
        </Box>
      </Box>
    )
  })
}
