# envreads

Checks that the environment variables your code reads match the files that document them.

Config drift is common: a new `os.environ["X"]` ships without an entry in `.env.example`, an old entry stays after the code stopped reading it, or the example shows a different default than the code uses. `envreads` finds these by reading source files. It never imports or runs your code, and it has no dependencies.

It reads Python, JavaScript and TypeScript, Go, Rust, Ruby, PHP, Java, Kotlin, C#, shell scripts and Docker Compose files.

## Use

```
python -m envreads path/to/project
```

Exit status is 1 when it finds something, so it works as a CI step. Use `--no-fail` to only print.

## Adding what is missing

```
python -m envreads path/to/project --suggest   # print the lines, write nothing
python -m envreads path/to/project --write     # append them, then check again
```

Each variable that no documenting file names gets an entry with where it is read:

```
# required, read at app/db.py:12
DATABASE_URL=

# optional, read at app/log.py:4 and 1 more
# LOG_LEVEL=info
```

Required means the code has no fallback, so the entry is left empty for you to
fill and is still reported as `required-empty`. Optional entries are commented
out, so copying the file changes nothing. Existing lines are never edited, and
`.env` itself is never written. `--write` uses the example file at the project
root, creates `.env.example` if there is none, and asks for `--to FILE` if there
are several. System variables such as `HOME` or `CI`, and names it cannot write
as a commented entry, are listed for you to check.

## What it reads

Code reads, found without running anything:

- Python (parsed with `ast`): `os.environ["X"]`, `os.environ.get("X", default)`, `os.getenv("X", default)`, `"X" in os.environ`, `os.environ.pop("X")` (required without a default) and `os.environ.setdefault("X", value)`, including `from os import environ, getenv` and aliases. A `pop` or `setdefault` on a line of its own throws the value away: it keeps a dotenv entry from being `unused`, but does not ask for one. `os.path.expandvars("...")` with a literal string reads each `$X` and `${X}` in it (not the Windows-only `%X%`); with anything else it counts as a dynamic read. Python 3.14's `except A, B:` is accepted on older interpreters; other syntax newer than the Python running `envreads` is reported as `could not parse`.
- python-decouple: `config("X")`, `decouple.config("X", default=...)`, and objects built with `AutoConfig(...)` or `Config(...)`, followed into files that import them with `from ... import config` or `*`. A call with no `default` is a required read.
- django-environ: `env("X")`, `env.str("X")`, `env.int("X", 5)` and the other typed methods on an `environ.Env()` object, with the casts and defaults declared in its constructor, and the fixed names behind `env.db()`, `env.cache()` and `env.email_url()`. Followed into files that import `env`. A call with no default is a required read.
- environs: `env("X")`, `env.str("X")`, `env.int("X", 5)`, `env.dj_db_url("X")` and the other built-in methods on an `Env()` object or the ready-made `from environs import env`, with `Env(prefix=...)` and `with env.prefixed(...)` applied. Followed into files that import `env`. A call with no default is a required read.
- pydantic settings classes (`pydantic_settings.BaseSettings`, and `pydantic.BaseSettings` from pydantic 1): one variable per field, with `env_prefix`, `alias`, `validation_alias`, `AliasChoices` and pydantic 1's `Field(env=...)` applied. A field with no default is a required read. Names match without case unless `case_sensitive=True`, and with `env_nested_delimiter` a documented `DB__HOST` counts as reading the `db` field.
- JavaScript and TypeScript: `process.env.X`, `process.env["X"]`, `import.meta.env.X`, `Bun.env.X`, also with `?.`, with `??` and `||` string defaults (a plain `=` assignment or `delete` is not a read; `??=`, `||=` and `+=` are), and Deno's `Deno.env.get("X")` (with the same defaults) and `Deno.env.has("X")`. A Deno name that is not a literal string is counted as a dynamic read; `Deno.env.toObject()` and a kept `Deno.env` are not followed. `import.meta.env.MODE`, `DEV`, `PROD`, `SSR` and `BASE_URL` are skipped, since Vite and Astro fill them in. In a Bun project `import.meta.env` is the real environment, so a variable of your own with one of those names is missed when read that way. Destructuring too: `const { X, Y = "3000", Z: local } = process.env`, over one line or several, with string defaults (`Bun.env` too). A `...rest` or computed key is counted as a dynamic read. So is reading through `const env = process.env` (or `import.meta.env` or `Bun.env`) in the same file, inside the block that declares it. If that block also has a parameter or another variable of the same name, the alias is not followed. An exported alias is not followed into other files. In TypeScript files, and in JavaScript files without markup, comments and string contents are skipped, apart from the code inside `${...}`. In JSX, TSX, Vue, Svelte and other files with markup, only whole comment lines are, since a quote or `//` in page text would hide real reads.
- Go: `os.Getenv("X")`, `os.LookupEnv("X")`, `syscall.Getenv("X")`, outside comments and string literals. `os.ExpandEnv("...")` with a literal string reads each `$X` and `${X}` in it; with anything else it counts as a dynamic read.
- Rust: `std::env::var` and `var_os` (also `dotenvy::var`), `env!` and `option_env!`, and clap's `#[arg(env = "X")]` or bare `env`. A name held in a `&str` constant is resolved when the project gives that constant one value. `?`, `unwrap` and `expect` make a read required; `unwrap_or` with a string literal is a default. Variables Cargo sets (`CARGO_*`, `OUT_DIR` and similar) are skipped, as are `env!` reads of names a build script sets with `cargo:rustc-env=NAME=` and of `VERGEN_*`. A build script kept in a `build/` folder is not seen, since that folder is skipped by default.
- PHP: `getenv('X')`, `$_ENV['X']`, and the `env('X', default)` and `Env::get('X', default)` helpers of Laravel and similar, in `.php` and `.phtml` files and in the code parts of Blade templates (echo tags, `@php` blocks, directive arguments). Literal defaults are compared, including `?:` and `??` fallbacks (`??` does not apply to `getenv`, which returns `false`). PHP returns `null` or `false` for an unset name, so no PHP read counts as required. Comments, string contents and HTML are skipped, apart from `$_ENV` written into a double-quoted string or heredoc.
- Java, Kotlin and Gradle: `System.getenv("X")`, `System.getenv().get("X")`, `getOrDefault`, `getValue`, `containsKey`, Kotlin and Groovy `System.getenv()["X"]`, Gradle's `providers.environmentVariable("X")` and Groovy's `System.env.X`. A name held in a constant (`static final String`, `const val`) is resolved when the project gives that constant one value. Literal string defaults are compared (`getOrDefault`, `?: "x"`). In Kotlin, `!!`, `getValue` and `?: throw` or `?: error(...)` make a read required. Comments and string contents are skipped, apart from `${...}` templates.
- C#: `Environment.GetEnvironmentVariable("X")`, also written `System.Environment...` or bare after `using static System.Environment` (a `global using static` in any C# file, or a `<Using Include="System.Environment" Static="true" />` item in any scanned `.csproj` or `Directory.Build.props`, covers them all, whatever its `Condition`). A name held in a `const string` or `static readonly string`, or written with `nameof`, is resolved when the project gives it one value (across files, only for names starting with a capital). `?? "x"` is a default and `?? throw` makes the read required. Comments and string contents are skipped, apart from the code inside `$"{...}"` holes. Reads in every `#if` branch count. `Environment.ExpandEnvironmentVariables("...")` with a literal string reads each `%NAME%` in it, and `Environment.GetEnvironmentVariables()["X"]` reads `X`; with anything else in those two places the call counts as a dynamic read.
- Ruby: `ENV["X"]`, `ENV.fetch("X", default)` and `ENV.fetch("X") { default }`, `ENV["X"] || default`, `||=`, `key?`, `include?`, `values_at`, `slice` and `fetch_values`, in `.rb`, `.rake`, `.ru`, `.gemspec`, `Gemfile`, `Rakefile` and similar, and in the `<% %>` tags of ERB templates and YAML such as `config/database.yml`. `fetch` with no default or block is a required read. Assignments are not reads, and comments and string contents are skipped.
- Shell: `${NAME:?message}` and `${NAME?message}` require a value; `${NAME:-default}` and `${NAME-default}` give a fallback, as do `:=` and `=`. The no-colon `?` accepts an empty value, but not an unset name. Reads are found in `.sh`, `.bash` and extensionless scripts with a recognized shell shebang. Common system names, names the same script sets to a value of its own, the `mvnw` and `gradlew` wrappers, comments, single quotes and quoted heredocs are skipped. Only plain and simply quoted defaults are compared.
- Docker Compose files (`compose.yaml`, `docker-compose.yml`, `docker-compose.prod.yml`, `compose-local.yaml` and similar): `$X` and every `${X...}` form, including nested defaults, and names that `environment` or `args` pass through from the shell (`- X`, `[X]`, `X:`, `X: null`, `X: ~`). `$$` escapes and YAML comments are ignored.

Documentation:

- Dotenv-style files: `.env.example`, `.env.sample`, `.env.template`, `.env.dist`, `example.env` and similar. Commented lines like `# X=value` count as entries marked optional.
- Variants of those, such as `.env.example.complete` or `.env.testing.example`: they count for the `undocumented` check only, since their values and extra entries differ on purpose.
- Markdown files named README, or under `docs/`: names in backticks, and `X=value` lines.

## What it reports

| kind | meaning |
| --- | --- |
| `undocumented` | the code reads `X`, no documenting file names it |
| `unused` | a dotenv file lists `X`, the code never reads it |
| `required-commented` | the code reads `X` with no fallback, the example only has it commented out |
| `required-empty` | the code reads `X` with no fallback, the example gives it an empty value |
| `default-mismatch` | the code default for `X` differs from the value in the example |

A read with no fallback is one of these: Python `os.environ["X"]`, a settings field or a decouple, django-environ or environs call with no default; Rust `env!`, or a `std::env` read followed by `?`, `unwrap` or `expect`; Ruby `ENV.fetch("X")` with no default or block, and `fetch_values`; Kotlin `!!`, `getValue`, `?: throw` or `?: error(...)`; C# `?? throw`; or `$X`, `${X}`, `${X?message}` and `${X:?message}` in a Compose file. JavaScript, Go and PHP reads never count, since an unset name just comes back empty. A variable used inside another one's default (`${A:-$B}`) is not treated as required. Shell requirements and literal defaults are checked the same way, with the distinction between unset and empty noted above.

Compose files are read for the variables they take from your shell or `.env`, so `HOME`, `PATH`, `PWD`, `SHELL` and `USER` are left out, and `COMPOSE_*` settings in a dotenv file are not reported as unused.

The same problem at several read sites is reported once, with a count of the others. A read whose name is not a string literal (`os.environ.get(name)`) cannot be matched, so it is counted and printed in the summary line, not guessed at.

`unused` is reported only for dotenv files. Markdown mentions can be constants or other names, so they only count as documentation for the `undocumented` check.

## Options

```
--format json     machine-readable output
--ignore NAME     skip a variable (repeatable)
--exclude DIR     skip a directory name (repeatable)
--only KIND       report only these kinds (repeatable)
--no-fail         exit 0 even when findings exist
```

`node_modules`, `.git`, `.yarn`, `.next`, virtualenvs and `site-packages`, `build`, `dist`, `target`, `vendor` and tool caches are skipped by default. A directory
named `env` or `venv` counts as a virtualenv only if it holds `pyvenv.cfg`, `conda-meta` or an activate
script, so source directories such as `lib/env/` are read.

## Limits

- Rust is read with a small lexer, not a parser. Wrappers such as `get_env("X")`, names built by macros, and config loaders that map a whole struct onto variables (`envy`, the `config` crate) are not followed, so their entries can show as unused.
- PHP is read with a small lexer, not a parser. `$_SERVER`, `%env(X)%` in Symfony YAML and XML, and wrapper functions of your own are not followed. `vendor` is skipped, so a variable that only an installed package reads can show as unused.
- Java, Kotlin and Groovy are read with a small lexer, not a parser. Wrappers of your own, names built at run time, a map kept from `System.getenv()` and read later, Spring `${X}` placeholders and framework config that maps variables onto properties are not followed, so their entries can show as unused.
- C# is read with a small lexer, not a parser. ASP.NET configuration (`Configuration["X"]`, `AddEnvironmentVariables()`), a map kept from `GetEnvironmentVariables()` and indexed or enumerated later, names in interpolated or concatenated strings given to `ExpandEnvironmentVariables`, and wrappers of your own are not followed, so their entries can show as unused. `Using` items are read only from `.csproj` and `Directory.Build.props` files under the scanned path, not from other imported MSBuild files.
- Ruby is read with a small lexer, not a parser. Constants that hold names (`ENV[KEY]`) and wrappers such as Rails credentials or Figaro are not followed.
- Reads are matched by pattern in JavaScript and Go, so a read built from a variable is not seen.
- A decouple `config` passed around any other way (`settings.config(...)`, a function argument) is not followed. `Csv` and `Choices` defaults are compared as plain text. `settings.ini` files are not read as documentation.
- A django-environ object with `env.prefix` set makes its reads dynamic. Parsers added to environs with `add_parser` or `parser_for` are not read, and `prefixed` only applies to calls written inside its `with` block.
- Settings classes and the classes they inherit fields from (other settings classes and mixins) are followed across scanned files through plain `from ... import` lines. A base reached another way (`import pkg.base`, `*` imports, installed packages, or a module path that fits two files equally well) is not seen. Neither are `_env_prefix` passed at construction or custom settings sources. A prefix or alias that is not a literal, or an `alias_generator`, makes the field a dynamic read.
- pydantic 1 also treats an unannotated class attribute (`port = 8000`) as a field. Those are not seen.
- Names other frameworks read for you are not seen.
- Compose files are read line by line, not with a full YAML parser. YAML aliases and merge keys are not expanded: names passed through by a block that is only pulled in with `*name` or `<<: *name` (for example an `x-env: &name` list) are missed, though `$X` inside it is still found. An anchor written directly on `environment:` or `args:` is read. `include` and `extends` targets are only seen if they are inside the scanned directory under a Compose file name.
- The shell scanner is a lexer, not an interpreter. It does not follow sourced files, `eval`, indirect assignments, nested fallback expressions, command or arithmetic substitutions, or plain `$NAME` / `${NAME}` reads. A same-script assignment hides the name even if it is in another branch, unless the new value is built from the name itself, as in `PORT="${PORT:-8000}"`. Complex heredoc delimiters are not supported. Dockerfiles are not read.

## License

MIT
