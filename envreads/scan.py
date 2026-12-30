"""Find environment-variable reads in source files. Nothing is imported or run."""

from __future__ import annotations

import ast
import os
import re
from typing import Dict, Iterable, Iterator, List, Optional, Sequence, Set, Tuple

from .compose import is_compose_file, scan_compose
from .model import Read
from .settings import imported_names, settings_reads

DEFAULT_EXCLUDES = (
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", "env",
    ".tox", ".mypy_cache", ".pytest_cache", "dist", "build", "vendor", ".next",
    "site-packages", ".eggs", "target",
)

PY_EXT = {".py"}
JS_EXT = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte"}
GO_EXT = {".go"}


def iter_source_files(root: str, excludes: Sequence[str]) -> Iterator[str]:
    root = os.path.abspath(root)
    if os.path.isfile(root):
        yield root
        return
    excl = set(excludes)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in excl)
        for name in sorted(filenames):
            ext = os.path.splitext(name)[1].lower()
            if ext in PY_EXT or ext in JS_EXT or ext in GO_EXT or is_compose_file(name):
                yield os.path.join(dirpath, name)


def _read_text(path: str) -> str:
    with open(path, "rb") as fh:
        return fh.read().decode("utf-8-sig", errors="replace")


# ---------------------------------------------------------------- Python


class _PyVisitor(ast.NodeVisitor):
    def __init__(self, path: str) -> None:
        self.path = path
        self.os_names: Set[str] = set()  # names bound to the os module
        self.environ_names: Set[str] = set()  # names bound to os.environ
        self.getenv_names: Set[str] = set()  # names bound to os.getenv
        self.decouple_names: Set[str] = set()  # names bound to the decouple module
        self.config_names: Set[str] = set()  # names that call into python-decouple
        self.factory_names: Set[str] = set()  # names bound to Config or AutoConfig
        self.reads: List[Read] = []

    # -- imports
    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            if alias.name == "os":
                self.os_names.add(alias.asname or "os")
            elif alias.name == "decouple":
                self.decouple_names.add(alias.asname or "decouple")

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module == "os" and node.level == 0:
            for alias in node.names:
                bound = alias.asname or alias.name
                if alias.name == "environ":
                    self.environ_names.add(bound)
                elif alias.name == "getenv":
                    self.getenv_names.add(bound)
        elif node.module == "decouple" and node.level == 0:
            for alias in node.names:
                if alias.name == "config":
                    self.config_names.add(alias.asname or "config")
                elif alias.name in ("Config", "AutoConfig"):
                    self.factory_names.add(alias.asname or alias.name)

    def _bind_config(self, value: Optional[ast.expr], targets: Sequence[ast.expr]) -> None:
        if isinstance(value, ast.Call) and self._is_decouple(value.func, self.factory_names,
                                                             ("Config", "AutoConfig")):
            self.config_names.update(t.id for t in targets if isinstance(t, ast.Name))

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

    def _is_decouple(self, node: ast.AST, names: Set[str], attrs: Tuple[str, ...]) -> bool:
        if isinstance(node, ast.Name):
            return node.id in names
        return (
            isinstance(node, ast.Attribute)
            and node.attr in attrs
            and isinstance(node.value, ast.Name)
            and node.value.id in self.decouple_names
        )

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

    # -- reads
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
        if self._is_decouple(func, self.config_names, ("config",)):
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


def _visit(path: str, tree: ast.AST, inherited: Iterable[str] = ()) -> _PyVisitor:
    visitor = _PyVisitor(path)
    visitor.config_names.update(inherited)
    visitor.visit(tree)
    return visitor


def _direct_reads(path: str, tree: ast.AST) -> List[Read]:
    return _visit(path, tree).reads


def _project_reads(trees: Sequence[Tuple[str, ast.AST]]) -> List[Read]:
    """Direct reads of every file, following decouple's config between files."""
    visitors = {path: _visit(path, tree) for path, tree in trees}
    shared = imported_names(trees, {path: v.config_names for path, v in visitors.items()})
    for path, tree in trees:
        if shared.get(path):
            visitors[path] = _visit(path, tree, shared[path])
    return [read for path, _ in trees for read in visitors[path].reads]


def scan_python(path: str, text: str) -> List[Read]:
    tree = ast.parse(text, filename=path)
    return _direct_reads(path, tree) + settings_reads([(path, tree)])


# ---------------------------------------------------------------- JS / TS

_NAME = r"[A-Za-z_][A-Za-z0-9_]*"
_JS_DOT = re.compile(r"(?:process\.env|import\.meta\.env)\.(" + _NAME + r")(?![A-Za-z0-9_])")
_JS_BRACKET = re.compile(r"(?:process\.env|import\.meta\.env)\[\s*(['\"`])((?:(?!\1).)*)\1\s*\]")
_JS_ANY_BRACKET = re.compile(r"(?:process\.env|import\.meta\.env)\[")
_JS_DEFAULT = re.compile(r"\s*(?:\?\?|\|\|)\s*(['\"])((?:(?!\1).)*)\1")


def _js_comment_line(line: str) -> bool:
    s = line.lstrip()
    return s.startswith("//") or s.startswith("*") or s.startswith("/*")


def scan_js(path: str, text: str) -> List[Read]:
    reads: List[Read] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if _js_comment_line(line):
            continue
        covered: List[Tuple[int, int]] = []
        for m in _JS_DOT.finditer(line):
            d = _JS_DEFAULT.match(line, m.end())
            reads.append(Read(m.group(1), path, lineno, False, d.group(2) if d else None, bool(d)))
            covered.append((m.start(), m.end()))
        for m in _JS_BRACKET.finditer(line):
            quote, name = m.group(1), m.group(2)
            covered.append((m.start(), m.end()))
            if quote == "`" and "${" in name:
                reads.append(Read(None, path, lineno, False))
                continue
            d = _JS_DEFAULT.match(line, m.end())
            reads.append(Read(name, path, lineno, False, d.group(2) if d else None, bool(d)))
        for m in _JS_ANY_BRACKET.finditer(line):
            if not any(a <= m.start() < b for a, b in covered):
                reads.append(Read(None, path, lineno, False))
    return reads


# ---------------------------------------------------------------- Go

_GO_LITERAL = re.compile(r"os\.(?:Getenv|LookupEnv)\(\s*\"([^\"\\]*)\"\s*\)")
_GO_ANY = re.compile(r"os\.(?:Getenv|LookupEnv)\(")


def scan_go(path: str, text: str) -> List[Read]:
    reads: List[Read] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("//"):
            continue
        spans: List[Tuple[int, int]] = []
        for m in _GO_LITERAL.finditer(line):
            reads.append(Read(m.group(1), path, lineno, False))
            spans.append((m.start(), m.end()))
        for m in _GO_ANY.finditer(line):
            if not any(a <= m.start() < b for a, b in spans):
                reads.append(Read(None, path, lineno, False))
    return reads


# ---------------------------------------------------------------- entry


def scan_reads(root: str, excludes: Sequence[str] = DEFAULT_EXCLUDES,
               skipped: Optional[List[str]] = None) -> Tuple[List[Read], int]:
    """Return (reads, number of files scanned). Unparseable Python files are appended to skipped."""
    reads: List[Read] = []
    count = 0
    trees: List[Tuple[str, ast.AST]] = []  # settings classes can span files
    base = os.path.abspath(root)
    rel_base = base if os.path.isdir(base) else os.path.dirname(base)
    for path in iter_source_files(root, excludes):
        rel = os.path.relpath(path, rel_base).replace(os.sep, "/")
        ext = os.path.splitext(path)[1].lower()
        text = _read_text(path)
        count += 1
        if ext in PY_EXT:
            try:
                tree = ast.parse(text, filename=rel)
                trees.append((rel, tree))
            except SyntaxError:
                if skipped is not None:
                    skipped.append(rel)
        elif ext in JS_EXT:
            reads.extend(scan_js(rel, text))
        elif ext in GO_EXT:
            reads.extend(scan_go(rel, text))
        elif is_compose_file(os.path.basename(path)):
            reads.extend(scan_compose(rel, text))
    reads.extend(_project_reads(trees))
    reads.extend(settings_reads(trees))
    return reads, count
