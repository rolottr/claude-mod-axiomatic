"""Tests for skills/axiomatic-design/scripts/{analyze,render_html}.py.

Run from the repository root:  python3 -m unittest discover -s tests
"""

import contextlib
import io
import itertools
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "axiomatic-design", "scripts")
sys.path.insert(0, SCRIPTS)

import analyze  # noqa: E402
import render_html  # noqa: E402


class Fixture:
    """A throwaway repository written from a {path: text} map."""

    def __init__(self, files):
        self.dir = tempfile.mkdtemp(prefix="axiomatic-test-")
        for rel, text in files.items():
            path = os.path.join(self.dir, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(text)

    def analyze(self, **kwargs):
        return analyze.analyze(self.dir, **kwargs)

    def cleanup(self):
        shutil.rmtree(self.dir, ignore_errors=True)


def edges_of(report):
    return {(e["from"], e["to"]): e for e in report["edges"]}


class Base(unittest.TestCase):
    def repo(self, files):
        fx = Fixture(files)
        self.addCleanup(fx.cleanup)
        return fx


# --------------------------------------------------------------------------
# Swift
# --------------------------------------------------------------------------

SWIFT_DIAGONAL = {
    "Sources/Alpha/A.swift": "struct AlphaThing {}\n",
    "Sources/Beta/B.swift": "enum BetaKind { case one }\n",
    "Sources/Gamma/G.swift": "protocol GammaService {}\n",
}

SWIFT_LOWER = {
    "Package.swift": "// swift-tools-version:5.7\n",
    "Sources/Core/Model.swift": "public struct Model { let id: Int }\npublic protocol Store {}\n",
    "Sources/Feature/View.swift": "import Core\nstruct FeatureView { var m: Model }\n",
    "Sources/App/App.swift": "import Feature\nstruct App { let v = FeatureView(); let s: Store? = nil }\n",
}

SWIFT_CYCLIC = {
    "Sources/Core/Model.swift": "public struct Model {}\n",
    "Sources/Core/Glue.swift": "// FeatureView in a comment does not count\nfunc glue() { _ = FeatureView() }\nlet text = \"Shell in a string does not count\"\n",
    "Sources/Feature/View.swift": "struct FeatureView { var m: Model? ; var s: Shell? }\n",
    "Sources/Shell/Shell.swift": "class Shell { let m = Model() }\n",
    "Sources/App/App.swift": "struct App { let v = FeatureView() }\n",
}


class SwiftTests(Base):
    def test_diagonal(self):
        r = self.repo(SWIFT_DIAGONAL).analyze()
        self.assertEqual(r["root"], "Sources")
        self.assertEqual(r["summary"]["verdict"], "diagonal")
        self.assertEqual(r["summary"]["edges"], 0)
        self.assertEqual(sorted(r["diagonal"]["isolated"]), ["Alpha", "Beta", "Gamma"])

    def test_lower_triangular(self):
        r = self.repo(SWIFT_LOWER).analyze()
        s = r["summary"]
        self.assertEqual(s["verdict"], "lower-triangular")
        self.assertEqual((s["sccs"], s["upper_cells"]), (0, 0))
        self.assertEqual(r["order"], ["Core", "Feature", "App"])
        e = edges_of(r)
        self.assertIn(("Feature", "Core"), e)
        self.assertIn(("App", "Feature"), e)
        self.assertIn(("App", "Core"), e)
        self.assertTrue(all(x["kind"] == "lower" for x in r["edges"]))
        symbols = {ev["symbol"] for ev in e[("Feature", "Core")]["evidence"]}
        self.assertIn("Model", symbols)
        self.assertIn("import Core", symbols)
        self.assertEqual(r["diagonal"]["foundations"], ["Core"])
        self.assertEqual(r["diagonal"]["hot_swappable"], ["App"])

    def test_cyclic_scc_with_evidence_and_cuts(self):
        r = self.repo(SWIFT_CYCLIC).analyze()
        s = r["summary"]
        self.assertEqual(s["verdict"], "coupled")
        self.assertEqual(s["sccs"], 1)
        self.assertEqual(s["largest_cycle"], 3)
        self.assertEqual(sorted(r["sccs"][0]["members"]), ["Core", "Feature", "Shell"])
        self.assertEqual(s["upper_cells"], 1)
        cell = r["upper_cells"][0]
        self.assertEqual((cell["from"], cell["to"]), ("Core", "Feature"))
        ev = cell["evidence"][0]
        self.assertEqual((ev["file"], ev["line"], ev["symbol"]), ("Sources/Core/Glue.swift", 2, "FeatureView"))
        # Strings and comments are not references.
        self.assertNotIn(("Core", "Shell"), edges_of(r))
        # One cut frees every module.
        step = r["cuts"]["edges"][0]
        self.assertEqual((step["from"], step["to"], step["cyclic_after"]), ("Core", "Feature", 0))
        self.assertEqual(r["cuts"]["remaining"], 0)
        self.assertTrue(r["cuts"]["hubs"])
        self.assertEqual(r["diagonal"]["hot_swappable"], ["App"])


# --------------------------------------------------------------------------
# TypeScript / JavaScript
# --------------------------------------------------------------------------

TS_REPO = {
    "tsconfig.json": '{\n  // comments and trailing commas are fine\n  "compilerOptions": { "baseUrl": ".", "paths": { "@/*": ["src/*"] }, },\n}\n',
    "src/ui/index.ts": "import { api } from '../api'\nimport type { Model } from '@/model/types'\nexport const ui = 1\n",
    "src/api/index.ts": "export * from '../model/types.js'\nimport {\n  helper,\n} from '../util/helper'\nexport const api = 2\n",
    "src/model/types.ts": "// import { ui } from '../ui'\nexport type Model = { id: number }\nconst back = require('../ui')\n",
    "src/util/helper.js": "import React from 'react'\nexport const helper = () => import('../model/types')\n",
}


class TypeScriptTests(Base):
    def test_imports_aliases_and_cycle(self):
        r = self.repo(TS_REPO).analyze()
        e = edges_of(r)
        self.assertEqual(r["root"], "src")
        self.assertIn(("ui", "api"), e)
        self.assertIn(("ui", "model"), e)  # tsconfig path alias
        self.assertIn(("api", "model"), e)  # export * from '...js' -> .ts
        self.assertIn(("api", "util"), e)  # multi-line import
        self.assertIn(("model", "ui"), e)  # require()
        self.assertIn(("util", "model"), e)  # dynamic import()
        self.assertEqual(len(r["sccs"]), 1)
        self.assertEqual(sorted(r["sccs"][0]["members"]), ["api", "model", "ui", "util"])
        model_ui = e[("model", "ui")]
        self.assertEqual(model_ui["kind"], "upper")
        self.assertEqual(model_ui["evidence"][0]["line"], 3)  # the commented import is ignored
        self.assertEqual(model_ui["evidence"][0]["kind"], "require")

    def test_external_packages_are_ignored(self):
        r = self.repo({"src/a/x.ts": "import React from 'react'\nimport fs from 'node:fs'\n"}).analyze()
        self.assertEqual(r["summary"]["verdict"], "diagonal")


# --------------------------------------------------------------------------
# Python, Go, Rust, C#, Java
# --------------------------------------------------------------------------


class OtherLanguageTests(Base):
    def test_python_absolute_and_relative_imports(self):
        r = self.repo({
            "pkg/__init__.py": "",
            "pkg/core/__init__.py": "from .util import helper\n",
            "pkg/core/util.py": "def helper():\n    return 1\n",
            "pkg/api/__init__.py": "from pkg.core import util\nfrom ..db import models\n",
            "pkg/db/models.py": "import pkg.api\n",
            "pkg/broken/bad.py": "from pkg.core import util\nmatch = [\n",  # falls back to regex
        }).analyze(root="pkg")
        e = edges_of(r)
        self.assertIn(("api", "core"), e)
        self.assertIn(("api", "db"), e)
        self.assertIn(("db", "api"), e)
        self.assertIn(("broken", "core"), e)
        self.assertEqual(sorted(r["sccs"][0]["members"]), ["api", "db"])

    def test_go_module_imports(self):
        r = self.repo({
            "go.mod": "module example.com/svc\n\ngo 1.21\n",
            "internal/store/store.go": 'package store\n\nimport (\n\t"fmt"\n\th "example.com/svc/internal/http"\n)\n',
            "internal/http/http.go": 'package http\n\nimport "example.com/svc/internal/store"\n',
        }).analyze(root="internal")
        self.assertEqual(r["summary"]["verdict"], "coupled")
        self.assertEqual(sorted(r["sccs"][0]["members"]), ["http", "store"])

    def test_rust_use_mod_and_lifetimes(self):
        r = self.repo({
            "Cargo.toml": '[package]\nname = "my-crate"\nversion = "0.1.0"\n',
            "src/lib.rs": "mod net;\nmod db;\npub use crate::db::Pool;\n",
            "src/net/mod.rs": "use crate::{db::Pool, util as u};\nfn f<'a>(x: &'a str) -> char { 'x' }\n",
            "src/db.rs": "use super::net::Client;\npub struct Pool;\n",
            "src/util.rs": "pub fn u() {}\n",
        }).analyze()
        e = edges_of(r)
        self.assertIn(("net", "db"), e)
        self.assertIn(("net", "util"), e)
        self.assertIn(("db", "net"), e)
        self.assertIn(("lib", "net"), e)  # mod net;
        self.assertEqual(sorted(r["sccs"][0]["members"]), ["db", "net"])

    def test_csharp_namespaces_and_visibility(self):
        r = self.repo({
            "Core/Thing.cs": "namespace Shop.Core { public class Thing { } }\n",
            "Web/Ctl.cs": "using Shop.Core;\nnamespace Shop.Web;\npublic class Ctl { Thing t; }\n",
            "Data/Repo.cs": "namespace Shop.Core.Data;\npublic class Repo { Ctl c; Thing t; }\n",
        }).analyze()
        e = edges_of(r)
        self.assertIn(("Web", "Core"), e)
        self.assertIn(("Data", "Core"), e)
        self.assertNotIn(("Data", "Web"), e)  # Shop.Web is not in scope for Shop.Core.Data
        self.assertEqual(r["summary"]["verdict"], "lower-triangular")

    def test_java_imports_fqn_and_same_package(self):
        base = "src/main/java/com/acme/shop/"
        r = self.repo({
            "build.gradle": "plugins { id 'java' }\n",
            base + "App.java": "package com.acme.shop;\nimport com.acme.shop.web.*;\npublic class App { OrderController c; }\n",
            base + "domain/Order.java": "package com.acme.shop.domain;\npublic record Order(String id) {\n  public enum Status { NEW }\n}\n",
            base + "domain/Pricing.java": "package com.acme.shop.domain;\nclass Pricing { Order o; }\n",
            base + "adapter/OrderEntity.java": (
                "package com.acme.shop.adapter;\n"
                "import com.acme.shop.domain.Order.Status;\n"
                "import static com.acme.shop.web.Paths.ORDERS;\n"
                "// com.acme.shop.config.Settings in a comment does not count\n"
                "class OrderEntity { String s = \"com.acme.shop.config.Settings\"; String t = \"\"\"\n Settings\n\"\"\"; }\n"
            ),
            base + "web/OrderController.java": "package com.acme.shop.web;\nclass OrderController { com.acme.shop.adapter.OrderEntity e; }\n",
            base + "web/Paths.java": "package com.acme.shop.web;\npublic final class Paths { public static final String ORDERS = \"/orders\"; }\n",
            base + "config/Settings.java": "package com.acme.shop.config;\npublic class Settings {}\n",
            "src/test/java/com/acme/shop/web/OrderControllerTest.java": "package com.acme.shop.web;\nimport com.acme.shop.config.Settings;\nclass OrderControllerTest {}\n",
        }).analyze()
        self.assertTrue(r["root"].endswith("src/main/java/com/acme/shop"))
        e = edges_of(r)
        self.assertIn(("adapter", "domain"), e)  # nested type import
        self.assertIn(("adapter", "web"), e)  # static import
        self.assertIn(("web", "adapter"), e)  # fully qualified name
        self.assertIn(("App", "web"), e)  # on-demand import
        self.assertNotIn(("adapter", "config"), e)  # comment, string and text block
        self.assertNotIn(("web", "config"), e)  # src/test is not scanned
        self.assertEqual(sorted(r["sccs"][0]["members"]), ["adapter", "web"])
        self.assertEqual(r["engines"]["java"], "packages+types")

    def test_java_same_package_names_need_no_import(self):
        r = self.repo({
            "a/One.java": "package p;\npublic class One {}\n",
            "b/Two.java": "package p;\nclass Two { One one; }\n",
            "c/Three.java": "package q;\nclass Three { One one; }\n",
        }).analyze(languages=["java"])
        e = edges_of(r)
        self.assertIn(("b", "a"), e)
        self.assertNotIn(("c", "a"), e)  # One is not visible from package q


# --------------------------------------------------------------------------
# Math
# --------------------------------------------------------------------------


class MathTests(unittest.TestCase):
    def test_tarjan(self):
        adj = {"a": {"b"}, "b": {"c"}, "c": {"a"}, "d": {"a"}, "e": set()}
        comps = analyze.tarjan(sorted(adj), adj)
        self.assertIn(["a", "b", "c"], comps)
        self.assertIn(["d"], comps)
        self.assertIn(["e"], comps)

    def test_exact_order_matches_brute_force(self):
        nodes = ["a", "b", "c", "d", "e", "f"]
        pairs = [("a", "b"), ("b", "c"), ("c", "a"), ("c", "d"), ("d", "e"), ("e", "c"), ("f", "a"), ("b", "f"), ("e", "f")]
        adj = analyze.adjacency(nodes, pairs)
        best = min(analyze.upper_count(list(p), adj) for p in itertools.permutations(nodes))
        order = analyze.exact_order(nodes, adj, {})
        self.assertEqual(analyze.upper_count(order, adj), best)

    def test_greedy_order_is_a_permutation_and_reasonable(self):
        nodes = ["n%02d" % i for i in range(14)]
        pairs = [(nodes[i], nodes[(i + 1) % 14]) for i in range(14)] + [(nodes[i], nodes[i - 3]) for i in range(3, 14)]
        adj = analyze.adjacency(nodes, pairs)
        order = analyze.greedy_order(nodes, adj)
        self.assertEqual(sorted(order), nodes)
        exact = analyze.upper_count(analyze.exact_order(nodes, adj, {}), adj)  # 4: optimal
        self.assertLessEqual(analyze.upper_count(order, adj), exact + 1)

    def test_large_scc_uses_greedy(self):
        files = {}
        for i in range(12):
            nxt = (i + 1) % 12
            files["Sources/M%02d/F.swift" % i] = "struct T%02d { var n: T%02d? }\n" % (i, nxt)
        fx = Fixture(files)
        try:
            r = fx.analyze()
        finally:
            fx.cleanup()
        self.assertEqual(r["sccs"][0]["size"], 12)
        self.assertEqual(r["sccs"][0]["method"], "greedy")
        self.assertEqual(r["summary"]["upper_cells"], 1)


# --------------------------------------------------------------------------
# CLI and compare
# --------------------------------------------------------------------------


class CliTests(Base):
    def run_cli(self, argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = analyze.main(argv)
        self.assertEqual(code, 0)
        return out.getvalue()

    def test_json_markdown_and_compare(self):
        fx = self.repo(SWIFT_CYCLIC)
        before = os.path.join(fx.dir, "before.json")
        line = self.run_cli([fx.dir, "--out", before])
        # The one-line summary counts in the singular when it should.
        self.assertIn("1 SCC · largest cycle 3 · 1 upper cell →", line)
        report = json.loads(self.run_cli([fx.dir, "--json"]))
        self.assertEqual(report["schema"], "axiomatic-design/1")
        md = self.run_cli([fx.dir, "--markdown"])
        self.assertIn("**COUPLED**", md)
        self.assertIn("Sources/Core/Glue.swift:2", md)
        # Break the cycle, then compare.
        with open(os.path.join(fx.dir, "Sources/Core/Glue.swift"), "w") as handle:
            handle.write("func glue() {}\n")
        after = json.loads(self.run_cli([fx.dir, "--json", "--compare", before]))
        c = after["compare"]
        self.assertEqual(c["status"], "improved")
        self.assertEqual((c["before"]["verdict"], c["after"]["verdict"]), ("coupled", "lower-triangular"))
        self.assertEqual(c["delta"]["upper_cells"], -1)
        self.assertEqual(c["upper_fixed"], [["Core", "Feature"]])
        self.assertEqual(c["upper_new"], [])
        # The baseline can come on stdin, as the mod's Re-scan sends it.
        with open(before, "r", encoding="utf-8") as handle, mock.patch("sys.stdin", io.StringIO(handle.read())):
            piped = json.loads(self.run_cli([fx.dir, "--json", "--compare", "-"]))
        self.assertEqual(piped["compare"]["upper_fixed"], [["Core", "Feature"]])

    def test_max_evidence_and_depth(self):
        fx = self.repo({
            "src/a/one/x.ts": "import '../../b/y'\nimport '../two/z'\n",
            "src/a/two/z.ts": "export {}\n",
            "src/b/y.ts": "export {}\n",
        })
        r = analyze.analyze(fx.dir, depth=2, max_evidence=0)
        self.assertEqual(sorted(r["order"]), ["a/one", "a/two", "b/y"])
        self.assertTrue(all(e["evidence"] == [] for e in r["edges"]))

    def test_vendor_and_build_folders_are_ignored(self):
        r = self.repo({
            "src/a/x.ts": "export {}\n",
            "src/node_modules/pkg/index.ts": "export {}\n",
            "src/dist/out.js": "export {}\n",
            "src/.build/gen.swift": "struct X {}\n",
        }).analyze()
        self.assertEqual(r["order"], ["a"])


# --------------------------------------------------------------------------
# HTML
# --------------------------------------------------------------------------


class RenderTests(Base):
    def setUp(self):
        fx = self.repo(SWIFT_CYCLIC)
        self.report = fx.analyze()
        self.dir = fx.dir

    def test_self_contained_page(self):
        page = render_html.render(self.report)
        size = len(page.encode("utf-8"))
        self.assertLess(size, 512 * 1024)
        self.assertTrue(page.startswith("<!DOCTYPE html>"))
        self.assertNotRegex(page, r"""(src|href)\s*=\s*["']https?:""")
        self.assertNotIn("@import", page)
        self.assertNotIn("fetch(", page)
        self.assertNotIn("100vh", page)
        for tab in ("Design Matrix", "Cycles & Refactor Cuts", "Diagonal / Hot-Swappable"):
            self.assertIn(tab, page)
        data = json.loads(re.search(r'<script type="application/json" id="ax-data">(.*?)</script>', page, re.S).group(1).replace("<\\/", "</"))
        self.assertEqual(data["summary"]["verdict"], "coupled")
        self.assertIsNone(data["compare"])

    def test_orca_tokens_with_fallbacks_never_redefined(self):
        page = render_html.render(self.report)
        for token in ("--background", "--foreground", "--card", "--muted", "--muted-foreground", "--border",
                      "--secondary", "--secondary-foreground", "--accent", "--accent-foreground", "--primary",
                      "--primary-foreground", "--destructive", "--destructive-foreground", "--radius",
                      "--font-sans", "--font-mono", "--chart-1", "--chart-2", "--chart-3"):
            self.assertRegex(page, r"var\(%s\s*," % re.escape(token), token)
        style = re.search(r"<style>(.*?)</style>", page, re.S).group(1)
        self.assertNotRegex(style, r"(^|[;{\s])--(background|foreground|card|muted|border|primary|secondary|accent|destructive|radius|chart-\d)\s*:")
        self.assertIn('data-ax-theme="light"', page)
        self.assertIn("theme-toggle", page)

    def test_scorecard_with_before(self):
        before = dict(self.report)
        after = json.loads(json.dumps(self.report))
        after["summary"] = dict(after["summary"], verdict="lower-triangular", sccs=0, upper_cells=0, largest_cycle=0, cyclic_nodes=0)
        after["upper_cells"] = []
        page = render_html.render(after, before)
        self.assertIn("Before → After Scorecard", page)
        self.assertIn('"status":"improved"', page)

    def test_large_matrix_stays_under_512kb(self):
        report = json.loads(json.dumps(self.report))
        report["edges"] = report["edges"] * 1
        big = [{"file": "Sources/%s/%s.swift" % ("x" * 40, i), "line": i, "symbol": "Symbol%d" % i, "kind": "type-ref"} for i in range(400)]
        for e in report["edges"]:
            e["evidence"] = big
        report["edges"] = [dict(e, **{"from": "%s%d" % (e["from"], k)}) for e in report["edges"] for k in range(12)]
        page = render_html.render(report)
        self.assertLess(len(page.encode("utf-8")), 512 * 1024)
        self.assertIn("Evidence", page)

    def test_orca_scratch_writes_there_and_prints_directive(self):
        scratch = tempfile.mkdtemp(prefix="orca-scratch-")
        self.addCleanup(shutil.rmtree, scratch, True)
        src = os.path.join(scratch, "report.json")
        with open(src, "w") as handle:
            json.dump(self.report, handle)
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"ORCA_CHAT_SCRATCH_DIR": scratch}), contextlib.redirect_stdout(out):
            render_html.main([src, "--orca-scratch", "--name", "My Repo!", "--json-result"])
        result = json.loads(out.getvalue())
        self.assertTrue(result["orca"])
        self.assertEqual(os.path.dirname(result["path"]), scratch)
        self.assertRegex(result["file"], r"^my-repo-axiomatic-\d{8}-[0-9a-f]{4}\.html$")
        self.assertEqual(result["directive"], '::orca-visual{file="%s" title="%s · Axiomatic Design Matrix"}' % (result["file"], self.report["name"]))
        self.assertTrue(os.path.isfile(result["path"]))

    def test_orca_scratch_falls_back_outside_orca(self):
        tmp = tempfile.mkdtemp(prefix="axiomatic-fallback-")
        self.addCleanup(shutil.rmtree, tmp, True)
        src = os.path.join(tmp, "report.json")
        with open(src, "w") as handle:
            json.dump(self.report, handle)
        env = {k: v for k, v in os.environ.items() if k != "ORCA_CHAT_SCRATCH_DIR"}
        out = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(render_html, "FALLBACK_DIR", tmp), contextlib.redirect_stdout(out):
            render_html.main([src, "--orca-scratch", "--json-result"])
        result = json.loads(out.getvalue())
        self.assertFalse(result["orca"])
        self.assertIsNone(result["directive"])
        self.assertEqual(os.path.dirname(result["path"]), tmp)

    def test_out_and_analyze_in_one_step(self):
        out_path = os.path.join(self.dir, "page.html")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            render_html.main(["--analyze", self.dir, "--out", out_path])
        self.assertIn(out_path, out.getvalue())
        with open(out_path, encoding="utf-8") as handle:
            self.assertIn("MIT Axiomatic Design", handle.read())


if __name__ == "__main__":
    unittest.main()
