"""Safety tests can retain execution without listing every dependency."""

import pytest

from .git_helpers import INI, run


@pytest.mark.parametrize("placement", ["function", "class", "module"])
@pytest.mark.parametrize("mode", ["deselect", "skip"])
def test_marked_failures_survive_empty_selection(make_git_project, placement, mode):
    bodies = {
        "function": (
            "@pytest.mark.impacted_always\n"
            "@pytest.mark.parametrize('value', [1, 2])\n"
            "def test_safety(value):\n    assert False\n"
        ),
        "class": (
            "@pytest.mark.impacted_always\nclass TestSafety:\n"
            "    @pytest.mark.parametrize('value', [1, 2])\n"
            "    def test_safety(self, value):\n        assert False\n"
        ),
        "module": (
            "pytestmark = pytest.mark.impacted_always\n"
            "@pytest.mark.parametrize('value', [1, 2])\n"
            "def test_safety(value):\n    assert False\n"
        ),
    }
    project = make_git_project(
        {
            "app/__init__.py": "",
            "suite/test_safety.py": "import pytest\n" + bodies[placement],
            "suite/test_unrelated.py": "def test_unrelated():\n    assert True\n",
        },
        INI,
    )

    result = run(project, "--strict-markers", f"--impacted-unimpacted={mode}")

    result.assert_outcomes(failed=2, **{"deselected" if mode == "deselect" else "skipped": 1})


@pytest.mark.parametrize(
    "arguments, expected",
    [
        (("-m", "impacted_always"), {"failed": 1, "deselected": 1}),
        (("-m", "not impacted_always"), {"deselected": 2}),
        (("-k", "unrelated"), {"deselected": 2}),
        (("-n", "2"), {"failed": 1}),
    ],
)
def test_explicit_filters_and_xdist_remain_supported(make_git_project, arguments, expected):
    project = make_git_project(
        {
            "app/__init__.py": "",
            "suite/test_safety.py": (
                "import pytest\n@pytest.mark.impacted_always\ndef test_safety():\n    assert False\n"
            ),
            "suite/test_unrelated.py": "def test_unrelated():\n    assert True\n",
        },
        INI,
    )

    result = run(project, *arguments)

    result.assert_outcomes(**expected)


def test_a_marked_parameter_runs_without_the_others(make_git_project):
    project = make_git_project(
        {
            "app/__init__.py": "",
            "suite/test_cases.py": (
                "import pytest\n"
                "@pytest.mark.parametrize('value', [1, pytest.param(2, marks=pytest.mark.impacted_always)])\n"
                "def test_case(value):\n    assert False\n"
            ),
        },
        INI,
    )

    result = run(project, "--strict-markers")

    result.assert_outcomes(failed=1, deselected=1)
    result.stdout.fnmatch_lines(["*test_case?2? FAILED*"])


def test_a_run_without_impacted_knows_the_marker(make_git_project):
    """A run without ``--impacted`` must accept the marker under ``--strict-markers`` too.

    In a subprocess: pytest keeps the marker names it has seen for the whole process, so in-process another run's
    registration would hide a missing one.
    """
    project = make_git_project(
        {
            "app/__init__.py": "",
            "suite/test_safety.py": "import pytest\n@pytest.mark.impacted_always\ndef test_safety():\n    pass\n",
        },
        INI,
    )

    result = project.runpytest_subprocess("-p", "no:cacheprovider", "--strict-markers")

    result.assert_outcomes(passed=1)
