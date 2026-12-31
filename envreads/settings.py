"""Variables that pydantic settings classes read, worked out from their fields."""

from __future__ import annotations

import ast
from typing import Dict, List, Optional, Sequence, Set, Tuple, Iterator

from .model import Read

_UNKNOWN = object()  # an option or alias that is not written as a literal
_OPTIONS = ("env_prefix", "env_nested_delimiter", "case_sensitive", "alias_generator")


class _Class:
    def __init__(self) -> None:
        self.settings = False  # derives from BaseSettings
        self.v1 = False
        self.options: Dict[str, object] = {}
        self.fields: Dict[str, Tuple["_Module", ast.AnnAssign]] = {}
        self.ancestors: Set[int] = set()  # ids of the settings classes it extends


def _statements(tree: ast.AST) -> Iterator[ast.AST]:
    """The tree's statements in source order. Classes and imports are always
    statements, and leaving expressions unvisited is much quicker than ast.walk."""
    stack = [tree]
    while stack:
        node = stack.pop()
        yield node
        children: list = []
        for name in ("body", "handlers", "orelse", "finalbody", "cases"):
            value = getattr(node, name, None)
            if isinstance(value, list):
                children.extend(value)
        stack.extend(reversed(children))


class _Module:
    """The classes and imports of one file."""

    def __init__(self, path: str, tree: ast.AST) -> None:
        self.path = path
        self.tree = tree
        self.classes: List[ast.ClassDef] = []
        # local name -> its (line, class or (level, module, name) import), in line order
        self.names: Dict[str, List[Tuple[int, object]]] = {}
        self.pydantic: Dict[str, bool] = {}  # spelling of BaseSettings -> is pydantic v1
        for node in _statements(tree):
            if isinstance(node, ast.ClassDef):
                self.classes.append(node)
                self.names.setdefault(node.name, []).append((node.lineno, node))
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    bound = alias.asname or alias.name
                    pydantic = node.module in ("pydantic", "pydantic_settings", "pydantic.v1")
                    if node.level == 0 and pydantic and alias.name == "BaseSettings":
                        self.pydantic[bound] = node.module != "pydantic_settings"
                    else:
                        source = (node.level, node.module or "", alias.name)
                        self.names.setdefault(bound, []).append((node.lineno, source))
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name in ("pydantic", "pydantic_settings"):
                        module = alias.asname or alias.name
                        self.pydantic[module + ".BaseSettings"] = alias.name == "pydantic"
        self.classes.sort(key=lambda n: n.lineno)
        for bindings in self.names.values():
            bindings.sort(key=lambda b: b[0])


class _Project:
    def __init__(self, modules: Sequence[_Module]) -> None:
        self.paths = {m.path: m for m in modules}
        self.by_file: Dict[str, List[_Module]] = {}
        for m in modules:
            parts = m.path[:-3].split("/") if m.path.endswith(".py") else m.path.split("/")
            if parts[-1] == "__init__" and len(parts) > 1:
                parts = parts[:-1]
            self.by_file.setdefault(parts[-1], []).append(m)
        self.evaluated: Dict[int, _Class] = {}

    def module(self, importer: _Module, level: int, dotted: str) -> Optional[_Module]:
        """The scanned file an import names, if exactly one fits best."""
        want = dotted.split(".") if dotted else []
        if level:
            here = importer.path.split("/")[:-1]
            if level - 1 > len(here):
                return None
            stem = "/".join(here[: len(here) - (level - 1)] + want)
            for path in (stem + ".py", (stem + "/" if stem else "") + "__init__.py"):
                if path in self.paths:
                    return self.paths[path]
            return None
        if not want:
            return None
        suffixes = ("/".join(want) + ".py", "/".join(want) + "/__init__.py")
        found = [m for m in self.by_file.get(want[-1], ())
                 if any(m.path == s or m.path.endswith("/" + s) for s in suffixes)]

        def shared(m: _Module) -> int:
            count = 0
            for one, two in zip(m.path.split("/"), importer.path.split("/")):
                if one != two:
                    break
                count += 1
            return count

        found.sort(key=shared, reverse=True)
        if len(found) > 1 and shared(found[0]) == shared(found[1]):
            return None
        return found[0] if found else None

    def find(self, module: _Module, name: str, before: Optional[int] = None,
             seen: Optional[Set[Tuple[str, str]]] = None) -> Optional[Tuple[_Module, ast.ClassDef]]:
        """The class this file calls name, as bound above line before if it is."""
        bindings = module.names.get(name)
        if not bindings:
            return None
        earlier = [b for b in bindings if before is not None and b[0] < before]
        target = (earlier or bindings)[-1][1]
        if isinstance(target, ast.ClassDef):
            return module, target
        seen = set() if seen is None else seen
        if (module.path, name) in seen:
            return None
        seen.add((module.path, name))
        level, dotted, original = target  # type: ignore[misc]
        source = self.module(module, level, dotted)
        return self.find(source, original, None, seen) if source else None

    def evaluate(self, module: _Module, node: ast.ClassDef) -> _Class:
        """The fields and options of a class, including what it inherits."""
        if id(node) in self.evaluated:
            return self.evaluated[id(node)]
        cls = self.evaluated[id(node)] = _Class()  # placeholder stops cycles
        parents: List[_Class] = []
        for base in node.bases:
            dotted = _tail(base)
            if isinstance(base, ast.Attribute) and isinstance(base.value, ast.Name):
                dotted = base.value.id + "." + base.attr
            if dotted in module.pydantic:
                cls.settings, cls.v1 = True, module.pydantic[dotted]
                continue
            found = self.find(module, dotted, node.lineno)
            if found and found[1] is not node:
                parent = self.evaluate(*found)
                parents.append(parent)
                if parent.settings:
                    cls.settings, cls.v1 = True, parent.v1
                    cls.ancestors |= parent.ancestors | {id(found[1])}
        for parent in reversed(parents):
            cls.options.update(parent.options)
            cls.fields.update(parent.fields)
        cls.options.update(_options(node))
        for stmt in node.body:
            if not isinstance(stmt, ast.AnnAssign) or not isinstance(stmt.target, ast.Name):
                continue
            name = stmt.target.id
            annotation = stmt.annotation
            if isinstance(annotation, ast.Subscript):
                annotation = annotation.value
            if name.startswith("_") or name == "model_config" or _tail(annotation) == "ClassVar":
                continue
            cls.fields[name] = (module, stmt)
        return cls


def _tail(node: ast.AST) -> str:
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _literal(node: ast.AST) -> object:
    try:
        return ast.literal_eval(node)
    except ValueError:
        return _UNKNOWN


def _options(node: ast.ClassDef) -> Dict[str, object]:
    """Settings options from class keywords, model_config and class Config."""
    found: Dict[str, object] = {}
    pairs: List[Tuple[str, ast.expr]] = [(k.arg, k.value) for k in node.keywords if k.arg]
    for stmt in node.body:
        if isinstance(stmt, ast.ClassDef) and stmt.name == "Config":
            for item in stmt.body:
                if isinstance(item, ast.Assign):
                    pairs += [(t.id, item.value) for t in item.targets if isinstance(t, ast.Name)]
        elif isinstance(stmt, (ast.Assign, ast.AnnAssign)) and stmt.value is not None:
            targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]
            if not any(_tail(t) == "model_config" for t in targets):
                continue
            value = stmt.value
            if isinstance(value, ast.Call):
                pairs += [(k.arg, k.value) for k in value.keywords if k.arg]
            elif isinstance(value, ast.Dict):
                pairs += [(k.value, v) for k, v in zip(value.keys, value.values)
                          if isinstance(k, ast.Constant)]
    for name, value in pairs:
        if name in _OPTIONS:
            found[name] = _literal(value)
    return found


def _field_call(stmt: ast.AnnAssign) -> Tuple[Optional[ast.Call], Optional[ast.expr]]:
    """(the Field(...) call if any, the plain default if any)."""
    if isinstance(stmt.value, ast.Call) and _tail(stmt.value.func) == "Field":
        return stmt.value, None
    annotation = stmt.annotation
    if isinstance(annotation, ast.Subscript) and _tail(annotation.value) == "Annotated":
        inside = annotation.slice
        if isinstance(inside, ast.Index):  # Python 3.8
            inside = inside.value  # type: ignore[attr-defined]
        for item in getattr(inside, "elts", [])[1:]:
            if isinstance(item, ast.Call) and _tail(item.func) == "Field":
                return item, stmt.value
    return None, stmt.value


def _allows_none(annotation: ast.expr) -> bool:
    text = ast.dump(annotation)
    return "'Optional'" in text or "value=None" in text or "id='Any'" in text


def _names(value: ast.expr) -> List[object]:
    """Variable names given by an alias: a string, a list, or AliasChoices."""
    if isinstance(value, ast.Call) and _tail(value.func) == "AliasChoices":
        items = value.args
    elif isinstance(value, (ast.List, ast.Tuple)):
        items = value.elts
    else:
        items = [value]
    names = [_literal(item) for item in items]
    return names if names and all(isinstance(n, str) for n in names) else [_UNKNOWN]


def _read(cls: _Class, name: str, stmt: ast.AnnAssign, path: str) -> Read:
    call, default = _field_call(stmt)
    keywords = {k.arg: k.value for k in call.keywords if k.arg} if call else {}
    factory = "default_factory" in keywords
    if call:
        if call.args:
            default = call.args[0]
        default = keywords.get("default", default)
    if isinstance(default, ast.Constant) and default.value is Ellipsis:
        default = None
    has_default = factory or default is not None
    required = not has_default and not (cls.v1 and _allows_none(stmt.annotation))
    text = None
    if isinstance(default, ast.Constant) and type(default.value) in (str, int, float):
        text = str(default.value)

    number = text is not None and not isinstance(default.value, str)

    prefix = cls.options.get("env_prefix", "")
    alias = keywords.get("env") if cls.v1 else keywords.get("validation_alias", keywords.get("alias"))
    if alias is not None:
        names = _names(alias)
    elif "alias_generator" in cls.options and not cls.v1:
        names = [_UNKNOWN]
    else:
        names = [prefix + name] if isinstance(prefix, str) else [_UNKNOWN]

    if _UNKNOWN in names:
        return Read(None, path, stmt.lineno, False)
    any_case = cls.options.get("case_sensitive") is not True
    delimiter = cls.options.get("env_nested_delimiter")
    return Read(str(names[0]), path, stmt.lineno, required, text, has_default,
                number=number, any_case=any_case, choices=tuple(str(n) for n in names[1:]),
                nested=delimiter if isinstance(delimiter, str) and delimiter else None)


def settings_reads(files: Sequence[Tuple[str, ast.AST]]) -> List[Read]:
    """Reads declared by the settings classes in these (path, tree) files."""
    modules = [_Module(path, tree) for path, tree in files]
    if not any(m.pydantic for m in modules):
        return []
    project = _Project(modules)
    found: List[Tuple[_Module, ast.ClassDef, _Class]] = []
    for module in modules:
        for node in module.classes:
            cls = project.evaluate(module, node)
            if cls.settings:
                found.append((module, node, cls))

    # A base whose subclasses change the prefix is only read under its own
    # names if something creates it.
    reprefixed: Set[int] = set()
    for _, _, cls in found:
        for _, node, parent in found:
            if id(node) in cls.ancestors and \
                    cls.options.get("env_prefix") != parent.options.get("env_prefix"):
                reprefixed.add(id(node))
    # walking every expression is slow, so only when some base is in question
    called = {_tail(n.func) for m in modules for n in ast.walk(m.tree)
              if isinstance(n, ast.Call)} if reprefixed else set()

    reads: Dict[Read, None] = {}  # inherited fields repeat; keep one of each
    for _, node, cls in found:
        if id(node) in reprefixed and node.name not in called:
            continue
        for name, (module, stmt) in cls.fields.items():
            nested = project.find(module, _tail(stmt.annotation), stmt.lineno)
            if nested and project.evaluate(*nested).settings:
                continue  # a nested settings class reads its own variables
            reads[_read(cls, name, stmt, module.path)] = None
    return list(reads)


def _defined(tree: ast.AST) -> Set[str]:
    """Names a file binds itself at top level, which hide an imported one."""
    names: Set[str] = set()
    for node in getattr(tree, "body", []):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update(a.asname or a.name for a in node.names if a.name != "*")
    return names


def imported_names(files: Sequence[Tuple[str, ast.AST]],
                   own: Dict[str, Dict[str, object]]) -> Dict[str, Dict[str, object]]:
    """The names each file gets by importing them from a file that has them.

    own maps a path to the names it has directly, each with whatever the caller
    knows about it. Follows `from x import name`
    and `from x import *` through any number of the scanned files.
    """
    shared: Dict[str, Dict[str, object]] = {}
    if not any(own.values()):
        return shared
    modules = [_Module(path, tree) for path, tree in files]
    project = _Project(modules)
    links: List[Tuple[str, str, str, str]] = []  # (importer, source, name there, name here)
    for module in modules:
        for bound, bindings in module.names.items():
            for _, target in bindings:
                if isinstance(target, tuple):
                    level, dotted, original = target
                    source = project.module(module, level, dotted)
                    if source:
                        links.append((module.path, source.path, original, bound))
    hidden = {path: _defined(tree) for path, tree in files}
    changed = True
    while changed:
        changed = False
        for importer, source, original, bound in links:
            there = {**shared.get(source, {}), **own.get(source, {})}
            if original == "*":
                got = {n: v for n, v in there.items() if n not in hidden[importer]}
            else:
                got = {bound: there[original]} if original in there else {}
            if not got.keys() <= shared.get(importer, {}).keys():
                shared.setdefault(importer, {}).update(got)
                changed = True
    return shared


def resolve_names(reads: Sequence[Read], documented: Sequence[str]) -> List[Read]:
    """Give settings reads the spelling the documenting files use.

    Settings match names without case unless told otherwise, accept any of a
    field's alias choices, and fill nested models from NAME__KEY variables.
    """
    out: List[Read] = []
    for r in reads:
        if r.name is None or not (r.any_case or r.choices or r.nested):
            out.append(r)
            continue
        fold = str.casefold if r.any_case else str
        spelled: Dict[str, List[str]] = {}
        for doc in documented:
            spelled.setdefault(fold(doc), []).append(doc)
        matches: List[str] = []
        for choice in (r.name,) + r.choices:
            found = spelled.get(fold(choice), [])
            matches += sorted(found, key=lambda d: d != choice)[:1]
        inner: List[str] = []
        if r.nested:
            for choice in (r.name,) + r.choices:
                start = fold(choice + r.nested)
                inner += [d for key, ds in sorted(spelled.items()) if key.startswith(start) for d in ds[:1]]
        unmatched = r.name.upper() if r.any_case else r.name
        if matches:
            out.append(_renamed(r, matches[0]))
        elif not inner:
            out.append(_renamed(r, unmatched))
        out += [Read(name, r.path, r.line, False) for name in matches[1:] + inner]
    return out


def _renamed(r: Read, name: str) -> Read:
    return Read(name, r.path, r.line, r.required, r.default, r.has_default, number=r.number)
