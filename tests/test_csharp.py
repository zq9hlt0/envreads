import os
import tempfile
import time
import unittest

from envreads.check import run
from envreads.csharp import scan_csharp


def reads(source):
    return [(r.name, r.required, r.default) for r in scan_csharp("A.cs", source)]


def names(source):
    return [r.name for r in scan_csharp("A.cs", source)]


class CSharpReads(unittest.TestCase):
    def test_calls_defaults_and_constants(self):
        source = ('Environment.GetEnvironmentVariable("A"); System.Environment.GetEnvironmentVariable(@"B");\n'
                  'var c = Environment.GetEnvironmentVariable("C") ?? "c";\n'
                  'var d = Environment.GetEnvironmentVariable("D") ?? throw new Exception();\n'
                  'var e = Environment.GetEnvironmentVariable("E") ?? "a" + b;\n'
                  'private const string Key = "F";\nEnvironment.GetEnvironmentVariable(Key, target);\n'
                  'Environment.GetEnvironmentVariable(name); other.Environment.GetEnvironmentVariable("no");\n')
        self.assertEqual(reads(source), [("A", False, None), ("B", False, None), ("C", False, "c"),
                                         ("D", True, None), ("E", False, None), ("F", False, None),
                                         (None, False, None)])

    def test_nameof(self):
        source = ('public static readonly string A_B = nameof(A_B);\n'
                  'Environment.GetEnvironmentVariable(A_B); Environment.GetEnvironmentVariable(nameof(Keys.C));\n')
        self.assertEqual(names(source), ["A_B", "C"])

    def test_comments_and_every_kind_of_string(self):
        no = 'Environment.GetEnvironmentVariable("NO")'
        quiet = ['// %s\n' % no, '/* %s */' % no, 'var s = "Environment.GetEnvironmentVariable(x)";',
                 'var s = @"a "" %s "" b";' % no, 'var s = """\n %s "" \n""";' % no,
                 'var s = $"{{%s}}";' % no.replace('"', '\\"'), 'var s = $$"""{ Environment }""";']
        for source in quiet:
            self.assertEqual(names(source + ' Environment.GetEnvironmentVariable("A");'), ["A"], source)
        holes = ['$"{%s}/x"', '$@"c:\\{%s}"', '@$"{%s}"', '$"""{%s}"""', '$$"""{ {{%s}} }"""',
                 '$"{(x ? %s : "}")}"']
        for hole in holes:
            source = "var s = " + hole % no.replace("NO", "H") + '; Environment.GetEnvironmentVariable("A"); "' \
                     'Environment.GetEnvironmentVariable(y)";'
            self.assertEqual(names(source), ["H", "A"], hole)
        chars = 'var q = \'"\'; var e = ""; var v = @""; var w = @""""; Environment.GetEnvironmentVariable("A");'
        self.assertEqual(names(chars), ["A"])

    def test_using_static(self):
        source = ('using static System.Environment;\nGetEnvironmentVariable("A");\n'
                  'static string GetEnvironmentVariable(string n) => n;\n')
        self.assertEqual(names(source), ["A"])
        self.assertEqual(names('GetEnvironmentVariable("A");'), [])

    def test_global_using_static_covers_other_files(self):
        with tempfile.TemporaryDirectory() as root:
            files = {"Usings.cs": "global using static System.Environment;\n",
                     "A.cs": 'var a = GetEnvironmentVariable("A");\n',
                     "Own.cs": 'string GetEnvironmentVariable(string n) => n;\nGetEnvironmentVariable("NO");\n'}
            for name, text in files.items():
                with open(os.path.join(root, name), "w") as handle:
                    handle.write(text)
            self.assertEqual([r.name for r in run(root).reads], ["A"])

    def test_long_unclosed_input_is_quick(self):
        for piece in ('Environment.GetEnvironmentVariable(', '$"{', '"', '/*', '{', '@"', '$$"""{{', '$', '@$'):
            start = time.perf_counter()
            scan_csharp("A.cs", "GetEnvironmentVariable" + piece * 30000)
            self.assertLess(time.perf_counter() - start, 5, piece)

    def test_project(self):
        with tempfile.TemporaryDirectory() as root:
            files = {"Names.cs": 'class Names { public const string Url = "DB_URL"; }\n',
                     "Db.cs": "var u = Environment.GetEnvironmentVariable(Names.Url);\n",
                     ".env.example": "DB_URL=\nOLD=1\n"}
            for name, text in files.items():
                with open(os.path.join(root, name), "w") as handle:
                    handle.write(text)
            self.assertEqual([(f.kind, f.name) for f in run(root).findings], [("unused", "OLD")])



class SharedNames(unittest.TestCase):
    def test_a_variable_is_not_another_files_local_constant(self):
        shared = {"name": "OTHER", "HomeVar": "HOME_DIR"}
        code = ("Environment.GetEnvironmentVariable(name);\n"
                "Environment.GetEnvironmentVariable(Names.HomeVar);\n")
        self.assertEqual([r.name for r in scan_csharp("a.cs", code, shared)], [None, "HOME_DIR"])


if __name__ == "__main__":
    unittest.main()
