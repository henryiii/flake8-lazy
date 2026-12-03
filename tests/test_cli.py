from __future__ import annotations

import ast
import re
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from flake8_lazy.__main__ import main
from flake8_lazy._analysis import collect_recommended_lazy_modules
from flake8_lazy._collect import build_module_info
from flake8_lazy._config import (
    ConfigError,
    ScriptConfigError,
    ScriptSettings,
    find_config_file,
    load_script_settings,
    load_standalone_defaults,
)
from flake8_lazy._rewriter import apply_lazy_modules
from flake8_lazy.api import (
    _build_noqa_map,
    _deduplicate_paths,
    _process_single_file,
    collect_errors_for_file,
    collect_recommended_lazy_modules_for_file,
)

if TYPE_CHECKING:
    from collections.abc import Callable


def test_main_help_lists_rules_in_order(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit, match="0"):
        main(["--help"])
    out = capsys.readouterr().out
    codes = re.findall(r"^\s*(LZY\d{3})\b", out, flags=re.MULTILINE)
    assert len(codes) > 10
    assert codes == sorted(codes)


def _assert_no_output(capsys: pytest.CaptureFixture[str]) -> None:
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""


def _run_main_and_assert_no_output(
    args: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    main(args)
    _assert_no_output(capsys)


def test_collect_errors_for_file(tmp_path: Path) -> None:
    path = tmp_path / "mod.py"
    path.write_text("import numpy\n", encoding="utf-8")

    errors = collect_errors_for_file(path)

    assert errors == [
        (
            1,
            0,
            "LZY102 module 'numpy' should be listed in __lazy_modules__",
        ),
    ]


def test_collect_errors_for_file_respects_encoding_cookie(tmp_path: Path) -> None:
    path = tmp_path / "mod.py"
    source = '# coding: koi8-r\nmessage = "\u0442\u0435\u0441\u0442"\nimport numpy\n'
    path.write_bytes(source.encode("koi8-r"))

    errors = collect_errors_for_file(path)

    assert errors == [
        (
            3,
            0,
            "LZY102 module 'numpy' should be listed in __lazy_modules__",
        ),
    ]


@pytest.mark.skipif(
    sys.version_info < (3, 15),
    reason="Python 3.15 lazy import AST is required",
)
def test_process_single_file_native_mode_skips_native_recommendations(
    tmp_path: Path,
) -> None:
    path = tmp_path / "mod.py"
    path.write_text("lazy import numpy\n", encoding="utf-8")

    _path, analysis = _process_single_file(
        path,
        import_preset="default",
        exclude_modules=frozenset(),
        apply_mode="native",
        include_errors=False,
    )

    assert analysis.has_native_lazy is False
    assert analysis.recommended_modules == []


def test_deduplicate_paths_tolerates_missing_paths(tmp_path: Path) -> None:
    missing = tmp_path / "missing.py"
    assert _deduplicate_paths([missing]) == [missing]


def test_collect_errors_for_file_includes_path_in_decode_error(tmp_path: Path) -> None:
    path = tmp_path / "mod.py"
    path.write_bytes(b"# coding: utf-8\n\xff\n")

    with pytest.raises(
        UnicodeDecodeError, match=f"while reading {re.escape(str(path))}$"
    ):
        collect_errors_for_file(path)


def test_main_accepts_directory_recursively(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    top = tmp_path / "mod.py"
    top.write_text("import numpy\n", encoding="utf-8")
    nested = tmp_path / "pkg" / "sub" / "inner.py"
    nested.parent.mkdir(parents=True)
    nested.write_text("import scipy\n", encoding="utf-8")
    hidden = tmp_path / ".venv" / "skipped.py"
    hidden.parent.mkdir()
    hidden.write_text("import numpy\n", encoding="utf-8")
    cache = tmp_path / "__pycache__" / "cached.py"
    cache.parent.mkdir()
    cache.write_text("import numpy\n", encoding="utf-8")

    with pytest.raises(SystemExit) as excinfo:
        main([str(tmp_path)])

    assert excinfo.value.code == 1

    output = capsys.readouterr().out
    assert f"{top}:1:0: LZY102" in output
    assert f"{nested}:1:0: LZY102" in output
    assert str(hidden) not in output
    assert str(cache) not in output


def test_main_exclude_skips_matching_paths(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    kept = tmp_path / "pkg" / "mod.py"
    kept.parent.mkdir()
    kept.write_text("import numpy\n", encoding="utf-8")
    tests_dir = tmp_path / "pkg" / "tests" / "test_mod.py"
    tests_dir.parent.mkdir()
    tests_dir.write_text("import numpy\n", encoding="utf-8")
    by_glob = tmp_path / "pkg" / "conftest_gen.py"
    by_glob.write_text("import numpy\n", encoding="utf-8")
    by_path = tmp_path / "pkg" / "vendor" / "lib.py"
    by_path.parent.mkdir()
    by_path.write_text("import numpy\n", encoding="utf-8")
    explicit = tmp_path / "other_gen.py"
    explicit.write_text("import numpy\n", encoding="utf-8")

    with pytest.raises(SystemExit) as excinfo:
        main(["--exclude=tests,*_gen.py,pkg/vendor", "pkg", str(explicit)])

    assert excinfo.value.code == 1

    output = capsys.readouterr().out
    assert "mod.py:1:0: LZY102" in output
    assert "test_mod.py" not in output
    assert "conftest_gen.py" not in output
    assert "lib.py" not in output
    assert "other_gen.py" not in output


def test_main_exclude_from_config(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_config(tmp_path, 'exclude = ["tests"]\n')
    tests_dir = tmp_path / "tests" / "test_mod.py"
    tests_dir.parent.mkdir()
    tests_dir.write_text("import numpy\n", encoding="utf-8")

    main(["."])

    assert capsys.readouterr().out == ""


def test_main_exclude_path_from_config_is_relative_to_config_dir(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_config(tmp_path, 'exclude = ["pkg/vendor"]\n')
    vendored = tmp_path / "pkg" / "vendor" / "lib.py"
    vendored.parent.mkdir(parents=True)
    vendored.write_text("import numpy\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path / "pkg")

    main(["."])

    assert capsys.readouterr().out == ""


def test_main_exclude_name_pattern_ignores_parent_dirs(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "test-project"
    kept = project / "pkg" / "mod.py"
    kept.parent.mkdir(parents=True)
    kept.write_text("import numpy\n", encoding="utf-8")
    monkeypatch.chdir(project)

    with pytest.raises(SystemExit):
        main(["--exclude=*test*", "pkg"])

    assert "mod.py:1:0: LZY102" in capsys.readouterr().out


def test_main_exclude_normalizes_parent_segments(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "project"
    excluded = project / "pkg" / "mod.py"
    excluded.parent.mkdir(parents=True)
    excluded.write_text("import numpy\n", encoding="utf-8")
    monkeypatch.chdir(project)

    main(["--exclude=pkg/mod.py", "../project/pkg/mod.py", "../project/pkg"])

    assert capsys.readouterr().out == ""


def test_main_outputs_lzy102_and_exits_nonzero(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text("import numpy\n", encoding="utf-8")

    with pytest.raises(SystemExit) as excinfo:
        main([str(path)])

    assert excinfo.value.code == 1

    output = capsys.readouterr().out
    assert (
        f"{path}:1:0: LZY102 module 'numpy' should be listed in __lazy_modules__"
        in output
    )


def test_collect_recommended_lazy_modules_sorts_and_filters() -> None:
    tree = ast.parse(
        """
__lazy_modules__ = ["unused"]
import requests
import pathlib

HOME = pathlib.Path.home()
""",
    )

    assert collect_recommended_lazy_modules(build_module_info(tree)) == ["requests"]


def test_collect_recommended_lazy_modules_for_file_skips_enclosing_packages(
    tmp_path: Path,
) -> None:
    package_dir = tmp_path / "a" / "b"
    package_dir.mkdir(parents=True)
    (tmp_path / "a" / "__init__.py").write_text("", encoding="utf-8")
    (package_dir / "__init__.py").write_text("", encoding="utf-8")
    path = package_dir / "c.py"
    path.write_text(
        "import a\nimport a.b\nimport requests\n",
        encoding="utf-8",
    )

    assert collect_recommended_lazy_modules_for_file(path) == ["requests"]


def test_collect_recommended_lazy_modules_for_file_keeps_enclosing_from_imports(
    tmp_path: Path,
) -> None:
    # ``from a import X`` defers the attribute fetch, which can load a submodule.
    package_dir = tmp_path / "a"
    package_dir.mkdir()
    (package_dir / "__init__.py").write_text("", encoding="utf-8")
    path = package_dir / "__main__.py"
    path.write_text(
        "import a\nimport a.env\nfrom a import Builder\n\n"
        "def f():\n    return a.__version__, Builder\n",
        encoding="utf-8",
    )

    assert collect_recommended_lazy_modules_for_file(path) == ["a", "a.env"]


def test_collect_errors_for_file_allows_enclosing_package_with_from_import(
    tmp_path: Path,
) -> None:
    package_dir = tmp_path / "a"
    package_dir.mkdir()
    (package_dir / "__init__.py").write_text("", encoding="utf-8")
    path = package_dir / "__main__.py"
    path.write_text(
        '__lazy_modules__ = ["a"]\nfrom a import Builder\n\n'
        "def f():\n    return Builder\n",
        encoding="utf-8",
    )

    assert collect_errors_for_file(path) == []


def test_collect_recommended_lazy_modules_for_repo_review_rich_children() -> None:
    path = Path(__file__).parent / "examples" / "repo_review" / "__main__.py.txt"

    recommended = collect_recommended_lazy_modules_for_file(path)

    assert "rich.console" in recommended
    assert "rich.markdown" in recommended
    assert "rich.syntax" in recommended
    assert "rich.terminal_theme" in recommended
    assert "rich.text" in recommended
    assert "rich.tree" in recommended
    assert "rich" not in recommended
    assert "rich.traceback" not in recommended


def test_collect_recommended_lazy_modules_omits_intermediate_parents() -> None:
    path = Path(__file__).parent / "examples" / "repo_review" / "_compat.py.txt"

    recommended = collect_recommended_lazy_modules_for_file(path)

    # importlib.abc is NOT recommended because it's guarded by
    # sys.version_info < (3, 11) which excludes Python 3.15+
    assert recommended == ["importlib.resources.abc"]


def test_collect_errors_for_file_skips_enclosing_package_diagnostics(
    tmp_path: Path,
) -> None:
    package_dir = tmp_path / "a" / "b"
    package_dir.mkdir(parents=True)
    (tmp_path / "a" / "__init__.py").write_text("", encoding="utf-8")
    (package_dir / "__init__.py").write_text("", encoding="utf-8")
    path = package_dir / "c.py"
    path.write_text(
        '__lazy_modules__ = ["a", "a.b"]\nimport a\nimport a.b\nimport requests\n',
        encoding="utf-8",
    )

    errors = collect_errors_for_file(path)

    assert errors == [
        (
            4,
            0,
            "LZY102 module 'requests' should be listed in __lazy_modules__",
        ),
        (
            1,
            20,
            (
                "LZY402 module 'a' is an enclosing package for this file and "
                "should not be declared lazy"
            ),
        ),
        (
            1,
            25,
            (
                "LZY402 module 'a.b' is an enclosing package for this file and "
                "should not be declared lazy"
            ),
        ),
    ]


def test_collect_errors_for_package_init_skips_enclosing_package_diagnostics(
    tmp_path: Path,
) -> None:
    package_dir = tmp_path / "a" / "b"
    package_dir.mkdir(parents=True)
    (tmp_path / "a" / "__init__.py").write_text("", encoding="utf-8")
    path = package_dir / "__init__.py"
    path.write_text(
        '__lazy_modules__ = ["a", "a.b"]\nimport a\nimport a.b\nimport pandas\n',
        encoding="utf-8",
    )

    errors = collect_errors_for_file(path)

    assert errors == [
        (
            4,
            0,
            "LZY102 module 'pandas' should be listed in __lazy_modules__",
        ),
        (
            1,
            20,
            (
                "LZY402 module 'a' is an enclosing package for this file and "
                "should not be declared lazy"
            ),
        ),
        (
            1,
            25,
            (
                "LZY402 module 'a.b' is an enclosing package for this file and "
                "should not be declared lazy"
            ),
        ),
    ]


def test_collect_declared_lazy_modules_returns_last_static_list() -> None:
    tree = ast.parse(
        """
__lazy_modules__ = ["numpy"]
__lazy_modules__ = ["pandas", "numpy"]
""",
    )

    assert build_module_info(tree).declared_lazy_modules == ["pandas", "numpy"]


def test_collect_declared_lazy_modules_supports_relative_spec_parent_syntax() -> None:
    tree = ast.parse(
        """
__lazy_modules__ = [f"{__spec__.parent}.subpackage"]
""",
    )

    assert build_module_info(tree).declared_lazy_modules == [
        "{__spec__.parent}.subpackage"
    ]


def test_main_outputs_lazy_modules_format_and_exits_nonzero(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text("import pandas\nimport numpy\n", encoding="utf-8")

    with pytest.raises(SystemExit) as excinfo:
        main(["--format", "lazy-modules", str(path)])

    assert excinfo.value.code == 1

    captured = capsys.readouterr()
    assert captured.out == f'{path}: __lazy_modules__ = ["numpy", "pandas"]\n'
    assert captured.err == ""


def test_main_outputs_lazy_modules_format_for_relative_import(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text("from .subpackage import helper\n", encoding="utf-8")

    with pytest.raises(SystemExit) as excinfo:
        main(["--format", "lazy-modules", str(path)])

    assert excinfo.value.code == 1

    captured = capsys.readouterr()
    assert (
        captured.out
        == f'{path}: __lazy_modules__ = [f"{{__spec__.parent}}.subpackage"]\n'
    )
    assert captured.err == ""


@pytest.mark.parametrize(
    ("relative", "absolute"),
    [
        (".helpers", "pkg.sub.helpers"),
        ("..helpers.tools", "pkg.helpers.tools"),
        (".", "pkg.sub"),
    ],
)
def test_main_prefer_absolute(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    relative: str,
    absolute: str,
) -> None:
    monkeypatch.syspath_prepend(str(tmp_path / "src"))
    package = tmp_path / "src" / "pkg"
    subpackage = package / "sub"
    subpackage.mkdir(parents=True)
    (package / "__init__.py").touch()
    path = subpackage / "__init__.py"
    source = f"from {relative} import helper\n\n\ndef f():\n    return helper\n"
    path.write_text(source, encoding="utf-8")

    with pytest.raises(SystemExit) as excinfo:
        main(["--prefer-absolute", "--format=lazy-modules", str(path)])
    assert excinfo.value.code == 1
    assert capsys.readouterr().out == f'{path}: __lazy_modules__ = ["{absolute}"]\n'

    _run_main_and_assert_no_output(
        ["--prefer-absolute", "--apply=list", str(path)], capsys
    )
    assert (
        path.read_text(encoding="utf-8")
        == f'__lazy_modules__ = ["{absolute}"]\n\n{source}'
    )
    assert collect_errors_for_file(path) == []


def test_main_prefer_absolute_falls_back_without_package(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "mod.py"
    path.write_text("from .helpers import helper\n", encoding="utf-8")

    _run_main_and_assert_no_output(
        ["--prefer-absolute", "--apply=list", str(path)], capsys
    )
    assert path.read_text(encoding="utf-8") == (
        '__lazy_modules__ = [f"{__spec__.parent}.helpers"]\n\n'
        "from .helpers import helper\n"
    )


def test_main_prefer_absolute_uses_regular_package(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.syspath_prepend(str(tmp_path))
    package = tmp_path / "code" / "proj" / "pkg"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    path = package / "mod.py"
    source = "from .sub import helper\n"
    path.write_text(source, encoding="utf-8")

    _run_main_and_assert_no_output(
        ["--prefer-absolute", "--apply=list", str(path)], capsys
    )
    assert (
        path.read_text(encoding="utf-8")
        == f'__lazy_modules__ = ["pkg.sub"]\n\n{source}'
    )


def test_prefer_absolute_config_in_parallel(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    (tmp_path / "pyproject.toml").write_text(
        "[tool.flake8-lazy.standalone]\nprefer-absolute = true\n",
        encoding="utf-8",
    )
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").touch()
    paths = [package / "one.py", package / "two.py"]
    for path in paths:
        path.write_text(
            '__lazy_modules__ = [f"{__spec__.parent}.helpers"]\n'
            "from .helpers import helper\n",
            encoding="utf-8",
        )
        assert collect_errors_for_file(path) == []

    files = [str(path) for path in paths]
    _run_main_and_assert_no_output(["-j2", "--apply=set", *files], capsys)
    expected = '__lazy_modules__ = {"pkg.helpers"}\nfrom .helpers import helper\n'
    assert all(path.read_text(encoding="utf-8") == expected for path in paths)
    _run_main_and_assert_no_output(["-j2", "--apply=set", *files], capsys)
    assert all(path.read_text(encoding="utf-8") == expected for path in paths)

    # Without the flag, entries already written as absolute names keep their
    # spelling instead of being rewritten back to the f-string form.
    _run_main_and_assert_no_output(
        ["-j2", "--apply=set", "--no-prefer-absolute", *files], capsys
    )
    assert all(path.read_text(encoding="utf-8") == expected for path in paths)


@pytest.mark.skipif(
    sys.version_info < (3, 15),
    reason="Python 3.15 lazy import AST is required",
)
def test_main_prefer_absolute_converts_native_relative_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.syspath_prepend(str(tmp_path))
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").touch()
    path = package / "mod.py"
    path.write_text("lazy from .helpers import helper\n", encoding="utf-8")

    _run_main_and_assert_no_output(
        ["--apply=tuple", "--prefer-absolute", str(path)], capsys
    )
    assert path.read_text(encoding="utf-8") == (
        '__lazy_modules__ = ("pkg.helpers",)\n\nfrom .helpers import helper\n'
    )


@pytest.mark.parametrize("symlink", [False, True])
def test_main_apply_preserves_handwritten_absolute_entries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *,
    symlink: bool,
) -> None:
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").touch()
    if symlink:
        link = tmp_path / "link"
        link.symlink_to(tmp_path, target_is_directory=True)
        monkeypatch.syspath_prepend(str(link))
        package = link / "pkg"
    path = package / "mod.py"
    source = (
        '__lazy_modules__ = ["pkg.helpers"]\n'
        "from .helpers import helper\n"
        "\n"
        "\n"
        "def f():\n"
        "    return helper\n"
    )
    path.write_text(source, encoding="utf-8")

    _run_main_and_assert_no_output(["--apply=list", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == source
    _run_main_and_assert_no_output(["--format=lazy-modules", str(path)], capsys)
    assert collect_errors_for_file(path) == []


def test_collect_errors_deduplicates_absolute_and_relative_imports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(str(tmp_path))
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").touch()
    path = package / "mod.py"
    path.write_text(
        "import pkg.sub as sub\nfrom .sub import helper\n", encoding="utf-8"
    )

    assert collect_errors_for_file(path) == [
        (1, 0, "LZY102 module 'pkg.sub' should be listed in __lazy_modules__"),
    ]


def test_main_apply_native_keeps_both_import_spellings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").touch()
    path = package / "mod.py"
    path.write_text(
        "import pkg.sub as sub\nfrom .sub import helper\n", encoding="utf-8"
    )

    _run_main_and_assert_no_output(["--apply=native", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        "lazy import pkg.sub as sub\nlazy from .sub import helper\n"
    )


@pytest.mark.parametrize("roots", [(), (".",), (".", "outer")])
def test_main_apply_keeps_distinct_imports_in_namespace_package(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    roots: tuple[str, ...],
) -> None:
    package = tmp_path / "outer" / "pkg"
    package.mkdir(parents=True)
    path = package / "mod.py"
    source = "from .helpers import local\nfrom pkg.helpers import external\n"
    path.write_text(source, encoding="utf-8")
    for root in roots:
        monkeypatch.syspath_prepend(str(tmp_path / root))

    expected = (
        '__lazy_modules__ = ["pkg.helpers", f"{__spec__.parent}.helpers"]\n\n' + source
    )
    _run_main_and_assert_no_output(["--apply=list", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == expected


def test_main_apply_corrects_extra_dot_in_relative_entry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    package = tmp_path / "pkg" / "sub"
    package.mkdir(parents=True)
    (package.parent / "__init__.py").touch()
    (package / "__init__.py").touch()
    monkeypatch.syspath_prepend(str(tmp_path))
    path = package / "mod.py"
    path.write_text(
        '__lazy_modules__ = [f"{__spec__.parent}..helpers"]\n'
        "from ..helpers import run\n",
        encoding="utf-8",
    )

    assert {message.split()[0] for _, _, message in collect_errors_for_file(path)} == {
        "LZY102",
        "LZY202",
    }
    _run_main_and_assert_no_output(["--apply=list", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        "__lazy_modules__ = [f\"{__spec__.parent.rsplit('.', 1)[0]}.helpers\"]\n"
        "from ..helpers import run\n"
    )
    assert collect_errors_for_file(path) == []


def test_absolute_lazy_declaration_after_relative_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(str(tmp_path))
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").touch()
    path = package / "mod.py"
    path.write_text(
        'from .helpers import helper\n__lazy_modules__ = ["pkg.helpers"]\n',
        encoding="utf-8",
    )

    assert [message.split()[0] for _, _, message in collect_errors_for_file(path)] == [
        "LZY204"
    ]


@pytest.mark.parametrize("noqa_line", [0, 1])
def test_main_apply_noqa_suppresses_equivalent_imports(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    noqa_line: int,
) -> None:
    monkeypatch.syspath_prepend(str(tmp_path))
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").touch()
    path = package / "mod.py"
    imports = ["import pkg.sub as sub", "from .sub import helper", "import pandas"]
    imports[noqa_line] += "  # noqa: LZY102"
    source = "\n".join([*imports, ""])
    path.write_text(source, encoding="utf-8")

    with pytest.raises(SystemExit, match="1"):
        main(["--format=lazy-modules", str(path)])
    assert capsys.readouterr().out == f'{path}: __lazy_modules__ = ["pandas"]\n'
    _run_main_and_assert_no_output(["--apply=list", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        f'__lazy_modules__ = ["pandas"]\n\n{source}'
    )
    assert collect_errors_for_file(path) == []


def test_main_outputs_lazy_modules_format_for_multilevel_relative_import(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The suggested snippet must be copy-paste valid on Python < 3.12, so the
    # ``rsplit`` separator uses the opposite quote of the outer f-string.
    path = tmp_path / "mod.py"
    path.write_text(
        "from ..subpackage import helper\n\n\ndef f():\n    return helper\n",
        encoding="utf-8",
    )

    with pytest.raises(SystemExit) as excinfo:
        main(["--format", "lazy-modules", str(path)])

    assert excinfo.value.code == 1

    captured = capsys.readouterr()
    assert captured.out == (
        f"{path}: __lazy_modules__ = "
        "[f\"{__spec__.parent.rsplit('.', 1)[0]}.subpackage\"]\n"
    )
    assert captured.err == ""


def test_main_outputs_lazy_modules_format_multilevel_strict_typing(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # ``--strict-typing`` adds the ``(__spec__.parent or "")`` guard so the
    # snippet type-checks under strict optional checking.
    path = tmp_path / "mod.py"
    path.write_text(
        "from ..subpackage import helper\n\n\ndef f():\n    return helper\n",
        encoding="utf-8",
    )

    with pytest.raises(SystemExit) as excinfo:
        main(["--format", "lazy-modules", "--strict-typing", str(path)])

    assert excinfo.value.code == 1

    captured = capsys.readouterr()
    assert captured.out == (
        f"{path}: __lazy_modules__ = "
        "[f\"{(__spec__.parent or '').rsplit('.', 1)[0]}.subpackage\"]\n"
    )
    assert captured.err == ""


def test_main_outputs_lazy_modules_format_for_clean_file(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text(
        '__lazy_modules__ = ["numpy"]\nimport numpy\n',
        encoding="utf-8",
    )

    _run_main_and_assert_no_output(["--format", "lazy-modules", str(path)], capsys)


def test_main_outputs_lazy_modules_format_skips_empty_recommendation(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text("import pathlib\nBASE = pathlib.Path.home()\n", encoding="utf-8")

    _run_main_and_assert_no_output(["--format", "lazy-modules", str(path)], capsys)


def test_main_passes_when_file_is_configured(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text(
        '__lazy_modules__ = ["numpy"]\nimport numpy\n',
        encoding="utf-8",
    )

    _run_main_and_assert_no_output([str(path)], capsys)


def test_main_apply_replaces_existing_lazy_modules(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text(
        '__lazy_modules__ = ["unused"]\nimport numpy\n',
        encoding="utf-8",
    )

    _run_main_and_assert_no_output(["--apply=list", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        '__lazy_modules__ = ["numpy"]\nimport numpy\n'
    )


@pytest.mark.parametrize("mode", ["list", "tuple", "set", "native", "dynamic"])
@pytest.mark.parametrize(
    "declaration",
    [
        '__lazy_modules__ = ["decimal"]; sentinel = 42',
        'é = 42; __lazy_modules__ = ["decimal"]',
        '__lazy_modules__ = [\n    "decimal",\n]; sentinel = 42',
        'sentinel = 42; \\\n__lazy_modules__ = ["decimal"]',
        '__lazy_modules__ = sentinel = ["decimal"]',
        '__lazy_modules__ = ["decimal"]  # keep this comment',
    ],
)
def test_main_apply_preserves_shared_assignment(
    tmp_path: Path,
    mode: str,
    declaration: str,
) -> None:
    path = tmp_path / "mod.py"
    source = f"{declaration}\nimport decimal\n\ndef f(): return decimal.Decimal\n"
    path.write_text(source, encoding="utf-8")

    main([f"--apply={mode}", str(path)])
    assert path.read_text(encoding="utf-8") == source


def test_main_apply_preserves_code_after_duplicate_assignments(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    declarations = (
        '__lazy_modules__ = [\n    "decimal",\n]\n__lazy_modules__ = ["decimal"]\n'
    )
    body = "import decimal\nsentinel = 42\n\ndef f(): return decimal.Decimal\n"
    path.write_text(declarations + body, encoding="utf-8")

    _run_main_and_assert_no_output(["--apply=tuple", str(path)], capsys)
    assert (
        path.read_text(encoding="utf-8") == f'__lazy_modules__ = ("decimal",)\n{body}'
    )


def test_main_apply_omits_parents_of_dotted_import(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    body = "import xml.etree.ElementTree as ET\n\ndef fn():\n    return ET\n"
    path.write_text(body, encoding="utf-8")

    _run_main_and_assert_no_output(["--apply=list", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        f'__lazy_modules__ = ["xml.etree.ElementTree"]\n\n{body}'
    )


@pytest.mark.parametrize(
    ("mode", "declaration", "expected"),
    [
        (
            "list",
            '__lazy_modules__ = ["xml", "xml.etree", "xml.etree.ElementTree"]',
            '__lazy_modules__ = ["xml.etree.ElementTree"]',
        ),
        (
            "set",
            '__lazy_modules__ = {"xml", "xml.etree", "xml.etree.ElementTree"}',
            '__lazy_modules__ = {"xml.etree.ElementTree"}',
        ),
    ],
)
def test_main_apply_removes_declared_parents_of_dotted_import(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    mode: str,
    declaration: str,
    expected: str,
) -> None:
    path = tmp_path / "mod.py"
    body = "import xml.etree.ElementTree as ET\n\ndef fn():\n    return ET\n"
    path.write_text(f"{declaration}\n{body}", encoding="utf-8")

    _run_main_and_assert_no_output([f"--apply={mode}", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == f"{expected}\n{body}"


def test_main_apply_leaves_try_block_imports_alone(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Imports inside try/except are not added to __lazy_modules__ (#82)."""
    path = tmp_path / "mod.py"
    content = (
        "try:\n"
        "    from ._version import version as __version__\n"
        "except ImportError:\n"
        "    __version__ = None\n"
    )
    path.write_text(content, encoding="utf-8")

    _run_main_and_assert_no_output(["--apply=set", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == content


def test_main_apply_preserves_single_quote_style(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text(
        "__lazy_modules__ = ['unused']\nimport numpy\n",
        encoding="utf-8",
    )

    _run_main_and_assert_no_output(["--apply=list", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        "__lazy_modules__ = ['numpy']\nimport numpy\n"
    )


def test_main_apply_leaves_correct_single_quoted_file_unchanged(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    content = "__lazy_modules__ = ['numpy']\nimport numpy\n"
    path.write_text(content, encoding="utf-8")

    _run_main_and_assert_no_output(["--apply=list", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == content


def test_main_apply_multilevel_relative_uses_non_clashing_quotes(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # ``from ..foo import bar`` becomes an f-string whose ``rsplit`` separator
    # must not reuse the outer quote, or it is a syntax error on Python < 3.12
    # (GH-78).
    path = tmp_path / "mod.py"
    path.write_text(
        "from ..foo import bar\n\n\ndef f():\n    return bar\n",
        encoding="utf-8",
    )

    _run_main_and_assert_no_output(["--apply=list", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        "__lazy_modules__ = [f\"{__spec__.parent.rsplit('.', 1)[0]}.foo\"]\n"
        "\nfrom ..foo import bar\n\n\ndef f():\n    return bar\n"
    )


def test_main_apply_multidotted_relative_keeps_full_path(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # ``from .builder.generator import parse`` must declare the full dotted path
    # ``…parent.builder.generator``; a truncated ``…parent.builder`` entry never
    # lazifies the import because PEP 810 matching is exact (GH-90).
    path = tmp_path / "mod.py"
    path.write_text(
        "from .builder.generator import parse\n\n\ndef f():\n    return parse\n",
        encoding="utf-8",
    )

    _run_main_and_assert_no_output(["--apply=list", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        '__lazy_modules__ = [f"{__spec__.parent}.builder.generator"]\n'
        "\nfrom .builder.generator import parse\n\n\ndef f():\n    return parse\n"
    )


def test_main_apply_relative_package_only_declares_parent(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text(
        "from . import helper\n\n\ndef f():\n    return helper\n",
        encoding="utf-8",
    )

    _run_main_and_assert_no_output(["--apply=list", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        '__lazy_modules__ = [f"{__spec__.parent}"]\n'
        "\nfrom . import helper\n\n\ndef f():\n    return helper\n"
    )


def test_main_apply_multilevel_relative_strict_typing_adds_guard(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # ``--strict-typing`` wraps the parent in ``(__spec__.parent or "")``; the
    # ``rsplit`` separator still uses the opposite quote (GH-78).
    path = tmp_path / "mod.py"
    path.write_text(
        "from ..foo import bar\n\n\ndef f():\n    return bar\n",
        encoding="utf-8",
    )

    _run_main_and_assert_no_output(
        ["--apply=list", "--strict-typing", str(path)], capsys
    )
    assert path.read_text(encoding="utf-8") == (
        "__lazy_modules__ = [f\"{(__spec__.parent or '').rsplit('.', 1)[0]}.foo\"]\n"
        "\nfrom ..foo import bar\n\n\ndef f():\n    return bar\n"
    )


def test_main_apply_multilevel_relative_preserves_single_quote_style(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # With a single-quote outer f-string, the ``rsplit`` separator keeps its
    # double quote (still non-clashing) and the existing style is preserved.
    path = tmp_path / "mod.py"
    path.write_text(
        "__lazy_modules__ = ['unused']\n"
        "from ..foo import bar\n\n\ndef f():\n    return bar\n",
        encoding="utf-8",
    )

    _run_main_and_assert_no_output(["--apply=list", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        "__lazy_modules__ = [f'{__spec__.parent.rsplit(\".\", 1)[0]}.foo']\n"
        "from ..foo import bar\n\n\ndef f():\n    return bar\n"
    )


def test_main_apply_default_drops_legacy_multilevel_guard(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Without ``--strict-typing`` the guarded ``(__spec__.parent or "")`` form is
    # recognized and rewritten back to the plainer default form.
    path = tmp_path / "mod.py"
    path.write_text(
        "__lazy_modules__ = [f\"{(__spec__.parent or '').rsplit('.', 1)[0]}.foo\"]\n"
        "\nfrom ..foo import bar\n\n\ndef f():\n    return bar\n",
        encoding="utf-8",
    )

    _run_main_and_assert_no_output(["--apply=list", str(path)], capsys)

    assert path.read_text(encoding="utf-8") == (
        "__lazy_modules__ = [f\"{__spec__.parent.rsplit('.', 1)[0]}.foo\"]\n"
        "\nfrom ..foo import bar\n\n\ndef f():\n    return bar\n"
    )


def test_main_apply_strict_typing_adds_guard_to_legacy_form(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # ``--strict-typing`` migrates a plain declaration to the guarded form so it
    # type-checks under strict optional checking.
    path = tmp_path / "mod.py"
    path.write_text(
        "__lazy_modules__ = [f\"{__spec__.parent.rsplit('.', 1)[0]}.foo\"]\n"
        "\nfrom ..foo import bar\n\n\ndef f():\n    return bar\n",
        encoding="utf-8",
    )

    _run_main_and_assert_no_output(
        ["--apply=list", "--strict-typing", str(path)], capsys
    )

    assert path.read_text(encoding="utf-8") == (
        "__lazy_modules__ = [f\"{(__spec__.parent or '').rsplit('.', 1)[0]}.foo\"]\n"
        "\nfrom ..foo import bar\n\n\ndef f():\n    return bar\n"
    )


def test_main_apply_inserts_after_comments_and_docstring(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text(
        "# SPDX-License-Identifier: BSD-3-Clause\n"
        '"""Module docs."""\n\n'
        "import pandas\n",
        encoding="utf-8",
    )

    _run_main_and_assert_no_output(["--apply=list", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        '# SPDX-License-Identifier: BSD-3-Clause\n"""Module docs."""\n\n'
        '__lazy_modules__ = ["pandas"]\n\nimport pandas\n'
    )


def test_main_apply_inserts_after_future_annotations_import(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text(
        "from __future__ import annotations\n\nimport requests\n",
        encoding="utf-8",
    )

    _run_main_and_assert_no_output(["--apply=list", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        "from __future__ import annotations\n"
        "\n"
        '__lazy_modules__ = ["requests"]\n'
        "\n"
        "import requests\n"
    )


def test_main_apply_inserts_blank_line_after_future_annotations_import_when_missing(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text(
        "from __future__ import annotations\nimport requests\n",
        encoding="utf-8",
    )

    _run_main_and_assert_no_output(["--apply=list", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        "from __future__ import annotations\n"
        "\n"
        '__lazy_modules__ = ["requests"]\n'
        "\n"
        "import requests\n"
    )


def test_apply_splits_long_assignment_multiline(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    imports = "".join(f"import long_package_name_{i}\n" for i in range(5))
    path.write_text(
        f"from __future__ import annotations\n\n{imports}", encoding="utf-8"
    )

    _run_main_and_assert_no_output(["--apply=list", str(path)], capsys)
    text = path.read_text(encoding="utf-8")
    assert "__lazy_modules__ = [\n" in text
    assert '    "long_package_name_0",\n' in text
    # Magic trailing comma on the final element keeps black/ruff from collapsing.
    assert '    "long_package_name_4",\n]\n' in text


def test_apply_keeps_short_assignment_single_line(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text(
        "from __future__ import annotations\n\nimport requests\n",
        encoding="utf-8",
    )

    _run_main_and_assert_no_output(["--apply=list", str(path)], capsys)
    assert '__lazy_modules__ = ["requests"]\n' in path.read_text(encoding="utf-8")


def test_apply_line_length_option_controls_split(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    imports = "".join(f"import pkg_{i}\n" for i in range(4))
    path.write_text(
        f"from __future__ import annotations\n\n{imports}", encoding="utf-8"
    )

    # A tiny line-length forces every assignment to be split.
    _run_main_and_assert_no_output(
        ["--apply=list", "--line-length=20", str(path)], capsys
    )
    assert "__lazy_modules__ = [\n" in path.read_text(encoding="utf-8")


def test_apply_line_length_zero_disables_split(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    imports = "".join(f"import long_package_name_{i}\n" for i in range(5))
    path.write_text(
        f"from __future__ import annotations\n\n{imports}", encoding="utf-8"
    )

    # A line length of 0 disables splitting, keeping the old single-line output.
    _run_main_and_assert_no_output(
        ["--apply=list", "--line-length=0", str(path)], capsys
    )
    text = path.read_text(encoding="utf-8")
    assert "__lazy_modules__ = [\n" not in text
    assert '"long_package_name_0", "long_package_name_1"' in text


def test_apply_invalid_line_length_errors(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text("import requests\n", encoding="utf-8")

    with pytest.raises(SystemExit):
        main(["--apply=list", "--line-length=-1", str(path)])
    assert "line-length must be a non-negative integer" in capsys.readouterr().err


def test_apply_lazy_modules_writes_raw_newlines(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = tmp_path / "mod.py"
    path.write_bytes(b"import numpy\r\n")

    original_write_text = type(path).write_text
    captured_newline: str | None = None

    def recording_write_text(
        self: Path,
        data: str,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ) -> int:
        nonlocal captured_newline
        captured_newline = newline
        return original_write_text(
            self,
            data,
            encoding=encoding,
            errors=errors,
            newline=newline,
        )

    monkeypatch.setattr(type(path), "write_text", recording_write_text)

    apply_lazy_modules(path, ["numpy"])

    assert captured_newline == ""


def test_main_apply_removes_existing_lazy_modules_when_none_recommended(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    # A file with __lazy_modules__ but no module-level imports to recommend
    path.write_text(
        '__lazy_modules__ = ["numpy"]\n\ndef helper() -> None:\n    import numpy\n',
        encoding="utf-8",
    )

    _run_main_and_assert_no_output(["--apply=list", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        "\ndef helper() -> None:\n    import numpy\n"
    )


def test_main_apply_leaves_file_unchanged_when_no_modules_and_no_existing(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    original = "def helper() -> None:\n    import numpy\n"
    path.write_text(original, encoding="utf-8")

    _run_main_and_assert_no_output(["--apply=list", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == original


def test_main_apply_list_mode_explicit_flag(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    # Existing container is a tuple; --apply=list must force a list regardless.
    path.write_text(
        '__lazy_modules__ = ("unused",)\nimport numpy\n',
        encoding="utf-8",
    )

    _run_main_and_assert_no_output(["--apply=list", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        '__lazy_modules__ = ["numpy"]\nimport numpy\n'
    )


def test_main_apply_set_mode_writes_set_literal(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text("import numpy\n", encoding="utf-8")

    _run_main_and_assert_no_output(["--apply=set", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        '__lazy_modules__ = {"numpy"}\n\nimport numpy\n'
    )


def test_main_apply_set_mode_keeps_type_checking_else_import(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = """\
__lazy_modules__ = {"tarfile"}

import sys

TYPE_CHECKING = False
if TYPE_CHECKING:
    import tarfile
elif sys.version_info < (3, 10, 13) or (3, 11) <= sys.version_info < (3, 11, 5):
    from backports import tarfile
else:
    import tarfile
"""
    path = tmp_path / "mod.py"
    path.write_text(source, encoding="utf-8")

    _run_main_and_assert_no_output(["--apply=set", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == source


def test_main_apply_set_mode_overrides_existing_list(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text(
        '__lazy_modules__ = ["unused"]\nimport numpy\n',
        encoding="utf-8",
    )

    _run_main_and_assert_no_output(["--apply=set", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        '__lazy_modules__ = {"numpy"}\nimport numpy\n'
    )


def test_main_apply_set_mode_overrides_existing_tuple(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text(
        '__lazy_modules__ = ("numpy",)\nimport numpy\nimport pandas\n',
        encoding="utf-8",
    )

    _run_main_and_assert_no_output(["--apply=set", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        '__lazy_modules__ = {"numpy", "pandas"}\nimport numpy\nimport pandas\n'
    )


def test_main_apply_set_mode_overrides_existing_correct_list(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Content is already correct but container type is list — must still convert.
    path = tmp_path / "mod.py"
    path.write_text(
        '__lazy_modules__ = ["numpy"]\nimport numpy\n',
        encoding="utf-8",
    )

    _run_main_and_assert_no_output(["--apply=set", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        '__lazy_modules__ = {"numpy"}\nimport numpy\n'
    )


def test_main_apply_list_mode_overrides_existing_correct_set(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Content is already correct but container type is set — must still convert.
    path = tmp_path / "mod.py"
    path.write_text(
        '__lazy_modules__ = {"numpy"}\nimport numpy\n',
        encoding="utf-8",
    )

    _run_main_and_assert_no_output(["--apply=list", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        '__lazy_modules__ = ["numpy"]\nimport numpy\n'
    )


@pytest.mark.skipif(
    sys.version_info < (3, 15),
    reason="Python 3.15 lazy import AST is required",
)
def test_main_apply_list_mode_converts_native_lazy_import(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text("lazy import numpy\n", encoding="utf-8")

    _run_main_and_assert_no_output(["--apply=list", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        '__lazy_modules__ = ["numpy"]\n\nimport numpy\n'
    )


@pytest.mark.skipif(
    sys.version_info < (3, 15),
    reason="Python 3.15 lazy import AST is required",
)
@pytest.mark.parametrize("statement", ["import numpy", "from numpy import array"])
def test_main_apply_list_mode_converts_continued_native_import(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], statement: str
) -> None:
    path = tmp_path / "mod.py"
    path.write_text(f"lazy \\\n    {statement}  # keep\n", encoding="utf-8")

    _run_main_and_assert_no_output(["--apply=list", str(path)], capsys)
    result = path.read_text(encoding="utf-8")
    ast.parse(result)
    assert result == f'__lazy_modules__ = ["numpy"]\n\n{statement}  # keep\n'


@pytest.mark.skipif(
    sys.version_info < (3, 15),
    reason="Python 3.15 lazy import AST is required",
)
def test_main_apply_set_mode_converts_native_lazy_import(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text("lazy import numpy\n", encoding="utf-8")

    _run_main_and_assert_no_output(["--apply=set", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        '__lazy_modules__ = {"numpy"}\n\nimport numpy\n'
    )


@pytest.mark.skipif(
    sys.version_info < (3, 15),
    reason="Python 3.15 lazy import AST is required",
)
def test_main_apply_tuple_mode_converts_native_lazy_import(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text("lazy import numpy\n", encoding="utf-8")

    _run_main_and_assert_no_output(["--apply=tuple", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        '__lazy_modules__ = ("numpy",)\n\nimport numpy\n'
    )


def test_main_apply_tuple_mode_writes_tuple_literal(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text("import numpy\n", encoding="utf-8")

    _run_main_and_assert_no_output(["--apply=tuple", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        '__lazy_modules__ = ("numpy",)\n\nimport numpy\n'
    )


def test_main_apply_tuple_mode_writes_multi_element_tuple(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text("import numpy\nimport pandas\n", encoding="utf-8")

    _run_main_and_assert_no_output(["--apply=tuple", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        '__lazy_modules__ = ("numpy", "pandas")\n\nimport numpy\nimport pandas\n'
    )


def test_main_apply_tuple_mode_overrides_existing_list(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text(
        '__lazy_modules__ = ["unused"]\nimport numpy\n',
        encoding="utf-8",
    )

    _run_main_and_assert_no_output(["--apply=tuple", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        '__lazy_modules__ = ("numpy",)\nimport numpy\n'
    )


def test_main_apply_tuple_mode_overrides_existing_set(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text(
        '__lazy_modules__ = {"numpy"}\nimport numpy\nimport pandas\n',
        encoding="utf-8",
    )

    _run_main_and_assert_no_output(["--apply=tuple", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        '__lazy_modules__ = ("numpy", "pandas")\nimport numpy\nimport pandas\n'
    )


def test_main_apply_tuple_mode_preserves_existing_tuple(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Content is already correct but --apply=tuple must still write it as a tuple.
    path = tmp_path / "mod.py"
    path.write_text(
        '__lazy_modules__ = ["numpy"]\nimport numpy\n',
        encoding="utf-8",
    )

    _run_main_and_assert_no_output(["--apply=tuple", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        '__lazy_modules__ = ("numpy",)\nimport numpy\n'
    )


@pytest.mark.skipif(
    sys.version_info < (3, 15),
    reason="Python 3.15 lazy import AST is required",
)
def test_main_apply_dynamic_mode_converts_native_lazy_import(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text("lazy import numpy\n", encoding="utf-8")

    _run_main_and_assert_no_output(["--apply=dynamic", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        "class AllLazy:\n"
        "    @staticmethod\n"
        "    def __contains__(_: str) -> bool:\n"
        "        return True\n"
        "\n"
        "\n"
        "__lazy_modules__ = AllLazy()\n"
        "\n"
        "import numpy\n"
    )


def test_main_apply_invalid_mode_exits(
    tmp_path: Path,
) -> None:
    path = tmp_path / "mod.py"
    path.write_text("import numpy\n", encoding="utf-8")

    with pytest.raises(SystemExit) as excinfo:
        main(["--apply=bad", str(path)])

    assert excinfo.value.code == 2


def test_main_jobs_rejects_non_positive(
    tmp_path: Path,
) -> None:
    path = tmp_path / "mod.py"
    path.write_text("import numpy\n", encoding="utf-8")

    with pytest.raises(SystemExit) as excinfo:
        main(["-j", "0", str(path)])

    assert excinfo.value.code == 2

    with pytest.raises(SystemExit) as excinfo:
        main(["-j", "-4", str(path)])

    assert excinfo.value.code == 2


def test_main_apply_native_adds_lazy_prefix_to_import(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text("import numpy\n", encoding="utf-8")

    _run_main_and_assert_no_output(["--apply=native", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == "lazy import numpy\n"


def test_main_apply_native_adds_lazy_prefix_to_from_import(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text("from pathlib import Path\n", encoding="utf-8")

    _run_main_and_assert_no_output(["--apply=native", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == "lazy from pathlib import Path\n"


def test_main_apply_native_removes_lazy_modules_assignment(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text(
        '__lazy_modules__ = ["numpy"]\nimport numpy\n',
        encoding="utf-8",
    )

    _run_main_and_assert_no_output(["--apply=native", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == "lazy import numpy\n"


def test_main_apply_native_only_lazifies_recommended_imports(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    # pathlib is used at module level so it should NOT be lazified
    path.write_text(
        "import numpy\nimport pathlib\nBASE = pathlib.Path.home()\n",
        encoding="utf-8",
    )

    _run_main_and_assert_no_output(["--apply=native", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        "lazy import numpy\nimport pathlib\nBASE = pathlib.Path.home()\n"
    )


def test_main_apply_native_handles_multiple_imports(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text("import numpy\nimport pandas\n", encoding="utf-8")

    _run_main_and_assert_no_output(["--apply=native", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        "lazy import numpy\nlazy import pandas\n"
    )


def test_main_apply_native_removes_existing_lazy_modules_when_no_recommended(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text(
        '__lazy_modules__ = ["numpy"]\n\ndef helper() -> None:\n    import numpy\n',
        encoding="utf-8",
    )

    _run_main_and_assert_no_output(["--apply=native", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        "\ndef helper() -> None:\n    import numpy\n"
    )


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "import json, os\nos.getcwd()\ndef f(): return json\n",
            "import os\nlazy import json\nos.getcwd()\ndef f(): return json\n",
            id="basic",
        ),
        pytest.param(
            "import json as j, os, csv as c\nos.getcwd()\ndef f(): return j, c\n",
            "import os\nlazy import json as j, csv as c\nos.getcwd()\n"
            "def f(): return j, c\n",
            id="aliases",
        ),
        pytest.param(
            "if True:\n    import json, os\n    os.getcwd()\ndef f(): return json\n",
            "if True:\n    import os\n    lazy import json\n    os.getcwd()\n"
            "def f(): return json\n",
            id="indent",
        ),
        pytest.param(
            "import json, os  # comment\nos.getcwd()\ndef f(): return json\n",
            "import os  # comment\nlazy import json  # comment\nos.getcwd()\n"
            "def f(): return json\n",
            id="comment",
        ),
        pytest.param(
            "import json, os;\nos.getcwd()\ndef f(): return json\n",
            "import os\nlazy import json\nos.getcwd()\ndef f(): return json\n",
            id="semicolon",
        ),
        pytest.param(
            "import json, \\\n    os\nos.getcwd()\ndef f(): return json\n",
            "import os\nlazy import json\nos.getcwd()\ndef f(): return json\n",
            id="continuation",
        ),
        pytest.param(
            "import json, os\r\nos.getcwd()\r\ndef f(): return json\r\n",
            "import os\r\nlazy import json\r\nos.getcwd()\r\ndef f(): return json\r\n",
            id="crlf",
        ),
    ],
)
def test_main_apply_native_splits_mixed_import(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    source: str,
    expected: str,
) -> None:
    path = tmp_path / "mod.py"
    path.write_bytes(source.encode())

    _run_main_and_assert_no_output(["--apply=native", str(path)], capsys)
    assert path.read_bytes().decode() == expected


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("import json, os; x = 1\n", id="trailing-stmt"),
        pytest.param("x = 1; import json, os\n", id="leading-stmt"),
        pytest.param("x = 1; import json\n", id="leading-all-lazy"),
        pytest.param("if True: import json\n", id="compound"),
    ],
)
def test_apply_native_skips_unsafe_import_line(tmp_path: Path, source: str) -> None:
    path = tmp_path / "mod.py"
    path.write_text(source, encoding="utf-8")

    apply_lazy_modules(path, ["json"], mode="native")
    assert path.read_text(encoding="utf-8") == source


def test_build_noqa_map_bare_noqa() -> None:
    noqa_map = _build_noqa_map("import numpy  # noqa\n")
    assert noqa_map == {1: None}


def test_build_noqa_map_noqa_with_single_code() -> None:
    noqa_map = _build_noqa_map("import numpy  # noqa: LZY102\n")
    assert noqa_map == {1: {"LZY102"}}


def test_build_noqa_map_noqa_with_multiple_codes() -> None:
    noqa_map = _build_noqa_map("import numpy  # noqa: LZY101, LZY102\n")
    assert noqa_map == {1: {"LZY101", "LZY102"}}


def test_build_noqa_map_noqa_case_insensitive() -> None:
    noqa_map = _build_noqa_map("import numpy  # NOQA\n")
    assert noqa_map == {1: None}


def test_build_noqa_map_no_noqa() -> None:
    noqa_map = _build_noqa_map("import numpy\n")
    assert noqa_map == {}


def test_collect_errors_suppressed_by_bare_noqa(tmp_path: Path) -> None:
    path = tmp_path / "mod.py"
    path.write_text("import numpy  # noqa\n", encoding="utf-8")

    errors = collect_errors_for_file(path)

    assert errors == []


def test_collect_errors_suppressed_by_matching_code(tmp_path: Path) -> None:
    path = tmp_path / "mod.py"
    path.write_text("import numpy  # noqa: LZY102\n", encoding="utf-8")

    errors = collect_errors_for_file(path)

    assert errors == []


def test_collect_errors_not_suppressed_by_different_code(tmp_path: Path) -> None:
    path = tmp_path / "mod.py"
    path.write_text("import numpy  # noqa: LZY101\n", encoding="utf-8")

    errors = collect_errors_for_file(path)

    assert errors == [
        (1, 0, "LZY102 module 'numpy' should be listed in __lazy_modules__"),
    ]


def test_collect_errors_suppressed_by_one_of_multiple_codes(tmp_path: Path) -> None:
    path = tmp_path / "mod.py"
    path.write_text("import numpy  # noqa: LZY101, LZY102\n", encoding="utf-8")

    errors = collect_errors_for_file(path)

    assert errors == []


def test_collect_errors_noqa_only_suppresses_its_own_line(tmp_path: Path) -> None:
    path = tmp_path / "mod.py"
    path.write_text("import numpy  # noqa\nimport pandas\n", encoding="utf-8")

    errors = collect_errors_for_file(path)

    assert errors == [
        (2, 0, "LZY102 module 'pandas' should be listed in __lazy_modules__"),
    ]


def test_main_noqa_suppresses_output_and_exits_zero(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text("import numpy  # noqa\n", encoding="utf-8")

    _run_main_and_assert_no_output([str(path)], capsys)


def test_main_noqa_with_code_suppresses_output_and_exits_zero(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text("import numpy  # noqa: LZY102\n", encoding="utf-8")

    _run_main_and_assert_no_output([str(path)], capsys)


@pytest.mark.parametrize("mode", ["list", "set", "dynamic", "native"])
@pytest.mark.parametrize(
    "comment", ["# noqa", "# noqa: LZY101", "# noqa: E501, LZY101"]
)
def test_main_apply_respects_noqa(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    mode: str,
    comment: str,
) -> None:
    """``--apply`` must not add back a noqa'd import (henryiii/flake8-lazy#118)."""
    path = tmp_path / "mod.py"
    content = (
        "import contextlib\n"
        "\n"
        "with contextlib.suppress(ImportError):\n"
        f"    import winreg  {comment}\n"
        "\n"
        'print("winreg" in globals())\n'
    )
    path.write_text(content, encoding="utf-8")

    _run_main_and_assert_no_output([f"--apply={mode}", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == content


def test_main_apply_noqa_keeps_other_recommendations(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    body = "import numpy  # noqa: LZY102\nimport pandas\n"
    path.write_text(body, encoding="utf-8")

    _run_main_and_assert_no_output(["--apply=list", str(path)], capsys)
    assert (
        path.read_text(encoding="utf-8") == f'__lazy_modules__ = ["pandas"]\n\n{body}'
    )


def test_main_apply_noqa_other_code_still_applies(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    body = "import numpy  # noqa: LZY101\n"
    path.write_text(body, encoding="utf-8")

    _run_main_and_assert_no_output(["--apply=list", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == f'__lazy_modules__ = ["numpy"]\n\n{body}'


def test_main_apply_noqa_keeps_already_declared_module(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    content = '__lazy_modules__ = ["numpy"]\nimport numpy  # noqa: LZY102\n'
    path.write_text(content, encoding="utf-8")

    _run_main_and_assert_no_output(["--apply=list", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == content


def test_main_lazy_modules_format_respects_noqa(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text("import numpy  # noqa\nimport pandas\n", encoding="utf-8")

    with pytest.raises(SystemExit, match="1"):
        main(["--format=lazy-modules", str(path)])
    assert capsys.readouterr().out == f'{path}: __lazy_modules__ = ["pandas"]\n'


def test_build_noqa_map_ignores_noqa_in_string() -> None:
    source = 'import numpy; marker = "# noqa"\ndoc = """\n# noqa\n"""\n'
    assert _build_noqa_map(source) == {}


def test_main_apply_ignores_noqa_in_string(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    body = 'import numpy; marker = "# noqa"\n'
    path.write_text(body, encoding="utf-8")

    _run_main_and_assert_no_output(["--apply=list", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == f'__lazy_modules__ = ["numpy"]\n\n{body}'


def test_main_lazy_modules_format_ignores_noqa_in_string(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text('import numpy; marker = "# noqa"\n', encoding="utf-8")

    with pytest.raises(SystemExit, match="1"):
        main(["--format=lazy-modules", str(path)])
    assert capsys.readouterr().out == f'{path}: __lazy_modules__ = ["numpy"]\n'


def test_main_apply_dynamic_inserts_alllazy_class(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text("import numpy\n", encoding="utf-8")

    _run_main_and_assert_no_output(["--apply=dynamic", str(path)], capsys)
    result = path.read_text(encoding="utf-8")
    assert "class AllLazy:" in result
    assert "__contains__" in result
    assert "__lazy_modules__ = AllLazy()" in result
    assert "import numpy" in result


def test_main_apply_dynamic_replaces_existing_list(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text(
        '__lazy_modules__ = ["numpy"]\nimport numpy\n',
        encoding="utf-8",
    )

    _run_main_and_assert_no_output(["--apply=dynamic", str(path)], capsys)
    result = path.read_text(encoding="utf-8")
    assert "__lazy_modules__ = AllLazy()" in result
    assert '["numpy"]' not in result


def test_main_apply_dynamic_is_noop_when_already_dynamic(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    original = (
        "class AllLazy:\n"
        "    @staticmethod\n"
        "    def __contains__(_: str) -> bool:\n"
        "        return True\n"
        "\n"
        "\n"
        "__lazy_modules__ = AllLazy()\n"
        "import numpy\n"
    )
    path = tmp_path / "mod.py"
    path.write_text(original, encoding="utf-8")

    _run_main_and_assert_no_output(["--apply=dynamic", str(path)], capsys)
    assert path.read_text(encoding="utf-8") == original


def test_main_apply_dynamic_produces_no_errors(
    tmp_path: Path,
) -> None:
    path = tmp_path / "mod.py"
    path.write_text("import numpy\n", encoding="utf-8")

    main(["--apply=dynamic", str(path)])
    # Re-run checker on the rewritten file — should produce no errors.
    errors = collect_errors_for_file(path)

    assert errors == []


def test_checker_produces_no_errors_for_dynamic_lazy_modules(
    tmp_path: Path,
) -> None:
    path = tmp_path / "mod.py"
    path.write_text(
        "class AllLazy:\n"
        "    @staticmethod\n"
        "    def __contains__(_: str) -> bool:\n"
        "        return True\n"
        "\n"
        "\n"
        "__lazy_modules__ = AllLazy()\n"
        "import numpy\n"
        "import pandas\n",
        encoding="utf-8",
    )

    errors = collect_errors_for_file(path)

    assert errors == []


# ---------------------------------------------------------------------------
# import_preset tests
# ---------------------------------------------------------------------------


def test_collect_errors_for_file_preset_none_flags_always_imported(
    tmp_path: Path,
) -> None:
    """With preset=none, even always-imported stdlib modules are flagged."""
    path = tmp_path / "mod.py"
    path.write_text("import sys\n", encoding="utf-8")

    errors = collect_errors_for_file(path, import_preset="none")

    assert any("sys" in msg for _, _, msg in errors)


def test_collect_errors_for_file_preset_default_skips_always_imported(
    tmp_path: Path,
) -> None:
    """With the default preset, always-imported modules are not flagged."""
    path = tmp_path / "mod.py"
    path.write_text("import sys\n", encoding="utf-8")

    errors = collect_errors_for_file(path)

    assert errors == []


def test_collect_errors_for_file_preset_default_skips_more_modules(
    tmp_path: Path,
) -> None:
    """With preset=default, site-startup modules like os are also not flagged."""
    path = tmp_path / "mod.py"
    path.write_text("import os\n", encoding="utf-8")

    errors_minimal = collect_errors_for_file(path, import_preset="minimal")
    errors_default = collect_errors_for_file(path, import_preset="default")

    assert any("os" in msg for _, _, msg in errors_minimal)
    assert errors_default == []


def test_collect_recommended_preset_none_includes_always_imported(
    tmp_path: Path,
) -> None:
    """With preset=none, always-imported modules appear in recommendations."""
    path = tmp_path / "mod.py"
    path.write_text("import sys\n", encoding="utf-8")

    mods = collect_recommended_lazy_modules_for_file(path, import_preset="none")

    assert "sys" in mods


def test_collect_recommended_preset_default_excludes_always_imported(
    tmp_path: Path,
) -> None:
    """With the default preset, always-imported modules are not recommended."""
    path = tmp_path / "mod.py"
    path.write_text("import sys\n", encoding="utf-8")

    mods = collect_recommended_lazy_modules_for_file(path)

    assert "sys" not in mods


@pytest.mark.parametrize("preset", ["none", "minimal", "default"])
def test_collect_recommended_includes_concurrent_futures(
    tmp_path: Path, preset: str
) -> None:
    path = tmp_path / "mod.py"
    path.write_text(
        "from concurrent.futures import ThreadPoolExecutor\n", encoding="utf-8"
    )

    mods = collect_recommended_lazy_modules_for_file(path, import_preset=preset)
    errors = collect_errors_for_file(path, import_preset=preset)

    assert "concurrent.futures" in mods
    assert any("'concurrent.futures'" in msg for _, _, msg in errors)


def test_main_import_preset_none_flags_always_imported(tmp_path: Path) -> None:
    """``--lazy-import-preset=none`` flags always-imported stdlib modules."""
    path = tmp_path / "mod.py"
    path.write_text("import sys\n", encoding="utf-8")

    with pytest.raises(SystemExit, match="1"):
        main(["--lazy-import-preset=none", str(path)])


def test_main_import_preset_default_skips_always_imported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--lazy-import-preset=default suppresses errors for always-imported modules."""
    path = tmp_path / "mod.py"
    path.write_text("import sys\n", encoding="utf-8")

    _run_main_and_assert_no_output([str(path)], capsys)


# ---------------------------------------------------------------------------
# exclude_modules tests
# ---------------------------------------------------------------------------


def test_collect_errors_exclude_modules_skips_listed_module(
    tmp_path: Path,
) -> None:
    """Modules in exclude_modules are not flagged even if they are importable."""
    path = tmp_path / "mod.py"
    path.write_text("import numpy\n", encoding="utf-8")

    errors_without = collect_errors_for_file(path)
    errors_with = collect_errors_for_file(path, exclude_modules=frozenset({"numpy"}))

    assert any("numpy" in msg for _, _, msg in errors_without)
    assert errors_with == []


def test_collect_recommended_exclude_modules_excludes_listed_module(
    tmp_path: Path,
) -> None:
    """Modules in exclude_modules are excluded from recommendations."""
    path = tmp_path / "mod.py"
    path.write_text("import numpy\nimport pandas\n", encoding="utf-8")

    mods_without = collect_recommended_lazy_modules_for_file(path)
    mods_with = collect_recommended_lazy_modules_for_file(
        path, exclude_modules=frozenset({"numpy"})
    )

    assert "numpy" in mods_without
    assert "numpy" not in mods_with
    assert "pandas" in mods_with


def test_main_exclude_modules_skips_listed_module(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--lazy-exclude-modules`` suppresses errors for listed modules."""
    path = tmp_path / "mod.py"
    path.write_text("import numpy\n", encoding="utf-8")

    _run_main_and_assert_no_output(["--lazy-exclude-modules=numpy", str(path)], capsys)


def test_main_exclude_modules_comma_separated(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--lazy-exclude-modules`` accepts a comma-separated list."""
    path = tmp_path / "mod.py"
    path.write_text("import numpy\nimport pandas\n", encoding="utf-8")

    _run_main_and_assert_no_output(
        ["--lazy-exclude-modules=numpy,pandas", str(path)], capsys
    )


# ---------------------------------------------------------------------------
# config file ([tool.flake8-lazy.standalone]) tests
# ---------------------------------------------------------------------------


def _write_config(directory: Path, body: str) -> Path:
    config = directory / "pyproject.toml"
    config.write_text(f"[tool.flake8-lazy.standalone]\n{body}", encoding="utf-8")
    return config


def test_find_config_file_walks_up(tmp_path: Path) -> None:
    config = tmp_path / "pyproject.toml"
    config.write_text("", encoding="utf-8")
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)

    assert find_config_file(nested) == config


def test_load_standalone_defaults_empty_without_table(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.other]\nfoo = "bar"\n', encoding="utf-8"
    )

    assert load_standalone_defaults(tmp_path) == {}


def test_load_standalone_defaults_normalizes_keys(tmp_path: Path) -> None:
    _write_config(
        tmp_path,
        'format = "lazy-modules"\n'
        'lazy-import-preset = "minimal"\n'
        'lazy-exclude-modules = ["numpy", "pandas"]\n'
        'apply = "list"\n'
        "line-length = 100\n"
        "jobs = 4\n"
        "strict-typing = true\n"
        'exclude = ["tests", "*_gen.py"]\n',
    )

    assert load_standalone_defaults(tmp_path) == {
        "format": "lazy-modules",
        "import_preset": "minimal",
        "exclude_modules": "numpy,pandas",
        "apply": "list",
        "line_length": 100,
        "jobs": 4,
        "strict_typing": True,
        "exclude": "tests,*_gen.py",
    }


def test_load_standalone_defaults_rejects_non_bool_strict_typing(
    tmp_path: Path,
) -> None:
    _write_config(tmp_path, 'strict-typing = "yes"\n')

    with pytest.raises(ConfigError, match="'strict-typing' must be a boolean"):
        load_standalone_defaults(tmp_path)


def test_load_standalone_defaults_rejects_underscore_keys(tmp_path: Path) -> None:
    # Only the exact dash-form CLI flag names are accepted.
    _write_config(tmp_path, 'lazy_exclude_modules = "numpy"\n')

    with pytest.raises(ConfigError, match="unknown key 'lazy_exclude_modules'"):
        load_standalone_defaults(tmp_path)


def test_load_standalone_defaults_rejects_string_exclude_modules(
    tmp_path: Path,
) -> None:
    # Only a TOML array is accepted; comma-separated strings are not.
    _write_config(tmp_path, 'lazy-exclude-modules = "numpy,pandas"\n')

    with pytest.raises(ConfigError, match="must be a list of strings"):
        load_standalone_defaults(tmp_path)


def test_load_standalone_defaults_rejects_string_jobs(tmp_path: Path) -> None:
    # "auto" is no longer accepted; omit the key for automatic parallelism.
    _write_config(tmp_path, 'jobs = "auto"\n')

    with pytest.raises(ConfigError, match="must be a positive integer"):
        load_standalone_defaults(tmp_path)


def test_load_standalone_defaults_rejects_unknown_key(tmp_path: Path) -> None:
    _write_config(tmp_path, 'unknown = "x"\n')

    with pytest.raises(ConfigError, match="unknown key 'unknown'"):
        load_standalone_defaults(tmp_path)


def test_load_standalone_defaults_rejects_bad_choice(tmp_path: Path) -> None:
    _write_config(tmp_path, 'format = "nonsense"\n')

    with pytest.raises(ConfigError, match="'format' must be one of"):
        load_standalone_defaults(tmp_path)


def test_load_standalone_defaults_rejects_negative_line_length(tmp_path: Path) -> None:
    _write_config(tmp_path, "line-length = -1\n")

    with pytest.raises(ConfigError, match="non-negative integer"):
        load_standalone_defaults(tmp_path)


def test_load_standalone_defaults_rejects_bool_jobs(tmp_path: Path) -> None:
    _write_config(tmp_path, "jobs = true\n")

    with pytest.raises(ConfigError, match="must be a positive integer"):
        load_standalone_defaults(tmp_path)


def test_load_standalone_defaults_rejects_malformed_toml(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("not = valid = toml", encoding="utf-8")

    with pytest.raises(ConfigError, match="failed to parse"):
        load_standalone_defaults(tmp_path)


def test_main_reads_exclude_modules_from_config(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_config(tmp_path, 'lazy-exclude-modules = ["numpy"]\n')
    path = tmp_path / "mod.py"
    path.write_text("import numpy\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    _run_main_and_assert_no_output([str(path)], capsys)


def test_main_reads_import_preset_from_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_config(tmp_path, 'lazy-import-preset = "none"\n')
    path = tmp_path / "mod.py"
    path.write_text("import sys\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    with pytest.raises(SystemExit, match="1"):
        main([str(path)])


def test_main_cli_overrides_config(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Config would flag sys (preset none), but the CLI flag wins.
    _write_config(tmp_path, 'lazy-import-preset = "none"\n')
    path = tmp_path / "mod.py"
    path.write_text("import sys\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    _run_main_and_assert_no_output(["--lazy-import-preset=default", str(path)], capsys)


def test_main_reads_format_from_config(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_config(tmp_path, 'format = "lazy-modules"\n')
    path = tmp_path / "mod.py"
    path.write_text("import numpy\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    with pytest.raises(SystemExit, match="1"):
        main([str(path)])

    captured = capsys.readouterr()
    assert captured.out == f'{path}: __lazy_modules__ = ["numpy"]\n'


def test_main_reads_apply_from_config(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_config(tmp_path, 'apply = "list"\n')
    path = tmp_path / "mod.py"
    path.write_text("import numpy\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    _run_main_and_assert_no_output([str(path)], capsys)
    assert path.read_text(encoding="utf-8") == (
        '__lazy_modules__ = ["numpy"]\n\nimport numpy\n'
    )


def test_main_invalid_config_exits_two(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_config(tmp_path, 'unknown = "x"\n')
    path = tmp_path / "mod.py"
    path.write_text("import numpy\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    with pytest.raises(SystemExit) as excinfo:
        main([str(path)])

    assert excinfo.value.code == 2
    assert "unknown key 'unknown'" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# PEP 723 script block ([tool.flake8-lazy]) tests
# ---------------------------------------------------------------------------


def _script(body: str, code: str = "import numpy\n") -> str:
    lines = "".join(f"# {line}\n" if line else "#\n" for line in body.splitlines())
    return f"# /// script\n# [tool.flake8-lazy]\n{lines}# ///\n{code}"


def test_load_script_settings_empty_without_block() -> None:
    assert load_script_settings("import numpy\n") == ScriptSettings()


def test_load_script_settings_ignores_other_tables() -> None:
    source = '# /// script\n# dependencies = ["numpy"]\n# ///\nimport numpy\n'
    assert load_script_settings(source) == ScriptSettings()


def test_load_script_settings_reads_keys() -> None:
    source = _script(
        'lazy-import-preset = "none"\n'
        'lazy-exclude-modules = ["numpy", "pandas.*"]\n'
        "strict-typing = true\n"
        "line-length = 40\n"
    )
    assert load_script_settings(source) == ScriptSettings(
        import_preset="none",
        exclude_modules=frozenset({"numpy", "pandas.*"}),
        strict_typing=True,
        line_length=40,
    )


@pytest.mark.parametrize(
    ("body", "match"),
    [
        ('format = "flake8"\n', "unknown key 'format'"),
        ('lazy-exclude-modules = "numpy"\n', "must be a list of strings"),
        ("not = valid = toml\n", "failed to parse"),
    ],
)
def test_load_script_settings_rejects_invalid(body: str, match: str) -> None:
    with pytest.raises(ScriptConfigError, match=match) as excinfo:
        load_script_settings("\n" + _script(body))
    assert excinfo.value.lineno == 2


@pytest.mark.parametrize("value", ['"oops"', "[]", "1"])
def test_load_script_settings_rejects_non_table_tool(value: str) -> None:
    source = f"\n# /// script\n# tool = {value}\n# ///\nimport numpy\n"
    with pytest.raises(ScriptConfigError, match=r"\[tool\] must be a table") as excinfo:
        load_script_settings(source)
    assert excinfo.value.lineno == 2


def test_load_script_settings_rejects_multiple_blocks() -> None:
    block = "# /// script\n# x = 1\n# ///\nimport os\n"
    with pytest.raises(ScriptConfigError, match="multiple script blocks"):
        load_script_settings(block + block)


def test_main_reads_exclude_modules_from_script(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = tmp_path / "mod.py"
    path.write_text(_script('lazy-exclude-modules = ["numpy"]\n'), encoding="utf-8")

    _run_main_and_assert_no_output([str(path)], capsys)


def test_main_script_overrides_config(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_config(tmp_path, 'lazy-exclude-modules = ["numpy"]\n')
    path = tmp_path / "mod.py"
    path.write_text(
        _script('lazy-exclude-modules = ["pandas"]\n', "import numpy\nimport pandas\n"),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    with pytest.raises(SystemExit, match="1"):
        main([str(path)])


@pytest.mark.skipif(sys.version_info >= (3, 15), reason="Requires Python before 3.15")
@pytest.mark.parametrize("jobs", ["1", "2"])
def test_main_apply_native_output_before_python315(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    jobs: str,
) -> None:
    monkeypatch.setattr("os.cpu_count", lambda: 2)
    paths = [tmp_path / "first.py", tmp_path / "second.py"]
    for path in paths:
        path.write_text("import numpy\n", encoding="utf-8")

    main(["--apply=native", "--format=lazy-modules", "-j", jobs, *map(str, paths)])

    captured = capsys.readouterr()
    expected = (
        ""
        if jobs == "1"
        else "".join(f'{path}: __lazy_modules__ = ["numpy"]\n' for path in paths)
    )
    assert captured.out == expected
    assert captured.err == ""
    for path in paths:
        assert path.read_text(encoding="utf-8") == "lazy import numpy\n"


@pytest.mark.parametrize("jobs", ["1", "2"])
def test_main_apply_uses_script_line_length(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    jobs: str,
) -> None:
    path = tmp_path / "mod.py"
    other = tmp_path / "other.py"
    code = "import numpy\nimport pandas\n"
    path.write_text(_script("line-length = 10\n", code), encoding="utf-8")
    other.write_text(code, encoding="utf-8")

    _run_main_and_assert_no_output(
        ["--apply=list", "-j", jobs, str(path), str(other)], capsys
    )
    assert '__lazy_modules__ = [\n    "numpy",\n    "pandas",\n]' in path.read_text(
        encoding="utf-8"
    )
    assert '__lazy_modules__ = ["numpy", "pandas"]' in other.read_text(encoding="utf-8")


@pytest.mark.parametrize("jobs", ["1", "2"])
def test_main_reports_invalid_script_config(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    jobs: str,
) -> None:
    path = tmp_path / "mod.py"
    other = tmp_path / "other.py"
    path.write_text(_script('unknown = "x"\n'), encoding="utf-8")
    other.write_text("", encoding="utf-8")

    with pytest.raises(SystemExit, match="1"):
        main(["-j", jobs, str(path), str(other)])

    err = capsys.readouterr().err
    assert err.startswith(f"{path}:1:0: LZY000 invalid [tool.flake8-lazy] in script")
    assert "unknown key 'unknown'" in err


def test_collect_errors_for_file_reads_script(tmp_path: Path) -> None:
    path = tmp_path / "mod.py"
    path.write_text(_script('lazy-exclude-modules = ["numpy"]\n'), encoding="utf-8")

    assert collect_errors_for_file(path) == []
    assert collect_recommended_lazy_modules_for_file(path) == []


@pytest.mark.parametrize(
    "collect", [collect_errors_for_file, collect_recommended_lazy_modules_for_file]
)
def test_file_api_validates_preset_before_reading(
    tmp_path: Path, collect: Callable[..., object]
) -> None:
    with pytest.raises(ValueError, match="invalid import_preset"):
        collect(tmp_path / "missing.py", import_preset="invalid")


def test_collect_recommended_keeps_noqa_imports(tmp_path: Path) -> None:
    path = tmp_path / "mod.py"
    path.write_text("import numpy  # noqa\n", encoding="utf-8")

    assert collect_recommended_lazy_modules_for_file(path) == ["numpy"]
    assert collect_errors_for_file(path) == []
    _, analysis = _process_single_file(
        path, "default", frozenset(), apply_mode="list", include_errors=True
    )
    assert analysis.recommended_modules == []
    assert analysis.errors == []
