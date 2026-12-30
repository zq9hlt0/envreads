"""Reads made through an environs Env object."""
import unittest

from envreads.scan import scan_python
from tests.test_decouple import project


def reads(code, header="from environs import Env\nenv = Env()\n"):
    return [(r.name, r.required, r.default, r.has_default) for r in scan_python("s.py", header + code)]


def names(code, header="from environs import Env\nenv = Env()\n"):
    return [row[0] for row in reads(code, header)]


class Environs(unittest.TestCase):
    def test_ways_of_making_an_env(self):
        for header in ["from environs import Env\nenv = Env()\n",
                       "import environs\nenv = environs.Env()\n",
                       "from environs import env\n",
                       "from environs import FileAwareEnv\nenv = FileAwareEnv()\n",
                       "from environ import Env\nfrom environs import Env\nenv = Env()\n"]:
            with self.subTest(header=header):
                self.assertEqual(reads('env("KEY")', header), [("KEY", True, None, False)])

    def test_the_default_is_always_second(self):
        for code, expected in [
                ('env("KEY", "x")', (False, "x", True)),
                ('env.str("KEY", default="x")', (False, "x", True)),
                ('env.int("KEY", 5)', (False, "5", True)),
                ('env.list("KEY", ["a"], str)', (False, None, True)),
                ('env.list("KEY", subcast=str)', (True, None, False)),
                ('env.str("KEY", validate=check)', (True, None, False)),
                ('env.bool("KEY", "false")', (False, None, True)),
                ('env.dj_db_url("KEY")', (True, None, False)),
                ('env.log_level("KEY", "INFO")', (False, "INFO", True)),
                ('env.str("KEY", None)', (False, None, True)),
                ('env.str("KEY", **extra)', (False, None, False)),
                ('env.str(name="KEY")', (True, None, False))]:
            with self.subTest(code=code):
                self.assertEqual(reads(code), [("KEY",) + expected])

    def test_prefixes_are_applied(self):
        code = ('with env.prefixed("DB_"):\n    env("HOST")\n    with env.prefixed("RO_"):\n'
                '        env("USER")\n    env("PORT")\nenv("AFTER")\n')
        self.assertEqual(names(code), ["DB_HOST", "DB_RO_USER", "DB_PORT", "AFTER"])
        header = 'from environs import Env\nenv = Env(prefix="APP_")\n'
        self.assertEqual(names('with env.prefixed("DB_"):\n    env("HOST")\n', header), ["APP_DB_HOST"])

    def test_the_as_name_reads_with_the_prefix(self):
        code = 'with env.prefixed("B_") as sub:\n    sub("X")\n    env("Y")\n'
        self.assertEqual(names(code), ["B_X", "B_Y"])
        self.assertEqual(names(code + 'sub("NOT")\n'), ["B_X", "B_Y"])
        kept = 'sub = Env(prefix="S_")\nwith env.prefixed("B_") as sub:\n    sub("X")\nsub("Z")\n'
        self.assertEqual(names(kept), ["B_X", "S_Z"])

    def test_an_unknown_prefix_makes_the_name_dynamic(self):
        self.assertEqual(names('with env.prefixed(which):\n    env("HOST")\nenv("AFTER")\n'),
                         [None, "AFTER"])
        self.assertEqual(names('env("KEY")', "from environs import Env\nenv = Env(prefix=which)\n"),
                         [None])

    def test_a_prefix_belongs_to_its_own_env(self):
        code = 'other = Env()\nwith env.prefixed("DB_"):\n    other("KEY")\n'
        self.assertEqual(names(code), ["KEY"])

    def test_calls_that_read_nothing_are_left_alone(self):
        for code in ["env.read_env()", "env.seal()", 'env.custom("KEY")', "env.dump()",
                     'env.add_parser("x", parse)']:
            with self.subTest(code=code):
                self.assertEqual(reads(code), [])

    def test_env_is_followed_between_files(self):
        base = 'from environs import Env\nenv = Env(prefix="A_")\nenv("BASE")\n'
        for statement in ["from .base import env", "from .base import *"]:
            with self.subTest(statement=statement):
                found = project({"s/base.py": base, "s/prod.py": statement + '\nenv("PROD")\n'})
                self.assertEqual(found, ["A_BASE", "A_PROD"])
