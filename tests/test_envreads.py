import os
import tempfile
import unittest

from envreads.check import run
from envreads.cli import main
from envreads.scan import scan_go, scan_js, scan_python
from envreads.docs import parse_dotenv, parse_markdown


def names(reads):
    return sorted((r.name or "?") for r in reads)


class PythonReads(unittest.TestCase):
    def test_forms(self):
        src = (
            "import os\nfrom os import environ as E, getenv as g\n"
            "a = os.environ['A']\nb = os.environ.get('B')\nc = os.getenv('C', 'x')\n"
            "d = E['D']\ne = g('E')\nf = 'F' in os.environ\n"
        )
        reads = scan_python("m.py", src)
        self.assertEqual(names(reads), list("ABCDEF"))
        by = {r.name: r for r in reads}
        self.assertTrue(by["A"].required)
        self.assertTrue(by["D"].required)
        self.assertFalse(by["B"].required)
        self.assertEqual(by["C"].default, "x")
        self.assertTrue(by["C"].has_default)

    def test_default_keyword_and_non_literal(self):
        reads = scan_python("m.py", "import os\nos.getenv('A', default='1')\nos.getenv(n)\nos.environ.get(n, 'z')\n")
        self.assertEqual(reads[0].default, "1")
        self.assertEqual([r.name for r in reads[1:]], [None, None])

    def test_other_objects_ignored(self):
        reads = scan_python("m.py", "import os\nclass C:\n    environ = {}\nC.environ['X']\nconfig.get('Y')\nos.path.join('a')\n")
        self.assertEqual(reads, [])

    def test_assignment_and_delete_are_not_reads(self):
        reads = scan_python("m.py", "import os\nos.environ['A'] = '1'\ndel os.environ['B']\n")
        self.assertEqual(reads, [])

    def test_none_default_is_has_default_without_text(self):
        r = scan_python("m.py", "import os\nos.getenv('A', None)\n")[0]
        self.assertTrue(r.has_default)
        self.assertIsNone(r.default)

    def test_unimported_os_name_ignored(self):
        self.assertEqual(scan_python("m.py", "os.environ['A']\n"), [])


class JsReads(unittest.TestCase):
    def test_forms(self):
        src = (
            "const a = process.env.A;\nconst b = process.env['B'] || 'x';\n"
            "const c = import.meta.env.C ?? \"y\";\nconst d = process.env[name];\n"
            "const e = process.env[`P_${n}`];\n// process.env.IGNORED\n"
        )
        reads = scan_js("a.ts", src)
        self.assertEqual(names(reads), ["?", "?", "A", "B", "C"])
        by = {r.name: r for r in reads if r.name}
        self.assertEqual(by["B"].default, "x")
        self.assertEqual(by["C"].default, "y")
        self.assertFalse(by["A"].has_default)

    def test_prefix_not_matched(self):
        self.assertEqual(scan_js("a.js", "const a = process.environment.A;\n"), [])

    def read(self, source):
        return [(r.name, r.line, r.default) for r in scan_js("a.ts", source)]

    def test_destructuring(self):
        self.assertEqual(
            self.read('const { API_KEY, PORT = "3000" } = process.env;\n'),
            [("API_KEY", 1, None), ("PORT", 1, "3000")])
        self.assertEqual(
            self.read("export let {\n  A: a, // one, {\n  /* B, */\n  C: c = 'x,}',\n"
                      "  'D': d,\n  E = `y`,\n} = import.meta.env\n"),
            [("A", 2, None), ("C", 4, "x,}"), ("D", 5, None), ("E", 6, "y")])

    def test_destructuring_other_forms(self):
        for source in ("const { A }: { A: string } = process.env;",
                       "var {A}: NodeJS.ProcessEnv=process.env",
                       "({ A } = process.env);",
                       "function f(x, { A } = process.env) {}",
                       "const { A } = process.env as Env;",
                       "const { A } = process.env || {};",
                       "const { A }: Record<string, string> = process.env;",
                       "const { A }: Partial<Record<K, () => void>> = process.env;"):
            with self.subTest(source=source):
                self.assertEqual(self.read(source), [("A", 1, None)])

    def test_destructuring_defaults_that_are_not_one_string(self):
        self.assertEqual(
            self.read("const { A = 3000, B = f({ x: 1 }, 2), C = 'a' + b, D = `p${q}` } = process.env"),
            [("A", 1, None), ("B", 1, None), ("C", 1, None), ("D", 1, None)])

    def test_destructuring_rest_and_computed_keys_are_dynamic(self):
        self.assertEqual(self.read("const { A, [key]: b, ...rest } = process.env"),
                         [("A", 1, None), (None, 1, None), (None, 1, None)])

    def test_destructuring_something_else_is_not_a_read(self):
        for source in ("const { A } = config;",
                       "const { A } = process.environment;",
                       "// const { A } = process.env;",
                       " * const { A } = process.env;",
                       "const o = { A: 1 }, env = process.env;",
                       "const { A } = x, env = process.env;",
                       "function f({ A }: Props, env = process.env) {}",
                       "(o: { b: string }, { A }: P, env: NodeJS.ProcessEnv = process.env) => 1",
                       "if (x == process.env) {}"):
            with self.subTest(source=source):
                self.assertEqual(self.read(source), [])
        self.assertEqual(self.read("const { length } = process.env.A;"), [("A", 1, None)])
        self.assertEqual(self.read("const { length } = process.env['A'];"), [("A", 1, None)])


class GoReads(unittest.TestCase):
    def test_forms(self):
        src = 'a := os.Getenv("A")\nb, ok := os.LookupEnv("B")\nc := os.Getenv(k)\n// os.Getenv("Z")\n'
        self.assertEqual(names(scan_go("m.go", src)), ["?", "A", "B"])


class DocParsing(unittest.TestCase):
    def test_dotenv(self):
        text = "# comment text\nA=1\n# B=2\nexport C='x y'\nD=\n# note=prose\nE=v # why\n"
        docs = {d.name: d for d in parse_dotenv(".env.example", text)}
        self.assertEqual(sorted(docs), ["A", "B", "C", "D", "E"])
        self.assertTrue(docs["B"].commented)
        self.assertEqual(docs["C"].value, "x y")
        self.assertEqual(docs["D"].value, "")
        self.assertEqual(docs["E"].value, "v")

    def test_markdown(self):
        docs = parse_markdown("README.md", "Set `API_URL` and `MODE=fast`.\n\n    TOKEN=abc\nNot `lower` or `AB`.\n")
        self.assertEqual(sorted(d.name for d in docs), ["API_URL", "MODE", "TOKEN"])
        self.assertEqual({d.name: d.value for d in docs}["MODE"], "fast")


def project(files):
    tmp = tempfile.mkdtemp()
    for rel, text in files.items():
        path = os.path.join(tmp, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(text)
    return tmp


class Checks(unittest.TestCase):
    def kinds(self, report):
        return sorted((f.kind, f.name) for f in report.findings)

    def test_clean_project(self):
        root = project({"app.py": "import os\nos.environ['A']\n", ".env.example": "A=1\n"})
        self.assertEqual(run(root).findings, [])

    def test_all_kinds(self):
        root = project({
            "app.py": "import os\nos.environ['REQ']\nos.environ['EMP']\nos.getenv('PORT', '8000')\nos.getenv('NEW')\n",
            ".env.example": "# REQ=1\nEMP=\nPORT=3000\nSTALE=1\n",
        })
        self.assertEqual(self.kinds(run(root)), sorted([
            ("undocumented", "NEW"),
            ("unused", "STALE"),
            ("required-commented", "REQ"),
            ("required-empty", "EMP"),
            ("default-mismatch", "PORT"),
        ]))

    def test_markdown_documents_but_is_not_checked_for_unused(self):
        root = project({"app.js": "const a = process.env.APIKEY;\n", "README.md": "Use `APIKEY` and `UNRELATED_CONST`.\n"})
        self.assertEqual(run(root).findings, [])

    def test_unused_when_doc_only_in_dotenv(self):
        root = project({"app.go": 'package m\nvar _ = os.Getenv("A")\n', ".env.sample": "A=1\nB=2\n"})
        self.assertEqual(self.kinds(run(root)), [("unused", "B")])

    def test_ignore_and_excluded_dirs(self):
        root = project({"app.py": "import os\nos.getenv('A')\n", "node_modules/x.js": "process.env.B;\n"})
        self.assertEqual(self.kinds(run(root)), [("undocumented", "A")])
        self.assertEqual(run(root, ignore=["A"]).findings, [])

    def test_dynamic_reads_counted(self):
        root = project({"app.py": "import os\nos.getenv(name)\n"})
        r = run(root)
        self.assertEqual(len(r.dynamic), 1)
        self.assertEqual(r.findings, [])

    def test_syntax_error_is_reported_not_fatal(self):
        root = project({"bad.py": "def (:\n", "ok.py": "import os\nos.getenv('A')\n"})
        r = run(root)
        self.assertEqual(r.skipped, ["bad.py"])
        self.assertEqual(self.kinds(r), [("undocumented", "A")])

    def test_default_with_empty_example_is_not_mismatch(self):
        root = project({"app.py": "import os\nos.getenv('A', 'x')\n", ".env.example": "A=\n"})
        self.assertEqual(run(root).findings, [])

    def test_quoted_example_value_equal_to_default(self):
        root = project({"app.py": "import os\nos.getenv('A', 'x y')\n", ".env.example": "A=\"x y\"\n"})
        self.assertEqual(run(root).findings, [])


class Cli(unittest.TestCase):
    def test_exit_codes(self):
        root = project({"app.py": "import os\nos.getenv('A')\n"})
        self.assertEqual(main([root]), 1)
        self.assertEqual(main([root, "--no-fail"]), 0)
        self.assertEqual(main([root, "--ignore", "A"]), 0)
        self.assertEqual(main([root, "--only", "unused"]), 0)


if __name__ == "__main__":
    unittest.main()
