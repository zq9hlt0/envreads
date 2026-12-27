import os
import tempfile
import textwrap
import unittest

from envreads.check import run
from envreads.compose import interpolations, is_compose_file, scan_compose


def reads(text):
    return scan_compose("compose.yml", textwrap.dedent(text))


def names(text):
    return [r.name for r in reads(text)]


class Interpolation(unittest.TestCase):
    def one(self, text):
        (name, required, default, has_default, _), = interpolations(text)
        return name, required, default, has_default

    def test_forms(self):
        for text in ("$A", "${A}", "${A?msg}", "${A:?set A first}"):
            self.assertEqual(self.one(text), ("A", True, None, False), text)
        self.assertEqual(self.one("${A:-x y}"), ("A", False, "x y", True))
        self.assertEqual(self.one("${A-}"), ("A", False, "", True))
        self.assertEqual(self.one("${A:+--flag}"), ("A", False, None, False))
        self.assertEqual(self.one("${A+--flag}"), ("A", False, None, False))

    def test_not_substitutions(self):
        for text in ("$$A", "$${A}", "$1", "cost $", "${A/x/y}", "${}", "${A"):
            self.assertEqual(interpolations(text), [], text)

    def test_nested_values_are_optional(self):
        found = interpolations("${A:-${B:-${C}}}/${D}")
        self.assertEqual([(n, r) for n, r, *_ in found], [("A", False), ("B", False), ("C", False), ("D", True)])
        self.assertIsNone(found[0][2])  # a default built from variables is not a literal


class ComposeFiles(unittest.TestCase):
    def test_file_names(self):
        for name in ("compose.yaml", "docker-compose.yml", "docker-compose.prod.yaml", "compose.override.yml"):
            self.assertTrue(is_compose_file(name), name)
        for name in ("decompose.yml", "composer.yaml", "values.yaml", "compose.py"):
            self.assertFalse(is_compose_file(name), name)

    def test_comments_and_quotes(self):
        self.assertEqual(names("""\
            # ${NO1}
            a: x  # ${NO2}
            b: "# ${YES1}"
            c: 'it''s # ${YES2}'
            d: it's fine  # ${NO3}
            e: x#${YES3}
            f: ["sh", "-c", "echo # ${YES4}"]
            """), ["YES1", "YES2", "YES3", "YES4"])

    def test_block_scalar_keeps_hash_and_ends_at_dedent(self):
        found = reads("""\
            command: |
              # ${IN_BLOCK}

              run $OTHER
            image: x  # ${NO}
            """)
        self.assertEqual([(r.name, r.line) for r in found], [("IN_BLOCK", 2), ("OTHER", 4)])

    def test_substitution_split_over_lines(self):
        found = reads("""\
            url: "${URL:\\
              -http://${HOST:-localhost}>
              /x}"
            folded: >
              ${A:-
              ${B}}
            open: ${NEVER_CLOSED
            after: ${C}
            """)
        self.assertEqual([(r.name, r.line, r.has_default) for r in found],
                         [("URL", 1, True), ("HOST", 2, True), ("A", 5, True), ("B", 6, False), ("C", 8, False)])

    def test_bare_names_are_passed_through(self):
        self.assertEqual(names("""\
            services:
              a:
                environment:
                  - TOKEN
                  - SET=1
                  - HOME
                build:
                  args:
                  - "VERSION"
              b:
                environment:
                  KEY:
                  OTHER: value
                ports:
                  - HTTP
            """), ["TOKEN", "VERSION", "KEY"])

    def test_host_variables_are_left_out(self):
        self.assertEqual(names("v: ${HOME}/data:$PWD\n"), [])


class EndToEnd(unittest.TestCase):
    def check(self, **files):
        with tempfile.TemporaryDirectory() as root:
            for name, text in files.items():
                with open(os.path.join(root, name.replace("__", ".")), "w") as fh:
                    fh.write(textwrap.dedent(text))
            return run(root).findings

    def test_kinds(self):
        found = self.check(**{
            "compose__yaml": """\
                services:
                  a:
                    image: app:${TAG:-latest}
                    environment:
                      SECRET: ${SECRET:?}
                      NEW: ${NEW}
                """,
            "__env__example": "TAG=v4\nSECRET=\nOLD=1\nCOMPOSE_PROJECT_NAME=x\n",
        })
        self.assertEqual([(f.kind, f.name) for f in found], [
            ("undocumented", "NEW"), ("unused", "OLD"),
            ("required-empty", "SECRET"), ("default-mismatch", "TAG")])

    def test_compose_settings_still_unused_without_compose_file(self):
        found = self.check(**{"__env__example": "COMPOSE_FILE=x\n"})
        self.assertEqual([f.name for f in found], ["COMPOSE_FILE"])

    def test_repeats_are_counted_once(self):
        found = self.check(**{
            "compose__yaml": "a: ${K}\n" * 12,
            "__env__example": "# K=1\n",
        })
        self.assertEqual(len(found), 1)
        self.assertIn("compose.yaml:1,", found[0].detail)
        self.assertTrue(found[0].detail.endswith("(and 11 more reads)"))

    def test_different_defaults_stay_separate(self):
        found = self.check(**{
            "compose__yaml": "a: ${K:-1}\nb: ${K:-2}\nc: ${K:-1}\n",
            "__env__example": "K=3\n",
        })
        self.assertEqual(len(found), 2)


if __name__ == "__main__":
    unittest.main()
