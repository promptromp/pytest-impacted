"""End-to-end tests for user-supplied invalidation patterns via pytester and a real git repo."""

import os
import subprocess
import sys
import textwrap

import pytest
from click.testing import CliRunner

from pytest_impacted.cli import impacted_tests_cli

from .git_helpers import assert_selected, edit_file, isolated_git_env


INI = textwrap.dedent(
    """
    [pytest]
    pythonpath = .
    impacted_module = pkg
    impacted_tests_dir = tests
    """
)
FILES = {
    "pkg/__init__.py": "",
    "pkg/core.py": "def add(a, b):\n    return a + b\n",
    "tests/unit/test_core.py": "from pkg.core import add\n\ndef test_add():\n    assert add(1, 2) == 3\n",
    "tests/integration/test_api.py": "from pkg.core import add\n\ndef test_api():\n    assert add(0, 0) == 0\n",
    "config/settings.json": "{}",
    "config/app.yaml": "key: value\n",
}


@pytest.fixture
def git_project(make_git_project):
    """A committed project with a package, two test directories, and non-Python data files.

    ``touch(rel)`` makes an unstaged change that ``unstaged`` git mode sees, and
    ``git(*args)`` runs git in the project, under the isolated environment.
    """
    project = make_git_project(FILES, INI)

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=project.path, check=True, capture_output=True)

    project.touch = lambda rel: edit_file(project, rel)
    project.git = git
    return project


def run(pytester, *args):
    return pytester.runpytest("--impacted", "-p", "no:cacheprovider", *args)


def test_json_change_is_ignored_by_default(git_project):
    git_project.touch("config/settings.json")
    run(git_project).assert_outcomes(deselected=2)


def test_invalidate_all_runs_every_test(git_project):
    git_project.touch("config/settings.json")
    result = run(git_project, "--impacted-invalidate-all=*.json")
    result.assert_outcomes(passed=2)
    result.stdout.fnmatch_lines(["*Invalidation file changes detected*config/settings.json*"])


def test_a_double_star_glob_watches_a_whole_tree(make_git_project):
    files = {
        "pkg/__init__.py": "",
        "pkg/core.py": FILES["pkg/core.py"],
        "suite/test_core.py": FILES["tests/unit/test_core.py"],
        "config/env/prod/db.yaml": "db: 1\n",
    }
    # In-process: a tests dir named "tests" would clash with this repository's own package.
    project = make_git_project(files, "[pytest]\npythonpath = .\nimpacted_module = pkg\nimpacted_tests_dir = suite\n")
    edit_file(project, "config/env/prod/db.yaml")

    run(project).assert_outcomes(deselected=1)
    run(project, "--impacted-invalidate-all=config/**").assert_outcomes(passed=1)


def test_invalidate_all_dir_scoped_glob_does_not_match_elsewhere(git_project):
    git_project.touch("config/settings.json")
    run(git_project, "--impacted-invalidate-all=other/*.json").assert_outcomes(deselected=2)


def test_patterns_from_ini(git_project):
    """Patterns configured in the ini file are applied, and every one of them counts."""
    git_project.makeini(INI + "impacted_invalidate_all = *.json config/*.yaml\n")
    # Matched by the second pattern only — the first (*.json) does not match a .yaml file.
    git_project.touch("config/app.yaml")
    run(git_project).assert_outcomes(passed=2)


def test_no_dep_files_flag_does_not_disable_invalidation(git_project):
    """The two features are independent: disabling built-in dep files keeps user rules active."""
    git_project.touch("config/settings.json")
    run(git_project, "--impacted-invalidate-all=*.json", "--no-impacted-dep-files").assert_outcomes(passed=2)


def test_help_lists_options(pytester):
    result = pytester.runpytest("--help")
    result.stdout.fnmatch_lines(["*--impacted-invalidate-all=PATTERN*"])


def test_runs_from_a_subdirectory_of_the_rootdir(git_project):
    """Paths resolve against the rootdir, so running from elsewhere must select the same tests.

    Driven through a real subprocess with ``cwd`` set to a subdirectory —
    ``runpytest_subprocess`` always runs in the rootdir, where a
    working-directory regression is invisible.
    """
    git_project.touch("pkg/core.py")
    root = git_project.path

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--impacted",
            "-p",
            "no:cacheprovider",
            "--rootdir",
            str(root),
            "-q",
            str(root / "tests"),
        ],
        cwd=root / "tests" / "unit",
        env={**os.environ, **isolated_git_env(root / "git-home"), "PYTHONPATH": str(root)},
        capture_output=True,
        text=True,
        check=False,
    )

    assert "2 passed" in result.stdout, result.stdout + result.stderr


def test_deleted_data_file_still_invalidates_every_test(git_project):
    """A deleted file reaches the pattern strategies: it is gone, so anything depending on it may break."""
    git_project.git("rm", "-q", "config/settings.json")

    result = run(git_project, "--impacted-invalidate-all=*.json")

    result.assert_outcomes(passed=2)


def test_deleted_conftest_impacts_the_tests_below_it(git_project):
    """Removing a conftest.py removes its fixtures, so those tests must run and fail, not be deselected."""
    (git_project.path / "tests" / "unit" / "conftest.py").write_text(
        "import pytest\n\n@pytest.fixture\ndef answer():\n    return 3\n"
    )
    (git_project.path / "tests" / "unit" / "test_core.py").write_text(
        "from pkg.core import add\n\ndef test_add(answer):\n    assert add(1, 2) == answer\n"
    )
    git_project.git("add", "tests/unit")
    git_project.git("commit", "-q", "-m", "add conftest")
    git_project.git("rm", "-q", "tests/unit/conftest.py")

    result = run(git_project, "-v")

    # The unit test is selected and errors on the missing fixture; the integration test is deselected.
    result.assert_outcomes(errors=1, deselected=1)
    result.stdout.fnmatch_lines(["*test_core.py::test_add ERROR*"])
    result.stdout.no_fnmatch_line("*test_api.py::*")


@pytest.mark.parametrize("rel", ["pytest.ini", "requirements-dev.txt", "backend/requirements.in", "constraints.txt"])
def test_config_and_requirements_variants_run_every_test(git_project, rel):
    """Test-runner config and conventionally named requirements files are dependency files too."""
    path = git_project.path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    # A pytest.ini outranks the fixture's tox.ini, so it must carry the same settings.
    path.write_text(INI if rel == "pytest.ini" else "# initial\n")
    git_project.git("add", rel)
    git_project.git("commit", "-q", "-m", f"add {rel}")
    git_project.touch(rel)

    run(git_project).assert_outcomes(passed=2)
    run(git_project, "--no-impacted-dep-files").assert_outcomes(deselected=2)


def test_editing_the_config_file_passed_with_c_runs_every_test(git_project):
    """``-c`` can load a config under any name; the file pytest loaded counts regardless."""
    ini = git_project.path / "ci" / "pytest-ci.ini"
    ini.parent.mkdir()
    ini.write_text(INI.replace("pythonpath = .", "pythonpath = .."))  # relative to the ini file
    git_project.git("add", "ci")
    git_project.git("commit", "-q", "-m", "add ci config")
    git_project.touch("ci/pytest-ci.ini")

    run(git_project, "-c", "ci/pytest-ci.ini", f"--rootdir={git_project.path}").assert_outcomes(passed=2)


def test_branch_mode_ignores_what_the_base_gained_since_the_fork(git_project):
    """The base branch moving on must not select tests for changes this branch never made."""
    git_project.git("branch", "-M", "trunk")
    git_project.git("checkout", "-q", "-b", "feature")
    git_project.touch("tests/unit/test_core.py")
    git_project.git("commit", "-q", "-am", "feature work")
    git_project.git("checkout", "-q", "trunk")
    git_project.touch("tests/integration/test_api.py")
    git_project.git("commit", "-q", "-am", "trunk moves on")
    git_project.git("checkout", "-q", "feature")
    branch_mode = ("--impacted-git-mode=branch", "--impacted-base-branch=trunk")

    assert_selected(run(git_project, *branch_mode, "-v"), passed=["test_core.py"], deselected=["test_api.py"])
    run(git_project, *branch_mode, "--impacted-no-merge-base").assert_outcomes(passed=2)


def test_branch_mode_without_a_fork_point_warns_on_the_terminal(git_project):
    """The fallback is reported where the user sees it, not in a log record pytest swallows."""
    git_project.git("branch", "-M", "trunk")
    git_project.git("checkout", "-q", "--orphan", "unrelated")
    git_project.git("rm", "-r", "-q", "--cached", ".")
    git_project.git("commit", "-q", "--allow-empty", "-m", "unrelated root")
    git_project.git("checkout", "-q", "-f", "trunk")

    result = run(git_project, "--impacted-git-mode=branch", "--impacted-base-branch=unrelated")

    result.stdout.fnmatch_lines(["*WARNING: No merge base*the histories are unrelated*"])
    result.assert_outcomes(passed=2)


def test_an_empty_glob_is_a_usage_error(git_project):
    """Not an INTERNALERROR from deep in the matcher, as it was."""
    result = run(git_project, "--impacted-git-mode=unstaged", "--impacted-invalidate-all=")

    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*impacted-invalidate-all*empty*"])
    result.stdout.no_fnmatch_line("*INTERNALERROR*")


def test_the_cli_calls_an_empty_glob_a_usage_error(git_project):
    result = CliRunner().invoke(impacted_tests_cli, ["--root-dir", str(git_project.path), "--invalidate-all", ""])

    assert result.exit_code == 2, result.output
    assert "empty" in result.output


@pytest.mark.parametrize("glob", [".", "./"], ids=["dot", "dot_slash"])
def test_a_glob_that_matches_no_path_is_a_usage_error(git_project, glob):
    """``PurePath.match`` refuses it with "empty pattern" too: met mid-run, it was an INTERNALERROR."""
    git_project.touch("config/settings.json")

    result = run(git_project, "--impacted-git-mode=unstaged", f"--impacted-invalidate-all={glob}")

    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*no path can match it (empty pattern)*"])


def test_a_glob_in_the_configuration_that_is_no_string_is_read_as_one(make_git_project):
    """A TOML list may hold any value: read as the CLI reads it. On main, ``path.match(1)`` raised a TypeError once
    a file changed, an INTERNALERROR."""
    toml = (
        "[tool.pytest.ini_options]\npythonpath = ['.']\nimpacted_module = 'pkg'\nimpacted_tests_dir = 'tests'\n"
        "impacted_invalidate_all = [1]\n"
    )
    project = make_git_project({**FILES, "pyproject.toml": toml, "1": ""}, "")  # read before the empty tox.ini
    edit_file(project, "1")

    result = run(project, "--impacted-git-mode=unstaged")

    result.assert_outcomes(passed=2)


def test_a_bad_glob_in_the_configuration_is_named_by_the_setting_and_file(git_project):
    git_project.makeini(INI + "impacted_invalidate_all = .\n")

    result = run(git_project, "--impacted-git-mode=unstaged")

    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*Invalid glob '.' in impacted_invalidate_all in *tox.ini*"])


def test_the_cli_names_the_setting_and_file_a_bad_glob_came_from(git_project):
    git_project.makeini(INI + "impacted_invalidate_all = .\n")

    result = CliRunner().invoke(impacted_tests_cli, ["--root-dir", str(git_project.path)])

    assert result.exit_code == 2, result.output
    assert "Invalid glob '.' in impacted_invalidate_all in " in result.output
    assert "--impacted-invalidate-all" not in result.output


@pytest.mark.parametrize(
    ("changed", "expected"),
    [
        ("client/README.md", 1),
        ("client/package.json", 1),
        ("tools/uv.lock", 1),
        ("tools/pyproject.toml", 1),
        # A uv workspace's one lock, above the project, pins its dependencies too.
        ("uv.lock", 2),
        ("backend/uv.lock", 2),
        ("backend/pytest.ini", 2),
        ("backend/config/settings.json", 2),
        ("backend/prompts/system.md", 2),
        ("shared/config/settings.json", 2),
    ],
)
@pytest.mark.parametrize("frontend", ["pytest", "cli"])
def test_project_scoped_invalidation_in_a_monorepo(make_git_project, changed, expected, frontend):
    """A code change selects its test; unrelated packages cannot turn that into a full run."""
    ini = (
        "[pytest]\npythonpath = .\nimpacted_module = pkg\nimpacted_tests_dir = suite\n"
        "impacted_invalidation_scope = project\n"
        "impacted_invalidate_all = *.json *.md ../shared/**/*.json\n"
    )
    files = {
        "backend/pytest.ini": ini,
        "backend/pkg/__init__.py": "",
        "backend/pkg/core.py": "value = 1\n",
        "backend/pkg/other.py": "value = 2\n",
        "backend/suite/test_core.py": "from pkg.core import value\ndef test_core(): assert value == 1\n",
        "backend/suite/test_other.py": "from pkg.other import value\ndef test_other(): assert value == 2\n",
        "uv.lock": "# workspace lock\n",
        "backend/uv.lock": "# backend lock\n",
        "backend/config/settings.json": "{}\n",
        "backend/prompts/system.md": "System prompt\n",
        "client/README.md": "Documentation\n",
        "client/package.json": "{}\n",
        "tools/uv.lock": "# tool lock\n",
        "tools/pyproject.toml": "# tool configuration\n",
        "shared/config/settings.json": "{}\n",
    }
    project = make_git_project(files, "[pytest]\n")
    edit_file(project, "backend/pkg/core.py")
    edit_file(project, changed)
    backend = project.path / "backend"

    if frontend == "pytest":
        result = run(project, "-c", str(backend / "pytest.ini"), f"--rootdir={backend}", str(backend / "suite"))
        result.assert_outcomes(passed=expected, deselected=2 - expected)
    else:
        result = CliRunner().invoke(impacted_tests_cli, ["--root-dir", str(backend)])
        assert result.exit_code == 0, result.output
        selected = [str(backend / "suite/test_core.py")]
        if expected == 2:
            selected.append(str(backend / "suite/test_other.py"))
        assert sorted(result.stdout.splitlines()) == selected
