"""File-oriented API helpers."""

from __future__ import annotations

__lazy_modules__ = [
    "ast",
    "io",
    "pathlib",
    "tokenize",
    f"{__spec__.parent}._always_imported",
    f"{__spec__.parent}._analysis",
    f"{__spec__.parent}._collect",
    f"{__spec__.parent}._config",
    f"{__spec__.parent}.checker",
]

import ast
import io
import re
import tokenize
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ._always_imported import IMPORT_PRESETS
from ._analysis import (
    collect_missing_lazy_modules,
    collect_native_lazy_modules,
    collect_recommended_lazy_modules,
    has_native_lazy_imports,
)
from ._collect import build_module_info
from ._config import ScriptSettings, load_script_settings
from .checker import build_diagnostics, lazy_module_error_code

if TYPE_CHECKING:
    from ._model import ModuleInfo

__all__ = [
    "_FileAnalysis",
    "_process_single_file",
    "collect_declared_lazy_modules_for_file",
    "collect_errors_for_file",
    "collect_native_lazy_modules_for_file",
    "collect_recommended_lazy_modules_for_file",
    "has_dynamic_lazy_modules_for_file",
    "has_native_lazy_imports_for_file",
]

# Pattern matching inline noqa suppression comments, optionally followed by a
# colon-separated list of error codes (e.g. ``LZY101, LZY102``).
_NOQA_RE = re.compile(r"#\s*noqa(?:\s*:\s*([^\n]*))?", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class _FileAnalysis:
    recommended_modules: list[str]
    declared_modules: list[str] | None
    is_dynamic: bool
    has_native_lazy: bool
    errors: list[tuple[int, int, str]]
    settings: ScriptSettings


def _process_single_file(
    path: Path,
    import_preset: str,
    exclude_modules: frozenset[str],
    *,
    apply_mode: str | None,
    include_errors: bool,
    strict_typing: bool = False,
    prefer_absolute: bool = False,
) -> tuple[Path, _FileAnalysis]:
    """Analyze a single file for parallel execution."""
    source, settings, info, always_imported = _prepare_file_analysis(
        path,
        import_preset=import_preset,
        exclude_modules=exclude_modules,
        strict_typing=strict_typing,
    )

    declared_modules = info.declared_lazy_modules
    is_dynamic = apply_mode == "dynamic" and info.has_dynamic_lazy_modules
    has_native_lazy = apply_mode in {
        "list",
        "tuple",
        "set",
        "dynamic",
    } and has_native_lazy_imports(info)
    native_modules: list[str] = []
    if has_native_lazy and apply_mode in {"list", "tuple", "set"}:
        native_modules = collect_native_lazy_modules(info)

    noqa_map = _build_noqa_map(source)
    suppressed = _suppressed_lazy_modules(info, always_imported, noqa_map)
    errors: list[tuple[int, int, str]] = []
    if include_errors:
        errors = _filter_noqa_errors(
            build_diagnostics(
                info, always_imported=always_imported, suppressed_modules=suppressed
            ),
            noqa_map,
        )

    recommended_modules = collect_recommended_lazy_modules(
        info,
        always_imported=always_imported,
    )
    if suppressed:
        recommended_modules = [
            module
            for module in recommended_modules
            if info.absolute_name(module) not in suppressed
        ]

    recommended_modules.extend(native_modules)
    if apply_mode in {None, "list", "tuple", "set"}:
        recommended_modules = _static_module_names(
            info, recommended_modules, prefer_absolute=prefer_absolute
        )

    return path, _FileAnalysis(
        recommended_modules=recommended_modules,
        declared_modules=declared_modules,
        is_dynamic=is_dynamic,
        has_native_lazy=has_native_lazy,
        errors=errors,
        settings=settings,
    )


def _static_module_names(
    info: ModuleInfo, modules: list[str], *, prefer_absolute: bool
) -> list[str]:
    """Return sorted entries, deduplicated by absolute name.

    Keep existing spellings unless absolute names are preferred.
    """
    if prefer_absolute:
        return sorted({info.absolute_name(module) for module in modules})

    declared: dict[str, str] = {}
    for module in info.declared_lazy_modules or ():
        declared.setdefault(info.absolute_name(module), module)
    names: dict[str, str] = {}
    for module in sorted(modules):
        name = info.absolute_name(module)
        names.setdefault(name, declared.get(name, module))
    return sorted(names.values())


def _prepare_file_analysis(
    path: str | Path,
    *,
    import_preset: str,
    exclude_modules: frozenset[str],
    strict_typing: bool,
) -> tuple[str, ScriptSettings, ModuleInfo, frozenset[str]]:
    """Parse a file and apply its script settings for analysis."""
    item, tree, source = _parse_file(path)
    settings = load_script_settings(source)
    import_preset, exclude_modules, strict_typing = _apply_settings(
        settings,
        import_preset=import_preset,
        exclude_modules=exclude_modules,
        strict_typing=strict_typing,
    )
    info = build_module_info(tree, item, strict_typing=strict_typing)
    always_imported = IMPORT_PRESETS[import_preset] | exclude_modules
    return source, settings, info, always_imported


def _apply_settings(
    settings: ScriptSettings,
    *,
    import_preset: str,
    exclude_modules: frozenset[str],
    strict_typing: bool,
) -> tuple[str, frozenset[str], bool]:
    """Return the options with per-file script settings applied."""
    return (
        import_preset if settings.import_preset is None else settings.import_preset,
        exclude_modules
        if settings.exclude_modules is None
        else settings.exclude_modules,
        strict_typing if settings.strict_typing is None else settings.strict_typing,
    )


def _deduplicate_paths(paths: list[Path]) -> list[Path]:
    """Resolve symlinks and remove duplicate paths while preserving order."""
    seen: set[Path] = set()
    result: list[Path] = []
    for p in paths:
        resolved = p.resolve(strict=False)
        if resolved not in seen:
            seen.add(resolved)
            result.append(p)
    return result


def _build_noqa_map(source: str) -> dict[int, set[str] | None]:
    """Return a map of 1-based line number to suppressed codes.

    A value of ``None`` means *all* codes are suppressed (bare ``# noqa``).
    A ``set`` value contains the specific codes suppressed on that line.
    """
    if "noqa" not in source.lower():
        return {}
    noqa_map: dict[int, set[str] | None] = {}
    # Only real comments count, not "# noqa" text inside string literals.
    try:
        comments = [
            (tok.start[0], tok.string)
            for tok in tokenize.generate_tokens(io.StringIO(source).readline)
            if tok.type == tokenize.COMMENT
        ]
    except (tokenize.TokenError, SyntaxError):
        return {}
    for lineno, comment in comments:
        m = _NOQA_RE.match(comment)
        if m:
            codes_str = m.group(1)
            if not codes_str or not codes_str.strip():
                noqa_map[lineno] = None
            else:
                noqa_map[lineno] = {
                    c.strip() for c in codes_str.split(",") if c.strip()
                }
    return noqa_map


def _is_noqa_suppressed(
    noqa_map: dict[int, set[str] | None], lineno: int, code: str
) -> bool:
    """Return True if ``code`` is silenced by a ``# noqa`` comment on ``lineno``."""
    if lineno not in noqa_map:
        return False
    codes = noqa_map[lineno]
    return codes is None or code in codes


def _filter_noqa_errors(
    errors: list[tuple[int, int, str]], noqa_map: dict[int, set[str] | None]
) -> list[tuple[int, int, str]]:
    """Drop errors silenced by ``# noqa`` comments."""
    if not noqa_map:
        return errors
    return [
        (line, col, message)
        for line, col, message in errors
        if not _is_noqa_suppressed(noqa_map, line, message.split()[0])
    ]


def _suppressed_lazy_modules(
    info: ModuleInfo,
    always_imported: frozenset[str],
    noqa_map: dict[int, set[str] | None],
) -> frozenset[str]:
    """Return the names of missing modules silenced on any eligible import."""
    if not noqa_map:
        return frozenset()
    return frozenset(
        info.absolute_name(module)
        for module, lineno, _col in collect_missing_lazy_modules(
            info, always_imported=always_imported
        )
        if _is_noqa_suppressed(noqa_map, lineno, lazy_module_error_code(module))
    )


def collect_errors_for_file(
    path: str | Path,
    *,
    import_preset: str = "default",
    exclude_modules: frozenset[str] = frozenset(),
    strict_typing: bool = False,
) -> list[tuple[int, int, str]]:
    """Return checker errors for a single Python file, respecting noqa comments."""
    if import_preset not in IMPORT_PRESETS:
        valid = ", ".join(sorted(IMPORT_PRESETS))
        msg = f"invalid import_preset {import_preset!r}; choose from: {valid}"
        raise ValueError(msg)
    source, _settings, info, always_imported = _prepare_file_analysis(
        path,
        import_preset=import_preset,
        exclude_modules=exclude_modules,
        strict_typing=strict_typing,
    )
    noqa_map = _build_noqa_map(source)
    errors = build_diagnostics(
        info,
        always_imported=always_imported,
        suppressed_modules=_suppressed_lazy_modules(info, always_imported, noqa_map),
    )
    return _filter_noqa_errors(errors, noqa_map)


def collect_recommended_lazy_modules_for_file(
    path: str | Path,
    *,
    import_preset: str = "default",
    exclude_modules: frozenset[str] = frozenset(),
    strict_typing: bool = False,
    prefer_absolute: bool = False,
) -> list[str]:
    """Return a sorted ``__lazy_modules__`` recommendation for a file.

    Matching entries keep their spelling unless ``prefer_absolute`` is set.
    """
    if import_preset not in IMPORT_PRESETS:
        valid = ", ".join(sorted(IMPORT_PRESETS))
        msg = f"invalid import_preset {import_preset!r}; choose from: {valid}"
        raise ValueError(msg)
    _source, _settings, info, always_imported = _prepare_file_analysis(
        path,
        import_preset=import_preset,
        exclude_modules=exclude_modules,
        strict_typing=strict_typing,
    )
    modules = collect_recommended_lazy_modules(info, always_imported=always_imported)
    return _static_module_names(info, modules, prefer_absolute=prefer_absolute)


def collect_native_lazy_modules_for_file(path: str | Path) -> list[str]:
    """Return a sorted list of packages declared via native ``lazy import`` syntax."""
    _item, tree, _source = _parse_file(path)
    return collect_native_lazy_modules(build_module_info(tree))


def collect_declared_lazy_modules_for_file(
    path: str | Path, *, strict_typing: bool = False
) -> list[str] | None:
    """Return the last static ``__lazy_modules__`` declaration for a file."""
    _item, tree, _source = _parse_file(path)
    return build_module_info(tree, strict_typing=strict_typing).declared_lazy_modules


def has_dynamic_lazy_modules_for_file(path: str | Path) -> bool:
    """Return True if the file has a non-static (dynamic) ``__lazy_modules__`` value."""
    _item, tree, _source = _parse_file(path)
    return build_module_info(tree).has_dynamic_lazy_modules


def has_native_lazy_imports_for_file(path: str | Path) -> bool:
    """Return True if the file contains any natively-lazy imports (Python 3.15+)."""
    _item, tree, _source = _parse_file(path)
    return has_native_lazy_imports(build_module_info(tree))


def _parse_file(path: str | Path) -> tuple[Path, ast.AST, str]:
    """Read and parse a Python file with filename-aware syntax errors."""
    item = Path(path).resolve(strict=False)
    try:
        with tokenize.open(item) as f:
            source = f.read()
    except UnicodeDecodeError as exc:
        exc.add_note(f"while reading {item}")
        raise
    return item, ast.parse(source, filename=str(item)), source
