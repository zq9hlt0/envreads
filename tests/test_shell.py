import os
import tempfile
import textwrap
import unittest
from pathlib import Path

from envreads.check import run
from envreads.shell import has_shell_shebang, scan_shell


def reads(text):
    return scan_shell('entrypoint.sh', textwrap.dedent(text))


class ShellTests(unittest.TestCase):
    def test_required_or_default(self):
        actual = [(r.name, r.line, r.required, r.accepts_empty, r.default, r.has_default)
                  for r in reads('''\
                    #!/bin/sh
                    : "${DATABASE_URL:?set a database URL}"
                    : "${PROJECT_TOKEN?set a token}"
                    exec app --port="${PORT:-8000}" --mode=${MODE-local} ${EMPTY-}
                    ''')]
        self.assertEqual(actual, [
            ('DATABASE_URL', 2, True, False, None, False),
            ('PROJECT_TOKEN', 3, True, True, None, False),
            ('PORT', 4, False, False, '8000', True),
            ('MODE', 4, False, False, 'local', True),
            ('EMPTY', 4, False, False, '', True),
        ])

    def test_comments_quotes_and_supported_forms(self):
        self.assertEqual([r.name for r in reads(r'''\
            # ${COMMENT:?}
            echo '${LITERAL:?}' \${ESCAPED:?} "\${ESCAPED2:?}" $'\'${ANSI:?}'
            echo "it's ${YES1:?}" x#${YES2:-} # ${COMMENT2:?}
            echo ${{not_shell}} $NO ${NO2} ${NO3%pattern} ${NO4:+other} "$${NO5:-}"
            echo "$$${YES3:-}"
            '''.lstrip('\\\n'))], ['YES1', 'YES2', 'YES3'])

    def test_here_documents_and_strings(self):
        source = (
            "cat <<-'RAW' 3<<\\LITERAL 4<<EXPAND\n"
            "\t\"${NO1:?}\n\tRAW\n"
            "${NO2:?}\nLITERAL\n"
            "'${YES1:-8080}' \\${NO3:?}\nEXPAND\n"
            'cat <<< "${YES2-plain}"\n'
        )
        self.assertEqual([(r.name, r.line, r.default) for r in reads(source)],
                         [('YES1', 6, '8080'), ('YES2', 8, 'plain')])

    def test_assignments(self):
        actual = reads('''\
            FIRST=1; if true; then SECOND=${SECOND:-1}; fi
            local THIRD='a b'; export FOURTH="x"
            for FIFTH in *; do echo "${FIFTH:?}"; done
            read -r SIXTH
            : "${SEVENTH:=value}"
            export ONLY_EXPORT
            echo ARG=1 "FICTITIOUS=2" "${FIRST:?}${SECOND:?}${THIRD:?}${FOURTH:?}"
            echo "${SIXTH:?}${SEVENTH:?}${ONLY_EXPORT:?}${ARG:?}${FICTITIOUS:?}${HOME:?}"
            ''')
        # SECOND=${SECOND:-1} and := pass the environment's value on
        self.assertEqual([r.name for r in actual],
                         ['SECOND', 'SEVENTH', 'SECOND', 'SEVENTH', 'ONLY_EXPORT', 'ARG', 'FICTITIOUS'])

    def test_nested_or_nonliteral_defaults(self):
        actual = reads('''\
            echo "${A:-${B:?conditional}} ${C:-$(hostname)} ${D:-$OTHER} ${E:-"x y"}"
            echo ${F:-'a} b'} ${G:-~/path}
            echo $( printf '%s' "${SKIPPED:?}" # ) is only in a comment
            ) "${AFTER:?}"
            ''')
        self.assertEqual([(r.name, r.default) for r in actual], [
            ('A', None), ('C', None), ('D', None), ('E', 'x y'),
            ('F', 'a} b'), ('G', None), ('AFTER', None),
        ])

    def test_opaque_substitutions_and_line_joined_heredoc(self):
        source = (
            'value=$(cat <<"RAW"\n) ${IGNORED:?}\nRAW\n)\n'
            'value=$((1 << 2)); (( value << 1 ))\n'
            'cat <<STOP\nprefix\\\nSTOP\n${HERE:-8080}\nSTOP\n'
            'echo "${AFTER:?}"\n'
        )
        self.assertEqual([r.name for r in reads(source)], ['HERE', 'AFTER'])

    def test_shebang(self):
        for line in ('#!/bin/sh', '#!/usr/bin/env bash', '#! /bin/dash -e', '#!/usr/bin/env -S bash -e'):
            self.assertTrue(has_shell_shebang(line), line)
        for line in ('#!/bin/fish', '#!/usr/bin/env python3', '# bash', 'echo anything'):
            self.assertFalse(has_shell_shebang(line), line)

    def test_reports_and_suggests_for_discovered_scripts(self):
        from envreads.write import suggest

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'entrypoint.sh').write_text(
                ': "${STRICT:?}${ALLOW_EMPTY?}${PORT:-8000}${MISSING:?}${OPTIONAL-abc}"\n')
            (root / 'launch').write_text('#!/usr/bin/env bash\n: "${LAUNCH:?}"\n')
            (root / 'Dockerfile').write_text('ARG ${DOCKER_ONLY:?}\n')
            (root / 'note.txt').write_text('Example: ${EXAMPLE:?}\n')
            (root / '.env.example').write_text('ALLOW_EMPTY=\nSTRICT=\nPORT=8080\n')
            report = run(os.fspath(root))
            self.assertEqual(report.files_scanned, 2)
            self.assertCountEqual([(f.kind, f.name) for f in report.findings], [
                ('required-empty', 'STRICT'), ('default-mismatch', 'PORT'),
                ('undocumented', 'LAUNCH'), ('undocumented', 'MISSING'), ('undocumented', 'OPTIONAL'),
            ])
            self.assertIn('# OPTIONAL=abc', suggest(report)[0])


class SelfDefaultTests(unittest.TestCase):
    def names(self, text):
        return [(r.name, r.default) for r in scan_shell("e.sh", text)]

    def test_passing_the_value_on_is_still_a_read(self):
        for line in ('PORT="${PORT:-8000}"', "export PORT=${PORT:-8000}",
                     ': "${PORT:=8000}"', "PORT=${PORT:-8000} exec app"):
            with self.subTest(line):
                self.assertEqual(self.names(line + "\necho ${PORT:-8000}\n")[0], ("PORT", "8000"))

    def test_a_value_of_its_own_still_hides_the_name(self):
        for line in ('PORT=8000', 'PORT="$HOST_PORT"', 'read -p "port: " PORT'):
            with self.subTest(line):
                self.assertEqual(self.names(line + "\necho ${PORT:-1}\n"), [])
