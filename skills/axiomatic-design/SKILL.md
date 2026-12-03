---
name: axiomatic-design
description: Map a repository's modules as an MIT Axiomatic Design Matrix (a dependency structure matrix, DSM). It finds coupling, import cycles and the dependencies to cut, and renders an interactive HTML matrix. Use it when asked about architecture, coupling, circular dependencies, module boundaries, layering, "is this decoupled", what to refactor first, or a before/after check of a refactor. It works on Swift, TypeScript/JavaScript, Python, Go, Rust, C# and Java.
license: MIT
---

# Axiomatic Design Matrix

This skill reads a repository's source and builds its **Design Matrix**. Rows are modules, used as the Functional Requirements (FRs). Columns are the modules each row depends on, used as the Design Parameters (DPs). The modules are sorted in the dependency-first order with the fewest cells above the diagonal. The matrix gets one of three verdicts:

| Verdict | Shape | Meaning |
| --- | --- | --- |
| **Diagonal** (uncoupled) | only `■` on the diagonal | No module depends on another. Each one can be changed, tested or replaced alone. |
| **Lower-triangular** (decoupled) | `x` only below the diagonal | Every dependency points down. There are no cycles, so build and change bottom-up. |
| **Coupled** | at least one `⚠` above the diagonal | A cycle (a Tarjan strongly connected component, SCC). Each `⚠` cell is a dependency that closes it. |

Two scripts do the work. Both use only the Python 3.9+ standard library: nothing to install, no network.

- `scripts/analyze.py` reads the repo and **never writes to it**. It prints a Markdown report, or `--json` for the full report.
- `scripts/render_html.py` turns a JSON report into one self-contained interactive HTML page, under 512 KB.

`scripts/` is the folder next to this `SKILL.md`. Call the scripts by their full path below, written here as `$SKILL`.

## Workflow

### 1. Analyze, read-only. Never guess the matrix.

Do not build a matrix from reading a few files or from memory. Run the analyzer and take its numbers:

```bash
python3 "$SKILL/scripts/analyze.py" <repo> --markdown
python3 "$SKILL/scripts/analyze.py" <repo> --out /tmp/<repo>-axiomatic.json    # the JSON report, for steps 3 and 4
```

The modules are the first-level folders under the root. The root is auto-detected: `Sources/`, `src/`, `packages/`, `app/` or `lib/`, whichever holds the most source files, else the repo itself. Use these flags when the default doesn't fit:

| Flag | Use |
| --- | --- |
| `--root Sources/Feature` | Matrix of one subtree: its subfolders become the modules. |
| `--depth 2` | Two folder levels make a module (`packages/core/api`). |
| `--languages swift,ts` | Only these languages: `swift,ts,js,py,go,rust,cs`. |
| `--exclude '*.test.ts'` | Skip files (repeatable). |
| `--index-store auto` | Swift: use the compiler's index store from a `swift build`. It finds real references instead of type-name matches. |
| `--max-evidence N` | File:line references kept per cell (default 5). |
| `--compare before.json` | Add Before → After deltas against an earlier report (see step 4). |

Each dependency comes with its **evidence**: the file, line and symbol that create it. Quote that evidence. Don't paraphrase it.

### 2. Map modules to FRs and DPs, then check the two axioms

From the report:

- **Axiom 1, Independence.** Each FR should be met by its own DP without disturbing the others.
  - Give the verdict.
  - List each SCC with its members.
  - For each `⚠` upper-triangular cell, give the file:line evidence.
  - Name the **diagonal / hot-swappable** modules: isolated ones, ones nothing depends on, and foundations that depend on nothing.
- **Axiom 2, Information.** Of the designs that satisfy Axiom 1, the one with the least information is best. As proxies, use fewer edges, fewer references per edge, smaller SCCs and lower density (`summary.density`).
  - Point out edges with only one or two references. They are cheap to cut.
  - Point out hubs with high fan-in and fan-out inside a cycle.
- **What to fix first.** The `cuts` section is a progressive plan. Each step removes the upper cell that frees the most modules, and reports how many stay in cycles afterwards. `hubs` suggests a module whose dependencies to **invert** (put a protocol or interface in the lower module) or whose dependents to **extract** into a new lower module. Recommend from these numbers, not from intuition.

### 3. Render the interactive matrix

**Inside Orca** (the `ORCA_CHAT_SCRATCH_DIR` environment variable is set):

```bash
python3 "$SKILL/scripts/render_html.py" /tmp/<repo>-axiomatic.json --orca-scratch
```

It writes the page into the chat's scratch folder and prints a directive. Put that directive **on its own line** in your answer, so Orca shows the matrix inline:

```text
::orca-visual{file="<repo>-axiomatic-20261203-ab12.html" title="<repo> · Axiomatic Design Matrix"}
```

**Anywhere else** (Claude Code without mods, Codex, agy, Cursor, OpenCode, any terminal):

```bash
python3 "$SKILL/scripts/render_html.py" /tmp/<repo>-axiomatic.json --out /tmp/<repo>-axiomatic-matrix.html
```

Give the user the link `file:///tmp/<repo>-axiomatic-matrix.html`. Add `--open` to open it in their browser. With no `--out`, the page is written to `/tmp/<repo>-axiomatic-matrix.html` anyway.

`--analyze <repo>` combines steps 1 and 3 in one call. It accepts `--root`, `--depth` and `--index-store`.

The page has a Matrix tab where any cell can be hovered or clicked to see the files, lines and symbols behind it. It also has a Cycles & Refactor Cuts tab, a Diagonal / Hot-Swappable tab, and a Before → After Scorecard tab when there is a baseline. It follows Orca's theme, and has a light/dark toggle elsewhere.

### 4. After a refactor: Before → After

Keep the report from before the change as the baseline. Once the change is made, run the analysis again against it:

```bash
cp /tmp/<repo>-axiomatic.json /tmp/<repo>-baseline.json            # before the refactor
# ... refactor ...
python3 "$SKILL/scripts/analyze.py" <repo> --compare /tmp/<repo>-baseline.json --markdown
python3 "$SKILL/scripts/render_html.py" --analyze <repo> --before /tmp/<repo>-baseline.json --orca-scratch   # or --out ...
```

The report gives a status: `improved`, `regressed` or `unchanged`. It also lists the deltas, which upper cells were fixed, and any **new** upper cells. Report new upper cells as regressions even when the totals went down. The refactor is done when the verdict is lower-triangular or diagonal, with **0 upper-triangular cells**.

## Notes

- The analysis is static. TypeScript, Python, Go, Rust and C# edges come from imports, with tsconfig paths, workspaces, go.mod and Cargo crates resolved. Java edges come from imports (single type, on demand and static), fully qualified names, and types of the same package used without an import; in a Maven or Gradle project only `src/main/java` is read, not the tests. Swift edges come from `import` of a local target, plus references to types declared in other modules; with `--index-store`, they come from the compiler's own index instead. External packages are ignored.
- Generated and vendored folders are skipped: `node_modules`, `.build`, `DerivedData`, `Pods`, `dist`, `build`, `target`, `vendor`, `__pycache__`, `.venv` and dot-folders.
- Inside an SCC of 9 modules or fewer, the order is exact: it has the minimum possible number of upper cells. Larger SCCs use a greedy order and are labeled `greedy`.
- The full JSON schema (`axiomatic-design/1`) holds `summary`, `order`, `modules`, `edges` (with `evidence`), `upper_cells`, `sccs`, `cuts`, `diagonal`, `compare` and `warnings`.
