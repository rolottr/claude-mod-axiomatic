#!/usr/bin/env python3
"""MIT Axiomatic Design analyzer for a source tree.

Reads a repository (never writes to it), groups its source files into modules,
extracts the dependencies between those modules, and reports the Design
Structure Matrix in its optimal order: Tarjan's strongly connected components,
a minimum feedback arc set ordering inside each component, the verdict
(diagonal, lower-triangular or coupled), every upper-triangular cell with the
file, line and symbol behind it, and the cuts that break the cycles fastest.

Languages: Swift (declared symbols, or the compiler's index store with
--index-store), TypeScript / JavaScript, Python, Go, Rust, C# and Java.

Python 3.8+ standard library only. Usage:

    analyze.py [repo] [--root DIR] [--depth N] [--json | --markdown] [--out FILE]
               [--compare BEFORE.json] [--index-store PATH|auto] [--languages ...]
"""

from __future__ import annotations

import argparse
import ast
import bisect
import ctypes
import datetime
import fnmatch
import glob
import json
import os
import re
import subprocess
import sys
from collections import defaultdict
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

VERSION = "0.1.0"
SCHEMA = "axiomatic-design/1"

IGNORED_DIRS = {
    ".git", "node_modules", ".build", "dist", "build", "target", "bin", "obj",
    "__pycache__", ".next", "DerivedData", "Pods", "vendor",
    # Common caches and tool folders that never hold the project's own design.
    ".venv", "venv", ".tox", ".mypy_cache", ".pytest_cache", ".gradle", ".swiftpm",
    "coverage", ".turbo", ".svelte-kit", ".nuxt", ".output", ".cache", "Carthage",
}

SOURCE_ROOT_CANDIDATES = ("Sources", "src", "packages", "app", "lib")

LANG_BY_EXT = {
    ".swift": "swift",
    ".ts": "typescript", ".tsx": "typescript", ".mts": "typescript", ".cts": "typescript",
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".py": "python",
    ".go": "go",
    ".rs": "rust",
    ".cs": "csharp",
    ".java": "java",
}

LANG_ALIASES = {
    "swift": {"swift"},
    "ts": {"typescript", "javascript"}, "typescript": {"typescript"},
    "js": {"javascript"}, "javascript": {"javascript"},
    "py": {"python"}, "python": {"python"},
    "go": {"go"}, "golang": {"go"},
    "rs": {"rust"}, "rust": {"rust"},
    "cs": {"csharp"}, "csharp": {"csharp"}, "c#": {"csharp"},
    "java": {"java"},
}

MAX_FILE_BYTES = 2_000_000
DEFAULT_MAX_EVIDENCE = 5
DEFAULT_EXACT_MAX = 9
MAX_CUT_STEPS = 25

VERDICT_LABELS = {
    "diagonal": "Uncoupled",
    "lower-triangular": "Decoupled",
    "coupled": "Coupled",
}


# --------------------------------------------------------------------------
# Source files and modules
# --------------------------------------------------------------------------


_NEWLINE = re.compile(r"\n")


class SourceFile:
    __slots__ = ("path", "rel", "lang", "module", "_text", "_newlines")

    def __init__(self, path: str, rel: str, lang: str, module: str):
        self.path = path
        self.rel = rel
        self.lang = lang
        self.module = module
        self._text: Optional[str] = None
        self._newlines: Optional[List[int]] = None

    @property
    def text(self) -> str:
        if self._text is None:
            try:
                with open(self.path, "r", encoding="utf-8", errors="replace") as handle:
                    self._text = handle.read()
            except OSError:
                self._text = ""
        return self._text

    def line_of(self, offset: int) -> int:
        if self._newlines is None:
            self._newlines = [m.start() for m in _NEWLINE.finditer(self.text)]
        return bisect.bisect_left(self._newlines, offset) + 1

    def loc(self) -> int:
        text = self.text
        return text.count("\n") + (0 if text.endswith("\n") or not text else 1)


def posix(path: str) -> str:
    return path.replace(os.sep, "/")


def strip_ext(name: str) -> str:
    if name.endswith(".d.ts"):
        return name[: -len(".d.ts")]
    return os.path.splitext(name)[0]


def module_for(rel_to_root: str, depth: int) -> str:
    """The module a file belongs to: its first `depth` folders under the root.

    A file above that depth is a module of its own, named by its path without
    the extension (a package's `__init__.py` takes its folder's name).
    """
    parts = rel_to_root.split("/")
    dirs = parts[:-1]
    if len(dirs) >= depth:
        return "/".join(dirs[:depth])
    stem = strip_ext(parts[-1])
    if stem in ("__init__", "mod") and dirs:
        return "/".join(dirs)
    if stem == "__init__":
        return "(root)"
    return "/".join(dirs + [stem])


def walk_sources(top: str, languages: Set[str], excludes: Sequence[str]) -> Iterable[Tuple[str, str]]:
    for current, dirnames, filenames in os.walk(top):
        dirnames[:] = sorted(
            d for d in dirnames if d not in IGNORED_DIRS and not d.startswith(".")
        )
        for name in sorted(filenames):
            lang = LANG_BY_EXT.get(os.path.splitext(name)[1])
            if lang is None or lang not in languages:
                continue
            path = os.path.join(current, name)
            rel = posix(os.path.relpath(path, top))
            if any(fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(name, pattern) for pattern in excludes):
                continue
            try:
                if os.path.getsize(path) > MAX_FILE_BYTES:
                    continue
            except OSError:
                continue
            yield path, lang


def count_sources(top: str, languages: Set[str]) -> int:
    return sum(1 for _ in walk_sources(top, languages, ()))


def java_package_root(source_dir: str) -> str:
    """Below a Maven/Gradle source folder (src/main/java), skip the package
    prefix that every class shares (com/acme/shop/...): go down while a folder
    holds one subfolder and no files, so the modules are the first packages
    that differ."""
    current = source_dir
    while True:
        try:
            entries = [e for e in os.listdir(current) if not e.startswith(".")]
        except OSError:
            return current
        dirs = [e for e in entries if os.path.isdir(os.path.join(current, e)) and e not in IGNORED_DIRS]
        files = [e for e in entries if os.path.isfile(os.path.join(current, e))]
        if len(dirs) != 1 or files:
            return current
        current = os.path.join(current, dirs[0])


def detect_root(repo: str, languages: Set[str]) -> str:
    """The folder whose subfolders are the modules: for a Maven/Gradle Java
    project, its common package under src/main/java; else the candidate holding
    the most source files among Sources/, src/, packages/, app/ and lib/, else
    the repository itself."""
    if "java" in languages:
        java_main = os.path.join(repo, "src", "main", "java")
        if os.path.isdir(java_main) and count_sources(java_main, {"java"}):
            return java_package_root(java_main)
    best, best_count = repo, 0
    for name in SOURCE_ROOT_CANDIDATES:
        path = os.path.join(repo, name)
        if os.path.isdir(path):
            n = count_sources(path, languages)
            if n > best_count:
                best, best_count = path, n
    return best


# --------------------------------------------------------------------------
# Code text helpers
# --------------------------------------------------------------------------

_SPECIAL = re.compile(r'/\*|//|"""|["\'`]')
_RUST_CHAR = re.compile(r"'(?:\\(?:x[0-9a-fA-F]{2}|u\{[0-9a-fA-F]{1,6}\}|.)|[^\\'\n])'")


def _blank(chunk: str) -> str:
    return re.sub(r"[^\n]", " ", chunk)


def strip_code(text: str, keep_strings: bool, quotes: str = "\"'`", triple: bool = False,
               rust: bool = False) -> str:
    """Blanks out comments (and string contents unless `keep_strings`) while
    keeping every offset and line where it was."""
    out: List[str] = []
    i, n = 0, len(text)
    while i < n:
        m = _SPECIAL.search(text, i)
        if m is None:
            out.append(text[i:])
            break
        start = m.start()
        out.append(text[i:start])
        token = m.group(0)
        if token == "/*":
            end = text.find("*/", start + 2)
            end = n if end < 0 else end + 2
            out.append(_blank(text[start:end]))
            i = end
            continue
        if token == "//":
            end = text.find("\n", start)
            end = n if end < 0 else end
            out.append(" " * (end - start))
            i = end
            continue
        if token == '"""' and triple:
            end = text.find('"""', start + 3)
            end = n if end < 0 else end + 3
            chunk = text[start:end]
            out.append(chunk if keep_strings else _blank(chunk))
            i = end
            continue
        quote = token[0]
        if quote not in quotes:
            out.append(token[0])
            i = start + 1
            continue
        if quote == "'" and rust:
            cm = _RUST_CHAR.match(text, start)
            if cm is None:  # a lifetime, not a character
                out.append("'")
                i = start + 1
                continue
            out.append(cm.group(0) if keep_strings else _blank(cm.group(0)))
            i = cm.end()
            continue
        j = start + 1
        multiline = quote == "`"
        while j < n:
            ch = text[j]
            if ch == "\\":
                j += 2
                continue
            if ch == quote:
                j += 1
                break
            if ch == "\n" and not multiline:
                break
            j += 1
        j = min(j, n)
        chunk = text[start:j]
        out.append(chunk if keep_strings else quote + _blank(chunk[1:-1]) + chunk[-1:] if len(chunk) > 1 else chunk)
        i = j
    return "".join(out)


def load_jsonc(path: str) -> Optional[dict]:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            raw = handle.read()
    except OSError:
        return None
    text = strip_code(raw, keep_strings=True, quotes='"')
    text = re.sub(r",(\s*[}\]])", r"\1", text)
    try:
        value = json.loads(text)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


# --------------------------------------------------------------------------
# References
# --------------------------------------------------------------------------


class Ref:
    __slots__ = ("src", "line", "symbol", "kind", "targets")

    def __init__(self, src: SourceFile, line: int, symbol: str, kind: str, targets: Iterable[str]):
        self.src = src
        self.line = line
        self.symbol = symbol
        self.kind = kind
        self.targets = tuple(targets)  # module ids


class Project:
    """The files under analysis and the lookups the extractors share."""

    def __init__(self, repo: str, root: str, depth: int, files: List[SourceFile]):
        self.repo = repo
        self.root = root
        self.depth = depth
        self.files = files
        self.by_path: Dict[str, SourceFile] = {f.path: f for f in files}
        self.by_dir: Dict[str, List[SourceFile]] = defaultdict(list)
        for f in files:
            self.by_dir[os.path.dirname(f.path)].append(f)
        self.warnings: List[str] = []

    def modules_in_dir(self, directory: str, recursive: bool = False) -> List[str]:
        directory = os.path.normpath(directory)
        if not recursive:
            return sorted({f.module for f in self.by_dir.get(directory, [])})
        prefix = directory + os.sep
        return sorted({f.module for f in self.files if f.path.startswith(prefix)})

    def module_of_path(self, path: str) -> Optional[str]:
        """The module a path inside the root would belong to."""
        path = os.path.normpath(path)
        if not (path == self.root or path.startswith(self.root + os.sep)):
            return None
        rel = posix(os.path.relpath(path, self.root))
        if rel == ".":
            return None
        return module_for(rel, self.depth)


# ---- TypeScript / JavaScript ---------------------------------------------

TS_EXTS = (".ts", ".tsx", ".d.ts", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
TS_JS_TO_TS = {".js": (".ts", ".tsx", ".d.ts"), ".jsx": (".tsx",), ".mjs": (".mts",), ".cjs": (".cts",)}

# One pass per file: `import ... from`, `export ... from`, side-effect
# `import '...'`, `require('...')` and dynamic `import('...')`.
TS_IMPORT = re.compile(
    r"\b(?:(?P<imp>import)\s+(?:type\s+)?[\w*${}\s,]*?\bfrom"
    r"|(?P<exp>export)\s+(?:type\s+)?(?:\*(?:\s+as\s+[\w$]+)?|\{[^}]*\})\s*from"
    r"|(?P<side>import)"
    r"|(?P<req>require)\s*\("
    r"|(?P<dyn>import)\s*\()"
    r"\s*(?P<q>['\"])(?P<spec>[^'\"\n]+)(?P=q)"
)
TS_KINDS = (("imp", "import"), ("exp", "export"), ("side", "import"), ("req", "require"), ("dyn", "import"))


class TsResolver:
    def __init__(self, project: Project):
        self.project = project
        self.aliases: List[Tuple[str, List[str]]] = []  # (pattern, absolute targets)
        self.base_urls: List[str] = []
        self.packages: Dict[str, str] = {}
        self._load_tsconfigs()
        self._load_packages()

    def _read_tsconfig(self, path: str, seen: Set[str]) -> dict:
        if path in seen or not os.path.isfile(path):
            return {}
        seen.add(path)
        data = load_jsonc(path) or {}
        options: dict = {}
        parent = data.get("extends")
        if isinstance(parent, str) and parent.startswith("."):
            parent_path = os.path.normpath(os.path.join(os.path.dirname(path), parent))
            if not parent_path.endswith(".json"):
                parent_path += ".json"
            inherited = self._read_tsconfig(parent_path, seen)
            options.update(inherited)
        own = data.get("compilerOptions")
        if isinstance(own, dict):
            for key in ("baseUrl", "paths"):
                if key in own:
                    options[key] = own[key]
                    options[key + "@dir"] = os.path.dirname(path)
        return options

    def _load_tsconfigs(self) -> None:
        dirs = [self.project.repo]
        if self.project.root != self.project.repo:
            dirs.append(self.project.root)
        for directory in dirs:
            for name in ("tsconfig.json", "tsconfig.base.json", "jsconfig.json"):
                options = self._read_tsconfig(os.path.join(directory, name), set())
                if not options:
                    continue
                base_dir = options.get("baseUrl@dir", directory)
                base = options.get("baseUrl")
                base_abs = os.path.normpath(os.path.join(base_dir, base)) if isinstance(base, str) else None
                if base_abs:
                    self.base_urls.append(base_abs)
                paths = options.get("paths")
                if isinstance(paths, dict):
                    anchor = base_abs or options.get("paths@dir", directory)
                    for pattern, targets in paths.items():
                        if isinstance(targets, list):
                            self.aliases.append((pattern, [os.path.join(anchor, t) for t in targets if isinstance(t, str)]))

    def _load_packages(self) -> None:
        repo = self.project.repo
        for current, dirnames, filenames in os.walk(repo):
            depth = posix(os.path.relpath(current, repo)).count("/")
            dirnames[:] = [d for d in dirnames if d not in IGNORED_DIRS and not d.startswith(".")] if depth < 4 else []
            if "package.json" in filenames:
                data = load_jsonc(os.path.join(current, "package.json"))
                name = data.get("name") if data else None
                if isinstance(name, str) and name:
                    self.packages[name] = current

    def resolve_file(self, base: str) -> Optional[str]:
        files = self.project.by_path
        base = os.path.normpath(base)
        if base in files:
            return base
        ext = os.path.splitext(base)[1]
        if ext in TS_JS_TO_TS:
            stem = base[: -len(ext)]
            for alt in TS_JS_TO_TS[ext]:
                if stem + alt in files:
                    return stem + alt
        for ext in TS_EXTS:
            if base + ext in files:
                return base + ext
        for ext in TS_EXTS:
            candidate = os.path.join(base, "index" + ext)
            if candidate in files:
                return candidate
        return None

    def resolve(self, src: SourceFile, spec: str) -> List[str]:
        spec = spec.split("?")[0]
        if spec.startswith("."):
            hit = self.resolve_file(os.path.join(os.path.dirname(src.path), spec))
            return [hit] if hit else []
        for pattern, targets in self.aliases:
            if "*" in pattern:
                prefix, _, suffix = pattern.partition("*")
                if spec.startswith(prefix) and spec.endswith(suffix) and len(spec) >= len(prefix) + len(suffix):
                    middle = spec[len(prefix): len(spec) - len(suffix)]
                    for target in targets:
                        hit = self.resolve_file(target.replace("*", middle))
                        if hit:
                            return [hit]
            elif spec == pattern:
                for target in targets:
                    hit = self.resolve_file(target)
                    if hit:
                        return [hit]
        for name, directory in self.packages.items():
            if spec == name or spec.startswith(name + "/"):
                sub = spec[len(name) + 1:]
                hit = self._resolve_package(directory, sub)
                if hit:
                    return hit
        for base in self.base_urls:
            hit = self.resolve_file(os.path.join(base, spec))
            if hit:
                return [hit]
        return []

    def _resolve_package(self, directory: str, sub: str) -> List[str]:
        if sub:
            for base in (os.path.join(directory, sub), os.path.join(directory, "src", sub)):
                hit = self.resolve_file(base)
                if hit:
                    return [hit]
        else:
            data = load_jsonc(os.path.join(directory, "package.json")) or {}
            for key in ("source", "types", "typings", "module", "main"):
                value = data.get(key)
                if isinstance(value, str):
                    hit = self.resolve_file(os.path.join(directory, strip_ext(value)))
                    if hit:
                        return [hit]
            for base in (os.path.join(directory, "src", "index"), os.path.join(directory, "index")):
                hit = self.resolve_file(base)
                if hit:
                    return [hit]
        modules = self.project.modules_in_dir(directory, recursive=True)
        if len(modules) == 1:
            return ["module:" + modules[0]]
        return []


def extract_typescript(project: Project, files: List[SourceFile]) -> List[Ref]:
    resolver = TsResolver(project)
    refs: List[Ref] = []
    for src in files:
        code = strip_code(src.text, keep_strings=True)
        if "import" not in code and "require" not in code and "from" not in code:
            continue
        seen: Set[Tuple[int, str]] = set()
        for m in TS_IMPORT.finditer(code):
            spec = m.group("spec")
            line = src.line_of(m.start())
            if (line, spec) in seen:
                continue
            seen.add((line, spec))
            kind = next(k for g, k in TS_KINDS if m.group(g))
            targets = _targets(project, resolver.resolve(src, spec))
            if targets:
                refs.append(Ref(src, line, spec, kind, targets))
    return refs


def _targets(project: Project, hits: Iterable[str]) -> List[str]:
    out = []
    for hit in hits:
        if hit.startswith("module:"):
            out.append(hit[len("module:"):])
        elif hit in project.by_path:
            out.append(project.by_path[hit].module)
    return out


# ---- Python ------------------------------------------------------------------

_PY_IMPORT = re.compile(r"^[ \t]*import[ \t]+([\w., \t]+)", re.M)
_PY_FROM = re.compile(r"^[ \t]*from[ \t]+(\.*)([\w.]*)[ \t]+import[ \t]+\(?([\w., \t*]+)", re.M)


def _py_imports(src: SourceFile) -> List[Tuple[int, int, str, List[str]]]:
    """(line, level, module, names) per import statement."""
    found: List[Tuple[int, int, str, List[str]]] = []
    try:
        tree = ast.parse(src.text, filename=src.rel)
    except (SyntaxError, ValueError):
        for m in _PY_IMPORT.finditer(src.text):
            for part in m.group(1).split(","):
                name = part.strip().split()[0] if part.strip() else ""
                if name:
                    found.append((src.line_of(m.start()), 0, name, []))
        for m in _PY_FROM.finditer(src.text):
            names = [p.strip().split()[0] for p in m.group(3).split(",") if p.strip()]
            found.append((src.line_of(m.start()), len(m.group(1)), m.group(2), names))
        return found
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append((node.lineno, 0, alias.name, []))
        elif isinstance(node, ast.ImportFrom):
            found.append((node.lineno, node.level or 0, node.module or "", [a.name for a in node.names]))
    return found


def extract_python(project: Project, files: List[SourceFile]) -> List[Ref]:
    roots = []
    for candidate in (project.root, project.repo, os.path.join(project.repo, "src")):
        if os.path.isdir(candidate) and candidate not in roots:
            roots.append(candidate)
    dotted: Dict[str, str] = {}
    for f in files:
        for root in roots:
            if not f.path.startswith(root + os.sep):
                continue
            rel = posix(os.path.relpath(f.path, root))[: -len(".py")]
            if rel.endswith("/__init__"):
                rel = rel[: -len("/__init__")]
            dotted.setdefault(rel.replace("/", "."), f.path)

    def by_path(base: str) -> Optional[str]:
        for candidate in (base + ".py", os.path.join(base, "__init__.py")):
            if candidate in project.by_path:
                return candidate
        return None

    def absolute(src: SourceFile, name: str) -> Optional[str]:
        parts = name.split(".")
        for k in range(len(parts), 0, -1):
            hit = dotted.get(".".join(parts[:k]))
            if hit:
                return hit
        # A script importing its sibling (`import analyze` next to analyze.py).
        for k in range(len(parts), 0, -1):
            hit = by_path(os.path.join(os.path.dirname(src.path), *parts[:k]))
            if hit:
                return hit
        return None

    refs: List[Ref] = []
    for src in files:
        for line, level, module, names in _py_imports(src):
            hits: List[Tuple[str, str]] = []
            if level == 0:
                if names and names != ["*"]:
                    for name in names:
                        full = module + "." + name
                        hit = dotted.get(full) or absolute(src, module)
                        if hit:
                            hits.append((full if dotted.get(full) else module, hit))
                else:
                    hit = absolute(src, module)
                    if hit:
                        hits.append((module, hit))
            else:
                base = os.path.dirname(src.path)
                for _ in range(level - 1):
                    base = os.path.dirname(base)
                pkg = os.path.join(base, *module.split(".")) if module else base
                symbol_base = "." * level + module
                for name in names or ["*"]:
                    hit = by_path(os.path.join(pkg, name)) if name != "*" else None
                    if hit:
                        hits.append((symbol_base + ("." if module else "") + name, hit))
                        continue
                    hit = by_path(pkg)
                    if hit:
                        hits.append((symbol_base, hit))
            seen = set()
            for symbol, hit in hits:
                if (symbol, hit) in seen:
                    continue
                seen.add((symbol, hit))
                refs.append(Ref(src, line, symbol, "import", [project.by_path[hit].module]))
    return refs


# ---- Go --------------------------------------------------------------------------

_GO_BLOCK = re.compile(r"\bimport\s*\(([^)]*)\)")
_GO_SPEC = re.compile(r"(?:^|\n)[ \t]*(?:[\w.]+[ \t]+)?\"([^\"\n]+)\"")
_GO_SINGLE = re.compile(r"\bimport[ \t]+(?:[\w.]+[ \t]+)?\"([^\"\n]+)\"")
_GO_MODULE = re.compile(r"^\s*module\s+(\S+)", re.M)


def extract_go(project: Project, files: List[SourceFile]) -> List[Ref]:
    mods: List[Tuple[str, str]] = []
    for gomod in glob.glob(os.path.join(project.repo, "**", "go.mod"), recursive=True):
        if any(part in IGNORED_DIRS for part in gomod.split(os.sep)):
            continue
        try:
            with open(gomod, "r", encoding="utf-8", errors="replace") as handle:
                m = _GO_MODULE.search(handle.read())
        except OSError:
            continue
        if m:
            mods.append((m.group(1), os.path.dirname(gomod)))
    mods.sort(key=lambda item: -len(item[0]))
    refs: List[Ref] = []
    for src in files:
        code = strip_code(src.text, keep_strings=True, quotes='"`')
        specs: List[Tuple[int, str]] = []
        for block in _GO_BLOCK.finditer(code):
            for m in _GO_SPEC.finditer(block.group(1)):
                specs.append((block.start(1) + m.start(1), m.group(1)))
        for m in _GO_SINGLE.finditer(code):
            specs.append((m.start(1), m.group(1)))
        for offset, spec in specs:
            for path, directory in mods:
                if spec == path or spec.startswith(path + "/"):
                    target_dir = os.path.join(directory, *spec[len(path):].strip("/").split("/")) if spec != path else directory
                    targets = [m for m in project.modules_in_dir(target_dir) if m]
                    if targets:
                        refs.append(Ref(src, src.line_of(offset), spec, "import", targets))
                    break
    return refs


# ---- Rust ------------------------------------------------------------------------

_RS_USE = re.compile(r"\buse\s+([^;]+);")
_RS_MOD = re.compile(r"(?:^|[\s;{}])mod\s+([A-Za-z_]\w*)\s*;")
_RS_PATH = re.compile(r"\b(crate|super|self)((?:\s*::\s*[A-Za-z_]\w*)+)")
_RS_PACKAGE = re.compile(r"^\s*\[package\][^\[]*?^\s*name\s*=\s*\"([^\"]+)\"", re.M | re.S)


def expand_use_tree(tree: str) -> List[str]:
    """`a::{b, c::{d, e}}` -> [a::b, a::c::d, a::c::e]."""
    tree = re.sub(r"\s+as\s+\w+", "", tree)
    tree = re.sub(r"\s+", "", tree)
    out: List[str] = []

    def walk(prefix: str, text: str) -> None:
        if "{" not in text:
            out.append(prefix + text)
            return
        head, _, rest = text.partition("{")
        body = rest[: rest.rfind("}")] if "}" in rest else rest
        depth, start, parts = 0, 0, []
        for k, ch in enumerate(body):
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            elif ch == "," and depth == 0:
                parts.append(body[start:k])
                start = k + 1
        parts.append(body[start:])
        for part in parts:
            if part:
                walk(prefix + head, part)

    walk("", tree)
    return [p for p in out if p]


def extract_rust(project: Project, files: List[SourceFile]) -> List[Ref]:
    crates: Dict[str, str] = {}  # crate dir -> crate name
    for cargo in glob.glob(os.path.join(project.repo, "**", "Cargo.toml"), recursive=True):
        if any(part in IGNORED_DIRS for part in cargo.split(os.sep)):
            continue
        try:
            with open(cargo, "r", encoding="utf-8", errors="replace") as handle:
                m = _RS_PACKAGE.search(handle.read())
        except OSError:
            continue
        if m:
            crates[os.path.dirname(cargo)] = m.group(1).replace("-", "_")
    by_name = {name: os.path.join(directory, "src") for directory, name in crates.items()}

    def src_root(path: str) -> str:
        best = ""
        for directory in crates:
            if path.startswith(directory + os.sep) and len(directory) > len(best):
                best = directory
        if best:
            return os.path.join(best, "src")
        # No Cargo.toml in scope: the nearest folder holding lib.rs or main.rs.
        cur = os.path.dirname(path)
        while cur.startswith(project.repo):
            if os.path.exists(os.path.join(cur, "lib.rs")) or os.path.exists(os.path.join(cur, "main.rs")):
                return cur
            cur = os.path.dirname(cur)
        return os.path.dirname(path)

    def module_path(path: str, root: str) -> List[str]:
        rel = posix(os.path.relpath(path, root))
        parts = rel[:-3].split("/") if rel.endswith(".rs") else rel.split("/")
        if parts and parts[-1] == "mod":
            parts = parts[:-1]
        if parts in (["lib"], ["main"]):
            return []
        return parts

    def locate(root: str, segments: List[str]) -> Optional[str]:
        files_ = project.by_path
        hit = None
        for name in ("lib.rs", "main.rs"):
            if os.path.join(root, name) in files_:
                hit = os.path.join(root, name)
                break
        cur = root
        for seg in segments:
            flat, nested = os.path.join(cur, seg + ".rs"), os.path.join(cur, seg, "mod.rs")
            if flat in files_:
                hit = flat
            elif nested in files_:
                hit = nested
            elif not os.path.isdir(os.path.join(cur, seg)):
                break
            cur = os.path.join(cur, seg)
        return hit

    def resolve(src: SourceFile, path: str) -> Optional[str]:
        segs = [s for s in path.split("::") if s and s != "*"]
        if not segs:
            return None
        root = src_root(src.path)
        here = module_path(src.path, root)
        head = segs[0]
        if head == "crate":
            return locate(root, segs[1:])
        if head in ("self", "super"):
            base = list(here)
            while segs and segs[0] in ("self", "super"):
                if segs.pop(0) == "super" and base:
                    base.pop()
            return locate(root, base + segs)
        if head in by_name:
            return locate(by_name[head], segs[1:])
        return None

    refs: List[Ref] = []
    for src in files:
        code = strip_code(src.text, keep_strings=False, rust=True)
        seen: Set[Tuple[int, str]] = set()

        def add(offset: int, symbol: str, kind: str, hit: Optional[str]) -> None:
            if not hit or hit == src.path:
                return
            line = src.line_of(offset)
            if (line, symbol) in seen:
                return
            seen.add((line, symbol))
            refs.append(Ref(src, line, symbol, kind, [project.by_path[hit].module]))

        for m in _RS_USE.finditer(code):
            for path in expand_use_tree(m.group(1)):
                add(m.start(), path, "use", resolve(src, path))
        for m in _RS_MOD.finditer(code):
            add(m.start(1), "mod " + m.group(1), "mod", resolve(src, "self::" + m.group(1)))
        for m in _RS_PATH.finditer(code):
            path = m.group(1) + re.sub(r"\s+", "", m.group(2))
            add(m.start(), path, "path", resolve(src, path))
        if by_name:
            names = "|".join(re.escape(n) for n in by_name)
            for m in re.finditer(r"\b(" + names + r")((?:\s*::\s*[A-Za-z_]\w*)+)", code):
                path = m.group(1) + re.sub(r"\s+", "", m.group(2))
                add(m.start(), path, "path", resolve(src, path))
    return refs


# ---- Declared symbols (Swift, C#) ------------------------------------------------

_SWIFT_DECL = re.compile(r"\b(?:class|struct|enum|protocol|actor|typealias)\s+([A-Za-z_]\w*)")
_SWIFT_IMPORT = re.compile(r"^[ \t]*(?:@\w+(?:\([^)]*\))?[ \t]+)*import[ \t]+(?:(?:struct|class|enum|protocol|func|var|let|typealias)[ \t]+)?([A-Za-z_]\w*)", re.M)
_SWIFT_NOT_NAMES = {"func", "var", "let", "case", "protocol", "class", "subscript", "init", "deinit", "static"}
_TYPE_NAME = re.compile(r"\b[A-Z][A-Za-z0-9_]*\b")


def _symbol_refs(project: Project, files: List[SourceFile], decls: Dict[str, Set[str]],
                 visible=None, kind: str = "type-ref") -> List[Ref]:
    refs: List[Ref] = []
    for src, code in files:
        first: Dict[str, int] = {}
        for m in _TYPE_NAME.finditer(code):
            name = m.group(0)
            if name in first or name not in decls:
                continue
            owners = decls[name]
            if src.module in owners:
                continue
            first[name] = m.start()
        for name, offset in first.items():
            owners = decls[name]
            if visible is not None:
                owners = visible(src, name, owners)
            if len(owners) != 1:
                continue
            refs.append(Ref(src, src.line_of(offset), name, kind, owners))
    return refs


def extract_swift(project: Project, files: List[SourceFile]) -> List[Ref]:
    stripped = [(f, strip_code(f.text, keep_strings=False, quotes='"', triple=True)) for f in files]
    decls: Dict[str, Set[str]] = defaultdict(set)
    for f, code in stripped:
        for m in _SWIFT_DECL.finditer(code):
            name = m.group(1)
            if name not in _SWIFT_NOT_NAMES:
                decls[name].add(f.module)
    refs = _symbol_refs(project, stripped, decls)
    modules = {f.module for f in files}
    by_base = defaultdict(set)
    for module in modules:
        by_base[module.split("/")[-1]].add(module)
    for f, code in stripped:
        for m in _SWIFT_IMPORT.finditer(code):
            targets = {t for t in by_base.get(m.group(1), set()) if t != f.module}
            if len(targets) == 1:
                refs.append(Ref(f, f.line_of(m.start(1)), "import " + m.group(1), "import", targets))
    return refs


_CS_NAMESPACE = re.compile(r"\bnamespace\s+([A-Za-z_][\w.]*)")
_CS_TYPE = re.compile(r"\b(?:class|struct|interface|enum|record|delegate\s+\w+)\s+([A-Z]\w*)")
_CS_USING = re.compile(r"^[ \t]*(?:global[ \t]+)?using[ \t]+(?:static[ \t]+)?(?:\w+[ \t]*=[ \t]*)?([A-Za-z_][\w.]*)[ \t]*;", re.M)
_CS_PROJECT_REF = re.compile(r"<ProjectReference\s+Include\s*=\s*\"([^\"]+)\"")


def extract_csharp(project: Project, files: List[SourceFile]) -> List[Ref]:
    stripped = [(f, strip_code(f.text, keep_strings=False, quotes="\"'")) for f in files]
    ns_of_file: Dict[str, List[str]] = {}
    ns_modules: Dict[str, Set[str]] = defaultdict(set)
    type_ns: Dict[str, Dict[str, Set[str]]] = defaultdict(lambda: defaultdict(set))  # name -> ns -> modules
    usings: Dict[str, List[Tuple[int, str]]] = {}
    for f, code in stripped:
        spaces = [m.group(1) for m in _CS_NAMESPACE.finditer(code)] or [""]
        ns_of_file[f.path] = spaces
        for ns in spaces:
            ns_modules[ns].add(f.module)
        for m in _CS_TYPE.finditer(code):
            type_ns[m.group(1)][spaces[0]].add(f.module)
        usings[f.path] = [(m.start(1), m.group(1)) for m in _CS_USING.finditer(code)]

    refs: List[Ref] = []
    for f, _ in stripped:
        for offset, ns in usings[f.path]:
            targets = ns_modules.get(ns, set()) - {f.module}
            if targets:
                refs.append(Ref(f, f.line_of(offset), "using " + ns, "using", sorted(targets)))

    def visible(src: SourceFile, name: str, owners: Set[str]) -> Set[str]:
        scopes: Set[str] = set()
        for ns in ns_of_file[src.path]:
            parts = ns.split(".")
            scopes.update(".".join(parts[:k]) for k in range(len(parts) + 1))
        scopes.update(ns for _, ns in usings[src.path])
        out: Set[str] = set()
        for ns, modules in type_ns[name].items():
            if ns in scopes:
                out.update(modules)
        return out - {src.module}

    decls = {name: {m for mods in by_ns.values() for m in mods} for name, by_ns in type_ns.items()}
    refs.extend(_symbol_refs(project, stripped, decls, visible=visible))

    # Project references between .csproj files map onto their folders' modules.
    for csproj in glob.glob(os.path.join(project.root, "**", "*.csproj"), recursive=True):
        own = project.module_of_path(csproj)
        try:
            with open(csproj, "r", encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError:
            continue
        if own is None:
            continue
        owner = SourceFile(csproj, posix(os.path.relpath(csproj, project.repo)), "csharp", own)
        for m in _CS_PROJECT_REF.finditer(text):
            target = os.path.normpath(os.path.join(os.path.dirname(csproj), m.group(1).replace("\\", "/")))
            module = project.module_of_path(target)
            if module and module != own:
                line = text.count("\n", 0, m.start()) + 1
                refs.append(Ref(owner, line, os.path.basename(target), "project-ref", [module]))
    return refs


# ---- Java ------------------------------------------------------------------------

_JAVA_PACKAGE = re.compile(r"^[ \t]*package[ \t]+([A-Za-z_][\w.]*)[ \t]*;", re.M)
_JAVA_IMPORT = re.compile(r"^[ \t]*import[ \t]+(static[ \t]+)?([A-Za-z_][\w.]*?)(\.\*)?[ \t]*;", re.M)
_JAVA_TYPE = re.compile(r"(?<![\w.@])(?:class|interface|enum|record|@interface)\s+([A-Z]\w*)")
_JAVA_FQN = re.compile(r"(?<![\w.])((?:[a-z_]\w*\.)+)([A-Z]\w*)")


def extract_java(project: Project, files: List[SourceFile]) -> List[Ref]:
    """Java edges come from imports (single type, on demand, static), from
    fully qualified names in the code, and from simple type names that a file
    sees without an import: its own package and its on-demand imports."""
    stripped = [(f, strip_code(f.text, keep_strings=False, quotes="\"'", triple=True)) for f in files]
    pkg_of_file: Dict[str, str] = {}
    pkg_modules: Dict[str, Set[str]] = defaultdict(set)
    type_modules: Dict[str, Set[str]] = defaultdict(set)  # fully qualified name -> modules
    type_pkg: Dict[str, Dict[str, Set[str]]] = defaultdict(lambda: defaultdict(set))  # name -> package -> modules
    for f, code in stripped:
        m = _JAVA_PACKAGE.search(code)
        pkg = m.group(1) if m else ""
        pkg_of_file[f.path] = pkg
        pkg_modules[pkg].add(f.module)
        for t in _JAVA_TYPE.finditer(code):
            # Nested types are keyed as members of the package too: an import of
            # a.b.Outer.Inner resolves through Outer, which lives in the same file.
            type_modules[(pkg + "." if pkg else "") + t.group(1)].add(f.module)
            type_pkg[t.group(1)][pkg].add(f.module)

    def resolve_type(name: str) -> Set[str]:
        # a.b.Outer.Inner or a.b.Outer.member: drop trailing parts until a type matches.
        parts = name.split(".")
        for k in range(len(parts), 0, -1):
            hit = type_modules.get(".".join(parts[:k]))
            if hit:
                return hit
        return set()

    def blank(m: "re.Match[str]") -> str:
        return _blank(m.group(0))

    refs: List[Ref] = []
    on_demand: Dict[str, Set[str]] = {}
    for f, code in stripped:
        wildcards: Set[str] = set()
        for m in _JAVA_IMPORT.finditer(code):
            static, name, star = m.group(1), m.group(2), m.group(3)
            if star and not static:
                wildcards.add(name)
                targets = set(pkg_modules.get(name, set()))
            elif static and not star:
                targets = resolve_type(name.rsplit(".", 1)[0])
            else:
                targets = resolve_type(name)
            targets = targets - {f.module}
            if targets:
                label = "import " + ("static " if static else "") + name + (".*" if star else "")
                refs.append(Ref(f, f.line_of(m.start(2)), label, "import", sorted(targets)))
        on_demand[f.path] = wildcards
        body = _JAVA_IMPORT.sub(blank, _JAVA_PACKAGE.sub(blank, code))
        seen: Set[str] = set()
        for m in _JAVA_FQN.finditer(body):
            fqn = m.group(1) + m.group(2)
            if fqn in seen:
                continue
            targets = type_modules.get(fqn, set()) - {f.module}
            if targets:
                seen.add(fqn)
                refs.append(Ref(f, f.line_of(m.start()), fqn, "fqn", sorted(targets)))

    def visible(src: SourceFile, name: str, owners: Set[str]) -> Set[str]:
        scopes = {pkg_of_file[src.path]} | on_demand[src.path]
        out: Set[str] = set()
        for pkg, modules in type_pkg[name].items():
            if pkg in scopes:
                out.update(modules)
        return out - {src.module}

    decls = {name: {m for mods in by_pkg.values() for m in mods} for name, by_pkg in type_pkg.items()}
    refs.extend(_symbol_refs(project, stripped, decls, visible=visible))
    return refs


# ---- Swift compiler index store ----------------------------------------------------


class _StringRef(ctypes.Structure):
    _fields_ = [("data", ctypes.c_char_p), ("length", ctypes.c_size_t)]

    def text(self) -> str:
        if not self.data:
            return ""
        return ctypes.string_at(self.data, self.length).decode("utf-8", "replace")


ROLE_DECLARATION, ROLE_DEFINITION, ROLE_REFERENCE, ROLE_IMPLICIT = 1, 2, 4, 1 << 8
DEP_RECORD = 2


def find_index_store(repo: str) -> Optional[str]:
    patterns = [
        os.path.join(repo, ".build", "*", "index", "store"),
        os.path.join(repo, ".build", "index", "store"),
        os.path.join(repo, ".build", "*", "*", "index", "store"),
    ]
    for pattern in patterns:
        for hit in sorted(glob.glob(pattern)):
            if os.path.isdir(hit):
                return hit
    # Newer SwiftPM builds keep the store elsewhere under .build (e.g. .build/out):
    # any folder there holding v*/units is one.
    for depth in ("*", "*/*", "*/*/*", "*/*/*/*"):
        for hit in sorted(glob.glob(os.path.join(repo, ".build", depth, "v*", "units"))):
            return os.path.dirname(os.path.dirname(hit))
    return None


def find_libindexstore() -> Optional[str]:
    candidates = [os.environ.get("AXIOMATIC_LIBINDEXSTORE", "")]
    try:
        swift = subprocess.run(["xcrun", "--find", "swift"], capture_output=True, text=True, timeout=10).stdout.strip()
        if swift:
            candidates.append(os.path.join(os.path.dirname(os.path.dirname(swift)), "lib", "libIndexStore.dylib"))
    except (OSError, subprocess.SubprocessError):
        pass
    candidates += [
        "/Library/Developer/CommandLineTools/usr/lib/libIndexStore.dylib",
        "/Applications/Xcode.app/Contents/Developer/Toolchains/XcodeDefault.xctoolchain/usr/lib/libIndexStore.dylib",
        "/usr/lib/libIndexStore.so",
        "/usr/lib/swift/linux/libIndexStore.so",
    ]
    for path in candidates:
        if path and os.path.exists(path):
            return path
    return None


def extract_swift_index(project: Project, files: List[SourceFile], store_path: str) -> List[Ref]:
    """Swift references from the compiler's index store, read through
    libIndexStore with ctypes: every symbol a file references, mapped to the
    module of the file that defines it."""
    lib_path = find_libindexstore()
    if lib_path is None:
        raise RuntimeError("libIndexStore was not found (set AXIOMATIC_LIBINDEXSTORE)")
    lib = ctypes.CDLL(lib_path)
    vp, cp = ctypes.c_void_p, ctypes.c_char_p
    lib.indexstore_store_create.restype = vp
    lib.indexstore_store_create.argtypes = [cp, ctypes.POINTER(vp)]
    lib.indexstore_store_dispose.argtypes = [vp]
    lib.indexstore_unit_reader_create.restype = vp
    lib.indexstore_unit_reader_create.argtypes = [vp, cp, ctypes.POINTER(vp)]
    lib.indexstore_unit_reader_dispose.argtypes = [vp]
    DepFn = ctypes.CFUNCTYPE(ctypes.c_bool, vp, vp)
    lib.indexstore_unit_reader_dependencies_apply_f.restype = ctypes.c_bool
    lib.indexstore_unit_reader_dependencies_apply_f.argtypes = [vp, vp, DepFn]
    lib.indexstore_unit_dependency_get_kind.restype = ctypes.c_int
    lib.indexstore_unit_dependency_get_kind.argtypes = [vp]
    for fn in ("indexstore_unit_dependency_get_filepath", "indexstore_unit_dependency_get_name",
               "indexstore_symbol_get_usr", "indexstore_symbol_get_name"):
        getattr(lib, fn).restype = _StringRef
        getattr(lib, fn).argtypes = [vp]
    lib.indexstore_record_reader_create.restype = vp
    lib.indexstore_record_reader_create.argtypes = [vp, cp, ctypes.POINTER(vp)]
    lib.indexstore_record_reader_dispose.argtypes = [vp]
    OccFn = ctypes.CFUNCTYPE(ctypes.c_bool, vp, vp)
    lib.indexstore_record_reader_occurrences_apply_f.restype = ctypes.c_bool
    lib.indexstore_record_reader_occurrences_apply_f.argtypes = [vp, vp, OccFn]
    lib.indexstore_occurrence_get_symbol.restype = vp
    lib.indexstore_occurrence_get_symbol.argtypes = [vp]
    lib.indexstore_occurrence_get_roles.restype = ctypes.c_uint64
    lib.indexstore_occurrence_get_roles.argtypes = [vp]
    lib.indexstore_occurrence_get_line_col.argtypes = [vp, ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint)]

    error = vp()
    store = lib.indexstore_store_create(store_path.encode(), ctypes.byref(error))
    if not store:
        raise RuntimeError("could not open the index store at " + store_path)

    units_dir = None
    for version in sorted(glob.glob(os.path.join(store_path, "v*")), reverse=True):
        if os.path.isdir(os.path.join(version, "units")):
            units_dir = os.path.join(version, "units")
            break
    if units_dir is None:
        lib.indexstore_store_dispose(store)
        raise RuntimeError("the index store has no units: " + store_path)

    wanted = {os.path.realpath(f.path): f for f in files}
    records: Dict[str, SourceFile] = {}
    for unit_name in sorted(os.listdir(units_dir)):
        reader = lib.indexstore_unit_reader_create(store, unit_name.encode(), ctypes.byref(error))
        if not reader:
            continue
        found: List[Tuple[str, str]] = []

        def on_dep(_ctx, dep):
            if lib.indexstore_unit_dependency_get_kind(dep) == DEP_RECORD:
                found.append((lib.indexstore_unit_dependency_get_filepath(dep).text(),
                              lib.indexstore_unit_dependency_get_name(dep).text()))
            return True

        lib.indexstore_unit_reader_dependencies_apply_f(reader, None, DepFn(on_dep))
        lib.indexstore_unit_reader_dispose(reader)
        for path, record in found:
            src = wanted.get(os.path.realpath(path))
            if src is not None and record:
                records[record] = src

    defs: Dict[str, Tuple[str, int]] = {}  # usr -> (module, strength)
    uses: List[Tuple[SourceFile, int, str, str]] = []
    for record, src in records.items():
        reader = lib.indexstore_record_reader_create(store, record.encode(), ctypes.byref(error))
        if not reader:
            continue

        def on_occ(_ctx, occ, src=src):
            roles = lib.indexstore_occurrence_get_roles(occ)
            sym = lib.indexstore_occurrence_get_symbol(occ)
            usr = lib.indexstore_symbol_get_usr(sym).text()
            if not usr:
                return True
            if roles & (ROLE_DEFINITION | ROLE_DECLARATION):
                strength = 2 if roles & ROLE_DEFINITION else 1
                if usr not in defs or defs[usr][1] < strength:
                    defs[usr] = (src.module, strength)
            elif roles & ROLE_REFERENCE and not roles & ROLE_IMPLICIT:
                line, col = ctypes.c_uint(), ctypes.c_uint()
                lib.indexstore_occurrence_get_line_col(occ, ctypes.byref(line), ctypes.byref(col))
                uses.append((src, int(line.value), usr, lib.indexstore_symbol_get_name(sym).text()))
            return True

        lib.indexstore_record_reader_occurrences_apply_f(reader, None, OccFn(on_occ))
        lib.indexstore_record_reader_dispose(reader)
    lib.indexstore_store_dispose(store)

    refs: List[Ref] = []
    seen: Set[Tuple[str, str]] = set()
    for src, line, usr, name in sorted(uses, key=lambda u: (u[0].rel, u[1])):
        owner = defs.get(usr)
        if owner is None or owner[0] == src.module or (src.rel, usr) in seen:
            continue
        seen.add((src.rel, usr))
        refs.append(Ref(src, line, name or usr, "index-ref", [owner[0]]))
    if not records:
        raise RuntimeError("the index store holds no records for the files under " + project.root)
    return refs


# --------------------------------------------------------------------------
# Graph algorithms
# --------------------------------------------------------------------------

Edge = Tuple[str, str]


def tarjan(nodes: Sequence[str], adj: Dict[str, Set[str]]) -> List[List[str]]:
    """Strongly connected components (iterative Tarjan), each sorted."""
    index: Dict[str, int] = {}
    low: Dict[str, int] = {}
    on_stack: Set[str] = set()
    stack: List[str] = []
    out: List[List[str]] = []
    counter = 0
    for root in nodes:
        if root in index:
            continue
        work = [(root, iter(sorted(adj.get(root, ()))))]
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        while work:
            node, children = work[-1]
            advanced = False
            for child in children:
                if child not in index:
                    index[child] = low[child] = counter
                    counter += 1
                    stack.append(child)
                    on_stack.add(child)
                    work.append((child, iter(sorted(adj.get(child, ())))))
                    advanced = True
                    break
                if child in on_stack:
                    low[node] = min(low[node], index[child])
            if advanced:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index[node]:
                comp = []
                while True:
                    top = stack.pop()
                    on_stack.discard(top)
                    comp.append(top)
                    if top == node:
                        break
                out.append(sorted(comp))
    return out


def adjacency(nodes: Iterable[str], edges: Iterable[Edge]) -> Dict[str, Set[str]]:
    adj: Dict[str, Set[str]] = {n: set() for n in nodes}
    for r, c in edges:
        if r != c:
            adj.setdefault(r, set()).add(c)
            adj.setdefault(c, set())
    return adj


def exact_order(members: List[str], adj: Dict[str, Set[str]], weight: Dict[Edge, int]) -> List[str]:
    """The ordering of one component with the fewest upper-triangular cells
    (ties: the least evidence above the diagonal), by dynamic programming over
    subsets: exact, and instant for the sizes it is used on."""
    n = len(members)
    pos = {m: i for i, m in enumerate(members)}
    out_mask = [0] * n
    for i, m in enumerate(members):
        for c in adj.get(m, ()):
            if c in pos:
                out_mask[i] |= 1 << pos[c]
    full = (1 << n) - 1
    best: List[Optional[Tuple[int, int]]] = [None] * (1 << n)
    parent = [-1] * (1 << n)
    best[0] = (0, 0)
    for s in range(1 << n):
        cur = best[s]
        if cur is None:
            continue
        for v in range(n):
            bit = 1 << v
            if s & bit:
                continue
            later = out_mask[v] & ~(s | bit) & full
            cells = bin(later).count("1")
            w = 0
            if later:
                for j in range(n):
                    if later >> j & 1:
                        w += weight.get((members[v], members[j]), 1)
            cand = (cur[0] + cells, cur[1] + w)
            t = s | bit
            if best[t] is None or cand < best[t]:
                best[t] = cand
                parent[t] = v
    order: List[str] = []
    s = full
    while s:
        v = parent[s]
        order.append(members[v])
        s &= ~(1 << v)
    order.reverse()
    return order


def upper_count(order: List[str], adj: Dict[str, Set[str]]) -> int:
    pos = {m: i for i, m in enumerate(order)}
    return sum(1 for r in order for c in adj.get(r, ()) if c in pos and pos[c] > pos[r])


def greedy_order(members: List[str], adj: Dict[str, Set[str]]) -> List[str]:
    """Eades-Lin-Smyth for a large component, then single-node moves while
    any lowers the number of upper-triangular cells."""
    inside = set(members)
    deps = {m: {c for c in adj.get(m, ()) if c in inside} for m in members}
    users: Dict[str, Set[str]] = {m: set() for m in members}
    for m in members:
        for c in deps[m]:
            users[c].add(m)
    remaining = set(members)
    head: List[str] = []
    tail: List[str] = []
    while remaining:
        changed = True
        while changed:
            changed = False
            for m in sorted(remaining):
                if not (deps[m] & remaining):  # depends on nothing left: goes first
                    head.append(m)
                    remaining.discard(m)
                    changed = True
            for m in sorted(remaining):
                if not (users[m] & remaining):  # nothing left depends on it: goes last
                    tail.insert(0, m)
                    remaining.discard(m)
                    changed = True
        if remaining:
            pick = max(sorted(remaining), key=lambda m: len(users[m] & remaining) - len(deps[m] & remaining))
            head.append(pick)
            remaining.discard(pick)
    order = head + tail
    if len(order) <= 400:
        order = improve_order(order, deps)
    return order


def improve_order(order: List[str], deps: Dict[str, Set[str]]) -> List[str]:
    order = list(order)
    for _ in range(30):
        improved = False
        for v in list(order):
            i = order.index(v)
            best_delta, best_j, delta = 0, i, 0
            for j in range(i - 1, -1, -1):  # v moves before order[j]
                u = order[j]
                delta += (u in deps[v]) - (v in deps[u])
                if delta < best_delta:
                    best_delta, best_j = delta, j
            delta = 0
            for j in range(i + 1, len(order)):  # v moves after order[j]
                u = order[j]
                delta += (v in deps[u]) - (u in deps[v])
                if delta < best_delta:
                    best_delta, best_j = delta, j
            if best_j != i:
                order.pop(i)
                order.insert(best_j, v)
                improved = True
        if not improved:
            break
    return order


class Layout:
    """Components, their layers and the optimal ordering of a graph."""

    def __init__(self, nodes: List[str], adj: Dict[str, Set[str]], weight: Dict[Edge, int], exact_max: int):
        self.sccs = tarjan(nodes, adj)
        self.comp_of = {m: k for k, comp in enumerate(self.sccs) for m in comp}
        comp_deps: Dict[int, Set[int]] = defaultdict(set)
        for r in nodes:
            for c in adj.get(r, ()):
                a, b = self.comp_of[r], self.comp_of[c]
                if a != b:
                    comp_deps[a].add(b)
        # Tarjan emits a component after every component it depends on.
        self.layer_of_comp: Dict[int, int] = {}
        for k in range(len(self.sccs)):
            self.layer_of_comp[k] = 1 + max((self.layer_of_comp[d] for d in comp_deps[k]), default=-1)
        self.methods: Dict[int, str] = {}
        order: List[str] = []
        for k in sorted(range(len(self.sccs)), key=lambda k: (self.layer_of_comp[k], self.sccs[k][0])):
            comp = self.sccs[k]
            if len(comp) == 1:
                order.extend(comp)
            elif len(comp) <= exact_max:
                order.extend(exact_order(comp, adj, weight))
                self.methods[k] = "exact"
            else:
                order.extend(greedy_order(comp, adj))
                self.methods[k] = "greedy"
        self.order = order
        self.pos = {m: i for i, m in enumerate(order)}

    def layer(self, module: str) -> int:
        return self.layer_of_comp[self.comp_of[module]]

    def cyclic(self) -> List[List[str]]:
        return [c for c in self.sccs if len(c) > 1]


def scc_stats(nodes: List[str], edges: Iterable[Edge]) -> Tuple[int, int, int, int]:
    """(nodes in cycles, sum of squared cycle sizes, cycles, largest cycle)."""
    comps = [c for c in tarjan(nodes, adjacency(nodes, edges)) if len(c) > 1]
    return (sum(len(c) for c in comps), sum(len(c) ** 2 for c in comps), len(comps), max((len(c) for c in comps), default=0))


# --------------------------------------------------------------------------
# Analysis
# --------------------------------------------------------------------------


def git_commit(repo: str) -> Optional[str]:
    try:
        out = subprocess.run(["git", "-C", repo, "rev-parse", "--short", "HEAD"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None if out.returncode == 0 else None


def pick_evidence(refs: List[Ref], cap: int) -> List[dict]:
    """Up to `cap` references, one per file first, in file and line order."""
    refs = sorted(refs, key=lambda r: (r.src.rel, r.line, r.symbol))
    chosen: List[Ref] = []
    seen_files: Set[str] = set()
    for r in refs:
        if len(chosen) >= cap:
            break
        if r.src.rel not in seen_files:
            chosen.append(r)
            seen_files.add(r.src.rel)
    for r in refs:
        if len(chosen) >= cap:
            break
        if r not in chosen:
            chosen.append(r)
    chosen.sort(key=lambda r: (r.src.rel, r.line))
    return [{"file": r.src.rel, "line": r.line, "symbol": r.symbol, "kind": r.kind} for r in chosen]


EXTRACTORS = {
    "typescript": extract_typescript,
    "python": extract_python,
    "go": extract_go,
    "rust": extract_rust,
    "swift": extract_swift,
    "csharp": extract_csharp,
    "java": extract_java,
}


def analyze(repo: str, root: Optional[str] = None, depth: int = 1, languages: Optional[Iterable[str]] = None,
            excludes: Sequence[str] = (), index_store: Optional[str] = None,
            max_evidence: int = DEFAULT_MAX_EVIDENCE, exact_max: int = DEFAULT_EXACT_MAX,
            name: Optional[str] = None) -> dict:
    repo = os.path.realpath(repo)
    if not os.path.isdir(repo):
        raise SystemExit("analyze.py: not a folder: " + repo)
    langs: Set[str] = set()
    for item in languages or ["swift", "ts", "py", "go", "rust", "cs", "java"]:
        key = item.strip().lower()
        if key not in LANG_ALIASES:
            raise SystemExit("analyze.py: unknown language: " + item)
        langs |= LANG_ALIASES[key]
    if root:
        root_abs = os.path.realpath(os.path.join(repo, root))
        if not os.path.isdir(root_abs):
            raise SystemExit("analyze.py: --root is not a folder: " + root_abs)
    else:
        root_abs = detect_root(repo, langs)
    depth = max(1, int(depth))

    files: List[SourceFile] = []
    for path, lang in walk_sources(root_abs, langs, excludes):
        rel_root = posix(os.path.relpath(path, root_abs))
        files.append(SourceFile(path, posix(os.path.relpath(path, repo)), lang, module_for(rel_root, depth)))
    project = Project(repo, root_abs, depth, files)

    by_lang: Dict[str, List[SourceFile]] = defaultdict(list)
    for f in files:
        by_lang["typescript" if f.lang == "javascript" else f.lang].append(f)

    refs: List[Ref] = []
    engine: Dict[str, str] = {}
    for lang, group in sorted(by_lang.items()):
        if lang == "swift" and index_store:
            store = find_index_store(repo) if index_store == "auto" else os.path.realpath(os.path.join(repo, index_store))
            if store and os.path.isdir(store):
                try:
                    refs.extend(extract_swift_index(project, group, store))
                    engine["swift"] = "index-store"
                    continue
                except (RuntimeError, OSError, AttributeError) as err:
                    project.warnings.append("Swift index store not used (%s); fell back to declared symbols." % err)
            else:
                project.warnings.append("No Swift index store found (%s); used declared symbols." % index_store)
        refs.extend(EXTRACTORS[lang](project, group))
        engine[lang] = {"swift": "declared-symbols", "csharp": "namespaces+types", "java": "packages+types"}.get(lang, "imports")

    modules = sorted({f.module for f in files})
    edge_refs: Dict[Edge, List[Ref]] = defaultdict(list)
    for ref in refs:
        for target in ref.targets:
            if target != ref.src.module and target in modules:
                edge_refs[(ref.src.module, target)].append(ref)

    weight = {e: len(rs) for e, rs in edge_refs.items()}
    adj = adjacency(modules, edge_refs.keys())
    layout = Layout(modules, adj, weight, exact_max)
    pos = layout.pos

    edges_out = []
    upper_cells = []
    for (r, c), rs in sorted(edge_refs.items(), key=lambda kv: (pos[kv[0][0]], pos[kv[0][1]])):
        kind = "upper" if pos[c] > pos[r] else "lower"
        item = {
            "from": r, "to": c, "kind": kind, "count": len(rs),
            "files": len({x.src.rel for x in rs}),
            "evidence": pick_evidence(rs, max_evidence),
        }
        edges_out.append(item)
        if kind == "upper":
            upper_cells.append(item)

    cyclic = layout.cyclic()
    cyclic_set = {m for comp in cyclic for m in comp}
    fan_in: Dict[str, int] = defaultdict(int)
    for (r, c) in edge_refs:
        fan_in[c] += 1

    module_rows = []
    stats: Dict[str, dict] = {m: {"files": 0, "loc": 0, "languages": set()} for m in modules}
    for f in files:
        s = stats[f.module]
        s["files"] += 1
        s["loc"] += f.loc()
        s["languages"].add(f.lang)
    scc_index = {m: k for k, comp in enumerate(cyclic) for m in comp}
    for m in layout.order:
        s = stats[m]
        fo, fi = len(adj[m]), fan_in[m]
        role = "isolated" if fo == 0 and fi == 0 else "foundation" if fo == 0 else "top" if fi == 0 else "middle"
        module_rows.append({
            "id": m, "files": s["files"], "loc": s["loc"], "languages": sorted(s["languages"]),
            "fan_in": fi, "fan_out": fo, "layer": layout.layer(m),
            "scc": scc_index.get(m), "role": "cyclic" if m in cyclic_set else role,
            "upward": sum(1 for c in adj[m] if pos[c] > pos[m]),
        })

    sccs_out = []
    for k, comp in enumerate(cyclic):
        inside = set(comp)
        internal = [(r, c) for r in comp for c in adj[r] if c in inside]
        method = layout.methods.get(layout.comp_of[comp[0]], "exact")
        sccs_out.append({
            "id": k, "members": sorted(comp, key=lambda m: pos[m]), "size": len(comp),
            "internal_edges": len(internal),
            "upper_cells": sum(1 for r, c in internal if pos[c] > pos[r]),
            "method": method, "layer": layout.layer(comp[0]),
        })
    sccs_out.sort(key=lambda s: (-s["size"], s["members"][0]))
    for k, s in enumerate(sccs_out):
        s["id"] = k
        for m in s["members"]:
            for row in module_rows:
                if row["id"] == m:
                    row["scc"] = k

    n_edges = len(edge_refs)
    if n_edges == 0:
        verdict = "diagonal"
    elif not cyclic:
        verdict = "lower-triangular"
    else:
        verdict = "coupled"

    summary = {
        "verdict": verdict,
        "label": VERDICT_LABELS[verdict],
        "nodes": len(modules),
        "edges": n_edges,
        "references": sum(weight.values()),
        "sccs": len(cyclic),
        "largest_cycle": max((len(c) for c in cyclic), default=0),
        "upper_cells": len(upper_cells),
        "cyclic_nodes": len(cyclic_set),
        "acyclic_nodes": len(modules) - len(cyclic_set),
        "density": round(n_edges / (len(modules) * (len(modules) - 1)), 4) if len(modules) > 1 else 0.0,
    }

    report = {
        "schema": SCHEMA,
        "tool": {"name": "axiomatic", "version": VERSION},
        "generated_at": datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat(),
        "name": name or os.path.basename(repo),
        "repo": repo,
        "commit": git_commit(repo),
        "root": posix(os.path.relpath(root_abs, repo)),
        "depth": depth,
        "engines": engine,
        "languages": {lang: sum(1 for f in files if f.lang == lang) for lang in sorted({f.lang for f in files})},
        "files": len(files),
        "loc": sum(stats[m]["loc"] for m in modules),
        "summary": summary,
        "order": layout.order,
        "modules": module_rows,
        "edges": edges_out,
        "upper_cells": upper_cells,
        "sccs": sccs_out,
        "cuts": cut_analysis(layout.order, edge_refs, exact_max) if cyclic else {"edges": [], "hubs": [], "remaining": 0},
        "diagonal": diagonal_analysis(module_rows, layout, cyclic_set),
        "compare": None,
        "warnings": project.warnings,
    }
    if not files:
        report["warnings"].append("No source files found under %s." % report["root"])
    return report


def cut_analysis(nodes: List[str], edge_refs: Dict[Edge, List[Ref]], exact_max: int) -> dict:
    """Ranks the edges and hubs whose removal shatters the cycles fastest.

    Edge cuts are progressive: each step removes the upper-triangular cell of
    the current optimal ordering that leaves the fewest modules in cycles
    (ties: smaller cycles, then the fewest files to change)."""
    weight = {e: len(rs) for e, rs in edge_refs.items()}
    files_of = {e: len({r.src.rel for r in rs}) for e, rs in edge_refs.items()}
    current = set(edge_refs)
    total = len(nodes)
    base = scc_stats(nodes, current)
    steps = []
    for step in range(1, MAX_CUT_STEPS + 1):
        if scc_stats(nodes, current)[0] == 0:
            break
        adj = adjacency(nodes, current)
        layout = Layout(nodes, adj, weight, exact_max)
        pos = layout.pos
        candidates = sorted((r, c) for (r, c) in current if pos[c] > pos[r])
        if not candidates:
            break
        best_key, best_edge, best_stats = None, None, None
        for e in candidates:
            st = scc_stats(nodes, current - {e})
            key = (st[0], st[1], files_of[e], weight[e], e)
            if best_key is None or key < best_key:
                best_key, best_edge, best_stats = key, e, st
        current.discard(best_edge)
        steps.append({
            "step": step, "from": best_edge[0], "to": best_edge[1],
            "count": weight[best_edge], "files": files_of[best_edge],
            "cyclic_after": best_stats[0], "acyclic_after": total - best_stats[0],
            "sccs_after": best_stats[2], "largest_after": best_stats[3],
        })
    remaining = 0
    if scc_stats(nodes, current)[0]:
        layout = Layout(nodes, adjacency(nodes, current), weight, exact_max)
        remaining = upper_count(layout.order, adjacency(nodes, current))

    # Hubs: what inverting a module's in-cycle dependencies (or its dependents'
    # dependencies on it) would leave.
    hubs = []
    adj = adjacency(nodes, edge_refs)
    comp_of = {}
    for comp in tarjan(nodes, adj):
        if len(comp) > 1:
            for m in comp:
                comp_of[m] = set(comp)
    for m, comp in comp_of.items():
        outgoing = {(m, c) for c in adj[m] if c in comp}
        incoming = {(r, m) for r in comp if m in adj[r]}
        after_out = scc_stats(nodes, set(edge_refs) - outgoing)
        after_in = scc_stats(nodes, set(edge_refs) - incoming)
        if (after_out[0], len(outgoing)) <= (after_in[0], len(incoming)):
            action, edges_, after = "invert-dependencies", outgoing, after_out
        else:
            action, edges_, after = "extract-dependents", incoming, after_in
        hubs.append({
            "module": m, "action": action, "edges": len(edges_),
            "files": sum(files_of[e] for e in edges_),
            "fan_in_cycle": len(incoming), "fan_out_cycle": len(outgoing),
            "cyclic_after": after[0], "acyclic_after": total - after[0], "largest_after": after[3],
        })
    hubs.sort(key=lambda h: (h["cyclic_after"], h["edges"], h["files"], h["module"]))
    return {
        "baseline": {"cyclic": base[0], "acyclic": total - base[0], "sccs": base[2], "largest": base[3]},
        "edges": steps,
        "remaining": remaining,
        "hubs": hubs[:8],
    }


def diagonal_analysis(module_rows: List[dict], layout: Layout, cyclic_set: Set[str]) -> dict:
    layers: Dict[int, List[str]] = defaultdict(list)
    for row in module_rows:
        layers[row["layer"]].append(row["id"])
    layer_rows = []
    for k in sorted(layers):
        members = layers[k]
        coupled = [m for m in members if m in cyclic_set]
        layer_rows.append({
            "layer": k, "members": members,
            "independent": [m for m in members if m not in cyclic_set],
            "coupled": coupled,
        })
    return {
        "isolated": [r["id"] for r in module_rows if r["role"] == "isolated"],
        "hot_swappable": [r["id"] for r in module_rows if r["role"] in ("isolated", "top")],
        "foundations": [r["id"] for r in module_rows if r["role"] == "foundation"],
        "layers": layer_rows,
    }


# --------------------------------------------------------------------------
# Before -> after
# --------------------------------------------------------------------------

COMPARE_KEYS = ("nodes", "edges", "sccs", "largest_cycle", "upper_cells", "cyclic_nodes")


def compare_reports(before: dict, after: dict) -> dict:
    b, a = before.get("summary", {}), after.get("summary", {})
    delta = {k: (a.get(k, 0) or 0) - (b.get(k, 0) or 0) for k in COMPARE_KEYS}
    b_edges = {(e["from"], e["to"]) for e in before.get("edges", [])}
    a_edges = {(e["from"], e["to"]) for e in after.get("edges", [])}
    b_upper = {(e["from"], e["to"]) for e in before.get("upper_cells", [])}
    a_upper = {(e["from"], e["to"]) for e in after.get("upper_cells", [])}
    b_mods = {m["id"] for m in before.get("modules", [])}
    a_mods = {m["id"] for m in after.get("modules", [])}
    rank = {"coupled": 0, "lower-triangular": 1, "diagonal": 2}
    score_b = (rank.get(b.get("verdict"), 0), -(b.get("upper_cells") or 0), -(b.get("cyclic_nodes") or 0))
    score_a = (rank.get(a.get("verdict"), 0), -(a.get("upper_cells") or 0), -(a.get("cyclic_nodes") or 0))
    status = "improved" if score_a > score_b else "regressed" if score_a < score_b else "unchanged"
    pick = lambda s: [list(e) for e in sorted(s)][:200]
    return {
        "before": {k: b.get(k) for k in ("verdict", "label") + COMPARE_KEYS},
        "after": {k: a.get(k) for k in ("verdict", "label") + COMPARE_KEYS},
        "before_commit": before.get("commit"),
        "after_commit": after.get("commit"),
        "before_generated_at": before.get("generated_at"),
        "delta": delta,
        "status": status,
        "modules_added": sorted(a_mods - b_mods),
        "modules_removed": sorted(b_mods - a_mods),
        "edges_added": pick(a_edges - b_edges),
        "edges_removed": pick(b_edges - a_edges),
        "upper_fixed": pick(b_upper - a_upper),
        "upper_new": pick(a_upper - b_upper),
    }


# --------------------------------------------------------------------------
# Markdown
# --------------------------------------------------------------------------


def text_matrix(report: dict, limit: int = 40) -> List[str]:
    order = report["order"][:limit]
    idx = {m: i for i, m in enumerate(order)}
    kinds = {(e["from"], e["to"]): e["kind"] for e in report["edges"]}
    width = len(str(len(order)))
    name_w = min(28, max((len(m) for m in order), default=4))
    lines = [" " * (width + name_w + 2) + " ".join(str(i + 1).rjust(width)[-width:] for i in range(len(order)))]
    for i, r in enumerate(order):
        cells = []
        for j, c in enumerate(order):
            if i == j:
                mark = "■"
            else:
                kind = kinds.get((r, c))
                mark = "x" if kind == "lower" else "⚠" if kind == "upper" else "·"
            cells.append(mark.rjust(width))
        label = r if len(r) <= name_w else r[: name_w - 1] + "…"
        lines.append("%s %s %s" % (str(i + 1).rjust(width), label.ljust(name_w), " ".join(cells)))
    if len(report["order"]) > limit:
        lines.append("… %d more modules (see the JSON or HTML report)" % (len(report["order"]) - limit))
    return lines


def _n(count: int, word: str, many: str = "") -> str:
    return "%s %s" % (format(count, ","), word if count == 1 else (many or word + "s"))


def headline(s: dict) -> str:
    return "%s · %s · %s · largest cycle %d" % (
        _n(s["nodes"], "module"), _n(s["edges"], "edge"), _n(s["sccs"], "SCC"), s["largest_cycle"])


def to_markdown(report: dict) -> str:
    s = report["summary"]
    out = [
        "# Axiomatic Design Matrix: %s" % report["name"],
        "",
        "**%s** (%s) · %s · %s"
        % (s["verdict"].upper(), s["label"], headline(s), _n(s["upper_cells"], "upper-triangular cell")),
        "",
        "Root `%s`, depth %d, %d files, %s LOC%s. Rows depend on columns; dependency-first order."
        % (report["root"], report["depth"], report["files"], format(report["loc"], ","),
           (", commit `%s`" % report["commit"]) if report.get("commit") else ""),
        "",
        "```",
        *text_matrix(report),
        "```",
        "",
        "Legend: ■ diagonal · x lower-triangular (valid) · ⚠ upper-triangular (coupling) · · none",
    ]
    if report["sccs"]:
        out += ["", "## Cycles (strongly connected components)", ""]
        for scc in report["sccs"]:
            out.append("- SCC %d · %s · %s (%s): %s"
                       % (scc["id"] + 1, _n(scc["size"], "module"), _n(scc["upper_cells"], "upper cell"),
                          scc["method"], ", ".join(scc["members"])))
    if report["upper_cells"]:
        out += ["", "## Upper-triangular cells ⚠", ""]
        for cell in report["upper_cells"]:
            out.append("- **%s → %s** · %s in %s" % (cell["from"], cell["to"], _n(cell["count"], "ref"), _n(cell["files"], "file")))
            for ev in cell["evidence"]:
                out.append("  - `%s:%d` %s" % (ev["file"], ev["line"], ev["symbol"]))
    cuts = report.get("cuts") or {}
    if cuts.get("edges"):
        out += ["", "## Refactor cuts (progressive)", ""]
        for step in cuts["edges"]:
            out.append("%d. Cut **%s → %s** (%s, %s) → %s left in cycles"
                       % (step["step"], step["from"], step["to"], _n(step["count"], "ref"), _n(step["files"], "file"),
                          _n(step["cyclic_after"], "module")))
        if cuts.get("remaining"):
            out.append("… %s more to reach zero cycles." % _n(cuts["remaining"], "cut"))
    if cuts.get("hubs"):
        out += ["", "## Hubs", ""]
        for hub in cuts["hubs"][:5]:
            out.append("- **%s**: %s (%s, %s) → %s left in cycles"
                       % (hub["module"], hub["action"].replace("-", " "), _n(hub["edges"], "edge"), _n(hub["files"], "file"),
                          _n(hub["cyclic_after"], "module")))
    d = report["diagonal"]
    out += ["", "## Diagonal / hot-swappable", "",
            "- Isolated (diagonal): %s" % (", ".join(d["isolated"]) or "none"),
            "- Hot-swappable (nothing depends on them): %s" % (", ".join(d["hot_swappable"]) or "none"),
            "- Foundations (depend on nothing): %s" % (", ".join(d["foundations"]) or "none")]
    cmp_ = report.get("compare")
    if cmp_:
        out += ["", "## Before → After (%s)" % cmp_["status"], "", "| Metric | Before | After | Δ |", "| --- | ---: | ---: | ---: |"]
        out.append("| Verdict | %s | %s | |" % (cmp_["before"]["verdict"], cmp_["after"]["verdict"]))
        for k in COMPARE_KEYS:
            out.append("| %s | %s | %s | %+d |" % (k.replace("_", " "), cmp_["before"][k], cmp_["after"][k], cmp_["delta"][k]))
        if cmp_["upper_fixed"]:
            out.append("")
            out.append("Fixed: " + ", ".join("%s → %s" % tuple(e) for e in cmp_["upper_fixed"][:20]))
        if cmp_["upper_new"]:
            out.append("New: " + ", ".join("%s → %s" % tuple(e) for e in cmp_["upper_new"][:20]))
    for warning in report.get("warnings", []):
        out.append("")
        out.append("> ⚠ " + warning)
    return "\n".join(out) + "\n"


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="analyze.py",
        description="MIT Axiomatic Design analyzer: dependency matrix, Tarjan SCCs, minimum feedback arc set ordering.",
    )
    p.add_argument("repo", nargs="?", default=".", help="repository to analyze (read-only; default: .)")
    p.add_argument("--root", help="folder whose subfolders are the modules (default: auto-detect Sources/, src/, packages/, app/, lib/ or the repo)")
    p.add_argument("--depth", type=int, default=1, help="folder levels under the root that make a module (default: 1)")
    p.add_argument("--languages", help="comma-separated: swift,ts,js,py,go,rust,cs,java (default: all)")
    p.add_argument("--exclude", action="append", default=[], help="glob of files to skip (repeatable), e.g. '*.test.ts'")
    p.add_argument("--index-store", help="Swift compiler index store path, or 'auto' to find .build/*/index/store")
    p.add_argument("--max-evidence", type=int, default=DEFAULT_MAX_EVIDENCE, help="file/line references kept per edge (default: 5)")
    p.add_argument("--exact-max", type=int, default=DEFAULT_EXACT_MAX, help="largest SCC ordered exactly (default: 9; greedy above)")
    p.add_argument("--name", help="display name (default: the repo folder's name)")
    p.add_argument("--compare", metavar="BEFORE_JSON", help="an earlier --json report to compute Before -> After deltas against (- reads it from stdin)")
    p.add_argument("--json", action="store_true", help="print the JSON report")
    p.add_argument("--markdown", action="store_true", help="print a compact Markdown report (the default)")
    p.add_argument("--out", help="write the JSON report to this file")
    p.add_argument("--version", action="version", version="axiomatic " + VERSION)
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    report = analyze(
        args.repo, root=args.root, depth=args.depth,
        languages=args.languages.split(",") if args.languages else None,
        excludes=args.exclude, index_store=args.index_store,
        max_evidence=max(0, args.max_evidence), exact_max=max(1, min(args.exact_max, 16)), name=args.name,
    )
    if args.compare == "-":
        report["compare"] = compare_reports(json.load(sys.stdin), report)
    elif args.compare:
        with open(args.compare, "r", encoding="utf-8") as handle:
            report["compare"] = compare_reports(json.load(handle), report)
    text = json.dumps(report, indent=2, ensure_ascii=False)
    if args.out:
        out_dir = os.path.dirname(os.path.abspath(args.out))
        os.makedirs(out_dir, exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as handle:
            handle.write(text + "\n")
    if args.json:
        sys.stdout.write(text + "\n")
    if args.markdown or (not args.json and not args.out):
        sys.stdout.write(to_markdown(report))
    elif args.out and not args.json:
        s = report["summary"]
        sys.stdout.write("%s: %s · %s · %s → %s\n"
                         % (report["name"], s["verdict"].upper(), headline(s), _n(s["upper_cells"], "upper cell"), args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
