import contextlib
import io
import os
import tempfile
import textwrap
import unittest

from envreads.check import run
from envreads.cli import main
from envreads.write import _encode
from envreads.docs import _unquote

APP = '''\
import os
a = os.environ["DATABASE_URL"]
b = os.getenv("LOG_LEVEL", "info")
c = os.getenv("LOG_LEVEL", "info")
d = os.getenv("WORKERS", 4)
e = os.getenv("OPTIONAL")
f = os.getenv("GREETING", "hello # world")
g = os.getenv("MODE", "a")
h = os.getenv("MODE", "b")
i = os.environ["HOME"]
j = os.getenv("lower_case")
k = os.getenv("BANNER", "two\\nlines")
'''


class Write(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = directory.name
        self.put("app.py", APP)

    def put(self, name, text):
        with open(os.path.join(self.root, name), "wb") as fh:
            fh.write(text.encode())

    def get(self, name):
        with open(os.path.join(self.root, name), "rb") as fh:
            return fh.read().decode()

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main([self.root, *args])
        return code, out.getvalue(), err.getvalue()

    def test_suggest_writes_nothing(self):
        code, out, err = self.cli("--suggest")
        self.assertEqual(code, 0)
        self.assertIn("# required, read at app.py:2\nDATABASE_URL=\n", out)
        self.assertIn("# optional, read at app.py:3 and 1 more\n# LOG_LEVEL=info\n", out)
        self.assertIn("# WORKERS=4\n", out)
        self.assertIn("different defaults: 'a', 'b'\n# MODE=\n", out)
        self.assertIn("cannot be written safely here; see the code\n# BANNER=\n", out)
        self.assertEqual(err, "not added, check by hand: HOME, lower_case\n")
        self.assertEqual(os.listdir(self.root), ["app.py"])

    def test_write_creates_file_and_second_run_adds_nothing(self):
        code, out, _ = self.cli("--write")
        self.assertIn("added 7 variable(s) to .env.example", out)
        self.assertEqual(code, 1)  # DATABASE_URL still needs a value
        kinds = {(f.kind, f.name) for f in run(self.root).findings}
        self.assertEqual(kinds, {("required-empty", "DATABASE_URL"),
                                 ("undocumented", "HOME"), ("undocumented", "lower_case")})
        before = self.get(".env.example")
        self.assertIn("nothing to add", self.cli("--write")[1])
        self.assertEqual(self.get(".env.example"), before)

    def test_existing_lines_and_line_endings_are_kept(self):
        self.put("env.sample", "KEEP=1\r\n# note")
        self.cli("--write")
        text = self.get("env.sample")
        self.assertTrue(text.startswith("KEEP=1\r\n# note\r\n\r\n# "))
        self.assertEqual(text.count("\n"), text.count("\r\n"))
        self.assertFalse(os.path.exists(os.path.join(self.root, ".env.example")))

    def test_refuses_unsafe_targets(self):
        for args in (["--to", ".env"], ["--to", "app.py"]):
            code, _, err = self.cli("--write", *args)
            self.assertEqual(code, 2, args)
            self.assertIn("never written", err)
        self.put(".env", "")
        os.symlink(".env", os.path.join(self.root, ".env.example"))
        self.assertEqual(self.cli("--write")[0], 2)
        self.assertEqual(self.get(".env"), "")

    def test_to_cannot_leave_the_project(self):
        outside = tempfile.TemporaryDirectory()
        self.addCleanup(outside.cleanup)
        os.symlink(outside.name, os.path.join(self.root, "link"))
        up = os.path.join("..", os.path.basename(outside.name), ".env.example")
        for name in (up, os.path.join("link", ".env.example"), os.path.join(outside.name, ".env.example")):
            code, _, err = self.cli("--write", "--to", name)
            self.assertEqual(code, 2, name)
            self.assertIn("outside the project", err)
        self.assertEqual(os.listdir(outside.name), [])
        os.mkdir(os.path.join(self.root, "svc"))
        self.assertEqual(self.cli("--write", "--to", "svc/.env.example")[0], 1)

    def test_file_names_cannot_add_lines(self):
        for name in ("a\nINJECTED=1\n.py", "b\rINJECTED=2.py", "c\u2028INJECTED=3.py"):
            self.put(name, 'import os\nos.getenv("FROM_%s")\n' % name[0].upper())
        self.cli("--write")
        lines = self.get(".env.example").splitlines()
        self.assertFalse([line for line in lines if line.startswith(("INJECTED", ".py"))])
        self.assertIn("# optional, read at a\\nINJECTED=1\\n.py:2", lines)

    def test_several_example_files_need_a_choice(self):
        self.put(".env.example", "")
        self.put(".env.sample", "")
        code, _, err = self.cli("--write")
        self.assertEqual(code, 2)
        self.assertIn("--to", err)
        self.assertEqual(self.cli("--write", "--to", ".env.sample")[0], 1)
        self.assertEqual(self.get(".env.example"), "")

    def test_values_read_back(self):
        for value in ("", "x", " padded ", "a # b", "#x", "$HOME/x", "a=b", "it's", 'say "hi"'):
            self.assertEqual(_unquote(_encode(value)), value, value)

    def test_values_loaders_disagree_on_are_left_empty(self):
        for value in ("${X}", "c:\\dir", "it's $5", 'a\'b"c', "two\nlines", "tab\there"):
            self.assertIsNone(_encode(value), value)


if __name__ == "__main__":
    unittest.main()
