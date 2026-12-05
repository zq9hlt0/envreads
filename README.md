# envreads

Checks that the environment variables your code reads match the files that document them.

Config drift is common: a new `os.environ["X"]` ships without an entry in `.env.example`, an old entry stays after the code stopped reading it, or the example shows a different default than the code uses. `envreads` finds these by reading source files. It never imports or runs your code, and it has no dependencies.

## Use

```
python -m envreads path/to/project
```

Exit status is 1 when it finds something, so it works as a CI step. Use `--no-fail` to only print.

## What it reads

Code reads, found without running anything:

- Python (parsed with `ast`): `os.environ["X"]`, `os.environ.get("X", default)`, `os.getenv("X", default)`, `"X" in os.environ`, including `from os import environ, getenv` and aliases.
- JavaScript and TypeScript: `process.env.X`, `process.env["X"]`, `import.meta.env.X`, with `??` and `||` string defaults.
- Go: `os.Getenv("X")`, `os.LookupEnv("X")`.

Documentation:

- Dotenv-style files: `.env.example`, `.env.sample`, `.env.template`, `.env.dist`, `example.env` and similar. Commented lines like `# X=value` count as entries marked optional.
- Markdown files named README, or under `docs/`: names in backticks, and `X=value` lines.

## What it reports

| kind | meaning |
| --- | --- |
| `undocumented` | the code reads `X`, no documenting file names it |
| `unused` | a dotenv file lists `X`, the code never reads it |
| `required-commented` | the code reads `X` with no fallback, the example only has it commented out |
| `required-empty` | the code reads `X` with no fallback, the example gives it an empty value |
| `default-mismatch` | the code default for `X` differs from the value in the example |

Only Python `os.environ["X"]` counts as a read with no fallback. A read whose name is not a string literal (`os.environ.get(name)`) cannot be matched, so it is counted and printed in the summary line, not guessed at.

`unused` is reported only for dotenv files. Markdown mentions can be constants or other names, so they only count as documentation for the `undocumented` check.

## Options

```
--format json     machine-readable output
--ignore NAME     skip a variable (repeatable)
--exclude DIR     skip a directory name (repeatable)
--only KIND       report only these kinds (repeatable)
--no-fail         exit 0 even when findings exist
```

`node_modules`, `.git`, virtualenvs, `build`, `dist` and `vendor` are skipped by default.

## Limits

- Reads are matched by pattern in JavaScript and Go, so a read built from a variable is not seen.
- Names a framework reads for you (for example a settings library that maps fields to variables) are not seen.
- Docker Compose files and shell scripts are not read as documentation yet.

## License

MIT
