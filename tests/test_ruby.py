import os
import tempfile
import unittest

from envreads.check import run
from envreads.ruby import scan_ruby, scan_template


def reads(source):
    return [(r.name, r.required, r.default) for r in scan_ruby("a.rb", source)]


class RubyReads(unittest.TestCase):
    def test_index_fetch_and_key(self):
        self.assertEqual(reads('ENV["A"]\nENV[\'B\'] || "x"\nENV.fetch("C")\nENV.fetch("D", 3_000)\n'),
                         [("A", False, None), ("B", False, "x"), ("C", True, None), ("D", False, "3000")])
        self.assertEqual(reads('ENV.fetch "E", false\nENV.fetch("F") { "y" }\nENV.fetch("G") do\n  compute\nend\n'),
                         [("E", False, "false"), ("F", False, "y"), ("G", False, None)])
        self.assertEqual(reads('ENV.key?("H") && ::ENV.values_at("I", "J")\n'),
                         [("H", False, None), ("I", False, None), ("J", False, None)])

    def test_computed_fallbacks_are_not_defaults(self):
        self.assertEqual(reads('ENV.fetch("A", 5 * 60)\nENV["B"] || "x" + y\nENV.fetch("C", other)\n'),
                         [("A", False, None), ("B", False, None), ("C", False, None)])
        self.assertEqual(reads('ENV.fetch("D", "5").to_i\nx = ENV["E"] || 1 if y\n'),
                         [("D", False, "5"), ("E", False, "1")])

    def test_writes_are_not_reads(self):
        self.assertEqual(reads('ENV["A"] = "1"\nENV.delete("B")\nENV["C"] ||= "d"\nENV["D"] == "1"\n'),
                         [("C", False, "d"), ("D", False, None)])
        self.assertEqual(reads('ENV[name] = v\nENV[keys[0]] = v\n  ENV["A"], ENV["B"] = x, y\n'), [])

    def test_computed_names_are_dynamic(self):
        self.assertEqual(reads('ENV[name]\nENV["P_#{x}"]\nENV.fetch(key)\n'), [(None, False, None)] * 3)

    def test_comments_and_strings_are_skipped(self):
        source = '''# ENV["A"]
=begin
ENV["B"]
=end
x = "set ENV['C']"
y = 'ENV["D"]'
z = %q(ENV["E"] (nested))
w = <<~SQL
  ENV["F"] #{ENV["G"]}
SQL
v = <<-'RAW'
  #{ENV["H"]}
RAW
re = /["#]/ ; ENV["I"]
q = ?" ; ENV["J"]
s = "#{a} #{ENV.fetch("K")}"
total = a / b # ENV["L"]
ENV["M"]
__END__
ENV["N"]
'''
        self.assertEqual([r.name for r in scan_ruby("a.rb", source)], ["G", "I", "J", "K", "M"])

    def test_other_constants_are_not_env(self):
        self.assertEqual(reads('Config::ENV["A"]\nMY_ENV["B"]\nfoo.ENV["C"]\n:ENV\n'), [])

    def test_templates(self):
        text = 'a: <%= ENV.fetch("A", 5) %>\n# b: <%= ENV["B"] %>\nc: <%# ENV["C"] %>\nd: <%= ENV["D"] %> <%= ENV["E"] %>\n'
        found = scan_template("config/database.yml", text)
        self.assertEqual([(r.name, r.line) for r in found], [("A", 1), ("D", 4), ("E", 4)])


class RubyProject(unittest.TestCase):
    def test_example_file_is_matched_against_ruby_and_erb(self):
        with tempfile.TemporaryDirectory() as root:
            files = {
                "Gemfile": 'ruby ENV.fetch("RUBY_VERSION", "3.3")\n',
                "config/database.yml": 'url: <%= ENV["DATABASE_URL"] %>\n',
                "config/plain.yml": "a: 1\n",
                ".env.example": "DATABASE_URL=\nRUBY_VERSION=3.3\nOLD=1\n",
            }
            for name, text in files.items():
                os.makedirs(os.path.dirname(os.path.join(root, name)), exist_ok=True)
                with open(os.path.join(root, name), "w") as fh:
                    fh.write(text)
            report = run(root)
            self.assertEqual([(f.kind, f.name) for f in report.findings], [("unused", "OLD")])
            self.assertEqual(report.files_scanned, 2)



class RubyLexingEdges(unittest.TestCase):
    def names(self, code):
        return [r.name for r in scan_ruby("a.rb", code)]

    def test_regex_without_parentheses_does_not_open_a_string(self):
        for line in ("x = s.gsub /'/, ''", 'raise "no" unless line.match /"/', "s.sub /#/, y"):
            self.assertEqual(self.names(line + "\ny = ENV['A']\n"), ["A"], line)

    def test_division_is_still_division(self):
        self.assertEqual(self.names("r = total /count + ENV['A'].to_i/2\n"), ["A"])

    def test_escaped_interpolation_in_a_heredoc_is_text(self):
        code = "x = <<~S\n  \\#{ENV['NO']} \\\\#{ENV['A']}\nS\n"
        self.assertEqual(self.names(code), ["A"])


if __name__ == "__main__":
    unittest.main()
