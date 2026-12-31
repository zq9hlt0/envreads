import os
import tempfile
import unittest

from envreads.check import run
from envreads.php import scan_php


def reads(source, path="a.php", tag="<?php\n"):
    return [(r.name, r.default) for r in scan_php(path, tag + source)]


class PhpReads(unittest.TestCase):
    def test_calls_and_defaults(self):
        self.assertEqual(
            reads("env('A'); env('B', 'x'); \\env('C', 5_000); env('D', FALSE); env('E', null);\n"),
            [("A", None), ("B", "x"), ("C", "5000"), ("D", "false"), ("E", None)])
        self.assertEqual(
            reads("Env::get('F', \"g\"); @getenv('H') ?: 'i'; env('J') ?? 'k'; (int) env('L', 3);\n"),
            [("F", "g"), ("H", "i"), ("J", "k"), ("L", "3")])

    def test_superglobal(self):
        self.assertEqual(reads("$_ENV['A']; $_ENV[\"B\"] ?? 'c'; isset($_ENV['D']);\n"),
                         [("A", None), ("B", "c"), ("D", None)])
        self.assertEqual(reads("$_ENV['A'] = 1; unset($_ENV['B'], $_ENV['C']); $_ENV['D'] ??= 'e';\n"),
                         [("D", "e")])

    def test_not_defaults(self):
        self.assertEqual(
            reads("env('A', base_path('x')); env('B', 'y' . $z); getenv('C', true); getenv('D') ?? 'e';\n"
                  "env('E', env('F', 'g')); env('H') ?: 1 + 2;\n"),
            [("A", None), ("B", None), ("C", None), ("D", None), ("E", None), ("F", "g"), ("H", None)])

    def test_dynamic_and_other_functions(self):
        self.assertEqual(reads("env($k); getenv(\"A_$k\"); env('B_' . $k); $_ENV[$k];\n"),
                         [(None, None)] * 4)
        self.assertEqual(reads("getenv(); function env($key) {} $x->env('A'); Foo::env('B');\n"
                               "my_env('C'); $env('D'); Dotenv::getenv('E');\n"), [])

    def test_comments_strings_and_html(self):
        self.assertEqual(reads(
            "// env('A')\n# env('B')\n/* env('C') */\n$s = \"env('D')\";\n"
            "$h = <<<'EOT'\n  env('E')\n  EOT;\n#[Attr(env('F'))]\n// done ?> env('G') <?= env('H') ?>\n"),
            [("F", None), ("H", None)])
        self.assertEqual(reads("<p>env('A')</p> <?xml env('B') ?>", tag=""), [])

    def test_blade(self):
        source = ("<p>env('A') it's</p>\n{{ env('B', 'c') }} {!! env('D') !!}\n{{-- env('E') --}}\n"
                  "@if(env('F') === 'x')\n@env('local')\n@endenv\n@endif\n@php\n  $g = env('G');\n@endphp\n"
                  "@{{ env('H') }} @@if(env('I'))\n")
        self.assertEqual(reads(source, "a.blade.php", ""),
                         [("B", "c"), ("D", None), ("F", None), ("G", None)])

    def test_superglobal_inside_strings(self):
        self.assertEqual(
            reads("$a = \"http://{$_ENV['A']}/$_ENV[B]\"; $b = \"{$_ENV[\"C\"]}\";\n"
                  "$c = <<<EOT\n{$_ENV['D']}\nEOT;\n"),
            [("A", None), ("B", None), ("C", None), ("D", None)])
        self.assertEqual(reads("'{$_ENV['A']}'; \"\\$_ENV[B]\";\n$c = <<<'EOT'\n$_ENV[C]\nEOT;\n"), [])

    def test_at_sign_prose_in_blade(self):
        source = "<p>mail @bob (he's)</p>\n{{ env('A') }}\n"
        self.assertEqual(reads(source, "a.blade.php", ""), [("A", None)])

    def test_project(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "config"))
            with open(os.path.join(root, "config", "app.php"), "w") as f:
                f.write("<?php\nreturn ['name' => env('APP_NAME', 'Laravel'), 'key' => env('APP_KEY')];\n")
            with open(os.path.join(root, ".env.example"), "w") as f:
                f.write("APP_NAME=Laravel\nOLD=1\n")
            self.assertEqual([(f.kind, f.name) for f in run(root).findings],
                             [("undocumented", "APP_KEY"), ("unused", "OLD")])


if __name__ == "__main__":
    unittest.main()
