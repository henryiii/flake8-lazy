---
icon: lucide/terminal
---

# CLI mode

You can also run the checker directly:

```bash
flake8-lazy path/to/file.py
# or
uvx flake8-lazy path/to/file.py
```

Arguments can be files or directories; directories are searched recursively for
Python files, skipping hidden directories and `__pycache__`:

```bash
flake8-lazy src/
```

To skip more files or directories, use `--exclude` with a comma-separated list
of glob patterns. A pattern matches the base name of a file or directory. A
pattern with a path separator matches the full path, relative to the current
directory (or to the directory of `pyproject.toml` when set there). Excluded
directories are not searched, and files given explicitly on the command line are
also skipped if they match:

```bash
flake8-lazy --exclude='tests,*_pb2.py,src/pkg/_vendor' src/
```

By default, output is flake8-like:

```text
path/to/file.py:1:0: LZY102 module 'numpy' should be listed in __lazy_modules__
```

For a copy-pasteable recommendation, use the alternate format:

```bash
flake8-lazy --format lazy-modules path/to/file.py
```

```text
path/to/file.py: __lazy_modules__ = ["numpy"]
```

This prints the sorted `__lazy_modules__` value the checker recommends for each
file when it differs from the file's current static `__lazy_modules__`
declaration, while keeping the same exit-status behavior.

## Configuration file

The standalone runner reads defaults from a `[tool.flake8-lazy.standalone]`
table in the nearest `pyproject.toml`, discovered by walking up from the current
working directory. Command-line flags always override the file:

```toml
[tool.flake8-lazy.standalone]
format = "lazy-modules"
lazy-import-preset = "minimal"
lazy-exclude-modules = ["numpy", "pandas"]
apply = "list"
line-length = 100
jobs = 4
strict-typing = true
prefer-absolute = true
exclude = ["tests", "*_pb2.py"]
```

The keys must match the command-line flag names exactly (e.g.
`lazy-import-preset`, not `lazy_import_preset`). `lazy-exclude-modules` and
`exclude` must be lists of strings, `jobs` must be a positive integer (omit it
for automatic parallelism), and `strict-typing` and `prefer-absolute` must be
booleans. Unknown keys or invalid values cause the runner to exit with status
`2`.

This table only configures the standalone runner. When running under flake8, use
the flake8 options described below instead.

## Per-file configuration in script blocks

A file can set its own options in a `[tool.flake8-lazy]` table inside its
[PEP 723](https://peps.python.org/pep-0723/) `# /// script` block. This works in
the standalone runner and under flake8:

```python
# /// script
# dependencies = ["numpy"]
#
# [tool.flake8-lazy]
# lazy-import-preset = "minimal"
# lazy-exclude-modules = ["numpy"]
# line-length = 100
# strict-typing = true
# ///
```

The valid keys are `lazy-import-preset`, `lazy-exclude-modules`, `line-length`,
and `strict-typing`, with the same types as in `pyproject.toml`. A value in the
script block replaces the value from the command line, `pyproject.toml`, or the
flake8 configuration for that file only. `lazy-exclude-modules` replaces the
list; it does not add to it. An invalid table gives an `LZY000` error on the
line of the `# /// script` marker.

## Auto-apply with `--apply`

To rewrite files in place with the recommended declaration, use `--apply=list`:

```bash
flake8-lazy --apply=list path/to/file.py another_file.py
```

`--apply` replaces an existing top-level `__lazy_modules__` assignment when
present. If there is no assignment yet, one is inserted near the top of the file
after leading comments/docstrings (and after `from __future__ import ...` lines,
to keep valid Python syntax).

If a declaration shares a line with another statement, ends with a comment, or
assigns to multiple targets, `--apply` skips the file.

An import whose `LZY101`/`LZY102` diagnostic is silenced with `# noqa` is left
eager: `--apply` (and `--format=lazy-modules`) will not add it to the
declaration.

The available modes are:

| Mode      | Output                                                                |
| --------- | --------------------------------------------------------------------- |
| `list`    | `__lazy_modules__ = ["a", "b"]`                                       |
| `tuple`   | `__lazy_modules__ = ("a", "b")`                                       |
| `set`     | `__lazy_modules__ = {"a", "b"}` (slower construct, faster membership) |
| `native`  | `lazy import a` / `lazy from b import ...` (3.15+)                    |
| `dynamic` | `AllLazy` class that always returns `True` for `in`                   |

### Dynamic mode

The `dynamic` mode inserts:

```python
class AllLazy:
    @staticmethod
    def __contains__(_: str) -> bool:
        return True


__lazy_modules__ = AllLazy()
```

This is the shortest way to declare every import as lazy without enumerating
them. It is idempotent: running `--apply=dynamic` on a file that already has a
dynamic `__lazy_modules__` is a no-op.

### Line length

The `list`, `tuple`, and `set` modes convert native `lazy` imports on Python
3.15+.

For the `list`, `tuple`, and `set` modes, if the single-line assignment would
exceed the line length (`--line-length`, default `88`, matching black/ruff), it
is written one module per line with a trailing comma, black/ruff style:

```python
__lazy_modules__ = [
    "long_package_name_one",
    "long_package_name_two",
    "long_package_name_three",
]
```

The trailing comma is a "magic trailing comma", so black and ruff keep the
exploded form instead of collapsing it. This means `--apply` output does not
need to be reformatted afterwards. Pass `--line-length=0` to disable splitting
and always write the assignment on a single line.

The command exits with status `1` if any diagnostics are produced.

## Use with pre-commit / prek

The standalone runner is also available as a
[pre-commit](https://pre-commit.com) / [prek](https://prek.j178.dev) hook, which
installs and runs it for you. Add it to your `.pre-commit-config.yaml`:

```yaml
- repo: https://github.com/henryiii/flake8-lazy
  rev: v0.11.0
  hooks:
    - id: flake8-lazy
```

The hook runs on staged Python files and reports diagnostics by default. Any of
the CLI options above can be passed through `args`. For example, to auto-apply
the recommended `__lazy_modules__` declaration on commit:

```yaml
- repo: https://github.com/henryiii/flake8-lazy
  rev: v0.11.0
  hooks:
    - id: flake8-lazy
      args: [--apply=list]
```

When `--apply` rewrites a file, pre-commit reports the hook as failed and leaves
the changes in your working tree for review, just like other auto-fixing hooks
(black, ruff, etc.). Re-stage the files and re-run the commit to accept them.

## Configuring always-imported modules with `--lazy-import-preset`

Some modules are always loaded before any user code runs (e.g. `sys`, `time`).
Declaring such modules in `__lazy_modules__` has no effect, so flake8-lazy skips
them from its recommendations by default. You can control which set of modules
is excluded via `--lazy-import-preset`:

| Preset    | Modules excluded from recommendations                                                   |
| --------- | --------------------------------------------------------------------------------------- |
| `default` | Modules imported during a normal Python startup (includes `os`, `site`, etc.). Default. |
| `minimal` | Modules imported when Python starts in isolated mode (`-IS`).                           |
| `none`    | No exclusions — all imported modules are candidates.                                    |

```bash
# Use the smaller isolated-startup set
flake8-lazy --lazy-import-preset=minimal path/to/file.py

# Recommend lazy imports for every module, even always-imported ones
flake8-lazy --lazy-import-preset=none path/to/file.py
```

When using flake8 directly, set the option in your `.flake8` or `setup.cfg`:

```ini
[flake8]
lazy-import-preset = default
```

## Excluding specific modules with `--lazy-exclude-modules`

To exclude individual modules from lazy-import recommendations — for example,
modules that your project always imports at startup, or that must stay eager for
correctness — use `--lazy-exclude-modules` with a comma-separated list:

```bash
flake8-lazy --lazy-exclude-modules=numpy,pandas path/to/file.py
```

Modules listed here are treated as always-imported and will not be flagged
(LZY101/LZY102) or included in `--format lazy-modules` recommendations.

A name matches only that exact module: `numpy` does not exclude
`from numpy.linalg import norm`. Add a trailing `.*` to exclude a package and
all of its submodules:

```bash
flake8-lazy --lazy-exclude-modules='numpy.*,pandas' path/to/file.py
```

When using flake8 directly, add the option to your `.flake8` or `setup.cfg`:

```ini
[flake8]
lazy-exclude-modules = numpy,pandas
```

When the enclosing package can be inferred from its `__init__.py` files,
relative and absolute names for the same module match. Recommendations keep the
spelling of a matching entry in an existing `__lazy_modules__` declaration.

## Absolute names for relative imports

Use `--prefer-absolute` with `--format=lazy-modules` or `--apply=list`, `tuple`,
or `set`. For example, in `src/example/cli.py`, `from .helpers import run` can
generate the entry `"example.helpers"`. The import statement stays relative.

```bash
flake8-lazy --apply=list --prefer-absolute src/example/
```

Package discovery follows consecutive parent directories that contain an
`__init__.py` file. It stops at the first directory without one, so it cannot
infer namespace package prefixes. For an import that cannot be resolved from
this chain, the runner falls back to a `__spec__.parent` expression.

Set `prefer-absolute = true` in `[tool.flake8-lazy.standalone]` to enable this
by default for a project.

## Type-checker-safe relative imports with `--strict-typing`

A relative import that reaches more than one package level up is recorded as
`f"{__spec__.parent.rsplit(".", 1)[0]}.name"`. Since `__spec__.parent` is typed
`str | None`, that `.rsplit` trips a strict optional checker (e.g. mypy
`--strict`). Pass `--strict-typing` to wrap the parent in a
`(__spec__.parent or "")` guard that narrows it to `str`:

```bash
flake8-lazy --apply=list --strict-typing path/to/file.py
```

```python
__lazy_modules__ = [f"{(__spec__.parent or '').rsplit('.', 1)[0]}.name"]
```

The guard never changes the value at runtime. It is off by default; both the
plain and guarded forms are recognized on input, so toggling the option migrates
existing declarations on the next `--apply`. Single-level relative imports
(`f"{__spec__.parent}.name"`) are unaffected.

When using flake8 directly, use `--lazy-strict-typing` in your `.flake8` or
`setup.cfg`:

```ini
[flake8]
lazy-strict-typing = true
```
