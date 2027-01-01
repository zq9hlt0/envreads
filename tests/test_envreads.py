import gc
import os
import tempfile
import sys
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

    def test_pop_and_setdefault_with_a_used_value(self):
        reads = scan_python("m.py", (
            "import os\nfrom os import environ as E\n"
            "a = os.environ.pop('A')\nb = E.pop('B', None)\nc = int(os.environ.pop('C', '2'))\n"
            "d = os.environ.setdefault('D', '1')\nf(E.setdefault('F', value='x'))\n"
            "g = os.environ.pop(name)\n"))
        by = {r.name: r for r in reads}
        self.assertEqual(names(reads), ["?", "A", "B", "C", "D", "F"])
        self.assertEqual([n for n in "ABCDF" if by[n].required], ["A"])
        self.assertEqual([by[n].default for n in "ABCDF"], [None, None, "2", "1", "x"])
        self.assertTrue(by["B"].has_default)
        self.assertFalse(any(r.discarded for r in reads))

    def test_a_discarded_value_keeps_an_entry_but_asks_for_none(self):
        with tempfile.TemporaryDirectory() as root:
            with open(os.path.join(root, "m.py"), "w") as handle:
                handle.write("import os\nos.environ.pop('KEPT')\n"
                             "os.environ.setdefault('ALSO', '1')\nos.environ.pop('GONE', None)\n"
                             "os.environ.pop(name, None)\nx = os.environ.pop('USED')\n")
            with open(os.path.join(root, ".env.example"), "w") as handle:
                handle.write("# KEPT=\nALSO=2\nUSED=\nSTALE=\n")
            report = run(root)
        self.assertEqual([(f.kind, f.name) for f in report.findings],
                         [("unused", "STALE"), ("required-empty", "USED")])
        self.assertEqual([r.name for r in report.reads], ["USED"])
        self.assertEqual(report.dynamic, [])

    def test_expandvars(self):
        src = ('import os.path\nfrom os import path as p\nfrom os.path import expandvars as ev\n'
               'import os.path as q\n'
               'os.path.expandvars("$CACHE_DIR/x"); p.expandvars("${B}_$C")\n'
               'ev(b"$D"); q.expandvars(path="$E/$$F $1 ${G-x} plain")\n'
               'os.environ["H"]\n')
        reads = scan_python("m.py", src)
        self.assertEqual(names(reads), ["B", "C", "CACHE_DIR", "D", "E", "F", "H"])
        self.assertFalse(any(r.required for r in reads if r.name != "H"))

    def test_expandvars_of_a_value_built_at_run_time_is_dynamic(self):
        src = ('import os\nos.path.expandvars(x); os.path.expandvars(f"$A/{x}"); os.path.expandvars("$B" + x)\n'
               'other.expandvars("$C"); expandvars("$D")\n')
        self.assertEqual(names(scan_python("m.py", src)), ["?", "?", "?"])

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

    def test_vite_builtins_are_not_reads(self):
        for source in ("import.meta.env.DEV; import.meta.env['BASE_URL']",
                       "const { MODE, PROD: p, SSR } = import.meta.env",
                       "const env = import.meta.env; env.DEV; env['PROD']; const { MODE } = env"):
            with self.subTest(source=source):
                self.assertEqual(scan_js("a.ts", source), [])

    def test_writes_are_not_reads(self):
        for env in ("process.env", "Bun.env", "import.meta.env"):
            source = ('E.A = "1"; E["B"] = "1"; delete E.C; delete E["D"]\n'
                      'E[k] = v; delete E[k]; E[keys[0]] = "1"; delete (E.F)\n'
                      'E.G! = "1"; E.H /* note */ = "1"\n'
                      'E.I\n  = "1"; delete globalThis.E.J\n'
                      'const env = E; env.K = "1"; delete env.L; env[k] = v\n').replace("E.", env + ".").replace(
                          "E[", env + "[").replace("= E;", "= " + env + ";")
            self.assertEqual(scan_js("a.ts", source), [], env)

    def test_comparisons_and_compound_assignments_are_reads(self):
        source = ('process.env.A == "1"; process.env.B === "1"; process.env.C != "1"\n'
                  'process.env.D ??= "1"; process.env["E"] ||= "1"; process.env.F += ":x"\n'
                  'process.env.G &&= "1"; process.env.H!== "1"; process.env[k] ??= "1"\n'
                  'x = process.env.I; cache.delete(process.env.J); delete cfg[process.env.K]\n'
                  'delete process.env.L.x; process.env.M = process.env.N || "n"\n'
                  'const env = process.env; env.O ??= "1"; env.P === env.Q\n')
        self.assertEqual(names(scan_js("a.ts", source)),
                         ["?", "A", "B", "C", "D", "E", "F", "G", "H", "I", "J", "K", "L", "N", "O", "P", "Q"])

    def test_bun_env(self):
        source = ('Bun.env.A; Bun.env["B"] || "x"\n'
                  'const { C, D = "4" } = Bun.env\n'
                  'const env = Bun.env; env.E\n'
                  'globalThis.Bun?.env.F; Bun.env[name]; Bun.env.MODE\n'
                  '// Bun.env.NO\n'
                  'const s = "Bun.env.NO"; NotBun.env.NO\n')
        found = {(r.name, r.default) for r in scan_js("a.ts", source)}
        self.assertEqual(found, {("A", None), ("B", "x"), ("C", None), ("D", "4"), ("E", None),
                                 ("F", None), ("MODE", None), (None, None)})

    def test_deno_env(self):
        source = ('Deno.env.get("A"); Deno.env.has(\'B\') || "no default"\n'
                  'const c = Deno.env.get(`C`) ?? "3"\n'
                  'const d = Deno.env.get(\n  "D",\n) || "4"\n'
                  'Deno.env.get(name); Deno.env.get(`P_${n}`)\n'
                  '// Deno.env.get("NO")\n'
                  '/* Deno.env.get("NO") */\n'
                  'const s = \'Deno.env.get("NO")\'; const t = `${Deno.env.get("E")}`\n'
                  'Deno.env.set("NO", "1"); Deno.env.delete("NO"); MyDeno.env.get("NO")\n')
        found = [(r.name, r.line, r.default) for r in scan_js("a.ts", source)]
        self.assertEqual(found, [("A", 1, None), ("B", 1, None), ("C", 2, "3"), ("D", 3, "4"),
                                 (None, 6, None), (None, 6, None), ("E", 9, None)])

    def test_same_names_from_process_env_are_reads(self):
        source = ("process.env.MODE; process.env['DEV']\n"
                  "const { PROD } = process.env\n"
                  "const env = process.env; env.BASE_URL\n"
                  "import.meta.env.VITE_MODE\n")
        self.assertEqual(names(scan_js("a.ts", source)),
                         ["BASE_URL", "DEV", "MODE", "PROD", "VITE_MODE"])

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

    def names(self, source):
        return [(r.name, r.line, r.default) for r in scan_js("a.ts", source)]

    def test_reads_through_a_const_alias(self):
        source = ("const env = process.env;\n"
                  "export const url = env.API_URL;\n"
                  "const port = env['PORT'] ?? '3000', x = env?.X, y = env[key];\n"
                  "const { A, B: b = 'two' } = env;\n"
                  "const t = `http://${env.HOST}/`;\n"
                  "spawn(cmd, { env }); log(env, env.Y);\n"
                  "if (env) { env.Z }\n")
        self.assertEqual(sorted(self.names(source), key=str), sorted([
            ("API_URL", 2, None), ("PORT", 3, "3000"), ("X", 3, None), (None, 3, None),
            ("A", 4, None), ("B", 4, "two"), ("HOST", 5, None), ("Y", 6, None),
            ("Z", 7, None)], key=str))

    def test_alias_forms(self):
        for source in ("export const e: NodeJS.ProcessEnv = process.env\ne.A",
                       "const meta = import.meta.env;\nmeta.A",
                       "function f() {\n  const env = process.env || {};\n  return env.A }",
                       "function f() { const env = process.env; env.A }\n"
                       "function g() { const env = process.env }"):
            with self.subTest(source=source):
                self.assertEqual([n for n, _, _ in self.names(source)], ["A"])

    def test_alias_ends_with_its_block(self):
        source = ("function f() {\n  const env = process.env; // }\n  g('}', /}/, `}`)\n"
                  "  return env.A\n}\nfunction h() { return env.B }\n")
        self.assertEqual(self.names(source), [("A", 4, None)])

    def test_alias_is_not_followed_when_the_name_is_bound_again(self):
        for again in ("export default { fetch(req, env) { return env.KV } }",
                      "const f = (env: Env) => env.KV",
                      "const f = env => env.KV",
                      "function f({ env }) { return env.KV }",
                      "const f = ({ env }: Ctx) => env.KV",
                      "function f() { const { env } = ctx; return env.KV }",
                      "function f() { let env = {}; return env.KV }",
                      "try {} catch (env) { env.KV }"):
            with self.subTest(again=again):
                self.assertEqual(self.names("const env = process.env;\n" + again), [])

    def test_not_an_alias(self):
        for source in ("const env = process.env.NODE_ENV;\nenv.length",
                       "let env = process.env;\nenv = other;\nenv.A",
                       "// const env = process.env;\nenv.A",
                       "const s = 'const env = process.env';\nenv.A",
                       "function f() { const env = process.env }\n<p>a // }</p>;\nenv.A",
                       "const env = process.env;\nconfig.env.A; env.toString(); 'env.B'; // env.C"):
            with self.subTest(source=source):
                self.assertEqual([n for n, _, _ in self.names(source) if n != "NODE_ENV"], [])


class CommentsAndStrings(unittest.TestCase):
    def test_js(self):
        src = (
            "f() // process.env.A\n"
            "/* old:\n   process.env.B\n*/\n"
            "const s = 'process.env.C', t = `set process.env.D to ${process.env.E}`\n"
            "g(process.env?.F, process?.env?.['G'], import.meta.env?.H)\n"
            "const u = 'http://x'; h(process.env.I)\n"
        )
        self.assertEqual(names(scan_js("a.ts", src)), list("EFGHI"))

    def test_js_unbalanced_braces_keeps_every_match(self):
        src = "<p>don't {</p>; // process.env.A\n"
        self.assertEqual(names(scan_js("a.tsx", src)), ["A"])

    def test_go(self):
        src = (
            'f() // os.Getenv("A")\n'
            '/* os.Getenv("B")\n os.Getenv("C") */\n'
            's := "os.Getenv(\\"D\\")"\n'
            't := `\nos.Getenv("E")\n`\n'
            "r := '\"'; os.Getenv(\"F\")\n"
            'u := "//"; os.LookupEnv("G")\n'
        )
        self.assertEqual(names(scan_go("a.go", src)), ["F", "G"])


class GoReads(unittest.TestCase):
    def test_forms(self):
        src = 'a := os.Getenv("A")\nb, ok := os.LookupEnv("B")\nc := os.Getenv(k)\n// os.Getenv("Z")\n'
        self.assertEqual(names(scan_go("m.go", src)), ["?", "A", "B"])

    def test_syscall_getenv(self):
        src = ('v, ok := syscall.Getenv("A")\nsyscall.Getenv(k)\n'
               '// syscall.Getenv("NO")\ns := "syscall.Getenv(x)"\nmysyscall.Getenv("NO")\n')
        self.assertEqual([(r.name, r.line) for r in scan_go("m.go", src)], [("A", 1), (None, 2)])

    def test_expand_env(self):
        src = ('os.ExpandEnv("${DATA_DIR}/cache"); os.ExpandEnv("$API_URL")\n'
               'os.ExpandEnv(`$A\n${B}_x`)\n'
               'os.ExpandEnv(\n\t"$C\\n$D-$$E $1F 5$ ${G:-x} ${}",\n)\n'
               'os.ExpandEnv("plain"); os.ExpandEnv(path); os.ExpandEnv("$NO" + x)\n'
               '// os.ExpandEnv("$NO")\n'
               's := `os.ExpandEnv("$NO")`\n')
        found = [(r.name, r.line) for r in scan_go("m.go", src)]
        self.assertEqual(found, [("DATA_DIR", 1), ("API_URL", 1), ("A", 2), ("B", 2),
                                 ("C", 4), ("D", 4), (None, 7), (None, 7)])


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
        root = project({"app.py": "import os\nos.getenv('A')\n", "node_modules/x.js": "process.env.B;\n",
                        ".yarn/releases/yarn.cjs": "process.env.C;\n"})
        self.assertEqual(self.kinds(run(root)), [("undocumented", "A")])
        self.assertEqual(run(root, ignore=["A"]).findings, [])

    def test_source_directory_named_env_is_read(self):
        root = project({"lib/env/values.ts": "process.env.A;\n", "venv/app.py": "import os\nos.getenv('B')\n"})
        self.assertEqual(self.kinds(run(root)), [("undocumented", "A"), ("undocumented", "B")])

    def test_virtualenvs_named_env_are_skipped(self):
        for marker in ("pyvenv.cfg", "conda-meta/history", "bin/activate", "Scripts/activate"):
            for name in ("env", "venv"):
                root = project({name + "/" + marker: "", name + "/lib/x.py": "import os\nos.getenv('A')\n",
                                name + "/.env.example": "B=1\n"})
                self.assertEqual(run(root).findings, [], (name, marker))

    def test_env_can_still_be_excluded_by_name(self):
        root = project({"env/values.ts": "process.env.A;\n"})
        self.assertEqual(run(root, excludes=("env",)).findings, [])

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

    def test_unparenthesized_except_is_parsed(self):
        source = (
            "import os\n"
            "try:\n    pass\n"
            "except ValueError, KeyError:  # a, b:\n    os.getenv('A')\n"
            "try:\n    pass\n"
            "except OSError, \\\n        TypeError:\n    pass\n"
            "text = 'except A, B:'\n"
            "os.getenv('B', 'except A, B:')\n"
        )
        report = run(project({"app.py": source}))
        self.assertEqual(report.skipped, [])
        self.assertEqual(self.kinds(report), [("undocumented", "A"), ("undocumented", "B")])

    @unittest.skipIf(sys.version_info < (3, 11), "except* needs Python 3.11")
    def test_unparenthesized_except_group_is_parsed(self):
        source = "import os\ntry:\n    pass\nexcept* errors.First, pick({1: 2}, 3):\n    os.getenv('A')\n"
        report = run(project({"app.py": source}))
        self.assertEqual((report.skipped, self.kinds(report)), ([], [("undocumented", "A")]))

    def test_other_syntax_errors_after_bare_except_still_skip(self):
        source = "try:\n    pass\nexcept A, B:\n    pass\ndef (:\n"
        self.assertEqual(run(project({"bad.py": source})).skipped, ["bad.py"])

    def test_default_with_empty_example_is_not_mismatch(self):
        root = project({"app.py": "import os\nos.getenv('A', 'x')\n", ".env.example": "A=\n"})
        self.assertEqual(run(root).findings, [])

    def test_quoted_example_value_equal_to_default(self):
        root = project({"app.py": "import os\nos.getenv('A', 'x y')\n", ".env.example": "A=\"x y\"\n"})
        self.assertEqual(run(root).findings, [])


class EmptyValueComment(unittest.TestCase):
    def test_a_comment_after_a_blank_is_not_the_value(self):
        docs = parse_dotenv(".env.example", "A= # note\n# B= # note\nC=#hash\nD=x # note\n")
        self.assertEqual([d.value for d in docs], ["", "", "#hash", "x"])


class DanglingLink(unittest.TestCase):
    def test_a_link_to_a_missing_file_is_skipped(self):
        with tempfile.TemporaryDirectory() as root:
            os.symlink("gone.js", os.path.join(root, "sw.js"))
            self.assertEqual(run(root).files_scanned, 0)


class Cli(unittest.TestCase):
    def test_exit_codes(self):
        root = project({"app.py": "import os\nos.getenv('A')\n"})
        self.assertEqual(main([root]), 1)
        self.assertEqual(main([root, "--no-fail"]), 0)
        self.assertEqual(main([root, "--ignore", "A"]), 0)
        self.assertEqual(main([root, "--only", "unused"]), 0)



class VariantExampleTests(unittest.TestCase):
    def test_variants_document_names_and_nothing_else(self):
        with tempfile.TemporaryDirectory() as root:
            files = {
                "app.py": 'import os\nos.environ["A"]\nos.getenv("B", "x")\nos.getenv("C")\n',
                ".env.example": "A=1\n",
                ".env.example.complete": "B=y\nUNREAD=1\n",
                ".env.testing.example": "A=\n",
                ".env.example.bak": "C=1\n",
            }
            for name, text in files.items():
                with open(os.path.join(root, name), "w") as handle:
                    handle.write(text)
            self.assertEqual([(f.kind, f.name) for f in run(root).findings], [("undocumented", "C")])


class CycleCollectionTests(unittest.TestCase):
    def test_run_leaves_the_collector_as_it_found_it(self):
        with tempfile.TemporaryDirectory() as root:
            run(root)
            self.assertTrue(gc.isenabled())
            gc.disable()
            try:
                run(root)
                self.assertFalse(gc.isenabled())
            finally:
                gc.enable()



class MarkupTextTests(unittest.TestCase):
    def test_page_text_never_hides_a_read(self):
        for source in ("<p>Don't {process.env.A} won't</p>\n",
                       "<a>see http://x.io {process.env.A}</a>\n",
                       "<p>files in src/* here</p>\nconst a = process.env.A;\n/* c */\n"):
            for path in ("a.tsx", "a.jsx", "a.js"):
                self.assertEqual([r.name for r in scan_js(path, source)], ["A"], (path, source))
        self.assertEqual(scan_js("a.ts", "const s = 'process.env.NO'; // process.env.NO\n"), [])


if __name__ == "__main__":
    unittest.main()
