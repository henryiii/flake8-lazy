# flake8-lazy

[![Actions Status][actions-badge]][actions-link]
[![Documentation Status][rtd-badge]][rtd-link]

[![PyPI version][pypi-version]][pypi-link]
[![PyPI platforms][pypi-platforms]][pypi-link]

flake8-lazy is a flake8 plugin that finds imports which can be made lazy in
Python 3.15 (following [PEP 810](https://peps.python.org/pep-0810/)). See
[the post here](https://iscinumpy.dev/post/flake8-lazy/) for more on the
development of this tool!

flake8-lazy helps keep import-time overhead low by detecting imports that can be
declared as lazy in `__lazy_modules__`. For this package itself,
`flake8-lazy --help` runs roughly twice as fast when using Python 3.15's new
lazy import system.

Error messages will mention `__lazy_modules__` since that is backward compatible
with older Python versions, but the `lazy` keyword is supported too.

## Quick run

There's a standalone `flake8-lazy` runner. If you use uv or pipx, you can run it
from anywhere without installation:

```bash
uvx flake8-lazy <filenames>
# OR
pipx run flake8-lazy <filenames>
```

Try `--format=lazy-modules` to get copy-paste lines or even `--apply=list` to
have the tool update your lazy modules automatically! For maximum laziness, try
`--apply=dynamic`.

Add `--prefer-absolute` to write fully qualified names in `__lazy_modules__`
using the package name from the file's enclosing `__init__.py` directories.

The standalone runner also reads defaults from a `[tool.flake8-lazy.standalone]`
table in your `pyproject.toml`. A file can set its own options in a
`[tool.flake8-lazy]` table inside a PEP 723 `# /// script` block; this also
works under flake8. See the
[CLI docs](https://flake8-lazy.readthedocs.io/en/latest/cli/) for details.

## Install

```bash
python -m pip install flake8-lazy
```

Usually you would include this in some sort of dependency-group in your project,
e.g. `dev` or `lint`.

flake8 will automatically discover the plugin.

## Pre-commit

flake8-lazy ships a [pre-commit](https://pre-commit.com) /
[prek](https://prek.j178.dev) hook. Add it to your `.pre-commit-config.yaml`:

```yaml
- repo: https://github.com/henryiii/flake8-lazy
  rev: v0.11.0
  hooks:
    - id: flake8-lazy
```

The hook reports diagnostics by default; add `args: [--apply=list]` (or another
`--apply` mode) to have it rewrite files in place on commit. _This is the
built-in runner_, use flake8's pre-commit integration if you want flake8 to run
it.

See the [full documentation](https://flake8-lazy.readthedocs.io/) for details,
examples, and the standalone CLI runner.

## Agent skill

This repo ships a skill, `setup-lazy-imports`, that adopts flake8-lazy for you:
it adds the pre-commit hook (defaulting to `--apply=set`), runs it once to
declare lazy imports, and verifies the result with your test suite and an import
check.

Add it with `gh` (`npx skills` should work too):

```bash
gh skill install henryiii/flake8-lazy setup-lazy-imports
```

(Add `--agent ...` to pick your tooling.) Then run directly or ask to "set up
lazy imports" in any Python project.

## Rule codes

### 1xx: Missing lazy declarations

- `LZY101`: Missing lazy stdlib module in `__lazy_modules__`
- `LZY102`: Missing lazy third-party or local module in `__lazy_modules__`

### 2xx: `__lazy_modules__` validation

- `LZY201`: `__lazy_modules__` list is not sorted (string entries first,
  relative `f"{__spec__.parent}..."` entries last, as an editor line sort
  produces)
- `LZY202`: Module listed in `__lazy_modules__` is never imported
- `LZY203`: Module listed in `__lazy_modules__` appears more than once
- `LZY204`: `__lazy_modules__` is assigned after importing modules it names
- `LZY205`: Module name in `__lazy_modules__` is relative (`.name`) instead of
  absolute

### 3xx: Native `lazy` keyword (Python 3.15+)

- `LZY301`: Lazy import inside `suppress(ImportError)` is misleading
- `LZY302`: Module is declared lazy by both `lazy` keyword and
  `__lazy_modules__`
- `LZY303`: Module is imported both eagerly and lazily

### 4xx: Lazy import safety and semantics

- `LZY401`: Module is declared lazy but accessed at the top level
- `LZY402`: Module is an enclosing package for this file and should not be lazy

## Basic example

```python
__lazy_modules__ = ["argparse", "requests"]

import argparse
import requests


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("url")
    args = parser.parse_args()

    response = requests.get(args.url, timeout=5)
    print(response.status_code)
```

In this example, `requests` is only used inside `main`, so it can be lazy. The
checker expects it in `__lazy_modules__` and emits `LZY102` until you add it.
Running `--help` will not import requests, resulting in a more responsive app!

## Authoring `__lazy_modules__`

Use a static, sorted list of strings:

```python
__lazy_modules__ = [
    "argparse",
    "numpy",
    "pathlib",
]
```

You can also use sets; sets are slower to construct, but faster to check -
around 2 items is enough to make sets faster.

Dynamic values (i.e. a custom object assigned to `__lazy_modules__`) are also
supported. If flake8-lazy detects a non-static assignment it treats the file as
fully covered and suppresses all LZY1xx/LZY2xx diagnostics. Use
`--apply=dynamic` to have the tool write a simple catch-all object:

```python
class AllLazy:
    @staticmethod
    def __contains__(_: str) -> bool:
        return True


__lazy_modules__ = AllLazy()
```

## How detection works

flake8-lazy inspects module-scope imports and module runtime usage.

- Counts top-level `import` and `from ... import ...` statements.
- Currently treats annotation-only usage as lazy-capable
  (`from __future__ import annotations` if not using 3.14+).
- Treats usage inside `if typing.TYPE_CHECKING:` as type-only.
- Handles static `sys.version_info` checks
- Skips `from __future__ import ...`.
- Skips imports inside `try`/`except`/`finally` blocks, which can never be made
  lazy.
- Requires exact module entries for nested imports. Parent packages are not
  needed: `import a.b.c` only needs `"a.b.c"`. Older versions recommended the
  parents; `LZY202` now reports them and `--apply` removes them.
- Treats enclosing package names as non-lazy for a file. For example, in
  `a/b/c.py`, `a` and `a.b` should not be listed as lazy. The exception is
  `from a import name`: a lazy import defers the attribute fetch, which can load
  a submodule, so `a` is recommended there.

## CLI

The project also provides a direct CLI runner:

```bash
flake8-lazy path/to/file.py another_file.py
# or
uvx flake8-lazy path/to/file.py another_file.py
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

The default output format matches flake8-style diagnostics:

```console
$ flake8-lazy path/to/file.py
path/to/file.py:12:0: LZY102 module 'numpy' should be listed in __lazy_modules__
```

You can also ask for a copy-pasteable recommendation instead:

```console
$ flake8-lazy --format lazy-modules path/to/file.py
path/to/file.py: __lazy_modules__ = ["numpy", "pandas"]
```

To rewrite files in place with the recommended declaration, use `--apply`:

```bash
flake8-lazy --apply=list path/to/file.py another_file.py
```

Available modes: `list`, `tuple`, `set`, `native` (3.15+ syntax), `dynamic`.
Long `list`, `tuple`, and `set` assignments are split one module per line with a
trailing comma (black/ruff style) when they exceed `--line-length` (default
`88`), so the output needs no reformatting. When an `__lazy_modules__`
assignment already exists, its quote style (single or double) is preserved, so
`--apply` stays a no-op once the module set is correct and does not fight a
single-quote formatter; new assignments use double quotes. The command exits
with status code `1` if any error is found.

When the enclosing package can be inferred from its `__init__.py` files,
relative and absolute names for the same module match. Recommendations keep the
spelling of a matching entry in an existing `__lazy_modules__` declaration.

To skip modules in recommendations, use these options. They also work under
flake8 and in `[tool.flake8-lazy.standalone]` in `pyproject.toml`:

- `--lazy-import-preset=none|minimal|default`: the built-in set of modules that
  Python always imports at startup (default: `default`).
- `--lazy-exclude-modules=MODULES`: a comma-separated list of more modules to
  skip. A name matches only that module. Use `numpy.*` to also match all
  submodules of `numpy`.

See the [CLI docs](https://flake8-lazy.readthedocs.io/en/latest/cli/) for all
options.

## Local development

See [CONTRIBUTING.md](.github/CONTRIBUTING.md) for local development
instructions.

## FAQ

### Why is this not in Ruff?

It's a bit complex. Maybe someday it will be? :)

### It's missing something!

Open an issue!

### Does anyone use it?

Yes! A number of projects use flake8-lazy through pre-commit / prek, including:

- [build](https://github.com/pypa/build)
- [check-sdist](https://github.com/henryiii/check-sdist)
- [cibuildwheel](https://github.com/pypa/cibuildwheel)
- [devpi-process](https://github.com/tox-dev/devpi-process)
- [filelock](https://github.com/tox-dev/filelock)
- [hist](https://github.com/scikit-hep/hist)
- [manylinux-timeline](https://github.com/mayeut/manylinux-timeline)
- [Meltano SDK](https://github.com/meltano/sdk)
- [MQT Core](https://github.com/munich-quantum-toolkit/core)
- [nab](https://github.com/notatallshaw/nab)
- [nox](https://github.com/wntrblm/nox)
- [packaging](https://github.com/pypa/packaging)
- [pep600_compliance](https://github.com/mayeut/pep600_compliance)
- [pipdeptree](https://github.com/tox-dev/pipdeptree)
- [pipx](https://github.com/pypa/pipx)
- [platformdirs](https://github.com/tox-dev/platformdirs)
- [plumbum](https://github.com/tomerfiliba/plumbum)
- [pypi-changes](https://github.com/gaborbernat/pypi-changes)
- [pyproject-api](https://github.com/tox-dev/pyproject-api)
- [python-discovery](https://github.com/tox-dev/python-discovery)
- [scikit-build-core](https://github.com/scikit-build/scikit-build-core)
- [tox](https://github.com/tox-dev/tox)
- [tox-ini-fmt](https://github.com/tox-dev/tox-ini-fmt)
- [turbohtml](https://github.com/tox-dev/turbohtml)
- [uproot-browser](https://github.com/scikit-hep/uproot-browser)
- [virtualenv](https://github.com/pypa/virtualenv)

If you use flake8-lazy and your project has 10+ GitHub stars, feel free to add
it with a PR!

## Acknowledgements

The
[Scientific Python Development Guide](https://learn.scientific-python.org/development/)
template was used as a starting point.

<!-- prettier-ignore-start -->
[actions-badge]:            https://github.com/henryiii/flake8-lazy/actions/workflows/ci.yml/badge.svg
[actions-link]:             https://github.com/henryiii/flake8-lazy/actions
[pypi-link]:                https://pypi.org/project/flake8-lazy/
[pypi-platforms]:           https://img.shields.io/pypi/pyversions/flake8-lazy
[pypi-version]:             https://img.shields.io/pypi/v/flake8-lazy
[rtd-badge]:                https://readthedocs.org/projects/flake8-lazy/badge/?version=latest
[rtd-link]:                 https://flake8-lazy.readthedocs.io/en/latest/?badge=latest
<!-- prettier-ignore-end -->
