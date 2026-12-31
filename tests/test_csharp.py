import os
import tempfile
import time
import unittest

from envreads.check import run
from envreads.csharp import scan_csharp
from envreads.scan import scan_reads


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

    def test_expand_names_in_a_literal(self):
        source = ('Environment.ExpandEnvironmentVariables("%DATA_DIR%/x");\n'
                  'System.Environment.ExpandEnvironmentVariables(@"%APPDATA%\\%ProgramFiles(x86)%");\n'
                  'Environment.ExpandEnvironmentVariables("\\t%A%%B% 50% or 60%");\n'
                  'Environment.ExpandEnvironmentVariables("no names");\n'
                  '// Environment.ExpandEnvironmentVariables("%NO%")\n'
                  'var s = "Environment.ExpandEnvironmentVariables(\'%NO%\')";\n')
        self.assertEqual(names(source), ["DATA_DIR", "APPDATA", "ProgramFiles(x86)", "A", "B"])

    def test_expand_of_anything_else_is_dynamic(self):
        for argument in ("path", '$"%A%/{x}"', '"%A%" + x'):
            self.assertEqual(names("Environment.ExpandEnvironmentVariables(%s);" % argument), [None], argument)

    def test_indexed_map(self):
        source = ('var a = Environment.GetEnvironmentVariables()["API_URL"];\n'
                  'var b = Environment.GetEnvironmentVariables(EnvironmentVariableTarget.User) [ @"B" ];\n'
                  'var c = Environment.GetEnvironmentVariables()["C"] as string ?? "x";\n'
                  'var d = Environment.GetEnvironmentVariables()["D"] ?? throw new Exception();\n'
                  'var e = Environment.GetEnvironmentVariables()[key];\n'
                  'foreach (var v in Environment.GetEnvironmentVariables()) { }\n')
        self.assertEqual(reads(source), [("API_URL", False, None), ("B", False, None), ("C", False, "x"),
                                         ("D", True, None), (None, False, None)])

    def test_new_forms_with_using_static(self):
        calls = 'ExpandEnvironmentVariables("%A%");\nvar b = GetEnvironmentVariables()["B"];\n'
        self.assertEqual(names("using static System.Environment;\n" + calls), ["A", "B"])
        self.assertEqual(names(calls), [])
        own = ('string ExpandEnvironmentVariables(string s) => s;\n'
               'IDictionary<string, string> GetEnvironmentVariables() => map;\n')
        self.assertEqual([r.name for r in scan_csharp("A.cs", own + calls, everywhere=True)], [])
        one = 'string ExpandEnvironmentVariables(string s) => s;\n'
        self.assertEqual([r.name for r in scan_csharp("A.cs", one + calls, everywhere=True)], ["B"])

    def scan(self, files):
        with tempfile.TemporaryDirectory() as root:
            for name, data in files.items():
                path = os.path.join(root, name)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "wb") as handle:
                    handle.write(data if isinstance(data, bytes) else data.encode())
            skipped = []
            reads, count = scan_reads(root, skipped=skipped)
            return [r.name for r in reads], count, skipped

    def test_project_file_static_using(self):
        code = 'var a = GetEnvironmentVariable("API_URL");\n'
        item = '<Using Include="System.Environment" Static="true" />'
        sdk = '<Project Sdk="Microsoft.NET.Sdk"><ItemGroup>%s</ItemGroup></Project>\n'
        for name, data in (
            ("App.csproj", sdk % item),
            ("App.CSPROJ", sdk % item),
            ("Directory.Build.props", sdk % item),
            ("App.csproj", (sdk % item).encode("utf-16")),
            ("App.csproj", sdk % ('<Using Include="System.Math;global::System.Environment">'
                                  '<Static>True</Static></Using>')),
            ("App.csproj", '<Project xmlns="http://schemas.microsoft.com/developer/msbuild/2003">'
                           '<ItemGroup>%s</ItemGroup></Project>' % item),
        ):
            self.assertEqual(self.scan({name: data, "A.cs": code}), (["API_URL"], 1, []), data)

    def test_project_files_that_import_nothing(self):
        code = 'var a = GetEnvironmentVariable("API_URL");\n'
        for item in ('<Using Include="System.Environment" />',
                     '<Using Include="System.Environment" Static="false" />',
                     '<Using Include="System.EnvironmentVariableTarget" Static="true" />',
                     '<!-- <Using Include="System.Environment" Static="true" /> -->',
                     '<Using Remove="System.Environment" />'):
            files = {"App.csproj": "<Project><ItemGroup>%s</ItemGroup></Project>" % item, "A.cs": code}
            self.assertEqual(self.scan(files), ([], 1, []), item)

    def test_project_import_keeps_own_method_and_excludes(self):
        project = '<Project><ItemGroup><Using Include="System.Environment" Static="true" /></ItemGroup></Project>'
        own = 'string GetEnvironmentVariable(string n) => n;\nGetEnvironmentVariable("NO");\n'
        self.assertEqual(self.scan({"App.csproj": project, "Own.cs": own}), ([], 1, []))
        self.assertEqual(self.scan({"node_modules/x/App.csproj": project,
                                    "A.cs": 'GetEnvironmentVariable("NO");\n'}), ([], 1, []))

    def test_unreadable_project_file_is_reported(self):
        broken = '<Project><ItemGroup><Using Include="System.Environment" Static="true">'
        self.assertEqual(self.scan({"App.csproj": broken}), ([], 0, ["App.csproj"]))
        self.assertEqual(self.scan({"App.csproj": "<Project>"}), ([], 0, []))
        self.assertEqual(self.scan({"App.csproj": '<?xml version="1.0" encoding="bogus"?><Project/>'}), ([], 0, []))

    def test_long_unclosed_input_is_quick(self):
        for piece in ('Environment.GetEnvironmentVariable(', '$"{', '"', '/*', '{', '@"', '$$"""{{', '$', '@$',
                      'Environment.ExpandEnvironmentVariables(@"', 'Environment.ExpandEnvironmentVariables("\\',
                      'Environment.GetEnvironmentVariables()[', 'IDictionary<'):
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
