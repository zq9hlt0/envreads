"""Reads made through python-decouple."""
import os
import tempfile
import unittest

from envreads.scan import scan_python, scan_reads


def reads(code):
    return [(r.name, r.required, r.default, r.has_default) for r in scan_python("s.py", code)]


def project(files):
    with tempfile.TemporaryDirectory() as root:
        for name, text in files.items():
            path = os.path.join(root, *name.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as handle:
                handle.write(text)
        return sorted(r.name for r in scan_reads(root)[0])


BASE = 'from decouple import config\nconfig("BASE")\n'


class Decouple(unittest.TestCase):
    def test_ways_of_reaching_config(self):
        for header, call in [('from decouple import config', 'config'), ('from decouple import config as env', 'env'), ('import decouple', 'decouple.config'), ("from decouple import AutoConfig\nconfig = AutoConfig(search_path='.')", 'config'), ("from decouple import Config, RepositoryEnv\nenv = Config(RepositoryEnv('.env'))", 'env'), ('import decouple as d\nconfig = d.AutoConfig()', 'config'), ('from decouple import AutoConfig\nconfig: AutoConfig = AutoConfig()', 'config')]:
            with self.subTest(header=header):
                self.assertEqual(reads(header + "\n" + call + '("KEY")'), [("KEY", True, None, False)])

    def test_defaults_decide_whether_it_is_required(self):
        for arguments, expected in [('"KEY", default="x"', (False, 'x', True)), ('"KEY", "x"', (False, 'x', True)), ('"KEY", default=5432, cast=int', (False, '5432', True)), ('"KEY", default=False, cast=bool', (False, None, True)), ('"KEY", default=None', (False, None, True)), ('"KEY", cast=int', (True, None, False)), ('"KEY", **options', (False, None, False)), ('option="KEY"', (True, None, False)), ('"KEY", default="False", cast=bool', (False, None, True)), ('"KEY", "0", bool', (False, None, True))]:
            with self.subTest(arguments=arguments):
                self.assertEqual(reads("from decouple import config\nconfig(%s)" % arguments),
                                 [("KEY",) + expected])

    def test_a_built_name_is_a_dynamic_read(self):
        self.assertEqual(reads("from decouple import config\nconfig(PREFIX + 'KEY')"),
                         [(None, True, None, False)])

    def test_other_functions_called_config_are_left_alone(self):
        for code in ['config("KEY")', 'from myapp.conf import config\nconfig("KEY")', 'from .decouple import config\nconfig("KEY")', 'from decouple import Csv\nconfig = load()\nconfig("KEY")', 'from decouple import config\nsettings.config("KEY")']:
            with self.subTest(code=code):
                self.assertEqual(reads(code), [])

    def test_config_is_followed_between_files(self):
        for statement in ["from .base import *", "from .base import config",
                          "from app.settings.base import *"]:
            with self.subTest(statement=statement):
                found = project({"app/settings/base.py": BASE,
                                 "app/settings/local.py": statement + '\nconfig("LOCAL")\n'})
                self.assertEqual(found, ["BASE", "LOCAL"])

    def test_config_is_followed_through_a_chain(self):
        found = project({"s/base.py": BASE, "s/shared.py": "from .base import *\n",
                         "s/prod.py": 'from .shared import config as env\nenv("PROD")\n'})
        self.assertEqual(found, ["BASE", "PROD"])

    def test_an_unrelated_config_stays_quiet(self):
        for local in ['from .base import *\ndef config(name):\n    return name\nconfig("NOT")\n', 'from .base import *\nconfig = {}.get\nconfig("NOT")\n', 'from .other import *\nconfig("NOT")\n', 'from somewhere import config\nconfig("NOT")\n', 'from .base import *\nfrom somewhere import config\nconfig("NOT")\n']:
            with self.subTest(local=local):
                found = project({"s/base.py": BASE, "s/other.py": "x = 1\n", "s/local.py": local})
                self.assertEqual(found, ["BASE"])
