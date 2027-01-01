"""Find environment-variable reads in source files. Nothing is imported or run."""

from __future__ import annotations

import ast
import io
import os
import re
import xml.etree.ElementTree as ET
import tokenize
from bisect import bisect_right
from typing import Dict, Iterable, Iterator, List, Optional, Sequence, Set, Tuple

from .compose import is_compose_file, scan_compose
from .model import Read
from .rust import RUST_EXT, build_variables, constants, scan_rust
from .csharp import (CS_EXT, constants as cs_constants, imports_globally, is_msbuild_file, msbuild_imports,
                     scan_csharp)
from .jvm import JVM_EXT, constants as jvm_constants, scan_jvm
from .php import PHP_EXT, scan_php
from .ruby import RUBY_EXT, RUBY_FILES, TEMPLATE_EXT, scan_ruby, scan_template
from .settings import imported_names, settings_reads
from .shell import SHELL_EXT, WRAPPERS, has_shell_shebang, scan_shell

DEFAULT_EXCLUDES = (
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv",
    ".tox", ".mypy_cache", ".pytest_cache", "dist", "build", "vendor", ".next",
    "site-packages", ".eggs", "target",
    ".yarn",  # Yarn's own release, plugin and SDK bundles
)

PY_EXT = {".py"}
JS_EXT = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte"}
GO_EXT = {".go"}


def subdirs(parent: str, names: Sequence[str], excludes: Set[str]) -> List[str]:
    """The child directories to walk, in a stable order.

    "env" and "venv" are skipped only when they hold a virtualenv or conda
    environment. Source directories such as lib/env/ go by the same names.
    """
    return sorted(
        d for d in names
        if d not in excludes
        and not (d in ("env", "venv") and _is_environment(os.path.join(parent, d)))
    )


def _is_environment(path: str) -> bool:
    markers = ("pyvenv.cfg", "conda-meta", "bin/activate", "Scripts/activate")
    return any(os.path.exists(os.path.join(path, m)) for m in markers)


def iter_source_files(root: str, excludes: Sequence[str]) -> Iterator[str]:
    root = os.path.abspath(root)
    if os.path.isfile(root):
        yield root
        return
    excl = set(excludes)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = subdirs(dirpath, dirnames, excl)
        for name in sorted(filenames):
            ext = os.path.splitext(name)[1].lower()
            if (ext in SHELL_EXT or ext in PY_EXT or ext in JS_EXT or ext in GO_EXT or is_compose_file(name)
                    or ext in PHP_EXT or ext in JVM_EXT or ext in CS_EXT or ext in RUBY_EXT or ext in RUST_EXT or name in RUBY_FILES or ext in TEMPLATE_EXT
                    or is_msbuild_file(name)):
                path = os.path.join(dirpath, name)
                if os.path.isfile(path):  # not a dangling link or a pipe
                    yield path
            elif not ext and not name.startswith(".") and name not in WRAPPERS:
                path = os.path.join(dirpath, name)
                if os.path.isfile(path) and _shell_script(path):
                    yield path


def _shell_script(path: str) -> bool:
    try:
        with open(path, "rb") as handle:
            return has_shell_shebang(handle.readline(256).decode("utf-8-sig", errors="replace"))
    except OSError:
        return False


def _read_text(path: str) -> str:
    with open(path, "rb") as fh:
        return fh.read().decode("utf-8-sig", errors="replace")


# ---------------------------------------------------------------- Python


# django-environ: method -> position of its default argument. The variable is
# first, and these *_url methods read a fixed name when it is left out.
_ENV_DEFAULT_AT = {
    "__call__": 2, "get_value": 2, "list": 2, "tuple": 2, "dict": 2,
    "str": 1, "bytes": 1, "bool": 1, "int": 1, "float": 1, "json": 1, "url": 1, "path": 1,
    "db": 1, "db_url": 1, "cache": 1, "cache_url": 1, "email": 1, "email_url": 1,
    "search_url": 1, "channels_url": 1, "channels": 1,
}
_ENV_FIXED_NAME = {
    "db": "DATABASE_URL", "db_url": "DATABASE_URL", "cache": "CACHE_URL", "cache_url": "CACHE_URL",
    "email": "EMAIL_URL", "email_url": "EMAIL_URL", "search_url": "SEARCH_URL",
    "channels_url": "CHANNELS_URL", "channels": "CHANNELS_URL",
}
_ENV_CLASSES = ("Env", "FileAwareEnv")

# What os.path.expandvars fills in: $X and ${X}. Text such as $1 names nothing.
_PY_REFERENCE = re.compile(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))", re.ASCII)


class _Env:
    """One django-environ object and what its constructor declared."""

    def __init__(self, call: ast.Call) -> None:
        self.schema = {kw.arg: kw.value for kw in call.keywords if kw.arg}
        self.open = any(kw.arg is None for kw in call.keywords)  # Env(**scheme)
        self.prefixed = False  # env.prefix changes every name


# environs: the variable is always the first argument and the default the second.
_ENVIRONS_METHODS = (
    "__call__", "int", "bool", "str", "float", "decimal", "list", "dict", "json", "datetime",
    "date", "time", "timedelta", "path", "log_level", "uuid", "url", "enum",
    "dj_db_url", "dj_email_url", "dj_cache_url",
)


class _Environs:
    """One environs object and the prefix its constructor gave it."""

    def __init__(self, prefix: Optional[ast.expr] = None) -> None:
        self.prefix: Optional[str] = ""  # None when it is not a literal
        if prefix is not None and not (isinstance(prefix, ast.Constant) and prefix.value is None):
            value = prefix.value if isinstance(prefix, ast.Constant) else None
            self.prefix = value if isinstance(value, str) else None


class _PyVisitor(ast.NodeVisitor):
    def __init__(self, path: str) -> None:
        self.path = path
        self.os_names: Set[str] = set()  # names bound to the os module
        self.environ_names: Set[str] = set()  # names bound to os.environ
        self.getenv_names: Set[str] = set()  # names bound to os.getenv
        self.path_names: Set[str] = set()  # names bound to os.path
        self.expandvars_names: Set[str] = set()  # names bound to os.path.expandvars
        self.decouple_names: Set[str] = set()  # names bound to the decouple module
        self.config_names: Set[str] = set()  # names that call into python-decouple
        self.factory_names: Set[str] = set()  # names bound to Config or AutoConfig
        self.environ_modules: Set[str] = set()  # names bound to the django-environ module
        self.env_classes: Set[str] = set()  # names bound to environ.Env
        self.environs_modules: Set[str] = set()  # names bound to the environs module
        self.environs_classes: Set[str] = set()  # names bound to environs.Env
        self.envs: Dict[str, object] = {}  # names bound to an _Env or _Environs
        self.blocks: List[Tuple[object, Optional[str]]] = []  # open `with env.prefixed(...)`
        self.reads: List[Read] = []
        self.statements: Set[ast.AST] = set()  # expressions whose value is thrown away

    # -- imports
    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if alias.name == "os" or (alias.name == "os.path" and not alias.asname):
                self.os_names.add(alias.asname or "os")
            elif alias.name == "os.path":
                self.path_names.add(alias.asname)
            elif alias.name == "decouple":
                self.decouple_names.add(alias.asname or "decouple")
            elif alias.name == "environ":
                self.environ_modules.add(alias.asname or "environ")
            elif alias.name == "environs":
                self.environs_modules.add(alias.asname or "environs")

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module == "os" and node.level == 0:
            for alias in node.names:
                bound = alias.asname or alias.name
                if alias.name == "environ":
                    self.environ_names.add(bound)
                elif alias.name == "getenv":
                    self.getenv_names.add(bound)
                elif alias.name == "path":
                    self.path_names.add(bound)
        elif node.module == "os.path" and node.level == 0:
            for alias in node.names:
                if alias.name == "expandvars":
                    self.expandvars_names.add(alias.asname or alias.name)
        elif node.module == "decouple" and node.level == 0:
            for alias in node.names:
                if alias.name == "config":
                    self.config_names.add(alias.asname or "config")
                elif alias.name in ("Config", "AutoConfig"):
                    self.factory_names.add(alias.asname or alias.name)
        elif node.module == "environ" and node.level == 0:
            for alias in node.names:
                if alias.name in _ENV_CLASSES:
                    self.env_classes.add(alias.asname or alias.name)
                    self.environs_classes.discard(alias.asname or alias.name)
        elif node.module == "environs" and node.level == 0:
            for alias in node.names:
                if alias.name in _ENV_CLASSES:
                    self.environs_classes.add(alias.asname or alias.name)
                    self.env_classes.discard(alias.asname or alias.name)
                elif alias.name == "env":  # the ready-made instance
                    self.envs[alias.asname or "env"] = _Environs()

    def _bind_config(self, value: Optional[ast.expr], targets: Sequence[ast.expr]) -> None:
        for target in targets:  # env.prefix = "APP_"
            if (isinstance(target, ast.Attribute) and target.attr == "prefix"
                    and isinstance(target.value, ast.Name)
                    and isinstance(self.envs.get(target.value.id), _Env)):
                self.envs[target.value.id].prefixed = True
        if not isinstance(value, ast.Call):
            return
        names = [t.id for t in targets if isinstance(t, ast.Name)]
        if self._is_from(value.func, self.factory_names, self.decouple_names,
                         ("Config", "AutoConfig")):
            self.config_names.update(names)
        elif self._is_from(value.func, self.env_classes, self.environ_modules, _ENV_CLASSES):
            env = _Env(value)
            self.envs.update((name, env) for name in names)
        elif self._is_from(value.func, self.environs_classes, self.environs_modules, _ENV_CLASSES):
            environs = _Environs(next((k.value for k in value.keywords if k.arg == "prefix"), None))
            self.envs.update((name, environs) for name in names)

    def visit_With(self, node: ast.With) -> None:
        depth = len(self.blocks)
        rebound: List[Tuple[str, Optional[object]]] = []
        for item in node.items:
            self.visit(item)
            call = item.context_expr
            if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
                    and call.func.attr == "prefixed" and isinstance(call.func.value, ast.Name)
                    and isinstance(self.envs.get(call.func.value.id), _Environs)):
                prefix = call.args[0] if call.args else next(
                    (k.value for k in call.keywords if k.arg == "prefix"), None)
                text = None if prefix is None else self._literal_name(prefix)
                env = self.envs[call.func.value.id]
                self.blocks.append((env, text))
                if isinstance(item.optional_vars, ast.Name):  # ... as sub: the same object
                    alias = item.optional_vars.id
                    rebound.append((alias, self.envs.get(alias)))
                    self.envs[alias] = env
        for statement in node.body:
            self.visit(statement)
        del self.blocks[depth:]
        for alias, previous in reversed(rebound):  # the prefix ends with the block
            if previous is None:
                del self.envs[alias]
            else:
                self.envs[alias] = previous

    visit_AsyncWith = visit_With

    def visit_Assign(self, node: ast.Assign) -> None:
        self.generic_visit(node)
        self._bind_config(node.value, node.targets)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self.generic_visit(node)
        self._bind_config(node.value, [node.target])

    # -- helpers
    def _is_environ(self, node: ast.AST) -> bool:
        if isinstance(node, ast.Name):
            return node.id in self.environ_names
        return (
            isinstance(node, ast.Attribute)
            and node.attr == "environ"
            and isinstance(node.value, ast.Name)
            and node.value.id in self.os_names
        )

    def _is_getenv(self, node: ast.AST) -> bool:
        if isinstance(node, ast.Name):
            return node.id in self.getenv_names
        return (
            isinstance(node, ast.Attribute)
            and node.attr == "getenv"
            and isinstance(node.value, ast.Name)
            and node.value.id in self.os_names
        )

    def _is_expandvars(self, node: ast.AST) -> bool:
        if isinstance(node, ast.Name):
            return node.id in self.expandvars_names
        if not (isinstance(node, ast.Attribute) and node.attr == "expandvars"):
            return False
        owner = node.value
        if isinstance(owner, ast.Name):
            return owner.id in self.path_names
        return (isinstance(owner, ast.Attribute) and owner.attr == "path"
                and isinstance(owner.value, ast.Name) and owner.value.id in self.os_names)

    @staticmethod
    def _is_from(node: ast.AST, names: Set[str], modules: Set[str], attrs: Tuple[str, ...]) -> bool:
        """node is one of names, or one of attrs on one of the modules."""
        if isinstance(node, ast.Name):
            return node.id in names
        return (
            isinstance(node, ast.Attribute)
            and node.attr in attrs
            and isinstance(node.value, ast.Name)
            and node.value.id in modules
        )

    def _env_method(self, func: ast.AST) -> Optional[Tuple[object, str]]:
        """env(...) or env.str(...) on a django-environ or environs object."""
        if isinstance(func, ast.Name) and func.id in self.envs:
            return self.envs[func.id], "__call__"
        if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name):
            env = self.envs.get(func.value.id)
            methods = _ENV_DEFAULT_AT if isinstance(env, _Env) else _ENVIRONS_METHODS
            if env is not None and func.attr in methods:
                return env, func.attr
        return None

    def _add_environs(self, node: ast.Call, env: _Environs, method: str) -> None:
        args = [a for a in node.args if not isinstance(a, ast.Starred)]
        keywords = {kw.arg: kw.value for kw in node.keywords}
        name_node = args[0] if args else keywords.get("name")
        if name_node is None:
            return
        name = self._literal_name(name_node)
        prefixes = [env.prefix] + [text for owner, text in self.blocks if owner is env]
        if name is not None:
            name = None if None in prefixes else "".join(prefixes) + name
        default_node = args[1] if len(args) > 1 else keywords.get("default")
        required = default_node is None and None not in keywords
        number = isinstance(default_node, ast.Constant) and type(default_node.value) in (int, float)
        default = None if default_node is None else self._default_text(default_node)
        if method in ("bool", "json"):
            default = None  # many spellings mean the same value
        self.reads.append(Read(name, self.path, node.lineno, required,
                               default, default_node is not None, number=number))

    def _add_env(self, node: ast.Call, env: _Env, method: str) -> None:
        args = [a for a in node.args if not isinstance(a, ast.Starred)]
        keywords = {kw.arg: kw.value for kw in node.keywords}
        name_node = args[0] if args else keywords.get("var")
        if name_node is None:
            name = _ENV_FIXED_NAME.get(method)
            if name is None:
                return
        else:
            name = self._literal_name(name_node)
        position = _ENV_DEFAULT_AT[method]
        default_node = args[position] if len(args) > position else keywords.get("default")
        cast: Optional[ast.AST] = None
        if position == 2:
            cast = args[1] if len(args) > 1 else keywords.get("cast")
        declared = env.schema.get(name) if name else None
        if declared is not None:  # NAME=cast or NAME=(cast, default)
            if isinstance(declared, ast.Tuple) and len(declared.elts) == 2:
                cast = cast or declared.elts[0]
                default_node = default_node or declared.elts[1]
            else:
                cast = cast or declared
        required = default_node is None and None not in keywords and not env.open
        number = isinstance(default_node, ast.Constant) and type(default_node.value) in (int, float)
        default = None if default_node is None else self._default_text(default_node)
        if method in ("bool", "json") or (isinstance(cast, ast.Name) and cast.id == "bool"):
            default = None  # many spellings mean the same value
        if env.prefixed:
            name = None
        self.reads.append(Read(name, self.path, node.lineno, required,
                               default, default_node is not None, number=number))

    def _add_config(self, node: ast.Call) -> None:
        """config("X", default=..., cast=...) raises when X is unset and has no default."""
        args = [a for a in node.args if not isinstance(a, ast.Starred)]
        keywords = {kw.arg: kw.value for kw in node.keywords}
        name_node = args[0] if args else keywords.get("option")
        if name_node is None:
            return
        default_node = args[1] if len(args) > 1 else keywords.get("default")
        # **kwargs may carry a default, so do not call such a read required.
        required = default_node is None and None not in keywords
        number = (isinstance(default_node, ast.Constant)
                  and type(default_node.value) in (int, float))
        default = None if default_node is None else self._default_text(default_node)
        cast = args[2] if len(args) > 2 else keywords.get("cast")
        if isinstance(cast, ast.Name) and cast.id == "bool":
            default = None  # "False", "0" and "off" all mean the same here
        self.reads.append(Read(self._literal_name(name_node), self.path, node.lineno, required,
                               default, default_node is not None, number=number))

    @staticmethod
    def _literal_name(node: ast.AST) -> Optional[str]:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        return None

    @staticmethod
    def _default_text(node: ast.AST) -> Optional[str]:
        if isinstance(node, ast.Constant) and node.value is not None:
            if isinstance(node.value, bool):
                return None
            if isinstance(node.value, (str, int, float)):
                return str(node.value)
        return None

    def _add(self, name: Optional[str], node: ast.AST, required: bool,
             default: Optional[str] = None, has_default: bool = False) -> None:
        self.reads.append(Read(name, self.path, getattr(node, "lineno", 0), required, default, has_default))

    def _add_take(self, node: ast.Call, method: str) -> None:
        """os.environ.pop(name[, default]) and os.environ.setdefault(name, value)."""
        keywords = {kw.arg: kw.value for kw in node.keywords}
        args = node.args
        name_node = args[0] if args else keywords.get("key")
        if name_node is None or isinstance(name_node, ast.Starred):
            return
        name = self._literal_name(name_node)
        if node in self.statements:
            if name is not None:
                self.reads.append(Read(name, self.path, node.lineno, False, discarded=True))
            return
        default_node = args[1] if len(args) > 1 else keywords.get(
            "default" if method == "pop" else "value")
        # pop without a default raises when the name is unset
        required = method == "pop" and default_node is None and None not in keywords
        self._add(name, node, required,
                  default=None if default_node is None else self._default_text(default_node),
                  has_default=default_node is not None)

    def _add_expanded(self, node: ast.Call) -> None:
        """os.path.expandvars(text): unset names are left as they are written."""
        text_node = node.args[0] if node.args else next(
            (kw.value for kw in node.keywords if kw.arg == "path"), None)
        if text_node is None:
            return
        text = text_node.value if isinstance(text_node, ast.Constant) else None
        if isinstance(text, bytes):
            text = text.decode("utf-8", errors="replace")
        if not isinstance(text, str):
            self._add(None, node, required=False)
            return
        for ref in _PY_REFERENCE.finditer(text):
            self._add(ref.group(1) or ref.group(2), node, required=False)

    # -- reads
    def visit_Expr(self, node: ast.Expr) -> None:
        self.statements.add(node.value)
        self.generic_visit(node)

    def visit_Subscript(self, node: ast.Subscript) -> None:
        if self._is_environ(node.value) and isinstance(node.ctx, ast.Load):
            key = node.slice
            if isinstance(key, ast.Index):  # Python 3.8
                key = key.value  # type: ignore[attr-defined]
            self._add(self._literal_name(key), node, required=True)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        func = node.func
        is_get = (
            isinstance(func, ast.Attribute) and func.attr == "get" and self._is_environ(func.value)
        )
        env_method = self._env_method(func)
        if (isinstance(func, ast.Attribute) and func.attr in ("pop", "setdefault")
                and self._is_environ(func.value)):
            self._add_take(node, func.attr)
        elif self._is_expandvars(func):
            self._add_expanded(node)
        elif env_method is not None:
            env, method = env_method
            if isinstance(env, _Env):
                self._add_env(node, env, method)
            else:
                self._add_environs(node, env, method)
        elif self._is_from(func, self.config_names, self.decouple_names, ("config",)):
            self._add_config(node)
        elif is_get or self._is_getenv(func):
            if node.args and not isinstance(node.args[0], ast.Starred):
                name = self._literal_name(node.args[0])
                default_node: Optional[ast.AST] = node.args[1] if len(node.args) > 1 else None
                if default_node is None:
                    for kw in node.keywords:
                        if kw.arg == "default":
                            default_node = kw.value
                if default_node is None:
                    self._add(name, node, required=False)
                else:
                    self._add(name, node, required=False,
                              default=self._default_text(default_node), has_default=True)
            else:
                self._add(None, node, required=False)
        self.generic_visit(node)

    def visit_Compare(self, node: ast.Compare) -> None:
        for op, comp in zip(node.ops, node.comparators):
            if isinstance(op, (ast.In, ast.NotIn)) and self._is_environ(comp):
                self._add(self._literal_name(node.left), node, required=False)
        self.generic_visit(node)


def _visit(path: str, tree: ast.AST,
           inherited: Optional[Dict[str, object]] = None) -> _PyVisitor:
    visitor = _PyVisitor(path)
    for name, env in (inherited or {}).items():
        if env is None:
            visitor.config_names.add(name)
        else:
            visitor.envs[name] = env
    visitor.visit(tree)
    return visitor


def _direct_reads(path: str, tree: ast.AST) -> List[Read]:
    return _visit(path, tree).reads


def _project_reads(trees: Sequence[Tuple[str, ast.AST]]) -> List[Read]:
    """Direct reads of every file, following decouple's config and the env objects
    of django-environ and environs between files."""
    visitors = {path: _visit(path, tree) for path, tree in trees}
    own = {path: {**{name: None for name in v.config_names}, **v.envs}
           for path, v in visitors.items()}
    shared = imported_names(trees, own)
    for path, tree in trees:
        if shared.get(path):
            visitors[path] = _visit(path, tree, shared[path])
    return [read for path, _ in trees for read in visitors[path].reads]


def parse_python(text: str, filename: str) -> ast.Module:
    """ast.parse, also accepting Python 3.14's "except A, B:" on older interpreters."""
    try:
        return ast.parse(text, filename=filename)
    except SyntaxError as error:
        rewritten = _parenthesize_excepts(text)
        if rewritten is None:
            raise
        try:
            return ast.parse(rewritten, filename=filename)
        except SyntaxError:
            raise error from None


def _parenthesize_excepts(text: str) -> Optional[str]:
    """Add brackets around bare exception lists. Line numbers do not change.

    Working on tokens leaves strings and comments alone. None if nothing to do.
    """
    inserts: List[Tuple[Tuple[int, int], str]] = []
    start = end = None
    after_except = comma = named = False
    depth = 0
    try:
        for token in tokenize.generate_tokens(io.StringIO(text).readline):
            if token.type == tokenize.NAME and token.string == "except":
                after_except, start, comma, named, depth = True, None, False, False, 0
                continue
            if not after_except or token.type in (tokenize.NL, tokenize.COMMENT):
                continue
            if start is None:
                if token.string == "*":
                    continue
                start = token.start
            if token.string in ("(", "[", "{"):
                depth += 1
            elif token.string in (")", "]", "}"):
                depth -= 1
            elif depth == 0 and token.string == ",":
                comma = True
            elif depth == 0 and token.string == "as":
                named = True
            elif depth == 0 and token.string == ":":
                if comma and not named:
                    inserts += [(start, "("), (end, ")")]
                after_except = False
            end = token.end
    except (tokenize.TokenError, SyntaxError):
        return None
    if not inserts:
        return None
    lines = text.split("\n")
    for (row, column), bracket in reversed(inserts):
        lines[row - 1] = lines[row - 1][:column] + bracket + lines[row - 1][column:]
    return "\n".join(lines)


def scan_python(path: str, text: str) -> List[Read]:
    tree = parse_python(text, path)
    return _direct_reads(path, tree) + settings_reads([(path, tree)])


# ---------------------------------------------------------------- JS / TS

_NAME = r"[A-Za-z_][A-Za-z0-9_]*"
_JS_ENV = r"(?:process\??\.env|import\.meta\.env|(?<![A-Za-z0-9_$])Bun\??\.env)"
# Deno reads through calls instead: Deno.env.get("X"), Deno.env.has("X")
_DENO_CALL = re.compile(r"(?<![A-Za-z0-9_$])Deno\??\.env\??\.(get|has)(?:\?\.)?\(")
_DENO_NAME = re.compile(r"\s*(['\"`])((?:(?!\1)[^\\\n])*)\1\s*,?\s*\)")
_JS_DOT = re.compile(_JS_ENV + r"\??\.(" + _NAME + r")(?![A-Za-z0-9_])")
_JS_BRACKET = re.compile(_JS_ENV + r"(?:\?\.)?\[\s*(['\"`])((?:(?!\1).)*)\1\s*\]")
_JS_ANY_BRACKET = re.compile(_JS_ENV + r"(?:\?\.)?\[")
# Vite and Astro fill these in on import.meta.env themselves; nobody sets them.
_VITE_BUILTINS = frozenset({"MODE", "DEV", "PROD", "SSR", "BASE_URL"})
_JS_DEFAULT = re.compile(r"\s*(?:\?\?|\|\|)\s*(['\"])((?:(?!\1).)*)\1")


# `= x` after a variable replaces it; "==", "=>", "??=", "||=" and "+=" do not
# match. "!" is TypeScript's non-null mark, which "!=" is told apart from by a space.
_JS_PLAIN_ASSIGN = re.compile(r"\s*(?:!(?=\s)\s*)?=(?![=>])")
_JS_DELETE = re.compile(r"(?<![A-Za-z0-9_$.])delete\b\s*\(?\s*(?:(?:globalThis|global|window)\??\.)?$")
_JS_MEMBER = re.compile(r"\s*(?:\?\.|\.|\[)")


def _js_only_written(code: str, start: int, end: int) -> bool:
    """Whether the variable at code[start:end] is assigned or deleted, not read."""
    if _JS_PLAIN_ASSIGN.match(code, end):
        return True
    return (_JS_DELETE.search(code[max(0, start - 40):start]) is not None
            and _JS_MEMBER.match(code, end) is None)


def _js_comment_line(line: str) -> bool:
    s = line.lstrip()
    return s.startswith("//") or s.startswith("*") or s.startswith("/*")


# const { A, B = "x", C: c } = process.env
_JS_ENV_ASSIGN = re.compile(
    r"=\s*(?:process\.env|import\.meta\.env|Bun\.env)(?![A-Za-z0-9_$]|\s*(?:\?\.|\.|\[))")
_JS_PATTERN_START = re.compile(r"(?:\b(?:const|let|var)\s*|[(,]\s*)(?=\{)")
_JS_PATTERN_LIMIT = 4000  # characters; longer than any destructuring list
_JS_ANNOTATED = re.compile(r"\}\s*:")
_JS_COMMENT = re.compile(r"[^\S\n]*(?://|/\*|\*)")
_JS_KEY = re.compile(
    r"(?:\[\s*)?(['\"])((?:(?!\1).)*)\1(?:\s*\])?(?=\s*(?::|=|$))"
    r"|([A-Za-z_$][A-Za-z0-9_$]*)(?=\s*(?::|=|$))")
_JS_KEY_DEFAULT = re.compile(
    r"(?:\s*:\s*[A-Za-z_$][A-Za-z0-9_$]*)?\s*=\s*(['\"`])((?:\\.|(?!\1)[^\\])*)\1\s*$")


def _js_scan(text: str, start: int, stop: str, limit: int) -> Tuple[int, List[Tuple[int, str]]]:
    """Walk from start to the first stop character outside brackets and strings.

    Returns (its index or -1, the comma-separated parts as (offset, code)),
    with comments removed from the code.
    """
    parts: List[Tuple[int, str]] = []
    code: List[str] = []
    first, depth, i = -1, 0, start
    while i < limit:
        c = text[i]
        if text.startswith("//", i):
            end = text.find("\n", i)
            i = limit if end < 0 else end
            continue
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = limit if end < 0 else end + 2
            code.append(" ")
            continue
        if depth == 0 and c == stop and not text.startswith("=>", i):
            parts.append((first, "".join(code).strip()))
            return i, parts
        if first < 0 and not c.isspace():
            first = i
        if c in "'\"`":
            end = i + 1
            while end < limit and text[end] != c:
                end += 2 if text[end] == "\\" else 1
            code.append(text[i:end + 1])
            i = end + 1
            continue
        if c in "{[(":
            depth += 1
        elif c in "}])":
            depth -= 1
            if depth < 0:
                break
        if c == "," and depth == 0:
            parts.append((first, "".join(code).strip()))
            code, first = [], -1
        else:
            code.append(c)
        i += 1
    return -1, parts


def _js_one_type(annotation: str) -> bool:
    """False when a comma ends the annotation first: `{ a }: Props, env = process.env`."""
    depth = 0
    for i, c in enumerate(annotation):
        if c in "{[(<":
            depth += 1
        elif c in "}])" or (c == ">" and annotation[i - 1:i] != "="):
            depth -= 1
        elif c in ",;" and depth <= 0:
            return False
    return True


def _js_commented(text: str, starts: List[int], at: int) -> bool:
    """Whether the line holding offset at is a comment line. starts: offset of each line."""
    return _JS_COMMENT.match(text, starts[bisect_right(starts, at) - 1]) is not None


def _js_pattern(text: str, starts: List[int], assign: int,
                seen: Dict[int, Tuple[int, List[Tuple[int, str]]]]) -> List[Tuple[int, str]]:
    """The entries of the { ... } that the '=' at assign destructures into, if any."""
    low = max(0, assign - _JS_PATTERN_LIMIT)
    before = text[low:assign].rstrip()
    if not before.endswith("}") and not _JS_ANNOTATED.search(before):
        return []  # `env = process.env`, the usual case: nothing to look for
    for m in _JS_PATTERN_START.finditer(text, low, assign):  # outermost first
        if _js_commented(text, starts, m.start()):
            continue
        start = m.end() + 1
        if start not in seen:  # where a brace closes does not depend on the '='
            seen[start] = _js_scan(text, start, "}", min(len(text), start + _JS_PATTERN_LIMIT))
        close, parts = seen[start]
        if not 0 <= close < assign:
            continue
        rest = text[close + 1:assign].lstrip()
        if rest.startswith(":"):  # a TypeScript annotation
            start = assign - len(rest) + 1
            if (_js_scan(text, start, "=", assign + 1)[0] != assign
                    or not _js_one_type(text[start:assign])):
                continue
        elif rest:
            continue
        return parts
    return []


def _js_destructured(path: str, text: str, assigns: Iterable["re.Match[str]"],
                     vite: bool = False) -> List[Read]:
    reads: List[Read] = []
    seen: Dict[int, Tuple[int, List[Tuple[int, str]]]] = {}
    starts = [0] + [m.end() for m in re.finditer("\n", text)]
    for assign in assigns:
        if _js_commented(text, starts, assign.start()):
            continue
        builtins = _VITE_BUILTINS if vite or "import." in assign.group() else frozenset()
        for offset, entry in _js_pattern(text, starts, assign.start(), seen):
            if not entry:
                continue
            lineno = bisect_right(starts, offset)
            key = _JS_KEY.match(entry)
            if key is None:  # ...rest or [computed]
                reads.append(Read(None, path, lineno, False))
                continue
            d = _JS_KEY_DEFAULT.match(entry, key.end())
            if d and d.group(1) == "`" and "${" in d.group(2):
                d = None
            name = key.group(2) if key.group(3) is None else key.group(3)
            if name in builtins:
                continue
            reads.append(Read(name, path, lineno, False, d.group(2) if d else None, bool(d)))
    return reads


# ---------------------------------------- const env = process.env

_JS_ALIAS = re.compile(
    r"\bconst\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*(?::[^=;\n]*)?=\s*(?:process\.env|import\.meta\.env|Bun\.env)"
    r"(?![A-Za-z0-9_$]|\s*(?:\?\.|\.|\[))")
_JS_TOKEN = re.compile(r"//|/\*|['\"`/{}]")
_JS_REGEX = re.compile(r"/(?![*/>])(?:\\.|\[(?:\\.|[^\]\\\n])*\]|[^/\\\[\n])+/")
_JS_BEFORE_REGEX = re.compile(r"(?:^|[(,=:\[!&|?{};+\-*%>~^]|\b(?:return|typeof|case))[ \t]*$")


def _js_code(text: str) -> str:
    """text with comments and the contents of strings and regexes blanked out.

    Offsets and newlines are kept, and so is the code inside `${...}`.
    """
    out = list(text)

    def blank(a: int, b: int) -> None:
        out[a:b] = [c if c == "\n" else " " for c in out[a:b]]

    def template(i: int) -> int:  # from inside a template to past its end or a ${
        j = i
        while j < len(text) and text[j] != "`":
            if text.startswith("${", j):
                braces.append(True)
                blank(i, j)
                return j + 2
            j += 2 if text[j] == "\\" else 1
        blank(i, j)
        return j + 1

    braces: List[bool] = []  # open braces; True for a ${ inside a template
    i = 0
    while True:
        m = _JS_TOKEN.search(text, i)
        if m is None:
            return "".join(out)
        token, i = m.group(), m.end()
        if token == "//":
            end = text.find("\n", i)
            end = len(text) if end < 0 else end
            blank(m.start(), end)
            i = end
        elif token == "/*":
            end = text.find("*/", i)
            end = len(text) if end < 0 else end + 2
            blank(m.start(), end)
            i = end
        elif token in ("'", '"'):
            j = i
            while j < len(text) and text[j] not in (token, "\n"):
                j += 2 if text[j] == "\\" else 1
            if j < len(text) and text[j] == token:  # else an apostrophe in JSX text
                blank(i, j)
                i = j + 1
        elif token == "`":
            i = template(i)
        elif token == "/":
            line = text[max(0, m.start() - 12):m.start()].rsplit("\n", 1)[-1]
            regex = _JS_REGEX.match(text, m.start())
            if regex and _JS_BEFORE_REGEX.search(line):
                blank(i, regex.end() - 1)
                i = regex.end()
        elif token == "{":
            braces.append(False)
        elif braces and braces.pop():
            i = template(i)


def _js_block_end(code: str, at: int) -> int:
    """Where the block holding offset at closes; the end of the file at top level."""
    depth = 0
    for m in re.compile(r"[{}]").finditer(code, at):
        depth += 1 if m.group() == "{" else -1
        if depth < 0:
            return m.start()
    return len(code)


def _js_block_start(code: str, at: int) -> int:
    """Where the block holding offset at opens; 0 at top level."""
    depth = 0
    for i in range(at - 1, -1, -1):
        if code[i] == "}":
            depth += 1
        elif code[i] == "{":
            if not depth:
                # keep the parameter list of a function body in view
                return code.rfind("\n", 0, i) + 1
            depth -= 1
    return 0


def _js_closing(code: str, at: int) -> int:
    """The offset of the bracket that closes the one around offset at, or -1."""
    depth = 0
    for m in re.compile(r"[(){}\[\]]").finditer(code, at):
        depth += 1 if m.group() in "([{" else -1
        if depth < 0:
            return m.start()
    return -1


def _js_rebound(code: str, name: str, start: int, end: int, aliases: Set[int]) -> bool:
    """Whether something else in code[start:end] may bind name again.

    This errs towards yes: the alias is then left alone, as if it were not one.
    """
    word = r"(?<![A-Za-z0-9_$.])" + re.escape(name) + r"(?![A-Za-z0-9_$])"
    for m in re.compile(word).finditer(code, start, end):
        before = code[max(start, m.start() - 40):m.start()].rstrip()
        after = code[m.end():m.end() + 40].lstrip()
        if re.search(r"\b(?:const|let|var|function|class|import)$", before):
            if m.start() not in aliases:
                return True
            continue
        if after.startswith("=>"):
            return True
        if after[:1] in (".", "[") or after.startswith("?."):
            continue
        # a parameter, or a name taken out of a pattern
        at = m.end()
        while True:
            close = _js_closing(code, at)
            if close < 0:
                break
            tail = code[close + 1:close + 120].lstrip()
            if code[close] == ")":
                head = code[max(0, code.rfind("\n", 0, m.start()) - 80):m.start()]
                if (re.match(r"(?:=>|\{|:[^;\n=]*(?:=>|\{))", tail)
                        and not re.search(r"\b(?:if|while|switch)\s*\([^()]*$", head)):
                    return True
                break
            if tail.startswith("=") and not tail.startswith(("==", "=>")):
                return True  # { env } = ... or [env] = ...
            at = close + 1
            if not tail.startswith((",", "}", "]", ")", ":")):
                break
    return False


def _js_aliased(path: str, text: str) -> List[Read]:
    """Reads through `const env = process.env`, within the block that declares it."""
    if not _JS_ALIAS.search(text):
        return []
    code = _js_code(text)
    if code.count("{") != code.count("}"):
        return []  # JSX text can mislead the blanking; block ends would be guesses
    found = list(_JS_ALIAS.finditer(code))
    declared = {m.start(1) for m in found}
    starts = [0] + [m.end() for m in re.finditer("\n", text)]
    reads: List[Read] = []
    covered: Set[int] = set()
    for alias in found:
        name, start = alias.group(1), alias.end()
        vite = "import." in alias.group()
        end = _js_block_end(code, start)
        if _js_rebound(code, name, _js_block_start(code, alias.start()), end, declared):
            continue
        word = r"(?<![A-Za-z0-9_$])(?<![^.]\.)(?<!^\.)" + re.escape(name)
        use = re.compile(word + r"(?:\s*(?:\?\.|\.)\s*(" + _NAME + r")(?![A-Za-z0-9_$]|\s*\()"
                         r"|\s*(?:\?\.)?\[)")
        for m in use.finditer(code, start, end):
            if m.start() in covered:
                continue
            covered.add(m.start())
            line, key, after = bisect_right(starts, m.start()), m.group(1), m.end()
            close = after if key is not None else _js_closing(code, after) + 1
            if close and _js_only_written(code, m.start(), close):
                continue
            if key is None:
                literal = re.compile(r"\s*(['\"`])((?:(?!\1).)*)\1\s*\]").match(text, after)
                if literal is None or "${" in literal.group(2):
                    reads.append(Read(None, path, line, False))
                    continue
                key, after = literal.group(2), literal.end()
            if vite and key in _VITE_BUILTINS:
                continue
            d = _JS_DEFAULT.match(text, after)
            reads.append(Read(key, path, line, False, d.group(2) if d else None, bool(d)))
        assign = re.compile(r"=\s*" + re.escape(name) + r"(?![A-Za-z0-9_$]|\s*(?:\?\.|\.|\[|\())")
        reads += _js_destructured(path, text, assign.finditer(code, start, end), vite)
    return reads


_JS_MARKUP = re.compile(r"</[A-Za-z>]|/>")


def _js_has_markup(path: str, text: str) -> bool:
    """Whether the file may hold JSX or HTML text, where a quote, "//" or "/*"
    is just text and blanking from it would hide real reads."""
    ext = os.path.splitext(path)[1].lower()
    if ext in (".ts", ".mts", ".cts"):
        return False  # TypeScript allows no JSX here
    return ext not in (".js", ".mjs", ".cjs") or _JS_MARKUP.search(text) is not None


def scan_js(path: str, text: str) -> List[Read]:
    reads: List[Read] = []
    code = None  # text without comments and strings, worked out only if needed
    offset = 0
    for lineno, whole in enumerate(text.splitlines(True), 1):
        start, offset = offset, offset + len(whole)
        line = whole.splitlines()[0]
        if _js_comment_line(line) or "env" not in line:
            continue
        if code is None:
            code = text if _js_has_markup(path, text) else _js_code(text)
            if code.count("{") != code.count("}"):
                code = text  # misread somewhere; keep every match

        def written(m: "re.Match[str]") -> bool:  # not in a comment or a string
            return code[start + m.start()] != " "

        def only_written(m: "re.Match[str]") -> bool:
            return _js_only_written(code, start + m.start(), start + m.end())

        covered: List[Tuple[int, int]] = []
        for m in filter(written, _JS_DOT.finditer(line)):
            if only_written(m):
                continue
            if m.group().startswith("import.") and m.group(1) in _VITE_BUILTINS:
                covered.append((m.start(), m.end()))
                continue
            d = _JS_DEFAULT.match(line, m.end())
            reads.append(Read(m.group(1), path, lineno, False, d.group(2) if d else None, bool(d)))
            covered.append((m.start(), m.end()))
        for m in filter(written, _JS_BRACKET.finditer(line)):
            quote, name = m.group(1), m.group(2)
            covered.append((m.start(), m.end()))
            if only_written(m) or m.group().startswith("import.") and name in _VITE_BUILTINS:
                continue
            if quote == "`" and "${" in name:
                reads.append(Read(None, path, lineno, False))
                continue
            d = _JS_DEFAULT.match(line, m.end())
            reads.append(Read(name, path, lineno, False, d.group(2) if d else None, bool(d)))
        for m in filter(written, _JS_ANY_BRACKET.finditer(line)):
            if not any(a <= m.start() < b for a, b in covered):
                close = _js_closing(code, start + m.end()) + 1  # past the "]"
                if not (close and _js_only_written(code, start + m.start(), close)):
                    reads.append(Read(None, path, lineno, False))
        for m in filter(written, _DENO_CALL.finditer(line)):
            # matched against the whole text: formatters wrap long calls
            arg = _DENO_NAME.match(text, start + m.end())
            if arg is None or (arg.group(1) == "`" and "${" in arg.group(2)):
                reads.append(Read(None, path, lineno, False))
                continue
            d = _JS_DEFAULT.match(text, arg.end()) if m.group(1) == "get" else None
            reads.append(Read(arg.group(2), path, lineno, False, d.group(2) if d else None, bool(d)))
    return (reads + _js_destructured(path, text, _JS_ENV_ASSIGN.finditer(text))
            + _js_aliased(path, text))


# ---------------------------------------------------------------- Go

_GO_LITERAL = re.compile(r"(?:os\.(?:Getenv|LookupEnv)|\bsyscall\.Getenv)\(\s*\"([^\"\\]*)\"\s*\)")
_GO_ANY = re.compile(r"(?:os\.(?:Getenv|LookupEnv)|\bsyscall\.Getenv)\(")
# os.ExpandEnv and the one string it is given, interpreted or raw
_GO_EXPAND = re.compile(r"\bos\.ExpandEnv\(")
_GO_EXPANDED = re.compile(r"\s*(?:\"((?:\\.|[^\"\\\n])*)\"|`([^`]*)`)\s*,?\s*\)")
# ${X} or $X; the last branch steps over "$$", "$1" and the like, as Go does
_GO_REFERENCE = re.compile(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*)|.)", re.ASCII | re.S)
# Comments, then the three kinds of literal, so that none is read inside another.
_GO_SKIP = re.compile(
    r"//[^\n]*|/\*.*?(?:\*/|\Z)|\"(?:\\.|[^\"\\\n])*\"?|`[^`]*`?|'(?:\\.|[^'\\\n])*'?", re.S)


def _go_code(text: str) -> str:
    """text with comments and literals blanked out; offsets and newlines kept."""
    return _GO_SKIP.sub(lambda m: re.sub(r"[^\n]", " ", m.group()), text)


def scan_go(path: str, text: str) -> List[Read]:
    reads: List[Read] = []
    code = _go_code(text).split("\n")
    offset = 0
    for lineno, (line, bare) in enumerate(zip(text.split("\n"), code), 1):
        start, offset = offset, offset + len(line) + 1
        def written(m: "re.Match[str]") -> bool:  # not in a comment or a string
            return bare[m.start()] != " "

        spans: List[Tuple[int, int]] = []
        for m in filter(written, _GO_LITERAL.finditer(line)):
            reads.append(Read(m.group(1), path, lineno, False))
            spans.append((m.start(), m.end()))
        for m in filter(written, _GO_ANY.finditer(line)):
            if not any(a <= m.start() < b for a, b in spans):
                reads.append(Read(None, path, lineno, False))
        for m in filter(written, _GO_EXPAND.finditer(line)):
            # matched against the whole text: a raw string can run over lines
            arg = _GO_EXPANDED.match(text, start + m.end())
            if arg is None:
                reads.append(Read(None, path, lineno, False))
                continue
            for ref in _GO_REFERENCE.finditer(arg.group(1) if arg.group(2) is None else arg.group(2)):
                name = ref.group(1) or ref.group(2)
                if name:
                    reads.append(Read(name, path, lineno, False))
    return reads


# ---------------------------------------------------------------- entry


def scan_reads(root: str, excludes: Sequence[str] = DEFAULT_EXCLUDES,
               skipped: Optional[List[str]] = None) -> Tuple[List[Read], int]:
    """Return (reads, number of files scanned). Unparseable Python files are appended to skipped."""
    reads: List[Read] = []
    count = 0
    trees: List[Tuple[str, ast.AST]] = []  # settings classes can span files
    rust: List[Tuple[str, str]] = []  # constants can be declared in another file
    jvm: List[Tuple[str, str]] = []  # and so can Java and Kotlin ones
    csharp: List[Tuple[str, str]] = []
    msbuild_static = False  # System.Environment imported by a project file
    base = os.path.abspath(root)
    rel_base = base if os.path.isdir(base) else os.path.dirname(base)
    for path in iter_source_files(root, excludes):
        rel = os.path.relpath(path, rel_base).replace(os.sep, "/")
        ext = os.path.splitext(path)[1].lower()
        name = os.path.basename(path)
        if is_msbuild_file(name):  # settings, not code: not counted as scanned
            with open(path, "rb") as fh:
                data = fh.read()
            try:
                msbuild_static = msbuild_imports(data) or msbuild_static
            except (ET.ParseError, LookupError, ValueError):  # LookupError: unknown encoding
                if skipped is not None and b"System.Environment" in data:
                    skipped.append(rel)
            continue
        text = _read_text(path)
        if ext in TEMPLATE_EXT and not is_compose_file(name):
            # YAML and other templates count as code only when they have ERB tags
            if "<%" not in text:
                continue
        count += 1
        if ext in PY_EXT:
            try:
                tree = parse_python(text, rel)
                trees.append((rel, tree))
            except SyntaxError:
                if skipped is not None:
                    skipped.append(rel)
        elif ext in JS_EXT:
            reads.extend(scan_js(rel, text))
        elif ext in SHELL_EXT or (not ext and has_shell_shebang(text.partition("\n")[0])):
            reads.extend(scan_shell(rel, text))
        elif ext in GO_EXT:
            reads.extend(scan_go(rel, text))
        elif is_compose_file(name):
            reads.extend(scan_compose(rel, text))
        elif ext in RUST_EXT:
            rust.append((rel, text))
        elif ext in JVM_EXT:
            jvm.append((rel, text))
        elif ext in CS_EXT:
            csharp.append((rel, text))
        elif ext in PHP_EXT:
            reads.extend(scan_php(rel, text))
        elif ext in RUBY_EXT or name in RUBY_FILES:
            reads.extend(scan_ruby(rel, text))
        elif ext in TEMPLATE_EXT:
            reads.extend(scan_template(rel, text))
    shared = constants([text for _, text in rust])
    built = build_variables([text for _, text in rust])
    for rel, text in rust:
        reads.extend(scan_rust(rel, text, shared, built))
    named = jvm_constants(jvm)
    for rel, text in jvm:
        reads.extend(scan_jvm(rel, text, named))
    cs_named = cs_constants(csharp)
    bare = msbuild_static or imports_globally(csharp)
    for rel, text in csharp:
        reads.extend(scan_csharp(rel, text, cs_named, bare))
    reads.extend(_project_reads(trees))
    reads.extend(settings_reads(trees))
    return reads, count
