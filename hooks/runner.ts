// Runs the shared Python scripts of the portable skill, so the mod and the
// skill read one analyzer: skills/axiomatic-design/scripts/{analyze,render_html}.py.

import type { EngineInterface } from 'claude-code'

import type { HtmlResult, Report, ScanRequest } from '../types'

export const ANALYZE_SCRIPT = 'skills/axiomatic-design/scripts/analyze.py'
export const RENDER_SCRIPT = 'skills/axiomatic-design/scripts/render_html.py'
export const PYTHON = 'python3'

/** References kept per edge in the pane: enough to fix, small enough to keep. */
export const EVIDENCE = 3
const ANALYZE_TIMEOUT_MS = 5 * 60 * 1000
const RENDER_TIMEOUT_MS = 60 * 1000

export type Args = {
  path: string | null
  html: boolean
  before: string | null
  depth: number | null
  close: boolean
}

/**
 * `/axiomatic [path] [html] [before <file>] [depth <n>] [close]`, words in
 * any order. Answers the parsed arguments, or why they do not parse.
 */
export function parseArgs(text: string): Args | { error: string } {
  const words = text.trim().split(/\s+/).filter(w => w !== '')
  const out: Args = { path: null, html: false, before: null, depth: null, close: false }
  for (let i = 0; i < words.length; i++) {
    const word = words[i] ?? ''
    const lower = word.toLowerCase()
    if (lower === 'close') {
      out.close = true
    } else if (lower === 'html') {
      out.html = true
    } else if (lower === 'before' || lower === '--before') {
      const file = words[++i]
      if (file === undefined) {
        return { error: 'Give the earlier report after `before`: /axiomatic before baseline.json' }
      }
      out.before = file
    } else if (lower === 'depth' || lower === '--depth') {
      const n = Number(words[++i])
      if (!Number.isInteger(n) || n < 1 || n > 8) {
        return { error: 'Give a depth from 1 to 8: /axiomatic depth 2' }
      }
      out.depth = n
    } else if (out.path === null) {
      out.path = word
    } else {
      return { error: `Unknown argument "${word}". Use /axiomatic [path] [html] [before <file>] [depth <n>] [close].` }
    }
  }
  return out
}

/** `p` against `base`, `.` and `..` folded; `~` is `home`. */
export function joinPath(base: string, p: string, home?: string): string {
  let raw = p
  if ((raw === '~' || raw.startsWith('~/')) && home !== undefined) {
    raw = home + raw.slice(1)
  }
  if (!raw.startsWith('/')) {
    raw = `${base.replace(/\/+$/, '')}/${raw}`
  }
  const parts: string[] = []
  for (const part of raw.split('/')) {
    if (part === '' || part === '.') {
      continue
    }
    if (part === '..') {
      parts.pop()
    } else {
      parts.push(part)
    }
  }
  return `/${parts.join('/')}`
}

/**
 * What a scan runs on. A relative path inside the session's folder becomes
 * the module root (so tsconfig paths, go.mod and Cargo.toml still resolve
 * from the repository); any other path is a repository of its own.
 */
export function toRequest(cwd: string, args: Args, home?: string): ScanRequest {
  const before = args.before === null ? null : joinPath(cwd, args.before, home)
  const depth = args.depth ?? 1
  if (args.path === null || args.path === '.') {
    return { repo: cwd, root: null, depth, before }
  }
  const target = joinPath(cwd, args.path, home)
  const base = cwd.replace(/\/+$/, '')
  if (target.startsWith(`${base}/`)) {
    return { repo: cwd, root: target.slice(base.length + 1), depth, before }
  }
  return { repo: target, root: null, depth, before }
}

export function label(req: ScanRequest): string {
  return req.root === null ? req.repo : `${req.repo}/${req.root}`
}

/** `baseline`: compare with a report given on stdin (a re-scan), when no `before` file was named. */
export function analyzeArgv(pluginRoot: string, req: ScanRequest, baseline = false): string[] {
  const argv = [PYTHON, `${pluginRoot}/${ANALYZE_SCRIPT}`, req.repo, '--json', '--max-evidence', String(EVIDENCE), '--depth', String(req.depth)]
  if (req.root !== null) {
    argv.push('--root', req.root)
  }
  if (req.before !== null) {
    argv.push('--compare', req.before)
  } else if (baseline) {
    argv.push('--compare', '-')
  }
  return argv
}

export function renderArgv(pluginRoot: string, req: ScanRequest): string[] {
  const argv = [PYTHON, `${pluginRoot}/${RENDER_SCRIPT}`, '-', '--orca-scratch', '--open', '--json-result']
  if (req.before !== null) {
    argv.push('--before', req.before)
  }
  return argv
}

/** The command a person or Claude runs to check the same scope again. */
export function analyzeCommand(pluginRoot: string, req: ScanRequest): string {
  const quote = (s: string) => (/^[\w@%+=:,./-]+$/.test(s) ? s : `'${s.replace(/'/g, `'\\''`)}'`)
  const argv = [PYTHON, `${pluginRoot}/${ANALYZE_SCRIPT}`, req.repo, '--depth', String(req.depth)]
  if (req.root !== null) {
    argv.push('--root', req.root)
  }
  argv.push('--markdown')
  return argv.map(quote).join(' ')
}

function why(stderr: string, exitCode: number): string {
  const lines = stderr.trim().split('\n').filter(l => l.trim() !== '')
  return lines[lines.length - 1] ?? `exit code ${exitCode}`
}

export type Ran<T> = { ok: true; value: T } | { ok: false; error: string }

export async function runAnalyze($: EngineInterface, req: ScanRequest, baseline: Report | null = null): Promise<Ran<Report>> {
  try {
    const compare = req.before === null && baseline !== null
    const res = await $.process.run(analyzeArgv($.plugin.root, req, compare), {
      cwd: req.repo,
      timeoutMs: ANALYZE_TIMEOUT_MS,
      ...(compare ? { stdin: JSON.stringify({ ...baseline, compare: null }) } : {}),
    })
    if (res.exitCode !== 0) {
      return { ok: false, error: why(res.stderr, res.exitCode) }
    }
    const report = JSON.parse(res.stdout) as Report
    if (typeof report?.summary?.verdict !== 'string' || !Array.isArray(report.order)) {
      return { ok: false, error: 'analyze.py printed something that is not a report.' }
    }
    return { ok: true, value: report }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : String(err) }
  }
}

export async function runRender($: EngineInterface, req: ScanRequest, report: Report): Promise<Ran<HtmlResult>> {
  try {
    const res = await $.process.run(renderArgv($.plugin.root, req), {
      cwd: req.repo,
      stdin: JSON.stringify(report),
      timeoutMs: RENDER_TIMEOUT_MS,
    })
    if (res.exitCode !== 0) {
      return { ok: false, error: why(res.stderr, res.exitCode) }
    }
    const result = JSON.parse(res.stdout.trim().split('\n').pop() ?? '') as HtmlResult
    if (typeof result?.path !== 'string') {
      return { ok: false, error: 'render_html.py did not say where it wrote the page.' }
    }
    return { ok: true, value: result }
  } catch (err) {
    return { ok: false, error: err instanceof Error ? err.message : String(err) }
  }
}
