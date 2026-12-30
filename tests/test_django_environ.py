"""Reads made through a django-environ Env object."""
import unittest

from envreads.scan import scan_python
from tests.test_decouple import project


def reads(code, header="import environ\nenv = environ.Env()\n"):
    return [(r.name, r.required, r.default, r.has_default) for r in scan_python("s.py", header + code)]


class DjangoEnviron(unittest.TestCase):
    def test_ways_of_making_an_env(self):
        for header in ["import environ\nenv = environ.Env()\n",
                       "from environ import Env\nenv = Env()\n",
                       "from environ import FileAwareEnv as F\nenv = F()\n",
                       "import environ as e\nenv: e.Env = e.Env()\n"]:
            with self.subTest(header=header):
                self.assertEqual(reads('env("KEY")', header), [("KEY", True, None, False)])

    def test_defaults_sit_where_the_method_puts_them(self):
        for code, expected in [
                ('env("KEY", default="x")', (False, "x", True)),
                ('env("KEY", str)', (True, None, False)),
                ('env("KEY", str, "x")', (False, "x", True)),
                ('env.str("KEY", "x")', (False, "x", True)),
                ('env.str("KEY", multiline=True)', (True, None, False)),
                ('env.int("KEY", 5)', (False, "5", True)),
                ('env.list("KEY", str)', (True, None, False)),
                ('env.list("KEY", default=[])', (False, None, True)),
                ('env.bool("KEY", "False")', (False, None, True)),
                ('env("KEY", bool, "0")', (False, None, True)),
                ('env("KEY", default=None)', (False, None, True)),
                ('env("KEY", **extra)', (False, None, False))]:
            with self.subTest(code=code):
                self.assertEqual(reads(code), [("KEY",) + expected])

    def test_url_methods_have_a_fixed_name(self):
        for code, name in [("env.db()", "DATABASE_URL"), ("env.db_url()", "DATABASE_URL"), ("env.channels()", "CHANNELS_URL"),
                           ("env.cache()", "CACHE_URL"), ("env.email_url()", "EMAIL_URL"),
                           ('env.db("OTHER_URL")', "OTHER_URL")]:
            with self.subTest(code=code):
                self.assertEqual(reads(code), [(name, True, None, False)])

    def test_the_constructor_declares_defaults(self):
        header = ('import environ\nenv = environ.Env(DEBUG=(bool, False), PORT=(int, 80), '
                  'KEY=str)\n')
        self.assertEqual(reads('env("DEBUG")\nenv("PORT")\nenv("KEY")', header),
                         [("DEBUG", False, None, True), ("PORT", False, "80", True),
                          ("KEY", True, None, False)])

    def test_a_prefix_makes_names_dynamic(self):
        self.assertEqual(reads('env.prefix = "APP_"\nenv("KEY")'), [(None, True, None, False)])

    def test_other_objects_called_env_are_left_alone(self):
        for code in ['env("KEY")', 'from environs import Env\nenv = Env()\nenv("KEY")\nenv.str("KEY")',
                     'env = Environment()\nenv("KEY")', 'import environ\nenviron.Path("/")']:
            with self.subTest(code=code):
                self.assertEqual(reads(code, ""), [])

    def test_env_is_followed_between_files(self):
        base = ('import environ\nenv = environ.Env(SHARED=(str, "d"))\nenv("BASE")\n')
        for statement in ["from .base import env", "from .base import *"]:
            with self.subTest(statement=statement):
                found = project({"s/base.py": base,
                                 "s/prod.py": statement + '\nenv.db()\nenv("PROD")\n'})
                self.assertEqual(found, ["BASE", "DATABASE_URL", "PROD"])

    def test_an_env_defined_locally_hides_the_imported_one(self):
        base = 'import environ\nenv = environ.Env()\n'
        found = project({"s/base.py": base,
                         "s/local.py": 'from .base import *\nenv = make()\nenv("NOT")\n'})
        self.assertEqual(found, [])
