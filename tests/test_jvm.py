import os
import tempfile
import unittest

from envreads.check import run
from envreads.jvm import scan_jvm


def reads(path, source):
    return [(r.name, r.required, r.default) for r in scan_jvm(path, source)]


class JvmReads(unittest.TestCase):
    def test_java(self):
        source = ('System.getenv("A"); System.getenv().get("B"); System.getenv().getOrDefault("C", "c");\n'
                  '// System.getenv("no")\n/* System.getenv("no") */ log("System.getenv(x)"); char q = \'"\';\n'
                  'static final String KEY = "D";\nSystem.getenv(KEY); System.getenv(name); var all = System.getenv();\n')
        self.assertEqual(reads("A.java", source),
                         [("A", False, None), ("B", False, None), ("C", False, "c"), ("D", False, None),
                          (None, False, None)])

    def test_kotlin(self):
        source = ('val a = System.getenv("A") ?: "d"\nval b = System.getenv("B")!!\n'
                  'val c = System.getenv()["C"] ?: error("x")\nval s = "${System.getenv("D")}/x $HOME"\n'
                  '/* /* nested */ System.getenv("no") */\nval f = System.getenv("F") ?: "a" + b\n')
        self.assertEqual(reads("a.kt", source),
                         [("A", False, "d"), ("B", True, None), ("C", True, None), ("D", False, None),
                          ("F", False, None)])

    def test_gradle(self):
        source = ("x = System.env.A ?: '1'\ny = System.env['B']\ne = ''\nz = System.getenv('C')\n"
                  'providers.environmentVariable("D")\ns = "${System.getenv(\'E\')}"\n'
                  "r = x ==~ /it's/\nSystem.getenv('F')\n")
        self.assertEqual([r[0] for r in reads("build.gradle", source)], ["A", "B", "C", "D", "E", "F"])
        self.assertEqual(reads("build.gradle", source)[0], ("A", False, "1"))

    def test_constant_from_another_file(self):
        with tempfile.TemporaryDirectory() as root:
            files = {
                "Names.java": 'class Names { static final String URL = "DB_URL"; }\n',
                "Db.java": "class Db { String u = System.getenv(Names.URL); }\n",
                ".env.example": "DB_URL=\nOLD=1\n",
            }
            for name, text in files.items():
                with open(os.path.join(root, name), "w") as handle:
                    handle.write(text)
            self.assertEqual([(f.kind, f.name) for f in run(root).findings], [("unused", "OLD")])



class StringEdges(unittest.TestCase):
    def test_groovy_dollar_without_braces(self):
        code = 'a = "$System.env.HOME/x"\nb = \'$System.env.NO\'\nc = "\\$System.env.NO"\n'
        self.assertEqual([r.name for r in scan_jvm("build.gradle", code)], ["HOME"])

    def test_escaped_quotes_in_a_java_text_block(self):
        code = 'String t = """\n \\""" System.getenv("NO")\n """; System.getenv("A");'
        self.assertEqual([r.name for r in scan_jvm("A.java", code)], ["A"])


if __name__ == "__main__":
    unittest.main()
