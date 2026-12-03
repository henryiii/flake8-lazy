"""Internal AST helpers for flake8-lazy."""

from __future__ import annotations

__lazy_modules__ = ["ast", "importlib.util", "pathlib"]

import ast
import sys
from importlib.util import resolve_name
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Self

__all__ = [
    "FStringModule",
    "bound_name_for_import",
    "collect_loaded_names",
    "containing_package_prefixes",
    "format_module_literal",
    "is_import_error_name",
    "is_lazy_import_node",
    "is_lazy_modules_target",
    "is_suppress_import_error_call",
    "is_type_checking_guard",
    "lazy_module_container_elements",
    "lazy_modules_assignment_value",
    "package_for_import_from",
    "parse_lazy_module_list",
    "parse_relative_lazy_module",
    "relative_import_package_name",
    "relative_parent_expression",
    "relative_parent_level",
    "resolve_module_name",
    "version_guard_excludes_315_plus",
]


def is_lazy_import_node(node: ast.Import | ast.ImportFrom) -> bool:
    return False if sys.version_info < (3, 15) else bool(node.is_lazy)  # type: ignore[union-attr]


def is_type_checking_guard(node: ast.AST) -> bool:
    match node:
        case ast.Name(id="TYPE_CHECKING"):
            return True
        case ast.Attribute(value=ast.Name(id="typing"), attr="TYPE_CHECKING"):
            return True
        case _:
            return False


def _extract_version_tuple(comparator: ast.expr) -> tuple[int, ...] | None:
    """Extract version tuple from a comparator node."""
    match comparator:
        case ast.Tuple(elts=elts):
            version_parts = []
            for elt in elts:
                match elt:
                    case ast.Constant(value=int() as val):
                        version_parts.append(val)
                    case _:
                        return None
            return tuple(version_parts)
        case _:
            return None


def _orderings_on_315(version: tuple[int, ...]) -> set[int]:
    """Possible signs of ``sys.version_info - version`` on any Python 3.15.x.

    ``sys.version_info`` has five fields, so it never equals a shorter tuple
    and compares greater than any prefix of it.
    """
    if len(version) <= 2 or version[:2] != (3, 15):
        return {1} if version[:2] <= (3, 15) else {-1}
    if len(version) == 3:
        return {1} if version[2] == 0 else {-1, 1}
    return {-1, 0, 1}


def _check_version_exclusion(op: ast.cmpop, signs: set[int]) -> bool:
    """Check if ``left <op> right`` is False for all signs of ``left - right``."""
    match op:
        case ast.Lt():
            return all(sign >= 0 for sign in signs)
        case ast.LtE():
            return all(sign > 0 for sign in signs)
        case ast.Gt():
            return all(sign <= 0 for sign in signs)
        case ast.GtE():
            return all(sign < 0 for sign in signs)
        case ast.Eq():
            return 0 not in signs
        case _:
            # NotEq always allows some versions
            return False


def _is_sys_version_info(node: ast.expr) -> bool:
    match node:
        case ast.Attribute(value=ast.Name(id="sys"), attr="version_info"):
            return True
        case _:
            return False


def _pair_excludes_315_plus(left: ast.expr, op: ast.cmpop, right: ast.expr) -> bool:
    if _is_sys_version_info(left):
        comparator, flip = right, 1
    elif _is_sys_version_info(right):
        comparator, flip = left, -1
    else:
        return False
    comp_version = _extract_version_tuple(comparator)
    if comp_version is None:
        return False
    signs = {flip * sign for sign in _orderings_on_315(comp_version)}
    return _check_version_exclusion(op, signs)


def version_guard_excludes_315_plus(node: ast.expr) -> bool:
    """Check if a sys.version_info guard excludes Python 3.15+.

    Returns True if the guard condition would be False for Python 3.15
    or later. Handles chained comparisons and ``and``/``or``.
    """
    match node:
        case ast.Compare(left=left, ops=ops, comparators=comparators):
            lefts = [left, *comparators[:-1]]
            return any(
                _pair_excludes_315_plus(a, op, b)
                for a, op, b in zip(lefts, ops, comparators, strict=True)
            )
        case ast.BoolOp(op=ast.Or(), values=values):
            return all(version_guard_excludes_315_plus(v) for v in values)
        case ast.BoolOp(op=ast.And(), values=values):
            return any(version_guard_excludes_315_plus(v) for v in values)
        case _:
            return False


def is_import_error_name(node: ast.AST) -> bool:
    match node:
        case ast.Name(id="ImportError" | "ModuleNotFoundError"):
            return True
        case _:
            return False


def is_suppress_import_error_call(node: ast.expr) -> bool:
    """Return True if ``node`` is suppress(ImportError/ModuleNotFoundError)."""
    match node:
        case ast.Call(func=ast.Name(id="suppress"), args=args):
            return any(is_import_error_name(arg) for arg in args)
        case ast.Call(
            func=ast.Attribute(value=ast.Name(id="contextlib"), attr="suppress"),
            args=args,
        ):
            return any(is_import_error_name(arg) for arg in args)
        case _:
            return False


def collect_loaded_names(node: ast.AST) -> set[str]:
    names: set[str] = set()
    for item in ast.walk(node):
        match item:
            case ast.Name(id=name, ctx=ast.Load()):
                names.add(name)
            case _:
                pass
    return names


def bound_name_for_import(alias: ast.alias, *, from_import: bool) -> str:
    if alias.asname is not None:
        return alias.asname
    if from_import:
        return alias.name
    return alias.name.split(".", maxsplit=1)[0]


def relative_parent_expression(*, level: int, strict_typing: bool = False) -> str:
    if level == 1:
        return "__spec__.parent"
    # ``__spec__.parent`` is typed ``str | None``, so ``.rsplit`` trips strict
    # optional checkers.  With ``strict_typing`` the ``or ""`` guard narrows it to
    # ``str``; a module deep enough to need ``rsplit`` always has a non-empty
    # parent, so the guard never alters the value at runtime.
    if strict_typing:
        return f'(__spec__.parent or "").rsplit(".", {level - 1})[0]'
    return f'__spec__.parent.rsplit(".", {level - 1})[0]'


class FStringModule(str):
    """Content of a relative ``__lazy_modules__`` entry's f-string.

    Holds ``{__spec__.parent...}.name`` without the ``f"..."`` wrapper, so a
    plain ``sorted()`` puts these entries after every real module name (``{``
    sorts after identifier characters), matching an editor's line sort where
    quoted entries come before f-strings (see GH-97).
    """

    __slots__ = ("level", "suffix")
    level: int
    suffix: str

    def __new__(cls, template: str, level: int = 0, suffix: str = "") -> Self:
        entry = super().__new__(cls, template)
        entry.level = level
        entry.suffix = suffix
        return entry

    def __repr__(self) -> str:
        return format_module_literal(self)


def format_module_literal(module: str, quote: str = '"') -> str:
    """Render a ``__lazy_modules__`` entry as a source literal.

    Plain modules become a simple quoted string.  Relative-import entries are
    :class:`FStringModule` contents rendered as f-strings; for higher levels
    the content embeds a ``(__spec__.parent or "").rsplit(".", n)`` call whose
    quotes must be re-quoted with the opposite character because Python < 3.12
    cannot reuse the outer f-string quote inside the expression (see GH-78).
    """
    if isinstance(module, FStringModule):
        inner_quote = "'" if quote == '"' else '"'
        template = module.replace('"', inner_quote)
        return f"f{quote}{template}{quote}"
    return f"{quote}{module}{quote}"


def relative_import_package_name(
    *, level: int, module: str | None, strict_typing: bool = False
) -> str:
    parent_expression = relative_parent_expression(
        level=level, strict_typing=strict_typing
    )
    suffix = f".{module}" if module else ""
    return FStringModule(f"{{{parent_expression}}}{suffix}", level, suffix)


def resolve_module_name(module: str, containing_package: str) -> str:
    """Resolve a relative entry if its containing package is known."""
    if containing_package and isinstance(module, FStringModule) and module.level > 0:
        try:
            return resolve_name("." * module.level, containing_package) + module.suffix
        except ImportError:
            pass
    return module


def _is_spec_parent(node: ast.AST) -> bool:
    """Match ``__spec__.parent`` and its ``(__spec__.parent or "")`` guarded form."""
    match node:
        case ast.Attribute(value=ast.Name(id="__spec__"), attr="parent"):
            return True
        case ast.BoolOp(
            op=ast.Or(),
            values=[
                ast.Attribute(value=ast.Name(id="__spec__"), attr="parent"),
                ast.Constant(value=""),
            ],
        ):
            return True
        case _:
            return False


def relative_parent_level(node: ast.AST) -> int | None:
    match node:
        case ast.Attribute(value=ast.Name(id="__spec__"), attr="parent"):
            return 1
        case ast.Subscript(
            value=ast.Call(
                func=ast.Attribute(value=inner, attr="rsplit"),
                args=[
                    ast.Constant(value="."),
                    ast.Constant(value=int() as level_minus_one),
                ],
                keywords=[],
            ),
            slice=ast.Constant(value=0),
        ) if _is_spec_parent(inner):
            return level_minus_one + 1
        case _:
            return None


def parse_relative_lazy_module(
    node: ast.JoinedStr, *, strict_typing: bool = False
) -> str | None:
    match node:
        case ast.JoinedStr(
            values=[
                ast.FormattedValue(value=expression, conversion=-1, format_spec=None)
            ],
        ):
            level = relative_parent_level(expression)
            if level is None:
                return None
            return relative_import_package_name(
                level=level, module=None, strict_typing=strict_typing
            )
        case ast.JoinedStr(
            values=[
                ast.FormattedValue(
                    value=expression,
                    conversion=-1,
                    format_spec=None,
                ),
                ast.Constant(value=str() as suffix),
            ],
        ) if suffix.startswith("."):
            level = relative_parent_level(expression)
            if level is None:
                return None

            module = suffix.removeprefix(".")
            if not module:
                return None

            return relative_import_package_name(
                level=level, module=module, strict_typing=strict_typing
            )
        case _:
            return None


def containing_package_prefixes(filename: str | Path | None) -> tuple[str, ...]:
    """Return enclosing package names for a file based on ``__init__.py`` parents."""
    if filename is None:
        return ()

    path = Path(filename)
    if path.name in {"-", "stdin"}:
        return ()

    package_parts: list[str] = []
    for directory in path.resolve().parents:
        name = directory.name
        if not name.isidentifier() or not (directory / "__init__.py").is_file():
            break
        package_parts.append(name)
    package_parts.reverse()

    return tuple(
        ".".join(package_parts[:index]) for index in range(1, len(package_parts) + 1)
    )


def package_for_import_from(
    node: ast.ImportFrom, alias: ast.alias, *, strict_typing: bool = False
) -> str | None:
    match alias:
        case ast.alias(name="*"):
            return None
        case _:
            pass

    match node:
        case ast.ImportFrom(module=str() as module, level=0):
            return module
        case ast.ImportFrom(module=module, level=level) if level > 0:
            # Keep the full dotted path: PEP 810 ``__lazy_modules__`` matching is
            # exact, so ``from .a.b import x`` must declare ``…parent.a.b`` (not
            # just ``…parent.a``, which never lazifies the import).
            return relative_import_package_name(
                level=level, module=module, strict_typing=strict_typing
            )
        case _:
            return None


def is_lazy_modules_target(node: ast.AST) -> bool:
    match node:
        case ast.Name(id="__lazy_modules__"):
            return True
        case _:
            return False


def lazy_modules_assignment_value(node: ast.AST) -> ast.AST | None:
    match node:
        case ast.Assign(targets=targets, value=value) if any(
            is_lazy_modules_target(target) for target in targets
        ):
            return value
        case ast.AnnAssign(target=ast.Name(id="__lazy_modules__"), value=value):
            return value
        case _:
            return None


_LAZY_MODULES_CALL_NAMES: frozenset[str] = frozenset(
    {"list", "tuple", "set", "frozenset"}
)


def lazy_module_container_elements(node: ast.AST) -> list[ast.expr] | None:
    """Return elements from a supported ``__lazy_modules__`` container, or None.

    Recognised forms: ``[...]``, ``(...)``, ``{...}``, and
    ``list/tuple/set/frozenset`` applied to any of those.
    """
    match node:
        case (
            ast.List(elts=elements) | ast.Tuple(elts=elements) | ast.Set(elts=elements)
        ):
            return list(elements)
        case ast.Call(func=ast.Name(id=name), args=[inner], keywords=[]) if (
            name in _LAZY_MODULES_CALL_NAMES
        ):
            match inner:
                case (
                    ast.List(elts=elements)
                    | ast.Tuple(elts=elements)
                    | ast.Set(elts=elements)
                ):
                    return list(elements)
                case _:
                    return None
        case _:
            return None


def parse_lazy_module_list(
    node: ast.AST, *, strict_typing: bool = False
) -> list[str] | None:
    elements = lazy_module_container_elements(node)
    if elements is None:
        return None

    modules: list[str] = []
    for element in elements:
        match element:
            case ast.Constant(value=str() as value):
                modules.append(value)
            case ast.JoinedStr():
                parsed_relative = parse_relative_lazy_module(
                    element, strict_typing=strict_typing
                )
                if parsed_relative is None:
                    return None
                modules.append(parsed_relative)
            case _:
                return None
    return modules
