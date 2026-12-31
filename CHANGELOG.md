# Changelog

## 0.2.0

- Read explicit environment requirements and fallbacks in shell scripts. Compare literal defaults, including `PORT="${PORT:-8000}"`, and distinguish an unset variable from an empty one for `${NAME?message}`.
- Read variables in Docker Compose, Rust, Ruby and ERB, PHP and Blade, Java, Kotlin, Gradle and C#. Recognize settings from Pydantic, python-decouple, django-environ and environs.
- Recognize Go environment lookups and string expansion, JavaScript environment destructuring and local aliases, and Deno and Bun reads. Skip plain JavaScript environment assignments and deletes.
- Use `--suggest` to print entries for undocumented variables or `--write` to append them to an example dotenv file. Recognize variant example files such as `.env.testing.example` as documentation.

## 0.1.0

Initial scanner for environment reads and their documentation.
