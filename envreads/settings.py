"""Variables that pydantic settings classes read, worked out from their fields."""

from __future__ import annotations

import ast
from typing import Dict, List, Optional, Sequence, Set, Tuple

from .model import Read

_UNKNOWN = object()  # an option or alias that is not written as a literal
_OPTIONS = ("env_prefix", "env_nested_delimiter", "case_sensitive", "alias_generator")


class _Class:
    def __init__(self, v1: bool) -> None:
        self.v1 = v1
        self.options: Dict[str, object] = {}
        self.fields: Dict[str, ast.AnnAssign] = {}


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


def _settings_classes(tree: ast.AST) -> Tuple[Dict[str, _Class], Set[str]]:
    """Classes deriving from BaseSettings in this file, and those used only as bases."""
    bases: Dict[str, bool] = {}  # dotted name -> is pydantic v1
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0:
            if node.module in ("pydantic", "pydantic_settings", "pydantic.v1"):
                for alias in node.names:
                    if alias.name == "BaseSettings":
                        bases[alias.asname or alias.name] = node.module != "pydantic_settings"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in ("pydantic", "pydantic_settings"):
                    module = alias.asname or alias.name
                    bases[module + ".BaseSettings"] = alias.name == "pydantic"
    classes: Dict[str, _Class] = {}
    parents: Set[str] = set()
    if not bases:
        return classes, parents
    defs = sorted((n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)), key=lambda n: n.lineno)
    for node in defs:
        inherited: List[_Class] = []
        v1: Optional[bool] = None
        for base in node.bases:
            dotted = _tail(base)
            if isinstance(base, ast.Attribute) and isinstance(base.value, ast.Name):
                dotted = base.value.id + "." + base.attr
            if dotted in bases:
                v1 = bases[dotted]
            elif dotted in classes:
                inherited.append(classes[dotted])
                parents.add(dotted)
                v1 = classes[dotted].v1
        if v1 is None:
            continue
        cls = _Class(v1)
        for parent in reversed(inherited):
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
            cls.fields[name] = stmt
        classes[node.name] = cls
    called = {_tail(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
    return classes, parents - called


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


def settings_reads(tree: ast.AST, path: str) -> List[Read]:
    classes, only_bases = _settings_classes(tree)
    reads: List[Read] = []
    for class_name, cls in classes.items():
        if class_name in only_bases:
            continue
        for name, stmt in cls.fields.items():
            annotation = stmt.annotation
            if _tail(annotation) in classes:
                continue  # a nested settings class reads its own variables
            reads.append(_read(cls, name, stmt, path))
    return reads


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
