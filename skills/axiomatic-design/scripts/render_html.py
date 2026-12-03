#!/usr/bin/env python3
"""Renders an analyze.py report as one self-contained interactive HTML page.

The page carries its CSS, JS and data inline, makes no network request, stays
under 512 KB, follows Orca's live theme tokens (with dark and light fallbacks
and a Light/Dark toggle when opened in an ordinary browser), and has four
tabs: Design Matrix, Cycles & Refactor Cuts, Diagonal / Hot-Swappable and,
with --before, a Before -> After scorecard.

Python 3.8+ standard library only. Usage:

    render_html.py REPORT.json [--before BEFORE.json] [--out PAGE.html | --orca-scratch [--name SLUG]]
                   [--title TITLE] [--open] [--json-result]
    render_html.py --analyze REPO [--root DIR] [--depth N] [...same output flags]
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import webbrowser
from typing import Optional, Sequence

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import analyze  # noqa: E402  (the analyzer beside this file)

MAX_BYTES = 512 * 1024
TARGET_BYTES = 480 * 1024
FALLBACK_DIR = "/tmp"


def slugify(text: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-._").lower()
    return (slug or "repo")[:48]


def page_data(report: dict, before: Optional[dict]) -> dict:
    data = {k: report.get(k) for k in (
        "schema", "tool", "generated_at", "name", "commit", "root", "depth", "engines", "languages",
        "files", "loc", "summary", "order", "modules", "edges", "sccs", "cuts", "diagonal", "warnings",
    )}
    if before is not None:
        data["compare"] = analyze.compare_reports(before, report)
    else:
        data["compare"] = report.get("compare")
    return data


def _trim_evidence(data: dict, cap: int) -> None:
    for edge in data.get("edges") or []:
        edge["evidence"] = edge.get("evidence", [])[:cap]


def render(report: dict, before: Optional[dict] = None, title: Optional[str] = None) -> str:
    data = page_data(report, before)
    title = title or "%s · MIT Axiomatic Design Matrix" % (report.get("name") or "repo")
    note = ""
    for cap in (None, 3, 1, 0):
        if cap is not None:
            _trim_evidence(data, cap)
            note = "Evidence trimmed to %d reference%s per cell to keep the page under 512 KB." % (cap, "" if cap == 1 else "s")
        data["page_note"] = note
        html = _fill(data, title)
        if len(html.encode("utf-8")) <= TARGET_BYTES:
            return html
    for edge in data.get("edges") or []:
        if edge.get("kind") == "lower":
            edge.pop("evidence", None)
    data["page_note"] = "Evidence removed to keep the page under 512 KB; the JSON report has it."
    return _fill(data, title)


def _fill(data: dict, title: str) -> str:
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    payload = payload.replace("</", "<\\/").replace("<!--", "<\\!--")
    return (TEMPLATE
            .replace("__TITLE__", _esc(title))
            .replace("__DATA__", payload))


def _esc(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))


def write_page(html: str, out: Optional[str], orca_scratch: bool, slug: str) -> dict:
    """Writes the page; returns where it went and, in an Orca chat, the
    directive that shows it inline."""
    scratch = os.environ.get("ORCA_CHAT_SCRATCH_DIR", "").strip()
    is_orca = False
    if out:
        path = os.path.abspath(out)
    else:
        stamp = datetime.datetime.now().strftime("%Y%m%d")
        if orca_scratch and scratch and os.path.isdir(scratch) and os.access(scratch, os.W_OK):
            name = "%s-axiomatic-%s-%s.html" % (slug, stamp, secrets.token_hex(2))
            path = os.path.join(scratch, name)
            is_orca = True
        else:
            base = FALLBACK_DIR if os.path.isdir(FALLBACK_DIR) and os.access(FALLBACK_DIR, os.W_OK) else tempfile.gettempdir()
            name = ("%s-axiomatic-%s-%s.html" % (slug, stamp, secrets.token_hex(2))) if orca_scratch else "%s-axiomatic-matrix.html" % slug
            path = os.path.join(base, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(html)
    size = os.path.getsize(path)
    return {
        "path": path,
        "file": os.path.basename(path),
        "url": "file://" + path,
        "bytes": size,
        "orca": is_orca,
        "directive": None,
    }


def open_in_browser(path: str) -> bool:
    for argv in (["open", path], ["xdg-open", path]):
        try:
            if subprocess.run(argv, capture_output=True, timeout=15).returncode == 0:
                return True
        except (OSError, subprocess.SubprocessError):
            continue
    try:
        return webbrowser.open("file://" + path)
    except webbrowser.Error:
        return False


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="render_html.py", description="Interactive, self-contained HTML Design Matrix from an analyze.py report.")
    p.add_argument("report", nargs="?", help="analyze.py --json report (or - for stdin)")
    p.add_argument("--analyze", metavar="REPO", help="analyze this repository first instead of reading a report")
    p.add_argument("--root", help="with --analyze: the module root")
    p.add_argument("--depth", type=int, default=1, help="with --analyze: module depth")
    p.add_argument("--index-store", help="with --analyze: Swift index store path or 'auto'")
    p.add_argument("--before", metavar="BEFORE_JSON", help="an earlier report: adds the Before -> After scorecard")
    p.add_argument("--out", help="write the page here")
    p.add_argument("--orca-scratch", action="store_true", help="write into $ORCA_CHAT_SCRATCH_DIR and print the ::orca-visual directive (falls back to /tmp)")
    p.add_argument("--name", help="file-name slug (default: the repo's name)")
    p.add_argument("--title", help="page title")
    p.add_argument("--open", action="store_true", help="open the page in the default browser")
    p.add_argument("--json-result", action="store_true", help="print where the page went as JSON")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.analyze:
        report = analyze.analyze(args.analyze, root=args.root, depth=args.depth, index_store=args.index_store)
    elif args.report == "-":
        report = json.load(sys.stdin)
    elif args.report:
        with open(args.report, "r", encoding="utf-8") as handle:
            report = json.load(handle)
    else:
        build_parser().error("give a report.json, - for stdin, or --analyze REPO")
        return 2
    before = None
    if args.before:
        with open(args.before, "r", encoding="utf-8") as handle:
            before = json.load(handle)
    html = render(report, before, args.title)
    result = write_page(html, args.out, args.orca_scratch, slugify(args.name or report.get("name") or "repo"))
    title = args.title or "%s · Axiomatic Design Matrix" % (report.get("name") or "repo")
    if result["orca"]:
        result["directive"] = '::orca-visual{file="%s" title="%s"}' % (result["file"], title.replace('"', "'"))
    if result["bytes"] > MAX_BYTES:
        sys.stderr.write("render_html.py: the page is %d bytes, over 512 KB\n" % result["bytes"])
    if args.open and not result["orca"]:
        result["opened"] = open_in_browser(result["path"])
    if args.json_result:
        sys.stdout.write(json.dumps(result) + "\n")
    else:
        sys.stdout.write("%s (%s KB)\n" % (result["path"], round(result["bytes"] / 1024, 1)))
        if result["directive"]:
            sys.stdout.write("\n" + result["directive"] + "\n")
        else:
            sys.stdout.write(result["url"] + "\n")
    return 0


TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>__TITLE__</title>
<style>
  /* Local fallbacks under their own names: Orca's tokens are never redefined. */
  :root {
    --ax-bg: #141414; --ax-fg: #ececec; --ax-card: #1d1d1d; --ax-muted: #262626;
    --ax-muted-fg: #a3a3a3; --ax-border: #2e2e2e; --ax-secondary: #242424;
    --ax-secondary-fg: #d4d4d4; --ax-accent: #2e2e2e; --ax-accent-fg: #ffffff;
    --ax-primary: #3b82f6; --ax-primary-fg: #ffffff; --ax-destructive: #ef4444;
    --ax-destructive-fg: #ffffff; --ax-c1: #3b82f6; --ax-c2: #22c55e; --ax-c3: #f59e0b;
    --ax-c4: #a855f7; --ax-c5: #06b6d4; --ax-code-bg: #141414;
  }
  :root[data-ax-theme="dark"] { color-scheme: dark; }
  :root[data-ax-theme="light"] {
    color-scheme: light;
    --ax-bg: #ffffff; --ax-fg: #171717; --ax-card: #fafafa; --ax-muted: #ececec;
    --ax-muted-fg: #616161; --ax-border: #e0e0e0; --ax-secondary: #f2f2f2;
    --ax-secondary-fg: #262626; --ax-accent: #e8e8e8; --ax-accent-fg: #171717;
    --ax-primary: #2563eb; --ax-primary-fg: #ffffff; --ax-destructive: #dc2626;
    --ax-destructive-fg: #ffffff; --ax-c1: #2563eb; --ax-c2: #16a34a; --ax-c3: #d97706;
    --ax-c4: #9333ea; --ax-c5: #0891b2; --ax-code-bg: #f2f2f2;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: var(--font-sans, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif);
    background: var(--background, var(--ax-bg));
    color: var(--foreground, var(--ax-fg));
    padding: 16px;
    line-height: 1.45;
    font-size: 13px;
  }
  code, .mono { font-family: var(--font-mono, ui-monospace, SFMono-Regular, Menlo, monospace); }
  .header { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: 8px; margin-bottom: 14px; }
  .title { font-size: 15px; font-weight: 600; letter-spacing: -0.01em; }
  .subtitle { font-size: 12px; color: var(--muted-foreground, var(--ax-muted-fg)); font-family: var(--font-mono, ui-monospace, monospace); }
  .head-right { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  .theme-toggle {
    background: var(--secondary, var(--ax-secondary)); color: var(--secondary-foreground, var(--ax-secondary-fg));
    border: 1px solid var(--border, var(--ax-border)); border-radius: var(--radius, 6px);
    padding: 4px 9px; font-size: 11px; cursor: pointer; font-family: inherit;
  }
  .theme-toggle:hover { background: var(--accent, var(--ax-accent)); color: var(--accent-foreground, var(--ax-accent-fg)); }
  .kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 8px; margin-bottom: 14px; }
  .kpi { background: var(--card, var(--ax-card)); border: 1px solid var(--border, var(--ax-border)); border-radius: var(--radius, 8px); padding: 10px 12px; }
  .kpi-label { font-size: 11px; color: var(--muted-foreground, var(--ax-muted-fg)); text-transform: uppercase; letter-spacing: 0.04em; }
  .kpi-val { font-size: 14px; font-weight: 600; margin-top: 3px; }
  .kpi-sub { font-size: 11px; color: var(--muted-foreground, var(--ax-muted-fg)); margin-top: 2px; }
  .ok { color: var(--chart-2, var(--ax-c2)); }
  .warn { color: var(--chart-3, var(--ax-c3)); }
  .bad { color: var(--destructive, var(--ax-destructive)); }
  .tabs { display: flex; gap: 6px; margin-bottom: 12px; flex-wrap: wrap; }
  .tab {
    background: var(--secondary, var(--ax-secondary)); color: var(--secondary-foreground, var(--ax-secondary-fg));
    border: 1px solid var(--border, var(--ax-border)); border-radius: var(--radius, 6px);
    padding: 6px 11px; font-size: 12px; font-weight: 500; cursor: pointer; font-family: inherit;
    transition: background 0.12s, color 0.12s, border-color 0.12s;
  }
  .tab:hover { background: var(--accent, var(--ax-accent)); color: var(--accent-foreground, var(--ax-accent-fg)); }
  .tab.active { background: var(--primary, var(--ax-primary)); color: var(--primary-foreground, var(--ax-primary-fg)); border-color: var(--primary, var(--ax-primary)); }
  .panel { background: var(--card, var(--ax-card)); border: 1px solid var(--border, var(--ax-border)); border-radius: var(--radius, 8px); padding: 14px; }
  .panel + .panel { margin-top: 10px; }
  .note { font-size: 12px; color: var(--muted-foreground, var(--ax-muted-fg)); margin-bottom: 10px; }
  .note code, .inspector code, td code {
    font-size: 11px; background: var(--background, var(--ax-code-bg)); padding: 1px 4px; border-radius: 4px;
  }
  h3 { font-size: 12px; font-weight: 600; margin: 4px 0 8px; text-transform: uppercase; letter-spacing: 0.04em; color: var(--muted-foreground, var(--ax-muted-fg)); }
  .legend { display: flex; flex-wrap: wrap; gap: 14px; font-size: 11px; color: var(--muted-foreground, var(--ax-muted-fg)); margin-bottom: 10px; align-items: center; }
  .legend-item { display: flex; align-items: center; gap: 5px; }
  .swatch { width: 12px; height: 12px; border-radius: 3px; display: inline-block; }
  .sw-diag { background: var(--chart-2, var(--ax-c2)); }
  .sw-lower { background: var(--chart-1, var(--ax-c1)); opacity: 0.78; }
  .sw-upper { background: var(--destructive, var(--ax-destructive)); }
  .sw-empty { background: var(--muted, var(--ax-muted)); border: 1px solid var(--border, var(--ax-border)); }
  .sw-block { background: transparent; border: 1px dashed var(--destructive, var(--ax-destructive)); }
  .matrix-wrap { overflow-x: auto; padding-bottom: 4px; }
  table.matrix { border-collapse: separate; border-spacing: 2px; font-family: var(--font-mono, ui-monospace, monospace); font-size: 11px; }
  table.matrix th { font-weight: 500; color: var(--muted-foreground, var(--ax-muted-fg)); padding: 2px 4px; white-space: nowrap; }
  table.matrix th.row-hdr { text-align: left; padding-right: 8px; color: var(--foreground, var(--ax-fg)); max-width: 260px; overflow: hidden; text-overflow: ellipsis; }
  table.matrix th.row-hdr .idx { color: var(--muted-foreground, var(--ax-muted-fg)); margin-right: 6px; }
  table.matrix th.col-hdr { text-align: center; min-width: var(--cell, 24px); }
  table.matrix th.hl { color: var(--foreground, var(--ax-fg)); }
  .cell {
    width: var(--cell, 24px); min-width: var(--cell, 24px); height: var(--cell-h, 22px);
    text-align: center; vertical-align: middle; border-radius: 3px; cursor: pointer;
    transition: transform 0.08s; font-weight: 700; font-size: 11px; line-height: 1;
  }
  .small .cell { font-size: 8px; }
  .cell.diag { background: var(--chart-2, var(--ax-c2)); color: #052e16; }
  .cell.lower { background: var(--chart-1, var(--ax-c1)); opacity: 0.78; color: #eff6ff; }
  .cell.upper { background: var(--destructive, var(--ax-destructive)); color: var(--destructive-foreground, var(--ax-destructive-fg)); }
  .cell.empty { background: var(--muted, var(--ax-muted)); opacity: 0.45; }
  .cell.empty.block { opacity: 0.8; box-shadow: inset 0 0 0 1px var(--destructive, var(--ax-destructive)); }
  .cell:hover, .cell.pinned { transform: scale(1.14); outline: 2px solid var(--foreground, var(--ax-fg)); opacity: 1; }
  .inspector {
    margin-top: 12px; padding: 10px 12px; border-radius: var(--radius, 6px);
    background: var(--muted, var(--ax-muted)); border: 1px solid var(--border, var(--ax-border));
    font-size: 12px; min-height: 44px;
  }
  .inspector strong { color: var(--foreground, var(--ax-fg)); }
  .inspector ul { list-style: none; margin-top: 6px; display: flex; flex-direction: column; gap: 3px; }
  .inspector .dim, .dim { color: var(--muted-foreground, var(--ax-muted-fg)); }
  table.data { width: 100%; border-collapse: collapse; font-size: 12px; }
  table.data th, table.data td { padding: 7px 8px; border-bottom: 1px solid var(--border, var(--ax-border)); text-align: left; vertical-align: top; }
  table.data th { color: var(--muted-foreground, var(--ax-muted-fg)); font-weight: 500; font-size: 11px; text-transform: uppercase; }
  table.data td.num, table.data th.num { text-align: right; font-family: var(--font-mono, ui-monospace, monospace); white-space: nowrap; }
  .table-wrap { overflow-x: auto; }
  .pill { display: inline-block; padding: 2px 7px; border-radius: 999px; font-size: 11px; font-weight: 600; white-space: nowrap; }
  .pill-ok { background: rgba(34, 197, 94, 0.16); color: var(--chart-2, var(--ax-c2)); }
  .pill-warn { background: rgba(245, 158, 11, 0.16); color: var(--chart-3, var(--ax-c3)); }
  .pill-bad { background: rgba(239, 68, 68, 0.16); color: var(--destructive, var(--ax-destructive)); }
  .chips { display: flex; flex-wrap: wrap; gap: 5px; }
  .chip {
    font-family: var(--font-mono, ui-monospace, monospace); font-size: 11px; padding: 2px 7px; border-radius: 999px;
    border: 1px solid var(--border, var(--ax-border)); background: var(--secondary, var(--ax-secondary)); color: var(--secondary-foreground, var(--ax-secondary-fg));
  }
  .chip.ok { border-color: var(--chart-2, var(--ax-c2)); color: var(--chart-2, var(--ax-c2)); background: rgba(34, 197, 94, 0.10); }
  .chip.bad { border-color: var(--destructive, var(--ax-destructive)); color: var(--destructive, var(--ax-destructive)); background: rgba(239, 68, 68, 0.10); }
  .cuts { display: flex; flex-direction: column; gap: 8px; }
  .cut-row { display: grid; grid-template-columns: minmax(180px, 260px) 1fr 82px; align-items: center; gap: 10px; }
  @media (max-width: 600px) { .cut-row { grid-template-columns: 1fr; gap: 4px; } }
  .cut-label { font-size: 12px; color: var(--foreground, var(--ax-fg)); overflow-wrap: anywhere; }
  .cut-label small { display: block; font-size: 11px; color: var(--muted-foreground, var(--ax-muted-fg)); }
  .bar-track { height: 18px; background: var(--muted, var(--ax-muted)); border-radius: 4px; overflow: hidden; display: flex; }
  .bar-acyclic { background: var(--chart-2, var(--ax-c2)); height: 100%; transition: width 0.25s; }
  .bar-scc { background: var(--destructive, var(--ax-destructive)); opacity: 0.85; height: 100%; transition: width 0.25s; }
  .cut-stat { font-family: var(--font-mono, ui-monospace, monospace); font-size: 11px; text-align: right; color: var(--muted-foreground, var(--ax-muted-fg)); }
  .layer-row { display: grid; grid-template-columns: 44px 1fr; gap: 10px; align-items: start; padding: 6px 0; border-bottom: 1px solid var(--border, var(--ax-border)); }
  .layer-row:last-child { border-bottom: 0; }
  .layer-id { font-family: var(--font-mono, ui-monospace, monospace); font-size: 11px; color: var(--muted-foreground, var(--ax-muted-fg)); padding-top: 2px; }
  .foot { margin-top: 12px; font-size: 11px; color: var(--muted-foreground, var(--ax-muted-fg)); }
  .hidden { display: none !important; }
</style>
</head>
<body>
<div class="header">
  <div class="title" id="ax-title"></div>
  <div class="head-right">
    <div class="subtitle" id="ax-subtitle"></div>
    <button class="theme-toggle hidden" id="ax-theme" type="button" aria-label="Toggle light or dark theme">Light</button>
  </div>
</div>
<div class="kpis" id="ax-kpis"></div>
<div class="tabs" id="ax-tabs" role="tablist"></div>
<div id="view-matrix"></div>
<div id="view-cycles" class="hidden"></div>
<div id="view-diagonal" class="hidden"></div>
<div id="view-scorecard" class="hidden"></div>
<div class="foot" id="ax-foot"></div>
<script type="application/json" id="ax-data">__DATA__</script>
<script>
(function () {
  "use strict";
  var D = JSON.parse(document.getElementById("ax-data").textContent);
  var S = D.summary || {};
  var order = D.order || [];
  var N = order.length;
  var pos = {};
  order.forEach(function (m, i) { pos[m] = i; });
  var mods = {};
  (D.modules || []).forEach(function (m) { mods[m.id] = m; });
  var edges = {};
  (D.edges || []).forEach(function (e) { edges[e.from + "\u0000" + e.to] = e; });
  var sccOf = {};
  (D.sccs || []).forEach(function (s) { s.members.forEach(function (m) { sccOf[m] = s.id; }); });

  function esc(v) {
    return String(v == null ? "" : v).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function fmt(n) { return (n == null ? 0 : n).toLocaleString("en-US"); }
  function el(id) { return document.getElementById(id); }
  var VERDICT = {
    "diagonal": { text: "Diagonal", cls: "ok", pill: "pill-ok", sub: "Uncoupled · 0 off-diagonal entries" },
    "lower-triangular": { text: "Lower-Triangular", cls: "ok", pill: "pill-ok", sub: "Decoupled · 0 cycles" },
    "coupled": { text: "Coupled", cls: "bad", pill: "pill-bad", sub: "Cyclic · upper-triangular cells" }
  };
  function verdict(v) { return VERDICT[v] || VERDICT.coupled; }

  // ---- Theme: Orca's live tokens when present, else a local Light/Dark toggle.
  (function theme() {
    var root = document.documentElement;
    var hasOrca = getComputedStyle(root).getPropertyValue("--background").trim() !== "";
    var btn = el("ax-theme");
    if (hasOrca) { return; }
    var saved = null;
    try { saved = localStorage.getItem("ax-theme"); } catch (e) { saved = null; }
    var prefersLight = window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches;
    var mode = saved === "light" || saved === "dark" ? saved : (prefersLight ? "light" : "dark");
    function apply(m) {
      root.setAttribute("data-ax-theme", m);
      btn.textContent = m === "dark" ? "Light" : "Dark";
      btn.setAttribute("aria-pressed", m === "light" ? "true" : "false");
    }
    apply(mode);
    btn.classList.remove("hidden");
    btn.addEventListener("click", function () {
      mode = mode === "dark" ? "light" : "dark";
      apply(mode);
      try { localStorage.setItem("ax-theme", mode); } catch (e) { /* private window */ }
    });
  })();

  // ---- Header and KPIs
  var vd = verdict(S.verdict);
  el("ax-title").textContent = (D.name || "repo") + " — MIT Axiomatic Design Matrix";
  var sub = [fmt(D.files) + " files", fmt(D.loc) + " LOC", "root " + (D.root || "."), "depth " + D.depth];
  if (D.commit) { sub.push("commit " + D.commit); }
  el("ax-subtitle").textContent = sub.join(" · ");
  var kpis = [
    { label: "Verdict", val: vd.text, cls: vd.cls, sub: vd.sub },
    { label: "Modules · Edges", val: fmt(S.nodes) + " × " + fmt(S.nodes), cls: "", sub: fmt(S.edges) + " dependencies · " + fmt(S.references) + " refs" },
    { label: "Cycles (SCCs)", val: S.sccs ? fmt(S.sccs) + " SCC" + (S.sccs === 1 ? "" : "s") : "0 cycles", cls: S.sccs ? "bad" : "ok",
      sub: S.sccs ? "largest " + S.largest_cycle + " · " + S.cyclic_nodes + "/" + S.nodes + " modules in cycles" : "Tarjan: every module acyclic" },
    { label: "Upper-Triangular", val: fmt(S.upper_cells) + " ⚠", cls: S.upper_cells ? "bad" : "ok",
      sub: S.upper_cells ? "minimum feedback arc set" : "strictly lower-triangular" }
  ];
  var C = D.compare;
  if (C) {
    kpis.push({ label: "Before → After", val: C.status === "improved" ? "Improved" : C.status === "regressed" ? "Regressed" : "Unchanged",
      cls: C.status === "improved" ? "ok" : C.status === "regressed" ? "bad" : "warn",
      sub: "upper " + C.before.upper_cells + " → " + C.after.upper_cells + " · SCCs " + C.before.sccs + " → " + C.after.sccs });
  }
  el("ax-kpis").innerHTML = kpis.map(function (k) {
    return '<div class="kpi"><div class="kpi-label">' + esc(k.label) + '</div><div class="kpi-val ' + k.cls + '">' + esc(k.val) +
      '</div><div class="kpi-sub">' + esc(k.sub) + "</div></div>";
  }).join("");

  // ---- Tabs
  var tabs = [
    { id: "matrix", label: "Design Matrix (" + N + "×" + N + ")" },
    { id: "cycles", label: "Cycles & Refactor Cuts" + (S.sccs ? " (" + S.sccs + ")" : "") },
    { id: "diagonal", label: "Diagonal / Hot-Swappable" }
  ];
  if (C) { tabs.push({ id: "scorecard", label: "Before → After Scorecard" }); }
  el("ax-tabs").innerHTML = tabs.map(function (t, i) {
    return '<button class="tab' + (i === 0 ? " active" : "") + '" role="tab" type="button" data-view="' + t.id + '">' + esc(t.label) + "</button>";
  }).join("");
  function show(view) {
    document.querySelectorAll(".tab").forEach(function (b) { b.classList.toggle("active", b.getAttribute("data-view") === view); });
    tabs.forEach(function (t) { el("view-" + t.id).classList.toggle("hidden", t.id !== view); });
  }
  document.querySelectorAll(".tab").forEach(function (b) {
    b.addEventListener("click", function () { show(b.getAttribute("data-view")); });
  });
  var initial = (location.hash || "").replace("#", "");

  // ---- Design Matrix
  function evidenceList(e) {
    var ev = e.evidence || [];
    var items = ev.map(function (x) {
      return "<li><code>" + esc(x.file) + ":" + x.line + "</code> " + esc(x.symbol) + ' <span class="dim">(' + esc(x.kind) + ")</span></li>";
    });
    if (e.count > ev.length) { items.push('<li class="dim">… ' + (e.count - ev.length) + " more reference" + (e.count - ev.length === 1 ? "" : "s") + " (full list in the JSON report)</li>"); }
    return items.length ? "<ul>" + items.join("") + "</ul>" : "";
  }
  function describe(r, c) {
    var row = order[r], col = order[c];
    if (r === c) {
      var m = mods[row] || {};
      var scc = sccOf[row];
      return "<strong>■ " + esc(row) + "</strong> · " + fmt(m.files) + " files · " + fmt(m.loc) + " LOC · " + esc((m.languages || []).join(", ")) +
        '<div class="dim">layer ' + m.layer + " · depends on " + m.fan_out + " · used by " + m.fan_in + " · " + esc(m.role) +
        (scc != null ? " · in cycle SCC " + (scc + 1) : "") + "</div>";
    }
    var e = edges[row + "\u0000" + col];
    if (!e) {
      return '<span class="dim">' + esc(row) + " does not depend on " + esc(col) + ".</span>";
    }
    var head = e.kind === "upper"
      ? "<strong>⚠ " + esc(row) + " → " + esc(col) + "</strong> · upper-triangular: " + esc(row) + " depends on a module ordered after it" +
        (sccOf[row] != null ? " (cycle SCC " + (sccOf[row] + 1) + ")" : "")
      : "<strong>" + esc(row) + " → " + esc(col) + "</strong> · lower-triangular (valid)";
    return head + ' <span class="dim">· ' + fmt(e.count) + " ref" + (e.count === 1 ? "" : "s") + " in " + fmt(e.files) + " file" + (e.files === 1 ? "" : "s") + "</span>" + evidenceList(e);
  }
  (function matrix() {
    var view = el("view-matrix");
    var small = N > 40;
    var cell = N > 80 ? 12 : N > 40 ? 16 : 24;
    var html = '<div class="panel"><div class="note">Rows = Functional Requirements (FR) / modules, columns = Design Parameters (DP) they depend on, in the dependency-first order that minimizes upper-triangular cells' +
      (S.sccs ? " (exact inside SCCs ≤ 9 modules, greedy above)" : "") + ". Hover or click <strong>any</strong> cell to see the files, lines and symbols behind it.</div>" +
      '<div class="legend"><span class="legend-item"><span class="swatch sw-diag"></span>Diagonal (self)</span>' +
      '<span class="legend-item"><span class="swatch sw-lower"></span>Lower-triangular (valid)</span>' +
      '<span class="legend-item"><span class="swatch sw-upper"></span>Upper-triangular ⚠ (coupling)</span>' +
      '<span class="legend-item"><span class="swatch sw-empty"></span>No dependency</span>' +
      (S.sccs ? '<span class="legend-item"><span class="swatch sw-block"></span>Inside a cycle block</span>' : "") + "</div>";
    if (!N) {
      html += '<div class="note">No modules found. Check --root and --depth.</div></div>';
      view.innerHTML = html;
      return;
    }
    html += '<div class="matrix-wrap"><table class="matrix' + (small ? " small" : "") + '" style="--cell:' + cell + "px;--cell-h:" + (cell - 2) + 'px"><thead><tr><th></th>';
    order.forEach(function (m, j) { html += '<th class="col-hdr" data-c="' + j + '" title="' + esc(m) + '">' + (j + 1) + "</th>"; });
    html += "</tr></thead><tbody>";
    order.forEach(function (row, i) {
      html += '<tr><th class="row-hdr" data-r="' + i + '" title="' + esc(row) + '"><span class="idx">' + (i + 1) + "</span>" + esc(row) + "</th>";
      order.forEach(function (col, j) {
        var cls = "empty", txt = "";
        if (i === j) { cls = "diag"; txt = small ? "" : "X"; }
        else {
          var e = edges[row + "\u0000" + col];
          if (e) { cls = e.kind; txt = e.kind === "upper" ? "⚠" : (small ? "" : "X"); }
          else if (sccOf[row] != null && sccOf[row] === sccOf[col]) { cls = "empty block"; }
        }
        html += '<td class="cell ' + cls + '" data-r="' + i + '" data-c="' + j + '">' + txt + "</td>";
      });
      html += "</tr>";
    });
    html += '</tbody></table></div><div class="inspector" id="ax-inspector">' +
      (S.upper_cells ? "Hover or click a red <strong>⚠</strong> cell to see the exact coupling to fix." : "Hover or click any cell to inspect a dependency.") +
      "</div></div>";
    view.innerHTML = html;
    var info = el("ax-inspector");
    var pinned = null;
    function highlight(r, c) {
      view.querySelectorAll("th.hl").forEach(function (h) { h.classList.remove("hl"); });
      var rh = view.querySelector('th.row-hdr[data-r="' + r + '"]');
      var ch = view.querySelector('th.col-hdr[data-c="' + c + '"]');
      if (rh) { rh.classList.add("hl"); }
      if (ch) { ch.classList.add("hl"); }
    }
    view.querySelector("tbody").addEventListener("mouseover", function (ev) {
      var t = ev.target.closest ? ev.target.closest(".cell") : null;
      if (!t || pinned) { return; }
      var r = +t.getAttribute("data-r"), c = +t.getAttribute("data-c");
      info.innerHTML = describe(r, c);
      highlight(r, c);
    });
    view.querySelector("tbody").addEventListener("click", function (ev) {
      var t = ev.target.closest ? ev.target.closest(".cell") : null;
      if (!t) { return; }
      if (pinned) { pinned.classList.remove("pinned"); }
      if (pinned === t) { pinned = null; return; }
      pinned = t;
      t.classList.add("pinned");
      var r = +t.getAttribute("data-r"), c = +t.getAttribute("data-c");
      info.innerHTML = describe(r, c) + '<div class="dim" style="margin-top:6px">Pinned · click the cell again to unpin.</div>';
      highlight(r, c);
    });
  })();

  // ---- Cycles & Refactor Cuts
  (function cycles() {
    var view = el("view-cycles");
    var sccs = D.sccs || [];
    if (!sccs.length) {
      view.innerHTML = '<div class="panel"><div class="note"><strong class="ok">No cycles.</strong> Tarjan finds every strongly connected component trivial: the matrix is ' +
        (S.verdict === "diagonal" ? "diagonal (uncoupled)." : "lower-triangular (decoupled). Nothing to cut.") + "</div></div>";
      return;
    }
    var html = '<div class="panel"><h3>Strongly connected components</h3><div class="table-wrap"><table class="data"><thead><tr><th>SCC</th><th class="num">Size</th><th class="num">Internal edges</th><th class="num">Upper cells</th><th>Order</th><th>Members (optimal order)</th></tr></thead><tbody>';
    sccs.forEach(function (s) {
      html += "<tr><td><strong>SCC " + (s.id + 1) + "</strong></td><td class=num>" + s.size + "</td><td class=num>" + s.internal_edges + "</td><td class=num>" + s.upper_cells +
        "</td><td>" + esc(s.method) + '</td><td><div class="chips">' + s.members.map(function (m) { return '<span class="chip bad">' + esc(m) + "</span>"; }).join("") + "</div></td></tr>";
    });
    html += "</tbody></table></div></div>";

    var cuts = D.cuts || {};
    var steps = cuts.edges || [];
    var base = cuts.baseline || { acyclic: S.acyclic_nodes, cyclic: S.cyclic_nodes };
    if (steps.length) {
      html += '<div class="panel"><h3>Progressive refactor cuts</h3><div class="note">Each step removes the upper-triangular dependency that leaves the fewest modules inside cycles (ties: smaller cycles, then the fewest files to change). Green = acyclic modules, red = modules still in an SCC.</div><div class="cuts">';
      var rows = [{ label: "0. Baseline (as-is)", sub: S.sccs + " SCC" + (S.sccs === 1 ? "" : "s") + " · largest " + S.largest_cycle, acyclic: base.acyclic, cyclic: base.cyclic }];
      steps.forEach(function (st) {
        rows.push({ label: st.step + ". Cut " + st.from + " → " + st.to, sub: st.count + " ref" + (st.count === 1 ? "" : "s") + " in " + st.files + " file" + (st.files === 1 ? "" : "s") + " · " + st.sccs_after + " SCC" + (st.sccs_after === 1 ? "" : "s") + " left", acyclic: st.acyclic_after, cyclic: st.cyclic_after, edge: st });
      });
      rows.forEach(function (row) {
        var total = row.acyclic + row.cyclic || 1;
        html += '<div class="cut-row"' + (row.edge ? ' title="click to inspect"' : "") + '><div class="cut-label">' + esc(row.label) + "<small>" + esc(row.sub) + '</small></div><div class="bar-track"><div class="bar-acyclic" style="width:' +
          (row.acyclic / total * 100).toFixed(1) + '%"></div><div class="bar-scc" style="width:' + (row.cyclic / total * 100).toFixed(1) + '%"></div></div><div class="cut-stat">' + row.acyclic + "/" + total + " free</div></div>";
      });
      if (cuts.remaining) { html += '<div class="note">… ' + cuts.remaining + " more cut" + (cuts.remaining === 1 ? "" : "s") + " to reach zero cycles.</div>"; }
      html += "</div></div>";
    }

    var hubs = cuts.hubs || [];
    if (hubs.length) {
      html += '<div class="panel"><h3>Hub inversions</h3><div class="note">What happens if one module stops depending on the rest of its cycle (invert its dependencies behind a protocol / interface), or if its dependents stop depending on it (extract what they use).</div><div class="table-wrap"><table class="data"><thead><tr><th>Module</th><th>Action</th><th class="num">Edges</th><th class="num">Files</th><th class="num">In-cycle in/out</th><th class="num">Left in cycles</th></tr></thead><tbody>';
      hubs.forEach(function (h) {
        html += "<tr><td><code>" + esc(h.module) + "</code></td><td>" + (h.action === "invert-dependencies" ? "Invert its dependencies" : "Extract what dependents use") +
          "</td><td class=num>" + h.edges + "</td><td class=num>" + h.files + "</td><td class=num>" + h.fan_in_cycle + " / " + h.fan_out_cycle + "</td><td class=num>" + h.cyclic_after + "</td></tr>";
      });
      html += "</tbody></table></div></div>";
    }

    var upper = (D.edges || []).filter(function (e) { return e.kind === "upper"; });
    html += '<div class="panel"><h3>Upper-triangular cells ⚠ (' + upper.length + ")</h3><div class=\"table-wrap\"><table class=\"data\"><thead><tr><th>Dependency</th><th class=\"num\">Refs</th><th class=\"num\">Files</th><th>Evidence</th></tr></thead><tbody>";
    upper.forEach(function (e) {
      var ev = (e.evidence || []).map(function (x) { return "<code>" + esc(x.file) + ":" + x.line + "</code> " + esc(x.symbol); }).join("<br>");
      html += "<tr><td><strong>" + esc(e.from) + " → " + esc(e.to) + "</strong></td><td class=num>" + e.count + "</td><td class=num>" + e.files + "</td><td>" + (ev || '<span class="dim">—</span>') + "</td></tr>";
    });
    html += "</tbody></table></div></div>";
    view.innerHTML = html;
  })();

  // ---- Diagonal / Hot-Swappable
  (function diagonal() {
    var view = el("view-diagonal");
    var d = D.diagonal || { isolated: [], hot_swappable: [], foundations: [], layers: [] };
    function chips(list, cls) {
      return list.length ? '<div class="chips">' + list.map(function (m) { return '<span class="chip ' + (cls || "") + '">' + esc(m) + "</span>"; }).join("") + "</div>" : '<span class="dim">none</span>';
    }
    var html = '<div class="kpis">' +
      '<div class="kpi"><div class="kpi-label">Diagonal (isolated)</div><div class="kpi-val ok">' + d.isolated.length + '</div><div class="kpi-sub">no row or column entries</div></div>' +
      '<div class="kpi"><div class="kpi-label">Hot-swappable</div><div class="kpi-val ok">' + d.hot_swappable.length + '</div><div class="kpi-sub">acyclic, nothing depends on them</div></div>' +
      '<div class="kpi"><div class="kpi-label">Foundations</div><div class="kpi-val">' + d.foundations.length + '</div><div class="kpi-sub">depend on nothing</div></div>' +
      '<div class="kpi"><div class="kpi-label">Layers</div><div class="kpi-val">' + d.layers.length + '</div><div class="kpi-sub">longest dependency chain</div></div></div>';
    html += '<div class="panel"><h3>Diagonal modules</h3><div class="note">Zero coupling in either direction: they can be developed, tested and replaced alone.</div>' + chips(d.isolated, "ok") + "</div>";
    html += '<div class="panel"><h3>Hot-swappable modules</h3><div class="note">Outside every cycle and with no dependents: swapping one touches no other module.</div>' + chips(d.hot_swappable, "ok") + "</div>";
    html += '<div class="panel"><h3>Foundations</h3><div class="note">Depend on nothing in the matrix: the stable base the rest is built on.</div>' + chips(d.foundations) + "</div>";
    html += '<div class="panel"><h3>Layers (diagonal peer blocks)</h3><div class="note">Modules in one layer never depend on each other unless they share a cycle (red): each green set is a diagonal block of independent peers.</div>';
    d.layers.forEach(function (l) {
      var parts = [];
      if (l.independent.length) { parts.push(chips(l.independent, "ok")); }
      if (l.coupled.length) { parts.push(chips(l.coupled, "bad")); }
      html += '<div class="layer-row"><div class="layer-id">L' + l.layer + "</div><div>" + parts.join('<div style="height:4px"></div>') + "</div></div>";
    });
    html += "</div>";
    view.innerHTML = html;
  })();

  // ---- Before -> After
  (function scorecard() {
    if (!C) { return; }
    var view = el("view-scorecard");
    var names = { nodes: "Modules", edges: "Dependencies", sccs: "SCCs (cycles)", largest_cycle: "Largest cycle", upper_cells: "Upper-triangular cells", cyclic_nodes: "Modules in cycles" };
    var lowerIsBetter = { sccs: 1, largest_cycle: 1, upper_cells: 1, cyclic_nodes: 1 };
    var html = '<div class="panel"><div class="note">Before' + (C.before_commit ? " <code>" + esc(C.before_commit) + "</code>" : "") + " → After" +
      (C.after_commit ? " <code>" + esc(C.after_commit) + "</code>" : "") + ': the same analyzer, the same root and depth. Status <span class="pill ' +
      (C.status === "improved" ? "pill-ok" : C.status === "regressed" ? "pill-bad" : "pill-warn") + '">' + esc(C.status.toUpperCase()) + "</span></div>";
    html += '<div class="table-wrap"><table class="data"><thead><tr><th>Metric</th><th class="num">Before</th><th class="num">After</th><th class="num">Δ</th></tr></thead><tbody>';
    html += "<tr><td><strong>Verdict</strong></td><td class=num>" + '<span class="pill ' + verdict(C.before.verdict).pill + '">' + esc((C.before.verdict || "").toUpperCase()) +
      "</span></td><td class=num>" + '<span class="pill ' + verdict(C.after.verdict).pill + '">' + esc((C.after.verdict || "").toUpperCase()) + "</span></td><td></td></tr>";
    Object.keys(names).forEach(function (k) {
      var dlt = C.delta[k] || 0;
      var cls = !dlt ? "dim" : (lowerIsBetter[k] ? (dlt < 0 ? "ok" : "bad") : "");
      html += "<tr><td>" + names[k] + "</td><td class=num>" + fmt(C.before[k]) + "</td><td class=num>" + fmt(C.after[k]) + '</td><td class="num ' + cls + '">' + (dlt > 0 ? "+" : "") + dlt + "</td></tr>";
    });
    html += "</tbody></table></div></div>";
    function pairs(list, cls) {
      return list.length ? '<div class="chips">' + list.map(function (p) { return '<span class="chip ' + cls + '">' + esc(p[0]) + " → " + esc(p[1]) + "</span>"; }).join("") + "</div>" : '<span class="dim">none</span>';
    }
    html += '<div class="panel"><h3>Upper-triangular cells fixed (' + C.upper_fixed.length + ")</h3>" + pairs(C.upper_fixed, "ok") + "</div>";
    html += '<div class="panel"><h3>New upper-triangular cells (' + C.upper_new.length + ")</h3>" + pairs(C.upper_new, "bad") + "</div>";
    if (C.modules_added.length || C.modules_removed.length) {
      html += '<div class="panel"><h3>Modules</h3><div class="note">Added</div>' + pairs(C.modules_added.map(function (m) { return ["+", m]; }), "ok") +
        '<div class="note" style="margin-top:8px">Removed</div>' + pairs(C.modules_removed.map(function (m) { return ["−", m]; }), "bad") + "</div>";
    }
    view.innerHTML = html;
  })();

  var foot = ["Generated by axiomatic " + ((D.tool || {}).version || "") + " · " + (D.generated_at || ""), "rows depend on columns", "engines: " +
    Object.keys(D.engines || {}).map(function (k) { return k + "=" + D.engines[k]; }).join(", ")];
  var notes = (D.warnings || []).slice();
  if (D.page_note) { notes.push(D.page_note); }
  el("ax-foot").innerHTML = esc(foot.join(" · ")) + notes.map(function (n) { return '<div class="warn">⚠ ' + esc(n) + "</div>"; }).join("");
  // A link to page.html#cycles (or #diagonal, #scorecard) opens on that tab.
  if (tabs.some(function (t) { return t.id === initial; })) { show(initial); }
})();
</script>
</body>
</html>
"""


if __name__ == "__main__":
    sys.exit(main())
