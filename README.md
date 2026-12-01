# pytest-impacted

[![CI](https://github.com/promptromp/pytest-impacted/actions/workflows/ci.yml/badge.svg)](https://github.com/promptromp/pytest-impacted/actions/workflows/ci.yml)
[![GitHub License](https://img.shields.io/github/license/promptromp/pytest-impacted)](https://github.com/promptromp/pytest-impacted/blob/main/LICENSE)
[![PyPI - Version](https://img.shields.io/pypi/v/pytest-impacted)](https://pypi.org/project/pytest-impacted/)
[![PyPI - Python Version](https://img.shields.io/pypi/pyversions/pytest-impacted)](https://pypi.org/project/pytest-impacted/)

**Run only the tests that matter.** A pytest plugin that uses git diff, AST parsing, and dependency graph analysis to selectively run tests impacted by your code changes.

```bash
pytest --impacted --impacted-module=my_package     # uncommitted changes
pytest --impacted --impacted-module=my_package \
       --impacted-git-mode=branch \
       --impacted-base-branch=main                 # branch changes vs main
```

---

## Key Features

| | Feature | Details |
|---|---|---|
| :zap: | **Fast feedback** | Only runs tests affected by your changes — skip the rest |
| :deciduous_tree: | **Dependency-aware** | Follows import chains transitively, not just direct file changes, including modules imported by name: `importlib.import_module("pkg.mod")`, `mock.patch("pkg.mod.func")`, `monkeypatch.setattr("pkg.mod.attr", …)` |
| :gear: | **No imports at analysis time** | Filesystem discovery + AST parsing — no module-level side effects |
| :test_tube: | **pytest-native** | Works as a standard pytest plugin with familiar CLI options, including under pytest-xdist (`-n auto`) |
| :wrench: | **conftest.py aware** | A `conftest.py` that changes, or imports changed fixture code, impacts every test beneath it (one importing changed *application* code too, with `--impacted-conftest-imports`); a change reaching a `pytest_plugins` / `-p` plugin impacts all tests |
| :package: | **Dependency-file aware** | Changes to `uv.lock`, `requirements*.txt`, `pyproject.toml`, `pytest.ini` etc. trigger all tests |
| :dart: | **Custom invalidation rules** | Declare your own globs (`*.json`, `config/*.yaml`, `schemas/**/*.sql`, …) that trigger all tests |
| :building_construction: | **CI-friendly** | Standalone `impacted-tests` CLI for two-stage CI pipelines |
| :rocket: | **Rust-accelerated** | Optional Rust extension for about 35-50x faster import parsing on large codebases |
| :electric_plug: | **Extensible** | Third-party strategies installable as plugins via Python entry points |
| :shield: | **Helpful errors** | Validates config early with clear messages and suggestions |

> [!CAUTION]
> This project is currently in beta. Please report bugs via the [Issues](https://github.com/promptromp/pytest-impacted/issues) tab.

---

## Reducing collection work

`pytest --impacted --impacted-early-collection` avoids expanding known-unaffected
Python test functions into items before the usual late selection. Modules still
import normally: inherited definitions and import failures remain visible.
Safety markers, marked parameter cases, and parametrized fixtures retain normal
collection. See [collection safeguards](docs/usage.md#early-collection) before
using it with custom collection plugins.

## Installation

```bash
pip install pytest-impacted
```

Or with [uv](https://docs.astral.sh/uv/):

```bash
uv add pytest-impacted
```

For **about 35-50x faster** import parsing on large codebases, install with the optional Rust extension:

```bash
pip install pytest-impacted[fast]
```

Requires **Python 3.11+** and a **git 2.24+** CLI on `PATH`. Without git (or GitPython), the plugin fails open: every test runs and a warning says why, while the `impacted-tests` CLI exits with status 1.

---

## Quick Start

**1. Run tests impacted by uncommitted changes:**

```bash
pytest --impacted --impacted-module=my_package
```

**2. Run tests impacted by branch changes (vs `main`):**

```bash
pytest --impacted \
       --impacted-module=my_package \
       --impacted-git-mode=branch \
       --impacted-base-branch=main
```

Tests outside `my_package` run every time until step 3 points `--impacted-tests-dir` at them: no analysis judges them, and a line at the end of the run says so.

**3. Include tests outside the package directory:**

```bash
pytest --impacted \
       --impacted-module=my_package \
       --impacted-tests-dir=tests
```

That's it. Unaffected tests are deselected, as `-k` deselects them (`--impacted-unimpacted=skip` marks them skipped instead), and a run whose changes impact no test still passes.

---

## Usage

### Git Modes

| Mode | Flag | What it compares |
|------|------|-----------------|
| **unstaged** (default) | `--impacted-git-mode=unstaged` | All uncommitted changes (staged and unstaged, including deletions) + untracked files |
| **branch** | `--impacted-git-mode=branch` | Everything your branch committed since it forked from the base ref (`git diff <base>...HEAD`, as a pull request shows it; uncommitted changes are not included). With no fork point (e.g. a shallow CI clone) it warns and diffs against the base tip; `--impacted-no-merge-base` always does |

The `--impacted-base-branch` flag accepts any valid git ref, including expressions like `HEAD~4`.

### External Tests Directory

When your tests live outside the namespace package (a common layout), use `--impacted-tests-dir` so the dependency graph includes them:

```bash
pytest --impacted \
       --impacted-module=my_package \
       --impacted-tests-dir=tests
```

If your tests live inside the package (`my_package/tests`), pass that directory too: without it, their fixture modules count as application code, and a conftest importing a changed one selects nothing beneath it unless `--impacted-conftest-imports` is set.

### Monorepo / src-Layout Support

The plugin works in monorepos where the Python project is nested in a subdirectory (the `.git` directory doesn't need to be in the project directory — parent directories are searched automatically). All paths are resolved against pytest's `rootdir` (or the CLI's `--root-dir`), not the directory you run from, so `--impacted-module` and `--impacted-tests-dir` are relative to that root.

For **src-layout** projects (e.g. `src/my_package/`), point `--impacted-module` at the full path including the `src/` prefix:

```bash
# From the project directory (e.g. monorepo/backend/)
pytest --impacted \
       --impacted-module=src/my_package \
       --impacted-tests-dir=tests
```

The plugin automatically detects that `src/` is not a Python package and uses the correct importable module name (`my_package`) for dependency analysis. If `src/` has an `__init__.py`, imports of `my_package` and of `src.my_package` both match. A flat directory of modules on pytest's `pythonpath` (`pythonpath = lib`, with `lib/alpha.py` imported as `import alpha`) works with `--impacted-module=lib`.

### CI Integration

For CI pipelines where git access and test execution happen in separate stages, use the `impacted-tests` CLI to generate the test file list:

```bash
# Stage 1: identify impacted tests. Stop if it fails (e.g. exit 1 when git is
# unavailable) — an empty file must mean "nothing impacted", never "unknown".
impacted-tests --module=my_package --git-mode=branch --base-branch=origin/main > impacted_tests.txt || exit 1

# Stage 2: run only those tests. An empty list means nothing was impacted —
# guard it, or a bare `pytest` would run the whole suite.
if [ -s impacted_tests.txt ]; then
  pytest $(cat impacted_tests.txt)
else
  echo "No impacted tests."
fi
```

The CLI accepts `--module`, `--git-mode`, `--base-branch`, `--no-merge-base`, `--root-dir`, `-c/--config-file`, `--tests-dir`,
`--verbose`, `--no-dep-files`, `--invalidate-all`, `--map`, `--conftest-imports`, `--package-imports`, `--ignore-type-checking-imports` and `--disable-ext`, each defaulting to its pytest setting (`impacted_module`, …) when one is configured, plus an `--impacted-ext-{ext}-{option} VALUE` option for each option of an installed extension (it takes a value, `true` or `false` for a boolean). If your tests live outside the package,
pass `--tests-dir` here as well — see the [usage guide](https://promptromp.github.io/pytest-impacted/usage/#impacted-tests-options).

In branch mode, CI must fetch the base ref and enough history to find the fork point — e.g. `fetch-depth: 0` with `actions/checkout`, whose default fetches only the checked-out commit — and name it as the remote-tracking ref (`origin/main`): a PR checkout has no local `main`.

### Configuration via `pyproject.toml`

All pytest options can be set as defaults in your `pyproject.toml` (or `pytest.ini`). The `impacted-tests` CLI reads them too (since 0.36), from the file pytest would read for a run from `--root-dir`, so a CI script need not repeat them as flags.

```toml
[tool.pytest.ini_options]
impacted = true
impacted_module = "my_package"
impacted_git_mode = "branch"
impacted_base_branch = "main"
impacted_tests_dir = "tests"
# no_impacted_dep_files = true  # uncomment to disable dep file detection
# impacted_invalidate_all = ["*.json"]  # non-Python files that should trigger every test
# impacted_map = ["reports/*.json=tests/test_bench.py"]  # a data file counts as a change to the file it belongs to
# impacted_conftest_imports = true  # a conftest importing changed app code selects every test beneath it
# impacted_ignore_type_checking_imports = true  # type-only imports (annotations alone) are no dependencies
# impacted_no_merge_base = true  # branch mode: diff against the base tip, not the fork point
# impacted_unimpacted = "skip"  # mark tests not impacted skipped instead of deselecting them
# impacted_backend = "python"  # the standard library's parser whatever is installed (the same imports)
```

Command-line flags override these defaults. A boolean set to `true` here has no flag to turn it off; override it with `-o`, e.g. `-o impacted_conftest_imports=false`.

### All Options

| Option | Default | Description |
|--------|---------|-------------|
| `--impacted` | `false` | Enable the plugin |
| `--impacted-module` | *(required)* | Top-level Python package to analyze |
| `--impacted-git-mode` | `unstaged` | Git comparison mode: `unstaged` or `branch` |
| `--impacted-base-branch` | *(required for branch mode)* | Base branch/ref for branch-mode comparison |
| `--impacted-no-merge-base` | `false` | In branch mode, diff against the base branch's tip instead of the fork point |
| `--impacted-tests-dir` | `None` | Directory containing the tests: needed when they live outside the package, and recommended when inside it (`my_package/tests`), so their fixture modules count as test code |
| `--no-impacted-dep-files` | `false` | Disable dependency and test-config file change detection |
| `--impacted-invalidate-all` | `[]` | Glob for files that, when changed, mark **all** tests as impacted (repeatable) |
| `--impacted-map` | `[]` | `GLOB=PATH`: a changed file matching `GLOB` counts as a change to `PATH` — a test file, a module, a `conftest.py` or a directory (repeatable) |
| `--impacted-conftest-imports` | `false` | Also select every test beneath a `conftest.py` that imports changed *application* code — see [below](#strategy-based-architecture) |
| `--impacted-package-imports` | `false` | Follow dependencies loaded by enclosing package initializers; safer for side effects, but eager facades can broaden selection substantially |
| `--impacted-ignore-type-checking-imports` | `false` | Leave application code's type-only imports out of the dependency graph — those under `if TYPE_CHECKING:` whose names only annotations use — so the import cycles they close stop selecting each other's tests. A name the code uses, a string names, or the module never uses (a lazy `__init__`'s exports) keeps its import, and test code and package `__init__.py` files keep all of their own; a test running a type checker is no longer selected through them — see the [usage guide](https://promptromp.github.io/pytest-impacted/usage/#astimpactstrategy) |
| `--impacted-unimpacted` | `deselect` | What becomes of tests not impacted: `deselect` them, or `skip` them (the behaviour up to 0.35) |
| `--impacted-backend` | `auto` | Which parser reads the imports: `auto` (pytest-impacted-rs when installed and new enough, the standard library's `ast` otherwise) or `python` (`ast`, whatever is installed); both find the same imports |
| `--impacted-disable-ext` | `[]` | Disable a strategy extension by name (repeatable) |
| `--impacted-ext-{ext}-{option}` | *(per extension)* | Set a config option on an installed extension (see `pytest --help`) |

---

## How It Works

```
Git diff → Changed files → Module resolution → AST import parsing → Dependency graph → Impacted tests
                         ↘ conftest.py / pytest plugins → Tests beneath the conftest, or all tests (plugins)
                         ↘ Dependency file detection → All tests (if dep files changed)
                         ↘ Invalidation patterns → All tests (if your globs match)
```

1. **Git introspection** identifies which files changed (uncommitted edits staged or not, untracked files and deletions, or a branch diff)
2. **Filesystem discovery** maps file paths to Python module names — without importing anything; a module outside the analysed directories joins when an analysed module imports it, and a deleted one reaches whatever still imports it
3. **AST parsing** (via the standard library's `ast`, or the optional Rust extension using [ruff's parser](https://github.com/astral-sh/ruff)) extracts import relationships from source files: import statements (a star import, `from pkg import *`, reaching each submodule `pkg.__all__` lists), and a literal module name passed to a call that imports by name (`importlib.import_module`, `mock.patch`, `monkeypatch.setattr`, …)
4. **Dependency graph** (via [NetworkX](https://networkx.org/)) traces transitive dependencies from changed modules to test modules; a changed package `__init__.py` counts as a change to every module in its package, since Python runs it for any import from it
5. **pytest wiring** — a `conftest.py` that changed, or imports changed test code (a fixture module, another conftest), selects every test in its directory and below — and with `--impacted-conftest-imports`, so does one importing changed application code; a change reaching a `pytest_plugins`, `-p` or `PYTEST_PLUGINS` plugin selects all tests
6. **Dependency file detection** — if files like `uv.lock`, `requirements*.txt`, `pyproject.toml` or `pytest.ini` changed, all tests are marked as impacted regardless of import analysis
7. **Invalidation patterns** — user-declared globs for non-Python files (JSON fixtures, SQL schemas, YAML configs, …) that static analysis cannot see; see `--impacted-invalidate-all`, or `--impacted-map` to run only the tests of the file they belong to
8. **Test filtering** deselects tests whose modules are not in the impact set (or skips them, with `--impacted-unimpacted=skip`) — a test counts as belonging both to the file it was collected from and to the file it is defined in, so inherited test methods and pytest-bdd scenarios are covered; doctests, tests collected from non-Python files (e.g. `--doctest-glob`) and tests marked `@pytest.mark.impacted_always` always run

The philosophy is to **err on the side of caution**: we favor false positives (running a test that didn't need to run) over false negatives (missing a test that should have run). The few deliberate exceptions are documented where they apply — most notably, application code used by tests only through a conftest fixture (see `--impacted-conftest-imports`). Ignoring type-only imports (`--impacted-ignore-type-checking-imports`) is one you can choose.

### Strategy-Based Architecture

Impact analysis is pluggable via a strategy pattern. The default pipeline combines these built-in strategies:

| Strategy | What it does |
|----------|-------------|
| **ASTImpactStrategy** | Traces transitive import dependencies through the dependency graph |
| **PytestImpactStrategy** | Extends AST analysis with pytest-specific knowledge — when a `conftest.py` file changes (conftests above the package, e.g. at the repo root, included), or test code it imports does (a fixture module, another conftest), **all tests in its directory and subdirectories** are marked as impacted; a change reaching a plugin module (`pytest_plugins`, `-p` or `PYTEST_PLUGINS`) impacts **all tests** |
| **ConftestImportImpactStrategy** | Selects only with `--impacted-conftest-imports`: a `conftest.py` that imports changed *application* code (`--impacted-module`, less `--impacted-tests-dir`), directly or transitively, then impacts **all tests beneath it** too. Without it, a test that uses changed application code only through a conftest fixture (and never imports it) is not selected, and a notice names the conftests concerned; with it, a top-level conftest importing your application selects almost every test on almost every change |
| **DependencyFileImpactStrategy** | When dependency or test-config files change (`uv.lock`, `requirements*.txt`, `pyproject.toml`, `pytest.ini`, etc.), **all tests** are marked as impacted |
| **InvalidationFileImpactStrategy** | Only active when configured. Files matching a `--impacted-invalidate-all` glob mark **all tests** as impacted — the user-extensible counterpart to the built-in dependency-file list |

All strategies are combined via `CompositeImpactStrategy`, which deduplicates and merges their results. Dependency file detection is enabled by default and can be disabled with `--no-impacted-dep-files`.

### Custom Strategy Extensions

Third-party packages can register custom strategies as installable plugins via Python entry points. Once installed, they are automatically discovered and composed into the analysis pipeline:

```toml
# In your extension's pyproject.toml
[project.entry-points."pytest_impacted.strategies"]
my_strategy = "my_package.strategy:MyCustomStrategy"
```

```python
from pytest_impacted import ImpactStrategy, ConfigOption, resolve_impacted_tests


class MyCustomStrategy(ImpactStrategy):
    config_options = [
        ConfigOption(name="threshold", help="Min score to consider", type=int, default=80),
    ]

    def __init__(self, threshold: int = 80):
        self.threshold = threshold

    def find_impacted_tests(self, changed_files, impacted_modules, ns_module, *, dep_tree, **kwargs):
        # dep_tree is the pre-built dependency graph (nx.DiGraph), shared across all strategies.
        # resolve_impacted_tests provides standard graph traversal.
        return resolve_impacted_tests(impacted_modules, dep_tree)
```

Users configure extensions via CLI (`--impacted-ext-my-strategy-threshold 90`) or `pyproject.toml`, and disable them with `--impacted-disable-ext my_strategy`.

Extensions can also be duck-typed (any class with a `find_impacted_tests` method — no inheritance required), set a `priority` to control ordering, override the `enrich_dep_tree` / `setup` / `teardown` lifecycle hooks to inject synthetic edges or do one-time indexing, and be supplied programmatically through the `get_impacted_tests()` API.

**→ See the [Extensions guide](https://promptromp.github.io/pytest-impacted/extensions/) for the full reference and worked examples.**

---

## Performance: Optional Rust Acceleration

For large codebases, install the optional Rust extension to accelerate import parsing by **about 35-50x** (pydantic, textual; results vary by project and machine):

```bash
pip install pytest-impacted[fast]
```

This installs `pytest-impacted-rs`, a pre-built Rust extension using [ruff's parser](https://github.com/astral-sh/ruff) and [rayon](https://github.com/rayon-rs/rayon) for parallel file processing. The extension is automatically detected at runtime — no configuration needed. When unavailable, the pure-Python implementation (the standard library's `ast`) is used.

---

## Alternatives

| Project | Notes |
|---------|-------|
| [pytest-testmon](https://testmon.org/) | Most popular option. Uses coverage-based granular change tracking. More precise but heavier; may conflict with other plugins. |
| [pytest-picked](https://github.com/anapaulagomes/pytest-picked) | Runs tests from directly modified files only — no transitive dependency analysis. |
| [pytest-affected](https://pypi.org/project/pytest-affected/0.1.6/) | Appears unmaintained, no source repository. |

---

## Development

This project uses [uv](https://docs.astral.sh/uv/) for dependency management.

```bash
# Setup (builds the Rust extension from source: needs a Rust toolchain, 1.98+ on macOS 27 and later)
uv sync --all-extras --dev

# Run tests (on every core)
uv run python -m pytest -n auto

# Only the tests your uncommitted change impacts, as the pre-commit hook does
uv run python -m pytest -n auto --impacted --impacted-git-mode=unstaged

# Run tests with coverage
uv run coverage run -m pytest -n auto && uv run coverage combine && uv run coverage report

# Lint + format + type check
uv run pre-commit run --all-files

# Install with Rust acceleration (pre-built wheels, no Rust toolchain needed)
pip install pytest-impacted[fast]

# Or build from source (requires Rust toolchain, as above)
pip install maturin
cd rust && maturin develop --release

# Run parsing benchmarks
uv run python -m benchmarks.bench_parsing
```

---

## License

[MIT](https://github.com/promptromp/pytest-impacted/blob/main/LICENSE)
