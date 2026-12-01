"""Early collection avoids unrelated item expansion, retaining tests it cannot judge."""

import pytest

from .git_helpers import INI, edit_file


FILES = {
    "app/__init__.py": "",
    "app/subject.py": "VALUE = 1\n",
    "suite/test_value.py": "from app.subject import VALUE\ndef test_value(): assert VALUE == 1\n",
    "suite/test_unrelated.py": (
        "from pathlib import Path\nPath('unrelated-imported').touch()\ndef test_unrelated(): assert True\n"
    ),
}


@pytest.mark.parametrize("arguments", [[], ["suite/test_value.py", "suite/test_unrelated.py"], ["-n", "2"]])
def test_unaffected_function_is_not_expanded(make_git_project, arguments):
    project = make_git_project(FILES, INI)
    edit_file(project, "app/subject.py")

    result = project.runpytest_subprocess("--impacted", "--impacted-early-collection", *arguments)

    result.assert_outcomes(passed=1)
    assert (project.path / "unrelated-imported").exists()
    result.stdout.fnmatch_lines(["*1 known unimpacted test functions not expanded*"])


def test_unknown_custom_named_test_is_retained(make_git_project):
    files = {**FILES, "checks/check_custom.py": "def test_custom(): assert True\n"}
    project = make_git_project(files, INI + "python_files = test_*.py check_*.py\n")
    edit_file(project, "app/subject.py")

    result = project.runpytest_subprocess("--impacted", "--impacted-early-collection")

    result.assert_outcomes(passed=2)
    assert (project.path / "unrelated-imported").exists()
    result.stdout.fnmatch_lines(["*1 known unimpacted test functions not expanded*"])


@pytest.mark.parametrize(
    "args,passed,skipped,exitcode",
    [
        (["--impacted-unimpacted=skip"], 1, 1, 0),
        (["-k", "nothing_matches"], 0, 0, 5),
        (["-m", "nothing_matches"], 0, 0, 5),
        (["suite/test_unrelated.py::test_unrelated"], 0, 0, 0),
    ],
)
def test_collection_sensitive_options_keep_the_late_path(make_git_project, args, passed, skipped, exitcode):
    project = make_git_project(FILES, INI)
    edit_file(project, "app/subject.py")

    result = project.runpytest_subprocess("--impacted", "--impacted-early-collection", *args)

    result.assert_outcomes(passed=passed, skipped=skipped)
    assert result.ret == exitcode
    assert (project.path / "unrelated-imported").exists()


def test_doctest_modules_keep_the_late_path(make_git_project):
    files = dict(FILES)
    files["suite/test_unrelated.py"] = '"""\n>>> 1 + 1\n2\n"""\n' + files["suite/test_unrelated.py"]
    project = make_git_project(files, INI)
    edit_file(project, "app/subject.py")

    result = project.runpytest_subprocess("--impacted", "--impacted-early-collection", "--doctest-modules")

    result.assert_outcomes(passed=2, deselected=1)
    assert (project.path / "unrelated-imported").exists()


def test_non_python_doctests_are_collected(make_git_project):
    files = {**FILES, "example.txt": ">>> 1 + 1\n2\n"}
    project = make_git_project(files, INI)
    edit_file(project, "app/subject.py")

    result = project.runpytest_subprocess("--impacted", "--impacted-early-collection", "--doctest-glob=*.txt")

    result.assert_outcomes(passed=2)
    assert (project.path / "unrelated-imported").exists()
    result.stdout.fnmatch_lines(["*1 known unimpacted test functions not expanded*"])


def test_custom_module_collector_is_not_replaced(make_git_project):
    files = {
        **FILES,
        "conftest.py": """
import pytest
class CustomModule(pytest.Module):
    pass
def pytest_pycollect_makemodule(module_path, parent):
    return CustomModule.from_parent(parent, path=module_path)
""",
    }
    project = make_git_project(files, INI)
    edit_file(project, "app/subject.py")

    result = project.runpytest_subprocess("--impacted", "--impacted-early-collection")

    result.assert_outcomes(passed=1, deselected=1)
    assert (project.path / "unrelated-imported").exists()


def test_configuration_enables_early_collection(make_git_project):
    project = make_git_project(FILES, INI + "impacted_early_collection = true\n")
    edit_file(project, "app/subject.py")

    result = project.runpytest_subprocess("--impacted")

    result.assert_outcomes(passed=1)
    assert (project.path / "unrelated-imported").exists()
    result.stdout.fnmatch_lines(["*1 known unimpacted test functions not expanded*"])


def test_an_unaffected_explicit_file_is_a_successful_empty_run(make_git_project):
    project = make_git_project(FILES, INI)
    edit_file(project, "app/subject.py")

    result = project.runpytest_subprocess("--impacted", "--impacted-early-collection", "suite/test_unrelated.py")

    assert result.ret == 0
    result.assert_outcomes(passed=0)
    assert (project.path / "unrelated-imported").exists()
    result.stdout.fnmatch_lines(["*1 known unimpacted test functions not expanded*"])


@pytest.mark.parametrize("args", [[], ["-n", "2"]])
def test_analysis_is_shared_with_late_filtering_and_workers(make_git_project, args):
    files = {
        **FILES,
        "conftest.py": """
from pathlib import Path
import pytest_impacted.plugin as plugin
original = plugin._analyse
def analyse(*args):
    with Path("analysis.log").open("a") as stream:
        stream.write("analysis\\n")
    return original(*args)
plugin._analyse = analyse
""",
    }
    project = make_git_project(files, INI)
    edit_file(project, "app/subject.py")

    result = project.runpytest_subprocess("--impacted", "--impacted-early-collection", *args)

    result.assert_outcomes(passed=1)
    assert (project.path / "analysis.log").read_text() == "analysis\n"


def test_inherited_tests_keep_the_changed_defining_module(make_git_project):
    files = dict(FILES)
    del files["suite/test_value.py"]
    files["suite/__init__.py"] = ""
    files["suite/shared.py"] = (
        "from app.subject import VALUE\nclass Base:\n    def test_value(self): assert VALUE == 1\n"
    )
    files["suite/test_derived.py"] = "from suite.shared import Base\nclass TestDerived(Base): pass\n"
    project = make_git_project(files, INI)
    edit_file(project, "app/subject.py")

    result = project.runpytest_subprocess("--impacted", "--impacted-early-collection")

    result.assert_outcomes(passed=1)
    assert (project.path / "unrelated-imported").exists()
    result.stdout.fnmatch_lines(["*1 known unimpacted test functions not expanded*"])


def test_dynamic_inherited_tests_retain_the_changed_definition(make_git_project):
    files = {
        "app/__init__.py": "",
        "suite/__init__.py": "",
        "suite/test_shared.py": "class Base:\n    def test_inherited(self): assert 1 == 1\n",
        "suite/test_derived.py": (
            "import importlib\nname = 'suite.' + 'test_shared'\n"
            "Base = importlib.import_module(name).Base\nclass TestDerived(Base): pass\n"
        ),
    }
    project = make_git_project(files, INI)
    (project.path / "suite/test_shared.py").write_text(files["suite/test_shared.py"].replace("1 == 1", "1 == 2"))

    result = project.runpytest_subprocess("--impacted", "--impacted-early-collection")

    result.assert_outcomes(failed=1)


def test_empty_known_module_does_not_turn_no_tests_into_success(make_git_project):
    files = {"app/__init__.py": "", "app/subject.py": "VALUE = 1\n", "suite/test_empty.py": "VALUE = 1\n"}
    project = make_git_project(files, INI)
    edit_file(project, "app/subject.py")

    result = project.runpytest_subprocess("--impacted", "--impacted-early-collection")

    assert result.ret == 5


def test_unaffected_parameter_expansion_is_avoided(make_git_project):
    files = dict(FILES)
    files["suite/test_unrelated.py"] = """
import pytest
@pytest.mark.parametrize("value", range(1000), ids=lambda value: (_ for _ in ()).throw(AssertionError("expanded")))
def test_unrelated(value): assert True
"""
    project = make_git_project(files, INI)
    edit_file(project, "app/subject.py")

    result = project.runpytest_subprocess("--impacted", "--impacted-early-collection")

    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["*1 known unimpacted test functions not expanded*"])


def test_empty_parameter_errors_retain_standard_collection(make_git_project):
    files = dict(FILES)
    files["suite/test_unrelated.py"] = (
        "import pytest\n@pytest.mark.parametrize('value', [])\ndef test_unrelated(value): pass\n"
    )
    project = make_git_project(files, INI + "empty_parameter_set_mark = fail_at_collect\n")
    edit_file(project, "app/subject.py")

    result = project.runpytest_subprocess("--impacted", "--impacted-early-collection")

    result.assert_outcomes(errors=1)


def test_custom_function_collector_keeps_standard_collection(make_git_project):
    files = {**FILES, "conftest.py": "def pytest_pycollect_makeitem(collector, name, obj): return None\n"}
    project = make_git_project(files, INI)
    edit_file(project, "app/subject.py")

    result = project.runpytest_subprocess("--impacted", "--impacted-early-collection")

    result.assert_outcomes(passed=1, deselected=1)


def test_async_plugins_preserve_selected_async_tests(make_git_project):
    pytest.importorskip("pytest_asyncio")
    pytest.importorskip("anyio")
    files = dict(FILES)
    files["suite/test_value.py"] = "from app.subject import VALUE\nasync def test_value(): assert VALUE == 1\n"
    files["suite/test_unrelated.py"] = "async def test_unrelated(): assert False\n"
    project = make_git_project(files, INI + "asyncio_mode = auto\n")
    edit_file(project, "app/subject.py")

    result = project.runpytest_subprocess("--impacted", "--impacted-early-collection")

    result.assert_outcomes(passed=1, deselected=1)


def test_bdd_generated_functions_keep_standard_collection(make_git_project):
    pytest.importorskip("pytest_bdd")
    files = dict(FILES)
    files["suite/test_unrelated.py"] = """
from pytest_bdd import scenario, given
@scenario('example.feature', 'Example')
def test_example(): pass
@given('something')
def something(): pass
"""
    files["suite/example.feature"] = "Feature: Example\n  Scenario: Example\n    Given something\n"
    project = make_git_project(files, INI)
    edit_file(project, "app/subject.py")

    result = project.runpytest_subprocess("--impacted", "--impacted-early-collection")

    result.assert_outcomes(passed=1, deselected=1)


def test_legacy_suffix_match_keeps_functions(make_git_project):
    files = {
        **FILES,
        "conftest.py": (
            "import pytest_impacted.plugin as plugin\n"
            "plugin._analyse = lambda *args: ['prefix/suite/test_unrelated.py']\n"
        ),
    }
    project = make_git_project(files, INI)

    result = project.runpytest_subprocess("--impacted", "--impacted-early-collection")

    result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(["*1 known unimpacted test functions not expanded*"])


@pytest.mark.parametrize("args", [[], ["-n", "2"]])
def test_no_handoff_preserves_standard_filtering(make_git_project, args):
    files = {
        **FILES,
        "conftest.py": "import pytest_impacted.plugin as plugin\nplugin._handoff = lambda *args: None\n",
    }
    project = make_git_project(files, INI)
    edit_file(project, "app/subject.py")

    result = project.runpytest_subprocess("--impacted", "--impacted-early-collection", *args)

    result.assert_outcomes(passed=1, skipped=int(bool(args)), deselected=int(not args))


def test_unaffected_import_errors_are_still_reported(make_git_project):
    files = dict(FILES)
    files["suite/test_unrelated.py"] = "raise RuntimeError('broken module')\ndef test_unrelated(): pass\n"
    project = make_git_project(files, INI)
    edit_file(project, "app/subject.py")

    result = project.runpytest_subprocess("--impacted", "--impacted-early-collection")

    result.assert_outcomes(errors=1)


@pytest.mark.parametrize("placement", ["function", "class", "module", "parameter", "fixture", "autouse"])
@pytest.mark.parametrize("args", [[], ["-n", "2"]])
def test_runtime_safety_marks_survive_early_selection(make_git_project, placement, args):
    bodies = {
        "function": "@pytest.mark.impacted_always\ndef test_safety(): assert False\n",
        "class": "@pytest.mark.impacted_always\nclass TestSafety:\n    def test_safety(self): assert False\n",
        "module": "pytestmark = pytest.mark.impacted_always\ndef test_safety(): assert False\n",
        "parameter": (
            '@pytest.mark.parametrize("value", [0, pytest.param(1, marks=pytest.mark.impacted_always)])\n'
            "def test_safety(value): assert False\n"
        ),
        "fixture": (
            "@pytest.fixture(params=[0, pytest.param(1, marks=pytest.mark.impacted_always)])\n"
            "def value(request): return request.param\n"
            "def test_safety(value): assert False\n"
        ),
        "autouse": (
            "@pytest.fixture(autouse=True, params=[0, pytest.param(1, marks=pytest.mark.impacted_always)])\n"
            "def value(request): return request.param\n"
            "def test_safety(): assert False\n"
        ),
    }
    project = make_git_project({**FILES, "suite/test_safety.py": "import pytest\n" + bodies[placement]}, INI)
    edit_file(project, "app/subject.py")

    result = project.runpytest_subprocess("--impacted", "--impacted-early-collection", *args)

    result.assert_outcomes(
        passed=1, failed=1, deselected=int(placement in ("parameter", "fixture", "autouse")) if not args else 0
    )


@pytest.mark.parametrize("hook", ["generate", "modify"])
def test_custom_hooks_can_attach_safety_marks(make_git_project, hook):
    hooks = {
        "generate": (
            "def pytest_generate_tests(metafunc):\n"
            '    if "value" in metafunc.fixturenames:\n'
            '        metafunc.parametrize("value", [pytest.param(1, marks=pytest.mark.impacted_always)])\n'
        ),
        "modify": (
            "def pytest_collection_modifyitems(items):\n"
            "    for item in items:\n"
            '        if item.name == "test_safety": item.add_marker(pytest.mark.impacted_always)\n'
        ),
    }
    files = {
        **FILES,
        "conftest.py": "import pytest\n" + hooks[hook],
        "suite/test_safety.py": "def test_safety(" + ("value" if hook == "generate" else "") + "): assert False\n",
    }
    project = make_git_project(files, INI)
    edit_file(project, "app/subject.py")

    result = project.runpytest_subprocess("--impacted", "--impacted-early-collection")

    result.assert_outcomes(passed=1, failed=1, deselected=1)


def test_parameter_generator_is_consumed_only_by_pytest(make_git_project):
    files = {
        **FILES,
        "suite/test_safety.py": """
import pytest
def cases():
    yield 0
    yield pytest.param(1, marks=pytest.mark.impacted_always)
@pytest.mark.parametrize('value', cases())
def test_safety(value): assert False
""",
    }
    project = make_git_project(files, INI)
    edit_file(project, "app/subject.py")

    result = project.runpytest_subprocess("--impacted", "--impacted-early-collection")

    result.assert_outcomes(passed=1, failed=1, deselected=1)


@pytest.mark.parametrize("placement", ["module", "class"])
def test_local_generate_hook_can_mark_a_parameter(make_git_project, placement):
    hook = """
def pytest_generate_tests(metafunc):
    metafunc.parametrize('value', [pytest.param(1, marks=pytest.mark.impacted_always)])
def test_safety(value): assert False
"""
    if placement == "class":
        hook = "class TestSafety:\n" + "\n".join(
            "    "
            + line.replace("test_safety(value)", "test_safety(self, value)").replace(
                "pytest_generate_tests(metafunc)", "pytest_generate_tests(self, metafunc)"
            )
            for line in hook.splitlines()
        )
    project = make_git_project({**FILES, "suite/test_safety.py": "import pytest\n" + hook}, INI)
    edit_file(project, "app/subject.py")

    result = project.runpytest_subprocess("--impacted", "--impacted-early-collection")

    result.assert_outcomes(passed=1, failed=1)
