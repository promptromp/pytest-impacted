"""Which collected items an impacted test file selects.

pytest gives every item two files: ``item.path``, the file it was collected from, and
``item.location``, the file its test function is defined in. They differ for an
inherited test (the base class's module) and a pytest-bdd scenario (inside the
``pytest_bdd`` package). Either being impacted must select the item: matching only
the location skipped every pytest-bdd scenario, and matching only the path skipped
inherited tests whose base changed without a graph edge to the child.
"""

import os
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from pytest_impacted import api, traversal
from pytest_impacted.plugin import _impacted_items

from .git_helpers import INI, assert_selected, edit_file, run


# --- end to end ------------------------------------------------------------------

# Not "tests": pytester runs in-process and shares sys.modules with this repo's own package.
PACKAGED = {
    "app/__init__.py": "",
    "app/calc.py": "def add(a, b):\n    return a + b\n",
    "suite/checks.py": """\
        from app.calc import add


        class Checks:
            def test_add(self):
                assert add(1, 1) == 2
        """,
    "suite/test_child.py": "from suite.checks import Checks\n\n\nclass TestChild(Checks):\n    pass\n",
    "suite/test_other.py": "def test_other():\n    assert True\n",
}

# A rootless tests dir (no __init__.py): `from checks import Checks` resolves through
# sys.path at run time, so the import graph has no edge from the child to its base.
ROOTLESS = {
    "app/__init__.py": "",
    "app/calc.py": "def add(a, b):\n    return a + b\n",
    "suite/tests/checks.py": "class Checks:\n    def test_base(self):\n        assert True\n",
    "suite/tests/test_child.py": "from checks import Checks\n\n\nclass TestChild(Checks):\n    pass\n",
    "suite/tests/test_other.py": "def test_other():\n    assert True\n",
}


@pytest.mark.parametrize(
    ("files", "edited", "runs"),
    [
        pytest.param(
            PACKAGED,
            "suite/test_child.py",
            "*test_child.py::TestChild::test_add PASSED*",
            id="inherited_test_collected_from_the_edited_file",
        ),
        pytest.param(
            PACKAGED,
            "suite/test_other.py",
            "*test_other.py::test_other PASSED*",
            id="control_an_unrelated_edit",
        ),
        pytest.param(
            ROOTLESS,
            "suite/tests/checks.py",
            "*test_child.py::TestChild::test_base PASSED*",
            id="inherited_test_whose_base_changed_without_a_graph_edge",
        ),
    ],
)
def test_one_test_runs_and_the_other_is_skipped(make_git_project, files, edited, runs):
    project = make_git_project(files, INI)
    edit_file(project, edited)

    result = run(project)

    result.assert_outcomes(passed=1, deselected=1)
    result.stdout.fnmatch_lines([runs])


def test_items_from_non_python_files_always_run(make_git_project):
    """A ``--doctest-glob`` text file cannot be judged by import analysis: it runs, never silently deselected."""
    project = make_git_project({**PACKAGED, "suite/guide.txt": ">>> 1 + 1\n2\n"}, INI)
    edit_file(project, "suite/test_other.py")

    result = run(project, "--doctest-glob=*.txt")

    result.stdout.fnmatch_lines(["*guide.txt::guide.txt PASSED*"])
    result.assert_outcomes(passed=2, deselected=1)


# --- the selection rule ------------------------------------------------------------


@pytest.fixture
def root(tmp_path):
    for rel in ("tests/test_a.py", "tests/base.py", "tests/test_b.py", "notes/guide.txt"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).touch()
    return tmp_path


@dataclass(eq=False)  # identity equality and hashing, like pytest's own nodes
class FakeItem:
    """Just the two attributes the rule reads: ``path`` (absolute) and ``location`` (root-relative)."""

    path: Path
    location: tuple[str, int, str]


def fake_item(root: Path, path: str, location: str) -> FakeItem:
    return FakeItem(path=root / path, location=(location, 1, "test_x"))


@pytest.mark.parametrize(
    ("path", "location", "impacted", "selected"),
    [
        pytest.param("tests/test_a.py", "tests/test_a.py", ["tests/test_a.py"], True, id="plain_test_impacted"),
        pytest.param("tests/test_b.py", "tests/test_b.py", ["tests/test_a.py"], False, id="plain_test_elsewhere"),
        pytest.param("tests/test_a.py", "tests/base.py", ["tests/test_a.py"], True, id="collected_from_impacted"),
        pytest.param("tests/test_a.py", "tests/base.py", ["tests/base.py"], True, id="defined_in_impacted"),
        pytest.param("tests/test_a.py", "tests/base.py", ["tests/test_b.py"], False, id="neither_impacted"),
        pytest.param("notes/guide.txt", "notes/guide.txt", [], True, id="non_python_file_always_runs"),
    ],
)
def test_impacted_items(root, path, location, impacted, selected):
    item = fake_item(root, path, location)

    assert (item in _impacted_items([item], [str(root / f) for f in impacted], root)) is selected


def test_relative_impacted_entries_are_anchored_at_the_root_not_the_cwd(root, monkeypatch):
    """Running pytest from a subdirectory must not change what a relative entry names."""
    monkeypatch.chdir(root / "tests")
    item = fake_item(root, "tests/test_a.py", "tests/test_a.py")

    assert item in _impacted_items([item], ["tests/test_a.py"], root)


@pytest.mark.parametrize("impacted", ["/elsewhere/checkout/tests/test_a.py", r"C:\elsewhere\checkout\tests\test_a.py"])
def test_a_location_matched_by_suffix_is_still_selected(root, impacted):
    """Anything 0.31.0's suffix match selected stays selected, e.g. a location
    outside a symlinked rootdir, which resolves to a different physical file;
    spelled with either separator."""
    item = fake_item(root, "tests/test_b.py", "tests/test_a.py")

    assert item in _impacted_items([item], [impacted], root)


def test_a_narrow_run_reads_each_impacted_path_and_location_once(root, monkeypatch):
    """Items matching nothing, most of a narrow run, cost one lookup each: matching every
    item against every impacted file made such a run seconds slower."""
    read = []
    normalized = api._normalized_match_path

    def recording(path):
        read.append(path)
        return normalized(path)

    monkeypatch.setattr(api, "_normalized_match_path", recording)
    impacted = [f"tests/test_{index}.py" for index in range(1000)]
    items = [fake_item(root, "tests/test_b.py", location) for location in ("tests/base.py", "tests/test_b.py") * 50]

    assert _impacted_items(items, impacted, root) == set()
    assert sorted(read) == sorted([*impacted, "tests/base.py", "tests/test_b.py"])


def test_distinct_items_in_the_same_file_are_judged_independently(root):
    """Real pytest items are distinct objects even in one file; each must be decided."""
    items = [fake_item(root, "tests/test_a.py", "tests/test_a.py") for _ in range(3)]

    assert _impacted_items(items, [str(root / "tests/test_a.py")], root) == set(items)


@pytest.fixture
def resolutions(monkeypatch):
    """Record actual canonicalization work without replacing filesystem semantics."""
    calls = []
    real_path = traversal.real_path

    def recording(path):
        calls.append(path)
        return real_path(path)

    monkeypatch.setattr(traversal, "real_path", recording)
    return calls


@pytest.mark.parametrize("match", ["path", "location"])
def test_exact_matches_resolve_no_paths_even_with_many_impacted_files(root, resolutions, match):
    """A narrow invocation should not canonicalize the whole project's impacted files."""
    impacted = [f"tests/test_{index}.py" for index in range(1000)]
    items = [
        fake_item(root, "tests/test_0.py", "../pytest_bdd/scenario.py")
        if match == "path"
        else fake_item(root, "tests/child.py", "tests/test_0.py")
        for _ in range(100)
    ]

    selected = _impacted_items(items, impacted, root)

    assert selected == set(items)
    assert resolutions == []


@pytest.mark.skipif(sys.platform == "win32", reason="needs symlinks")
@pytest.mark.parametrize("match", ["path", "location"])
@pytest.mark.parametrize("impacted_alias", [False, True])
def test_symlink_spellings_select_the_same_file(root, match, impacted_alias):
    """A lexical miss cannot reject either spelling of an impacted file."""
    (root / "alias").symlink_to(root / "tests", target_is_directory=True)
    impacted = "alias/test_a.py" if impacted_alias else "tests/test_a.py"
    collected = "tests/test_a.py" if impacted_alias else "alias/test_a.py"
    item = fake_item(
        root, collected if match == "path" else "tests/test_b.py", collected if match == "location" else "tests/base.py"
    )

    assert _impacted_items([item], [impacted], root) == {item}


@pytest.mark.skipif(sys.platform == "win32", reason="needs symlinks")
def test_canonical_targets_and_repeated_item_paths_are_resolved_once(root, resolutions):
    """Each impacted file and each item's path is resolved once, however many items share it."""
    (root / "alias").symlink_to(root / "tests", target_is_directory=True)
    items = [fake_item(root, "alias/test_a.py", "tests/base.py") for _ in range(50)]
    items += [fake_item(root, "tests/test_b.py", "tests/base.py") for _ in range(50)]
    impacted = ["tests/test_a.py"]

    selected = _impacted_items(items, impacted, root)

    assert selected == set(items[:50])
    assert sorted(resolutions) == sorted(
        root / name for name in ["tests/test_a.py", "alias/test_a.py", "tests/test_b.py", "tests/base.py"]
    )


@pytest.mark.skipif(sys.platform == "win32", reason="needs symlinks")
@pytest.mark.parametrize("selected", [False, True])
def test_parent_components_follow_the_symlink_before_going_up(root, selected):
    """Collapsing '..' lexically can select a different physical file."""
    (root / "nested" / "child").mkdir(parents=True)
    (root / "alias").symlink_to(root / "nested" / "child", target_is_directory=True)
    (root / "nested" / "test_a.py").touch()
    (root / "test_a.py").touch()
    item = fake_item(root, "nested/test_a.py" if selected else "test_a.py", "tests/base.py")

    assert (item in _impacted_items([item], ["alias/../test_a.py"], root)) is selected


@pytest.mark.skipif(sys.platform == "win32", reason="needs symlinks")
def test_a_symlinked_root_and_parent_component_resolve_canonically(root):
    """The rootdir is a symlink one level deeper than its target, so collapsing '..' as spelled would name
    ``deep/tests/test_a.py``; through the symlink it is ``tests/test_a.py``."""
    (root / "nested").mkdir()
    (root / "deep").mkdir()
    alias = root / "deep" / "root_alias"
    alias.symlink_to(root / "nested", target_is_directory=True)
    item = fake_item(root, "tests/test_a.py", "tests/base.py")

    assert _impacted_items([item], ["../tests/test_a.py"], alias) == {item}


def test_non_python_items_run_even_when_nothing_is_impacted(make_git_project):
    """The "nothing impacted" path must not skip what import analysis cannot judge."""
    project = make_git_project({**PACKAGED, "suite/guide.txt": ">>> 1 + 1\n2\n", "README.md": "x\n"}, INI)
    edit_file(project, "README.md")

    result = run(project, "--doctest-glob=*.txt")

    result.stdout.fnmatch_lines(["*guide.txt::guide.txt PASSED*"])
    result.assert_outcomes(passed=1, deselected=2)


def test_doctests_in_a_changed_source_module_run(make_git_project):
    """``--doctest-modules`` collects from source modules, which are never impacted *test* files."""
    source = 'def add(a, b):\n    """\n    >>> add(1, 1)\n    2\n    """\n    return a + b\n'
    project = make_git_project({**PACKAGED, "app/calc.py": source}, INI)
    edit_file(project, "app/calc.py")

    result = run(project, "--doctest-modules", "app", "suite")

    result.stdout.fnmatch_lines(["*app/calc.py::app.calc.add PASSED*"])


# --- tests outside the analysed directories -----------------------------------------

UNJUDGED = "pytest-impacted: 1 test that no analysis judges ran*"
TWO_TEST_DIRS = {
    "app/__init__.py": "",
    "app/a.py": "def a():\n    return 1\n",
    "app/b.py": "def b():\n    return 2\n",
    "suite/test_a.py": "from app.a import a\n\ndef test_a():\n    assert a() == 1\n",
    "suite/test_b.py": "from app.b import b\n\ndef test_b():\n    assert b() == 2\n",
    "integration/test_flow.py": "from app.a import a\n\ndef test_flow():\n    assert a() == 1\n",
}


@pytest.mark.parametrize(
    ("ini", "edited", "passed", "deselected"),
    [
        pytest.param(INI, "app/b.py", ["test_b.py", "test_flow.py"], ["test_a.py"], id="a second tests dir"),
        pytest.param(INI, "uv.lock", ["test_a.py", "test_b.py", "test_flow.py"], [], id="every test, all of them"),
        pytest.param(
            "[pytest]\npythonpath = .\nimpacted_module = app\n",
            "app/b.py",
            ["test_a.py", "test_b.py", "test_flow.py"],
            [],
            id="no tests dir at all",
        ),
    ],
)
@pytest.mark.parametrize("xdist", [[], ["-n", "2"]], ids=["", "xdist"])
def test_a_test_no_analysis_judges_runs_and_is_counted(make_git_project, ini, edited, passed, deselected, xdist):
    """Outside --impacted-module and --impacted-tests-dir a test file is no graph node: deselected on every run
    before, even when a change impacted "every test". It runs, as doctests do, and the summary says why."""
    project = make_git_project({**TWO_TEST_DIRS, "uv.lock": ""}, ini)
    edit_file(project, edited)

    result = run(project, *xdist)

    if xdist:  # whose summary leaves the deselected out
        result.assert_outcomes(passed=len(passed))
    else:
        assert_selected(result, passed=passed, deselected=deselected)
    unjudged = 1 if "impacted_tests_dir" in ini else 3
    expected = "test" if unjudged == 1 else "tests"
    result.stdout.fnmatch_lines([f"pytest-impacted: {unjudged} {expected} that no analysis judges ran*"])


def test_the_count_is_of_the_unjudged_tests_that_ran(make_git_project):
    """Counted after -k and -m: one -k leaves out is no test that ran."""
    project = make_git_project({**TWO_TEST_DIRS, "integration/test_other.py": "def test_other():\n    pass\n"}, INI)
    edit_file(project, "app/a.py")

    result = run(project, "-k", "flow or test_a")

    assert_selected(result, passed=["test_a.py", "test_flow.py"], deselected=["test_b.py", "test_other.py"])
    result.stdout.fnmatch_lines([UNJUDGED])


@pytest.mark.skipif(not hasattr(os, "symlink") or sys.platform == "win32", reason="needs symlinks")
def test_a_test_reached_through_a_symlink_inside_the_package_is_judged(make_git_project):
    """The walk follows the link, so the test is judged; resolved, its path lies outside the package."""
    project = make_git_project(
        {
            "app/__init__.py": "",
            "app/a.py": "def a():\n    return 1\n",
            "common/shared/__init__.py": "",
            "common/shared/test_shared.py": "def test_shared():\n    pass\n",
        },
        "[pytest]\npythonpath = .\nimpacted_module = app\n",
    )
    os.symlink(project.path / "common" / "shared", project.path / "app" / "shared", target_is_directory=True)
    edit_file(project, "app/a.py")

    result = run(project, "app")

    assert "no analysis judges" not in result.stdout.str()


@pytest.mark.skipif(sys.platform == "win32", reason="needs symlinks")
def test_a_test_reached_through_a_link_out_of_the_project_runs(make_git_project, tmp_path):
    """pytest collects through it, no walk follows a link out of the project: no analysis judges it, so it runs."""
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "test_far.py").write_text("def test_far():\n    pass\n")
    project = make_git_project(TWO_TEST_DIRS, INI)
    os.symlink(outside, project.path / "suite" / "far", target_is_directory=True)
    edit_file(project, "app/b.py")

    result = run(project, "suite")

    result.assert_outcomes(passed=2, deselected=1)
    result.stdout.fnmatch_lines(["*test_far.py::test_far PASSED*", UNJUDGED])


@pytest.mark.parametrize(
    ("module", "tests_dir", "files"),
    [
        ("./app", "suite", TWO_TEST_DIRS),
        ("app", "suite.unit", {name.replace("suite/", "suite/unit/"): code for name, code in TWO_TEST_DIRS.items()}),
    ],
    ids=["a module path", "a dotted tests dir"],
)
def test_the_spellings_the_settings_accept_judge_the_tests_they_name(make_git_project, module, tests_dir, files):
    """``./app`` and ``suite.unit`` name what ``app`` and ``suite/unit`` do: their tests are judged, never unjudged."""
    files = {name: source for name, source in files.items() if not name.startswith("integration/")}
    project = make_git_project(files, "[pytest]\npythonpath = .\n")
    edit_file(project, "app/b.py")

    result = run(project, f"--impacted-module={module}", f"--impacted-tests-dir={tests_dir}")

    result.assert_outcomes(passed=1, deselected=1)
    assert "no analysis judges" not in result.stdout.str()


@pytest.mark.parametrize("workers", [[], ["-n", "2"]], ids=["serial", "xdist"])
def test_a_test_a_python_files_pattern_collects_runs_unjudged(make_git_project, workers):
    """``check_db.py`` is a module of the tests dir, not a test module by name: no analysis selects or leaves it out.
    It was deselected on every run; it runs, and the summary says why (under xdist too: the controller hands the
    workers the test files the walks name)."""
    if workers:
        pytest.importorskip("xdist")
    files = {**TWO_TEST_DIRS, "suite/check_db.py": "def test_db():\n    assert True\n"}
    files = {name: code for name, code in files.items() if not name.startswith("integration/")}
    project = make_git_project(files, INI + "python_files = test_*.py check_*.py\n")
    edit_file(project, "app/b.py")

    result = run(project, *workers)

    result.assert_outcomes(passed=2, deselected=0 if workers else 1)  # xdist's summary leaves deselection out
    result.stdout.fnmatch_lines_random(
        ["*test_b.py::test_b*", "*check_db.py::test_db*", "pytest-impacted: 1 test not impacted*", UNJUDGED]
    )
    result.stdout.no_fnmatch_line("*test_a.py::test_a*")


@pytest.mark.parametrize("workers", [[], ["-n", "2"]], ids=["serial", "xdist"])
def test_both_kinds_of_unjudged_test_are_one_count(make_git_project, workers):
    """A test outside the analysed directories and one no walk names as a test module: one line, their sum (each
    pytest-xdist worker reports one count)."""
    if workers:
        pytest.importorskip("xdist")
    files = {**TWO_TEST_DIRS, "suite/check_db.py": "def test_db():\n    assert True\n"}
    project = make_git_project(files, INI + "python_files = test_*.py check_*.py\n")
    edit_file(project, "app/b.py")

    result = run(project, "suite", "integration", *workers)

    result.assert_outcomes(passed=3, deselected=0 if workers else 1)
    result.stdout.fnmatch_lines(["pytest-impacted: 2 tests that no analysis judges ran*"])
    assert result.stdout.str().count("no analysis judges") == 1


def test_a_test_in_a_directory_no_walk_enters_runs_unjudged(make_git_project):
    """``app/my-dir`` is no identifier, so no walk names what is in it; pytest collects it all the same."""
    files = {
        "app/__init__.py": "",
        "app/a.py": "def a():\n    return 1\n",
        "app/my-dir/test_x.py": "def test_x():\n    assert True\n",
        "app/tests/__init__.py": "",
        "app/tests/test_a.py": "from app.a import a\n\ndef test_a():\n    assert a() == 1\n",
        "README.md": "# app\n",
    }
    project = make_git_project(files, "[pytest]\npythonpath = .\nimpacted_module = app\n")
    edit_file(project, "README.md")

    result = run(project)

    result.assert_outcomes(passed=1, deselected=1)
    result.stdout.fnmatch_lines(["*my-dir/test_x.py::test_x PASSED*", UNJUDGED])


@pytest.mark.skipif(sys.platform == "win32", reason="needs symlinks")
def test_a_package_symlinked_from_outside_the_rootdir_leaves_the_known_tests_inside(make_git_project, tmp_path):
    """Its test files resolve outside the rootdir: left out of the known ones (they run as outside the analysed
    directories), never a path the rest are compared with (an INTERNALERROR)."""
    outside = tmp_path / "libs" / "shared"
    (outside / "tests").mkdir(parents=True)
    (outside / "__init__.py").write_text("")
    (outside / "tests" / "__init__.py").write_text("")
    (outside / "tests" / "test_s.py").write_text("def test_s():\n    assert True\n")
    files = {name: code for name, code in TWO_TEST_DIRS.items() if not name.startswith("integration/")}
    project = make_git_project(files, INI)
    os.symlink(outside, project.path / "app" / "shared", target_is_directory=True)
    edit_file(project, "app/b.py")

    result = run(project, "suite", "app/shared")

    assert result.ret == 0, result.stdout.str()
    result.stdout.fnmatch_lines_random(["*test_b.py::test_b PASSED*", "*test_s.py::test_s PASSED*"])
