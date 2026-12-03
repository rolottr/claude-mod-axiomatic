# CLAUDE mod: axiomatic

**This mod draws your repo's Design Matrix, marks each dependency cycle with the file and line that closes it, and tells you which dependency to cut first**

Run `/axiomatic` in Claude Code. A side pane shows the repository as an MIT Axiomatic Design Matrix. Rows are modules and columns are what they depend on, sorted so the fewest cells sit above the diagonal. Each `⚠` above the diagonal is a coupling that closes a cycle. The pane lists the cycles, the evidence behind each `⚠`, and a progressive plan of cuts. `f` asks Claude to fix the top one. `r` re-scans and shows Before → After. `o` opens the same matrix as an interactive page.

The same analyzer ships as a portable **Agent Skill**, so Codex, agy, Cursor, OpenCode, Orca and Claude without mods draw the same matrix.

<p align="center">
  <img src="assets/demo.webp" alt="Claude Code session: /axiomatic opens a side pane with a COUPLED 8×8 Design Matrix and three pulsing ⚠ upper-triangular cells. c lists the cycle and the file:line evidence of each ⚠, u shows the cuts, f asks Claude to fix the top cycle, r re-scans to LOWER-TRIANGULAR with Before → After IMPROVED, and o opens the interactive HTML matrix." width="100%">
</p>

<p align="center"><sub>Scan with <code>/axiomatic</code>, look at the cycle with <code>c</code> and the cuts with <code>u</code>, fix it with <code>f</code>, check with <code>r</code>, then open the HTML page with <code>o</code></sub></p>

## What it does

- **Draws the matrix from the code.** One zero-dependency Python analyzer reads Swift, TypeScript/JavaScript, Python, Go, Rust, C# and Java. It resolves tsconfig paths and workspaces, `go.mod`, Cargo crates, C# project references, Swift targets and Java packages. In a Maven or Gradle project it starts at `src/main/java`, below the package prefix that every class shares. For Swift it can read the compiler's index store. The analyzer never writes to the repository.
- **Gives one of three verdicts.** **Diagonal** means no module depends on another. **Lower-triangular** means every dependency points down and there are no cycles. **Coupled** means at least one `⚠` sits above the diagonal.
- **Orders the modules properly.** Tarjan's algorithm finds the cycles (strongly connected components). Inside a cycle of up to 9 modules, the order is the exact minimum feedback arc set: the fewest possible `⚠`. Above that, it is a greedy order with local improvement.
- **Shows the evidence.** Every cell carries the file, line and symbol that create the dependency, such as `Sources/Store/Cache.swift:41 FeatureFlags`.
- **Plans the cuts.** Each step removes the `⚠` that frees the most modules and says how many stay in cycles. Hubs say which module should invert its dependencies, or have its dependents extracted.
- **Hands the top cycle to Claude.** `f` sends a prompt with the violating dependency, its evidence, the cycle it closes and the command to check the fix.
- **Proves the refactor.** `r` re-scans against the last report and shows Before → After: upper cells, SCCs, the cells fixed and any new ones.
- **Exports one interactive page.** `o` writes a self-contained HTML matrix, under 512 KB. Hover or click any cell to see its evidence. The page has tabs for cycles and cuts, diagonal / hot-swappable modules, and the Before → After scorecard. In Orca it shows inline in the chat, in Orca's theme.

<p align="center">
  <img src="assets/anatomy.webp" alt="Three 5×5 matrices: Diagonal (uncoupled), Lower-triangular (decoupled) and Coupled, with two ⚠ cells above the diagonal. Below, a flow: your repo → analyze.py → report.json, which feeds the Claude Code mod, render_html.py and the Agent Skill." width="100%">
</p>

## Install

At the prompt of a Claude Code session in a terminal:

```text
/plugin install axiomatic --marketplace rolottr/claude-mod-axiomatic
```

Or from a shell:

```bash
claude plugin install axiomatic --marketplace rolottr/claude-mod-axiomatic
```

Answer `y` to add the marketplace, then pick a scope (user scope loads it in every session). The mod is active at once, with no restart.

In the Claude Desktop app, click **+** next to the prompt box, then **Plugins**, **Add marketplace** with `rolottr/claude-mod-axiomatic`, then **Add plugin**.

### Requirements

- Claude Code v2.1.335 or later (`claude --version`). Mods do not run in older versions.
- `python3` 3.9 or later on your `PATH`. No packages are needed.
- For the pane on the right side, use the fullscreen layout. Add this to `~/.claude/settings.json`:

  ```json
  { "tui": "fullscreen" }
  ```

  In the default layout, the pane opens above the prompt, at full width. Where no pane can be drawn, as with `claude -p`, `/axiomatic` answers in text.

## Use

Run `/axiomatic`. The pane scans the session's folder and opens on the matrix:

| In the pane | What it does |
| --- | --- |
| `m` Matrix | The Design Matrix: `■` diagonal, `x` lower-triangular, `⚠` upper-triangular, with SCCs outlined. |
| `c` Cycles | Each SCC with its members, and each `⚠` cell with its file:line evidence. |
| `u` Cuts | The progressive cuts, with a bar showing how many modules each cut frees, and the hubs. |
| `f` Ask Claude to fix top cycle | Sends Claude a prompt grounded in the top violation and its evidence. Shown while there is a cycle. |
| `r` Re-scan | Scans again and compares with the last report: Before → After. |
| `o` Open HTML | Writes the interactive page. In Orca it goes into the chat's scratch folder; elsewhere it opens in your browser. |
| `y` Copy directive | Copies the `::orca-visual{…}` line that shows the page inline in an Orca chat. |
| `x` or `Esc` | Closes the pane. |

| Command | What it does |
| --- | --- |
| `/axiomatic` | Scans the session's folder. |
| `/axiomatic Sources/Feature` | Scans one subfolder: its subfolders become the modules. Any other path scans that repository. |
| `/axiomatic html` | Scans, then writes the HTML page too. |
| `/axiomatic before <report.json>` | Compares with an earlier report (`analyze.py --out`). |
| `/axiomatic depth 2` | Two folder levels make a module, from 1 to 8. |
| `/axiomatic close` | Closes the pane. |

Arguments combine, for example `/axiomatic packages depth 2 html`.

## Use as a portable Skill

`skills/axiomatic-design/` is a standard Agent Skill: a `SKILL.md` and two zero-dependency Python scripts. It teaches any agent the same workflow:

1. Run `analyze.py`, read-only, and never guess the matrix.
2. Map the modules to FRs and DPs and check Axiom 1 (Independence) and Axiom 2 (Information).
3. Render the HTML. Inside Orca, `--orca-scratch` prints a `::orca-visual{…}` line for the answer. Elsewhere it writes `/tmp/<repo>-axiomatic-matrix.html` and gives a link.
4. After a refactor, run again with `--before baseline.json` for the Before → After report.

Install it where your agent looks for skills:

| Agent | Where |
| --- | --- |
| Claude Code (no mods), Claude Desktop | `~/.claude/skills/axiomatic-design/`, or `.claude/skills/` in a project. Installing the plugin installs the skill too. |
| Codex | `~/.codex/skills/axiomatic-design/` |
| agy, OpenCode, Cursor, other agents | The agent's skills folder, or `.agents/skills/axiomatic-design/` in the project. Without skills support, point the agent at `SKILL.md`. |
| Orca | Any of the above, for the agent you run in Orca. The page shows inline in the chat. |

```bash
git clone https://github.com/rolottr/claude-mod-axiomatic
mkdir -p ~/.codex/skills && cp -R claude-mod-axiomatic/skills/axiomatic-design ~/.codex/skills/
```

The scripts also work by hand:

```bash
S=skills/axiomatic-design/scripts
python3 $S/analyze.py ~/code/app                               # Markdown report
python3 $S/analyze.py ~/code/app --out /tmp/app.json           # JSON report
python3 $S/render_html.py /tmp/app.json --open                 # interactive page
python3 $S/render_html.py --analyze ~/code/app --before /tmp/app.json --open   # after a refactor
```

## How it works

`analyze.py` walks the source files under the module root, skipping generated and vendored folders. It strips comments and strings, then extracts each file's imports and references. Each reference resolves to a module, and the module pairs become the edges of a dependency graph. Each edge keeps a count and the file:line:symbol evidence. Tarjan's algorithm finds the strongly connected components. The components are ordered dependency-first. Inside each one, a dynamic program over subsets finds the order with the fewest upper cells, with a greedy order (Eades–Lin–Smyth plus insertion moves) above 9 modules. The cuts come from removing upper cells one at a time and running Tarjan again.

The mod runs `analyze.py --json` in the background with `python3`, and draws the pane from that one report. `render_html.py` reads the same report, so the pane, the page and the Skill never disagree.

## Uninstall

```bash
claude plugin uninstall axiomatic
```

Or run `/plugin`, open the **Installed** tab, and remove **axiomatic**.

## Development

```bash
claude plugin validate .
claude plugin test .
python3 -m unittest discover -s tests
claude --plugin-dir .
```

### README animations

`assets/demo.webp` and `assets/anatomy.webp` are rendered from the pages in `assets/src`:

```bash
cd assets/src
npm install --no-save playwright-core
node render.mjs demo 15 lossless
node render.mjs anatomy 15 lossless
```

This needs Google Chrome and `img2webp` from libwebp (`brew install webp`).

## License

[MIT](LICENSE)
