"""Conservative selection follows imports executed by enclosing package initializers."""

import os
from pathlib import Path

import pytest
from click.testing import CliRunner

from pytest_impacted.api import get_impacted_tests
from pytest_impacted.cli import impacted_tests_cli
from pytest_impacted.graph import resolve_impacted_tests
from pytest_impacted.graph_keys import Edge, Graph, only_reaches
from pytest_impacted.modes import GitMode
from pytest_impacted.strategies import cached_build_dep_tree

from .git_helpers import INI


FILES = {
    "app/__init__.py": "from app import subject\n",
    "app/subject.py": "import os\nos.environ['IMPACTED_INIT_VALUE'] = 'expected'\n",
    "app/child.py": "import os\ndef value(): return os.environ['IMPACTED_INIT_VALUE']\n",
    "suite/test_value.py": "from app.child import value\ndef test_value(): assert value() == 'expected'\n",
    "suite/test_unrelated.py": "def test_unrelated(): assert True\n",
}


@pytest.mark.parametrize("mode", ["option", "ini", "xdist"])
def test_an_initializer_dependency_selects_the_test_that_fails(make_git_project, mode):
    ini = INI + ("impacted_package_imports = true\n" if mode == "ini" else "")
    project = make_git_project(FILES, ini)
    (project.path / "app/subject.py").write_text("import os\nos.environ['IMPACTED_INIT_VALUE'] = 'broken'\n")

    args = [] if mode == "ini" else ["--impacted-package-imports"]
    if mode == "xdist":
        args += ["-n", "2"]
    result = project.runpytest_subprocess("--impacted", *args)

    result.assert_outcomes(failed=1, deselected=0 if mode == "xdist" else 1)
    result.stdout.fnmatch_lines(["*test_value*", "*broken*", "*1 test not impacted by the changes, deselected*"])


def test_default_selection_keeps_the_existing_facade_tradeoff(make_git_project):
    project = make_git_project(FILES, INI)
    (project.path / "app/subject.py").write_text("import os\nos.environ['IMPACTED_INIT_VALUE'] = 'broken'\n")

    result = project.runpytest_subprocess("--impacted")

    result.assert_outcomes(deselected=2)


@pytest.mark.parametrize("module", ["app", "app/nested"], ids=["inside-walk", "ancestor-of-walk"])
def test_namespace_children_follow_their_regular_parent_initializer(make_git_project, module):
    files = dict(FILES)
    files["app/nested/child.py"] = files.pop("app/child.py")
    files["suite/test_value.py"] = files["suite/test_value.py"].replace("app.child", "app.nested.child")
    project = make_git_project(files, INI.replace("impacted_module = app", f"impacted_module = {module}"))
    (project.path / "app/subject.py").write_text("import os\nos.environ['IMPACTED_INIT_VALUE'] = 'broken'\n")

    result = project.runpytest_subprocess("--impacted", "--impacted-package-imports")

    result.assert_outcomes(failed=1, deselected=1)


def test_deleted_initializer_dependency_is_still_followed(make_git_project):
    files = dict(FILES)
    files["app/__init__.py"] = (
        "import os\ntry:\n    from app import subject\n"
        "except ImportError:\n    os.environ['IMPACTED_INIT_VALUE'] = 'missing'\n"
    )
    project = make_git_project(files, INI)
    (project.path / "app/subject.py").unlink()

    result = project.runpytest_subprocess("--impacted", "--impacted-package-imports")

    result.assert_outcomes(failed=1, deselected=1)


def test_public_api_and_cli_follow_initializer_dependencies(make_git_project, monkeypatch):
    monkeypatch.delenv("IMPACTED_INIT_VALUE", raising=False)
    project = make_git_project(FILES, INI)
    (project.path / "app/subject.py").write_text("import os\nos.environ['IMPACTED_INIT_VALUE'] = 'broken'\n")

    selected = get_impacted_tests(
        GitMode.UNSTAGED, "main", project.path, "app", tests_dir="suite", package_imports=True
    )
    result = CliRunner().invoke(impacted_tests_cli, ["--root-dir", str(project.path), "--package-imports"])

    assert "IMPACTED_INIT_VALUE" not in os.environ
    assert {Path(path).name for path in selected or []} == {"test_value.py"}
    assert result.exit_code == 0, result.output
    assert "test_value.py" in result.stdout
    assert "test_unrelated.py" not in result.stdout


def test_a_test_package_initializer_dependency_selects_tests_beneath_it(make_git_project):
    files = dict(FILES)
    files["app/__init__.py"] = ""
    files["suite/__init__.py"] = "from app import subject\n"
    files["outside/test_independent.py"] = "def test_independent(): assert True\n"
    project = make_git_project(files, INI)
    (project.path / "app/subject.py").write_text("import os\nos.environ['IMPACTED_INIT_VALUE'] = 'broken'\n")

    result = project.runpytest_subprocess("--impacted", "--impacted-package-imports")

    # The outside test is unjudged (outside both configured walks), so it runs.
    result.assert_outcomes(failed=1, passed=2)


def test_dependencies_reached_through_two_initializers_are_followed(make_git_project):
    files = dict(FILES)
    files["app/__init__.py"] = "import other.child\n"
    files["other/__init__.py"] = "from app import subject\n"
    files["other/child.py"] = "VALUE = 1\n"
    project = make_git_project(files, INI)
    (project.path / "app/subject.py").write_text("import os\nos.environ['IMPACTED_INIT_VALUE'] = 'broken'\n")

    result = project.runpytest_subprocess("--impacted", "--impacted-package-imports")

    result.assert_outcomes(failed=1, deselected=1)


@pytest.mark.parametrize("regular", [True, False], ids=["regular", "namespace"])
def test_symlinked_module_keeps_the_initializer_of_its_imported_package(make_git_project, regular):
    files = dict(FILES)
    files["app/__init__.py"] = ""
    files["app/core/__init__.py"] = "from app import subject\n"
    if regular:
        files["app/other/__init__.py"] = ""
    files["app/other/child.py"] = files.pop("app/child.py")
    files["suite/test_value.py"] = files["suite/test_value.py"].replace("app.child", "app.core.linked.child")
    project = make_git_project(files, INI)
    (project.path / "app/core/linked").symlink_to("../other", target_is_directory=True)
    # The symlink is unrelated setup; only the existing dependency changes for analysis.
    project.run("git", "add", "app/core/linked")
    project.run("git", "commit", "-qm", "link package")
    (project.path / "app/subject.py").write_text("import os\nos.environ['IMPACTED_INIT_VALUE'] = 'broken'\n")

    result = project.runpytest_subprocess("--impacted", "--impacted-package-imports")

    result.assert_outcomes(failed=1, deselected=1)


def test_conservative_selection_does_not_reuse_the_default_cached_graph(make_git_project):
    project = make_git_project(FILES, INI)
    default = cached_build_dep_tree("app", "suite", project.path)

    conservative = cached_build_dep_tree("app", "suite", project.path, package_imports=True)

    assert resolve_impacted_tests(["app.subject"], default) == []
    selected = resolve_impacted_tests(["app.subject"], conservative)
    assert {Path(conservative.nodes[node]["path"]).name for node in selected} == {"test_value.py"}


def test_initializer_edges_only_reach(make_git_project):
    tree = cached_build_dep_tree("app", "suite", make_git_project(FILES, INI).path, package_imports=True)

    # Importing app.child runs app/__init__.py: the dependency edge from it reaches, but never places.
    assert tree.graph[Graph.RUNS_INIT]
    assert tree.edges["app", "app.child"][Edge.RUNS_INIT]
    assert only_reaches(tree.edges["app", "app.child"])


@pytest.mark.parametrize("option", [[], ["--impacted-package-imports"]], ids=["default", "package imports"])
def test_an_initializer_importing_a_test_helper_keeps_the_conftest_rule(make_git_project, option):
    # testing/helpers.py is test code: a conftest imports it, so an edit selects every test beneath that conftest.
    # The ancestor app/__init__.py importing it too must not make it application code (whose conftest rule is
    # opt-in): with the option, every test selected without it is still selected.
    files = {
        "app/__init__.py": "import testing.helpers\n",
        "app/nested/__init__.py": "",
        "app/nested/child.py": "X = 1\n",
        "testing/__init__.py": "",
        "testing/helpers.py": "H = 1\n",
        "suite/conftest.py": "import testing.helpers\n",
        "suite/test_child.py": "from app.nested.child import X\ndef test_child(): assert X\n",
        "suite/test_other.py": "def test_other(): assert True\n",
    }
    project = make_git_project(files, INI.replace("impacted_module = app", "impacted_module = app/nested"))
    (project.path / "testing/helpers.py").write_text("H = 2\n")

    result = project.runpytest_subprocess("--impacted", *option)

    result.assert_outcomes(passed=2)
