import os
import tempfile
import unittest

from envreads.check import run
from envreads.rust import constants, scan_rust
from envreads.scan import scan_reads


def reads(source, path="src/main.rs"):
    return [(r.name, r.required, r.default) for r in scan_rust(path, source)]


class RustReads(unittest.TestCase):
    def test_std_env(self):
        source = '''
let a = env::var("A");
let b = std::env::var_os("B").is_some();
let c = env::var("C").unwrap();
let d = dotenvy::var("D")?;
let e = env::var("E").ok().unwrap_or("x".to_string());
let f = env::var("F").unwrap_or_else(|_| String::from("y"));
let g = env::var("G").expect("set G");
let h = env::var("H").ok()?;
let i = env::var(&name);
'''
        self.assertEqual(reads(source), [
            ("A", False, None), ("B", False, None), ("C", True, None), ("D", True, None),
            ("E", False, "x"), ("F", False, "y"), ("G", True, None), ("H", False, None),
            (None, False, None)])

    def test_bare_var_needs_the_import(self):
        self.assertEqual(reads('let a = var("A");'), [])
        self.assertEqual(reads('use std::env::{self, var};\nlet a = var("A");\nfn var(x: u8) {}'),
                         [("A", False, None)])

    def test_comments_strings_and_lifetimes(self):
        source = '''
// env::var("A")
/* /* env::var("B") */ env::var("C") */
let s = "env::var(\\"D\\")";
let r = r#"env::var("E") " "#;
fn f<'a>(x: &'a str) -> char { env::var("F"); '"' }
let q = env::var("G");
'''
        self.assertEqual([r[0] for r in reads(source)], ["F", "G"])

    def test_constants(self):
        source = 'const KEY: &str = "APP_KEY";\nlet a = env::var(KEY);\nlet b = env::var(cfg::OTHER);'
        self.assertEqual(reads(source), [("APP_KEY", False, None), (None, False, None)])
        self.assertEqual(constants(['const A: &str = "1";', 'const A: &str = "2";']), {"A": None})

    def test_env_macros_and_cargo_variables(self):
        source = 'env!("A"); option_env!("B"); env!("CARGO_PKG_VERSION"); env::var("OUT_DIR");'
        self.assertEqual(reads(source), [("A", True, None), ("B", False, None)])
        self.assertEqual(reads('env::var("TARGET");', "build.rs"), [])
        self.assertEqual(reads('env::var("TARGET");'), [("TARGET", False, None)])

    def test_clap(self):
        source = '''
struct Args {
    #[arg(long, env = "PORT", default_value_t = 8_080)]
    port: u16,
    #[clap(env, default_value = "info")]
    pub log_level: String,
    #[arg(short, env = "HOST", default_value_t = default_host())]
    host: String,
    #[arg(long = "env", help = "env = nothing")]
    other: String,
}
'''
        self.assertEqual(reads(source), [
            ("PORT", False, "8080"), ("LOG_LEVEL", False, "info"), ("HOST", False, None)])


class RustProject(unittest.TestCase):
    def test_constant_from_another_file(self):
        with tempfile.TemporaryDirectory() as root:
            files = {
                "src/names.rs": 'pub const DB: &str = "DB_URL";\n',
                "src/main.rs": "let a = env::var(names::DB).unwrap();\n",
                ".env.example": "DB_URL=\n",
            }
            for name, text in files.items():
                os.makedirs(os.path.dirname(os.path.join(root, name)) or root, exist_ok=True)
                with open(os.path.join(root, name), "w") as fh:
                    fh.write(text)
            self.assertEqual([(f.kind, f.name) for f in run(root).findings],
                             [("required-empty", "DB_URL")])


class BuildScriptVariables(unittest.TestCase):
    def test_env_of_a_build_script_name_is_not_a_read(self):
        with tempfile.TemporaryDirectory() as root:
            for name, text in (
                ("build.rs", 'fn main() { println!("cargo:rustc-env=GIT_HASH={}", h); }'),
                ("main.rs", 'const H: &str = env!("GIT_HASH");\n'
                            'const V: &str = env!("VERGEN_GIT_SHA");\n'
                            'const T: &str = env!("API_TOKEN");\n'),
            ):
                with open(os.path.join(root, name), "w") as f:
                    f.write(text)
            reads, _ = scan_reads(root)
        self.assertEqual([r.name for r in reads], ["API_TOKEN"])


if __name__ == "__main__":
    unittest.main()
