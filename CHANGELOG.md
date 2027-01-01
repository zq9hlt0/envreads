# Changelog

## Unreleased

- Read the variables in Python's `os.path.expandvars("...")`, which were reported as unused, and count a non-literal argument as a dynamic read. `import os.path` alone now also counts as importing `os`.
- Count `os.environ.pop` and `os.environ.setdefault` as reads when their value is used. Their entries were reported as unused. A call that throws the value away only keeps an entry from being `unused`.

## 0.2.0

- Read explicit environment requirements and fallbacks in shell scripts. Compare literal defaults, including `PORT="${PORT:-8000}"`, and distinguish an unset variable from an empty one for `${NAME?message}`.
- Read variables in Docker Compose, Rust, Ruby and ERB, PHP and Blade, Java, Kotlin, Gradle and C#. Recognize settings from Pydantic, python-decouple, django-environ and environs.
- Recognize `syscall.Getenv` and `os.ExpandEnv` in Go, JavaScript environment destructuring and local aliases, and Deno and Bun reads. Skip plain JavaScript environment assignments and deletes.
- Use `--suggest` to print entries for undocumented variables or `--write` to append them to an example dotenv file. Recognize variant example files such as `.env.testing.example` as documentation.
- Skip comments and string contents when reading JavaScript, TypeScript and Go, and follow `?.` after `process.env`.
- Read source folders named `env` or `venv`, skip `.yarn`, accept Python 3.14 `except` clauses on older Pythons, no longer crash on dangling links, report a repeated finding once, and run faster on large projects.

## 0.1.0

Initial scanner for environment reads and their documentation.
