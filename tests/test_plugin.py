import os
import subprocess
import sys
import warnings
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from pytest_impacted import (
    _rust,
    backends,
    validation,  # not its functions: pytest would collect tests_dir_problem
)
from pytest_impacted.extensions import discover_extension_metadata
from pytest_impacted.git import GitMode
from pytest_impacted.plugin import (
    _analysed_dirs,
    _backend,
    _lazily,
    pytest_addoption,
    pytest_configure,
    pytest_report_header,
    validate_base_branch,
    validate_config,
    validate_module,
    validate_tests_dir,
)

from .git_helpers import isolated_git_env


CLI_OPTION_DESTS = {
    "impacted",
    "impacted_module",
    "impacted_git_mode",
    "impacted_base_branch",
    "impacted_no_merge_base",
    "impacted_tests_dir",
    "no_impacted_dep_files",
    "impacted_invalidate_all",
    "impacted_invalidation_scope",
    "impacted_map",
    "impacted_conftest_imports",
    "impacted_package_imports",
    "impacted_ignore_type_checking_imports",
    "impacted_unimpacted",
    "impacted_backend",
    "impacted_disable_ext",
}


@patch("pytest_impacted.plugin.discover_extension_metadata", return_value=())
def test_pytest_addoption(_mock_extensions):
    """Every option lands in the ``impacted`` group, and every one has a matching ini key.

    Extensions register options of their own, so they are stubbed out here —
    otherwise merely installing one would fail this test.
    """
    mock_group = MagicMock()
    mock_parser = MagicMock()
    mock_parser.getgroup.return_value = mock_group

    pytest_addoption(mock_parser)

    mock_parser.getgroup.assert_called_once_with("impacted")
    registered = {call.kwargs["dest"] for call in mock_group.addoption.call_args_list}
    assert registered == CLI_OPTION_DESTS
    ini_names = {call.args[0] for call in mock_parser.addini.call_args_list}
    assert ini_names == CLI_OPTION_DESTS


def test_pytest_configure(pytestconfig):
    """Test that the plugin configures correctly."""
    pytest_configure(pytestconfig)

    # Check that the marker is added
    markers = pytestconfig.getini("markers")
    assert "impacted(state): mark test as impacted by the state of the git repository" in markers


def test_pytest_report_header(pytestconfig, monkeypatch):
    """Test that the plugin adds the correct header information."""
    for name, value in (
        ("impacted_module", "test_module"),
        ("impacted_git_mode", GitMode.UNSTAGED),
        ("impacted_base_branch", "main"),
        ("impacted_tests_dir", "tests"),
        ("impacted_invalidate_all", ["*.json"]),
        ("impacted_conftest_imports", True),
        ("impacted_unimpacted", "skip"),
    ):
        monkeypatch.setattr(pytestconfig.option, name, value)

    header = pytest_report_header(pytestconfig)
    assert len(header) == 1
    assert "pytest-impacted:" in header[0]
    assert "impacted_module=test_module" in header[0]
    assert "impacted_git_mode=unstaged" in header[0]
    assert "impacted_base_branch=main" in header[0]
    assert "impacted_tests_dir=tests" in header[0]
    assert "impacted_invalidate_all=['*.json']" in header[0]
    assert "impacted_conftest_imports=True" in header[0]
    assert "impacted_unimpacted=skip" in header[0]
    assert "impacted_ignore_type_checking_imports=False" in header[0]
    assert "backend=" in header[0]


OUTDATED = (
    "pytest-impacted: WARNING: the installed pytest-impacted-rs predates ignoring type-only imports, so the "
    "slower pure-Python parser reads the files: upgrade it (pip install -U pytest-impacted-rs)."
)


@pytest.mark.parametrize(
    ("available", "accepts", "ignore", "asked", "backend", "warning"),
    [
        pytest.param(True, True, True, "auto", "rust (ruff parser + rayon)", False, id="rust"),
        pytest.param(True, False, False, "auto", "rust (ruff parser + rayon)", False, id="older_rust_option_off"),
        pytest.param(True, False, True, "auto", "python (ast)", True, id="older_rust_option_on"),
        pytest.param(False, False, True, "auto", "python (ast)", False, id="no_rust"),
        pytest.param(True, True, True, "python", "python (ast)", False, id="python_asked_for"),
    ],
)
def test_the_header_names_the_parser_the_options_leave(
    pytestconfig, monkeypatch, available, accepts, ignore, asked, backend, warning
):
    """An installed pytest-impacted-rs older than the option leaves the parsing to Python, several times slower
    on a large project: the header warns, as it does when git is missing (the controller writes it)."""
    monkeypatch.setattr(_rust, "RUST_AVAILABLE", available)
    monkeypatch.setattr(_rust, "RUST_SPLITS_TYPE_ONLY", accepts)
    monkeypatch.setattr(pytestconfig.option, "impacted", True)
    monkeypatch.setattr(pytestconfig.option, "impacted_ignore_type_checking_imports", ignore)
    monkeypatch.setattr(pytestconfig.option, "impacted_backend", asked)

    header = pytest_report_header(pytestconfig)

    assert f"backend={backend}" in header[0].split(", ")
    assert (OUTDATED in header[1:]) is warning


def test_validate_config_valid(pytestconfig, monkeypatch):
    """Test that valid configuration passes validation."""
    monkeypatch.setattr(pytestconfig.option, "impacted", True)
    monkeypatch.setattr(pytestconfig.option, "impacted_module", "pytest_impacted")
    monkeypatch.setattr(pytestconfig.option, "impacted_git_mode", GitMode.UNSTAGED)
    assert validate_config(pytestconfig) is None  # the rejections are the tests below


def test_validate_config_missing_module(pytestconfig, monkeypatch):
    """Test that validation fails when module is missing."""
    monkeypatch.setattr(pytestconfig.option, "impacted", True)
    monkeypatch.setattr(pytestconfig.option, "impacted_module", None)
    monkeypatch.setitem(pytestconfig._inicache, "impacted_module", None)
    monkeypatch.setattr(pytestconfig.option, "impacted_git_mode", GitMode.UNSTAGED)
    with pytest.raises(pytest.UsageError, match="No module specified"):
        validate_config(pytestconfig)


def test_validate_config_missing_git_mode(pytestconfig, monkeypatch):
    """Test that validation fails when git mode is missing."""
    monkeypatch.setattr(pytestconfig.option, "impacted", True)
    monkeypatch.setattr(pytestconfig.option, "impacted_module", "test_module")
    monkeypatch.setattr(pytestconfig.option, "impacted_git_mode", None)
    monkeypatch.setitem(pytestconfig._inicache, "impacted_git_mode", None)
    with pytest.raises(pytest.UsageError, match="No git mode specified"):
        validate_config(pytestconfig)


def test_validate_config_branch_mode_missing_base(pytestconfig, monkeypatch):
    """Test that validation fails when branch mode is used without base branch."""
    monkeypatch.setattr(pytestconfig.option, "impacted", True)
    monkeypatch.setattr(pytestconfig.option, "impacted_module", "pytest_impacted")
    monkeypatch.setattr(pytestconfig.option, "impacted_git_mode", GitMode.BRANCH)
    monkeypatch.setattr(pytestconfig.option, "impacted_base_branch", None)
    monkeypatch.setitem(pytestconfig._inicache, "impacted_base_branch", None)
    with pytest.raises(pytest.UsageError, match="No base branch specified"):
        validate_config(pytestconfig)


@pytest.fixture
def project_dirs(tmp_path):
    """A rootdir holding a package ``my_package/``, a ``tests/`` package and a plain ``scripts/`` directory."""
    for package in ("my_package", "tests"):
        (tmp_path / package).mkdir()
        (tmp_path / package / "__init__.py").touch()
    (tmp_path / "scripts").mkdir()
    return tmp_path


@pytest.mark.parametrize(
    ("module", "problem"),
    [
        pytest.param("my_package", None, id="a package"),
        pytest.param("./my_package/", None, id="spelled as a path"),
        pytest.param("my-package", "Did you mean: --impacted-module=my_package", id="hyphens"),
        pytest.param("doesnotexist", "Module 'doesnotexist' not found", id="no such directory"),
    ],
)
def test_module_problem(project_dirs, module, problem):
    found = validation.module_problem(module, project_dirs, "--impacted-module")

    assert found is None if problem is None else (found is not None and problem in found), found


@pytest.mark.parametrize(
    ("tests_dir", "problem"),
    [
        pytest.param("tests", None, id="a package"),
        pytest.param("scripts", None, id="a directory without __init__.py"),
        pytest.param("nonexistent_dir", "Tests directory 'nonexistent_dir' does not exist", id="no such directory"),
    ],
)
def test_tests_dir_problem(project_dirs, tests_dir, problem):
    found = validation.tests_dir_problem(tests_dir, project_dirs, "--impacted-tests-dir")

    assert found is None if problem is None else (found is not None and problem in found), found


def test_the_plugin_raises_each_problem_as_a_usage_error(project_dirs):
    """And accepts what has none: the shared checks above are what the plugin applies."""
    with pytest.raises(pytest.UsageError, match="Did you mean: --impacted-module=my_package"):
        validate_module("my-package", project_dirs)
    with pytest.raises(pytest.UsageError, match="Tests directory 'nope' does not exist"):
        validate_tests_dir("nope", project_dirs)
    assert validate_module("my_package", project_dirs) is None
    assert validate_tests_dir("tests", project_dirs) is None


@pytest.mark.parametrize("tests_dir", ["tests.unit", ".tests", "../tests", "{outside}"])
def test_validate_tests_dir_rejects_a_directory_the_analysis_cannot_name(tmp_path, tests_dir):
    """The tests dir travels as a dotted name: ``tests.unit`` would be walked as ``tests/unit``, finding nothing."""
    tests_dir = tests_dir.format(outside=tmp_path / "other" / "tests")  # absolute, outside the rootdir
    (tmp_path / "project").mkdir()
    (tmp_path / "project" / tests_dir).mkdir(parents=True)

    with pytest.raises(pytest.UsageError, match="its path inside the rootdir"):
        validate_tests_dir(tests_dir, tmp_path / "project")


def test_validate_base_branch_names_the_refs_there_are(real_repo):
    """An unknown base branch is a usage error listing the repository's refs, to pick the right one from."""
    repo, root = real_repo
    repo.git.branch("develop")

    with pytest.raises(pytest.UsageError, match="Base branch 'nonexistent' does not exist") as raised:
        validate_base_branch("nonexistent", str(root))

    assert "Available refs: develop, main" in str(raised.value)


@pytest.mark.parametrize("where", [".", "pkg"], ids=["root", "subdirectory (a monorepo's)"])
def test_validate_base_branch_accepts_a_ref_there_is(real_repo, where):
    _repo, root = real_repo

    assert validate_base_branch("main", str(root / where)) is None


def test_validate_base_branch_refuses_an_option_like_ref(real_repo):
    """Rejected as a usage error, never passed to git."""
    _repo, root = real_repo

    with pytest.raises(pytest.UsageError, match="Invalid base branch"):
        validate_base_branch("--output=/tmp/pwned", str(root))


def test_validate_base_branch_no_git_repo(tmp_path):
    """validate_base_branch gives a helpful error when no git repo is found."""
    with pytest.raises(pytest.UsageError, match="No git repository found"):
        validate_base_branch("main", str(tmp_path))


def test_validate_module_src_layout_suggestion(tmp_path):
    """When a module exists under src/, suggest the src-layout path."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "mypackage").mkdir()
    (tmp_path / "src" / "mypackage" / "__init__.py").touch()

    with pytest.raises(pytest.UsageError, match="--impacted-module=src/mypackage"):
        validate_module("mypackage", tmp_path)


def test_plugin_imports_without_git_executable(tmp_path):
    """A missing git binary must not break pytest: GitPython raises ImportError when the git executable is absent
    (slim containers), which is why ``pytest_impacted.git`` guards its import. The plugin loads it lazily now, but
    any importer must still get a module, silently."""
    script = "import pytest_impacted.plugin, pytest_impacted.git as g; print(g.GIT_AVAILABLE)"
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        env=_env_without_git(tmp_path),
        capture_output=True,
        text=True,
        check=False,  # assert below, so a failure reports the child's stderr
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "False"
    assert "git" not in result.stderr.lower(), result.stderr


def test_a_run_without_impacted_loads_none_of_the_analysis(tmp_path):
    """A pytest11 entry point loads on every pytest run: networkx and GitPython (which runs ``git version``
    as it loads) doubled the start-up of a run with one test, without --impacted. A whole session, not only the
    import: pytest probes every attribute of a plugin module for fixtures, which once imported them all."""
    (tmp_path / "test_one.py").write_text("def test_one():\n    pass\n")
    script = (
        "import subprocess, sys\n"
        "spawned = []\n"
        "real = subprocess.Popen.__init__\n"
        "subprocess.Popen.__init__ = lambda self, *a, **k: spawned.append(a) or real(self, *a, **k)\n"
        "import pytest\n"
        # Not -q: the report header, which pytest writes on every run, must load none of it either.
        "code = pytest.main(['-p', 'no:cacheprovider', 'test_one.py'])\n"
        "heavy = ('git', 'networkx', 'pytest_impacted.graph', 'pytest_impacted.api', 'pytest_impacted.backends',\n"
        "         'pytest_impacted.parsing', 'pytest_impacted.dynamic_imports', 'pytest_impacted.type_only')\n"
        "print('loaded:', [name for name in heavy if name in sys.modules], 'spawned:', spawned, 'exit:', int(code))\n"
    )
    if discover_extension_metadata():
        pytest.skip("a strategy extension is installed: loading it loads what it imports")
    env = {name: value for name, value in os.environ.items() if name not in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS")}
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True, check=False, timeout=120
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines()[-1] == "loaded: [] spawned: [] exit: 0", result.stdout


def test_the_analysis_loads_quietly_whatever_the_warning_filters(tmp_path, monkeypatch):
    """It loads inside a pytest hook, under the user's filters: a warning it gives must not fail the run."""
    (tmp_path / "warns_on_import.py").write_text("import warnings\nwarnings.warn('old', DeprecationWarning)\nX = 1\n")
    monkeypatch.syspath_prepend(tmp_path)
    monkeypatch.delitem(sys.modules, "warns_on_import", raising=False)

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        module = _lazily("warns_on_import")()

    assert module.X == 1


@pytest.mark.parametrize("ini_name", ["impacted", "no_impacted_dep_files", "impacted_no_merge_base"])
def test_boolean_ini_values_are_typed(pytester, ini_name):
    """Untyped ini values arrive as strings, and ``"false"`` is truthy — so ``= false`` did the opposite."""
    pytester.makeini(f"[pytest]\n{ini_name} = false\n")

    config = pytester.parseconfig()

    assert config.getini(ini_name) is False


def _env_without_git(tmp: Path) -> dict[str, str]:
    """The current environment with git unreachable, and no GitPython override to find it anyway."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_PYTHON_")}
    return {**env, "PATH": str(tmp / "no-git")}


@pytest.mark.parametrize(
    "pytest_ini", ["", "[pytest]\nfilterwarnings = error\n"], ids=["default", "warnings-as-errors"]
)
def test_runs_every_test_when_git_is_unavailable(pytester, pytest_ini):
    """Fail open: without git the changes are unknown, so nothing may be skipped.

    A real run with git missing from PATH, as in a slim CI container — the
    case that used to skip the whole suite and exit 0.
    """
    pytester.makepyfile(**{"mypkg/__init__.py": "", "tests/test_a.py": "def test_a(): pass\ndef test_b(): pass\n"})
    if pytest_ini:
        pytester.makeini(pytest_ini)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "--impacted",
            "--impacted-module=mypkg",
            "--impacted-git-mode=unstaged",
            "tests",
        ],
        cwd=pytester.path,
        env=_env_without_git(pytester.path),
        capture_output=True,
        text=True,
        check=False,  # assert below, so a failure reports the child's output
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "2 passed" in result.stdout
    assert result.stdout.count("Running every test") == 1, result.stdout  # once, not per hook


@pytest.mark.parametrize(
    "mode_args",
    [["--impacted-git-mode=unstaged"], ["--impacted-git-mode=branch", "--impacted-base-branch=main"]],
    ids=["unstaged", "branch"],
)
def test_fails_open_when_git_disappears_after_import(pytester, mode_args):
    """GitPython imports fine but the binary is gone at run time (e.g. ``GIT_PYTHON_REFRESH=quiet``).

    Branch mode also exercises base-branch validation, which must not crash either.
    """
    pytester.makepyfile(**{"mypkg/__init__.py": "", "tests/test_a.py": "def test_a(): pass\n"})
    git_env = {**os.environ, **isolated_git_env(pytester.path)}
    subprocess.run(["git", "init", "-q"], cwd=pytester.path, check=True, env=git_env)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "--impacted",
            "--impacted-module=mypkg",
            *mode_args,
            "tests",
        ],
        cwd=pytester.path,
        env={**_env_without_git(pytester.path), "GIT_PYTHON_REFRESH": "quiet"},
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 passed" in result.stdout
    assert result.stdout.count("Running every test") == 1, result.stdout  # once, not per hook


def test_report_header_warns_when_git_is_unavailable(pytestconfig, monkeypatch):
    """The header is written by the controller, so the notice survives pytest-xdist."""
    monkeypatch.setattr("pytest_impacted.git.GIT_AVAILABLE", False)
    monkeypatch.setattr(pytestconfig.option, "impacted", True)

    header = pytest_report_header(pytestconfig)

    assert "Running every test" in header[-1]


def test_report_header_is_quiet_about_git_without_impacted(pytestconfig, monkeypatch):
    monkeypatch.setattr("pytest_impacted.git.GIT_AVAILABLE", False)
    monkeypatch.setattr(pytestconfig.option, "impacted", False)
    monkeypatch.setitem(pytestconfig._inicache, "impacted", False)

    assert len(pytest_report_header(pytestconfig)) == 1


def test_validate_base_branch_skips_when_git_cannot_launch(monkeypatch):
    """Branch-mode validation must not crash when the binary is gone after import; the run fails open."""
    from git import GitCommandNotFound  # noqa: PLC0415

    repo = MagicMock()
    repo.git.rev_parse.side_effect = GitCommandNotFound("git", "not found")
    monkeypatch.setattr("pytest_impacted.git.find_repo", lambda _: repo)

    assert validate_base_branch("main", ".") is None  # validated nothing, and raised nothing
    repo.git.rev_parse.assert_called_once()


@pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0, reason="needs POSIX permissions and a non-root user")
@pytest.mark.parametrize(
    "validate",
    [
        pytest.param(lambda root: validate_module("pkg.data.sub", root), id="module"),
        pytest.param(lambda root: validate_module("pkg.data.my-sub", root), id="module_with_a_hyphen"),
        pytest.param(lambda root: validate_tests_dir("pkg/data/suite", root), id="tests_dir"),
    ],
)
def test_a_directory_in_a_listable_but_unsearchable_one_is_a_usage_error(tmp_path, validate):
    """Checked before any discovery: ``Path.is_dir()`` raises there on 3.11–3.13, an INTERNALERROR."""
    locked = tmp_path / "pkg/data"
    locked.mkdir(parents=True)
    locked.chmod(0o644)
    try:
        with pytest.raises(pytest.UsageError):
            validate(tmp_path)
    finally:
        locked.chmod(0o755)


@pytest.mark.parametrize("module", [".", "./", "../app", ".app", "...", "app/..", "ABSOLUTE"])
def test_validate_module_rejects_a_module_outside_the_rootdir(tmp_path, module):
    """Dots turn into separators: ``.`` was read as ``/`` (always a directory) and passed, ``.app`` as ``/app``."""
    (tmp_path / "project/app").mkdir(parents=True)
    (tmp_path / "app").mkdir()
    module = str(tmp_path / "project/app") if module == "ABSOLUTE" else module

    with pytest.raises(pytest.UsageError, match="names no package inside"):
        validate_module(module, tmp_path / "project")


@pytest.mark.parametrize(
    ("tests_dir", "expected"),
    [("ABSOLUTE", "ABSOLUTE"), ("suite", "suite"), ("suite.unit", "suite/unit")],
    ids=["absolute, as given", "relative", "dotted, as walked"],
)
def test_the_analysed_tests_dir_is_spelled_as_a_test_path_is(pytester, tests_dir, expected):
    """An item's path is compared with it as spelled, so ``/proj/suite`` must not become ``//proj/suite`` (the
    dotted name it travels as): a test reached through a symlinked directory beneath it no longer matched."""
    (pytester.path / "app").mkdir()
    (pytester.path / "suite/unit").mkdir(parents=True)
    given = str(pytester.path / "suite") if tests_dir == "ABSOLUTE" else tests_dir
    config = pytester.parseconfig("--impacted-module=app", f"--impacted-tests-dir={given}")

    analysed = _analysed_dirs(config)

    spelled = pytester.path / "suite" if expected == "ABSOLUTE" else Path(os.path.abspath(pytester.path / expected))
    assert analysed[1] == spelled


@pytest.mark.parametrize("available", [True, False])
@pytest.mark.parametrize("splits", [True, False])
@pytest.mark.parametrize("ignore", [True, False])
@pytest.mark.parametrize("requested", ["auto", "python"])
def test_the_header_names_the_backend_the_analysis_chooses(monkeypatch, available, splits, ignore, requested):
    """The header decides without loading the parsers (it is written on every run): it must still agree with
    ``backends.backend_for``, which the analysis uses, in every install and option."""
    monkeypatch.setattr(_rust, "RUST_AVAILABLE", available)
    monkeypatch.setattr(_rust, "RUST_SPLITS_TYPE_ONLY", splits)

    assert _backend(ignore, requested) == backends.backend_for(ignore, requested).name
