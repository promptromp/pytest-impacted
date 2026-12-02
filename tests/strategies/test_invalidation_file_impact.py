"""Unit-tests for the user-configurable file invalidation strategy."""

import logging
from itertools import product
from pathlib import PurePosixPath

import networkx as nx
import pytest

from pytest_impacted.strategies import (
    InvalidationFileImpactStrategy,
    matches_any_glob,
    parse_invalidation_patterns,
)


class TestMatchesAnyGlob:
    """Test the shared glob matcher used for user-supplied patterns."""

    @pytest.mark.parametrize(
        ("file_path", "glob_pattern", "expected"),
        [
            pytest.param("settings.json", "*.json", True, id="extension_glob_at_root"),
            pytest.param("config/nested/settings.json", "*.json", True, id="extension_glob_nested"),
            pytest.param("config/settings.json", "config/*.json", True, id="dir_scoped_glob"),
            pytest.param("other/settings.json", "config/*.json", False, id="dir_scoped_glob_wrong_dir"),
            pytest.param("fixtures/a/data.yaml", "fixtures/*/*.yaml", True, id="two_level_glob"),
            pytest.param("fixtures/a/b/data.yaml", "fixtures/*/*.yaml", False, id="star_spans_one_segment"),
            pytest.param("schema.graphql", "schema.graphql", True, id="bare_filename"),
            pytest.param("src/schema.graphql", "schema.graphql", True, id="bare_filename_matches_basename"),
            pytest.param("settings.json5", "*.json", False, id="no_partial_match"),
            # A "**" segment stands for any number of path segments, none included.
            pytest.param("config/a/x.yaml", "config/**/*.yaml", True, id="double_star_one_directory"),
            pytest.param("config/a/b/x.yaml", "config/**/*.yaml", True, id="double_star_recurses"),
            pytest.param("config/x.yaml", "config/**/*.yaml", True, id="double_star_no_directory"),
            pytest.param("other/a/x.yaml", "config/**/*.yaml", False, id="double_star_wrong_directory"),
            pytest.param("config/a/b/x.json", "config/**/*.yaml", False, id="double_star_wrong_name"),
            # At the end, the directory and everything in it: git reports a submodule, or a symlink
            # to a directory, by the directory's own path.
            pytest.param("docs/a/b/c.md", "docs/**", True, id="trailing_double_star_recurses"),
            pytest.param("docs/a.md", "docs/**", True, id="trailing_double_star_one_level"),
            pytest.param("vendor/lib", "vendor/lib/**", True, id="trailing_double_star_the_directory_itself"),
            pytest.param("vendor/library", "vendor/lib/**", False, id="trailing_double_star_not_a_longer_name"),
            # Right-anchored as every other glob: any directory of that name, at any depth.
            pytest.param("site/docs/a/b.md", "docs/**", True, id="double_star_right_anchored"),
            pytest.param("docs/x/y/config/z.yaml", "docs/**/config/*.yaml", True, id="double_star_then_segments"),
            pytest.param("docs/x/config/a/z.yaml", "docs/**/config/*.yaml", False, id="then_star_one_segment"),
            # Inside a segment, "**" is a plain "*" (as in .gitignore): it never spans a "/".
            pytest.param("aXYb/c", "a**b/c", True, id="double_star_in_a_segment_is_a_star"),
            pytest.param("aX/Yb/c", "a**b/c", False, id="double_star_in_a_segment_stays_in_it"),
            pytest.param("aX/Yb/c", "a**b/**", False, id="double_star_in_a_segment_beside_a_recursive_one"),
            pytest.param("a/b/x.json", "**.json", True, id="double_star_prefix_is_a_star"),
            # An absolute glob is anchored at the root too; a file outside the rootdir arrives absolute.
            pytest.param("/abs/x/y/z.json", "/abs/**/*.json", True, id="absolute_double_star_recurses"),
            pytest.param("/other/abs/z.json", "/abs/**", False, id="absolute_double_star_anchored_at_root"),
            pytest.param("abs/x/z.json", "/abs/**", False, id="absolute_glob_never_matches_a_relative_path"),
            pytest.param("q/abs/x.json", "/abs/**", False, id="absolute_glob_never_matches_a_relative_tail"),
            pytest.param("/outside/repo/data/a/b.csv", "data/**", True, id="relative_double_star_on_absolute_path"),
            pytest.param("/x/y", "*/x/**/y", False, id="the_root_is_no_directory"),
            pytest.param("Docs/a/b.md", "docs/**", False, id="double_star_glob_case_sensitive"),
        ],
    )
    def test_patterns(self, file_path, glob_pattern, expected):
        assert matches_any_glob(file_path, (glob_pattern,)) is expected

    def test_empty_patterns_never_match(self):
        assert matches_any_glob("anything.json", ()) is False

    def test_a_glob_without_a_double_star_segment_matches_as_pure_path_match(self):
        """Exactly as before, Python version quirks included: only a ``**`` segment widens."""
        for path, glob in product(SHORT_PATHS, (glob for glob in GLOBS if "**" not in glob.split("/"))):
            assert matches_any_glob(path, [glob]) is PurePosixPath(path).match(glob), (path, glob)

    def test_a_double_star_only_widens_what_a_glob_matches(self):
        """Every file a glob matched when ``**`` was a plain ``*`` it still matches: more tests, never fewer."""
        for path, glob in product(SHORT_PATHS, GLOBS):
            if PurePosixPath(path).match(glob):
                assert matches_any_glob(path, [glob]), (path, glob)

    @pytest.mark.skipif(not hasattr(PurePosixPath, "full_match"), reason="PurePath.full_match is new in Python 3.13")
    def test_a_relative_glob_matches_as_full_match_does_any_tail_of_the_path(self):
        """Python 3.13's ``full_match`` has the same ``**``; anchored at the end, a glob matches a path's tail."""
        for path, glob in product((path for path in PATHS if not path.startswith("/")), GLOBS):
            if not glob.startswith("/"):
                assert matches_any_glob(path, [glob]) is _full_match(path, f"**/{glob}"), (path, glob)

    @pytest.mark.skipif(not hasattr(PurePosixPath, "full_match"), reason="PurePath.full_match is new in Python 3.13")
    def test_a_relative_glob_matches_an_absolute_path_as_its_relative_spelling(self):
        """A file outside the rootdir arrives absolute: its root is no directory a glob can match."""
        for path, glob in product((path for path in PATHS if not path.startswith("/")), GLOBS):
            if not glob.startswith("/"):
                assert matches_any_glob(f"/{path}", [glob]) is _full_match(path, f"**/{glob}"), (path, glob)

    @pytest.mark.skipif(not hasattr(PurePosixPath, "full_match"), reason="PurePath.full_match is new in Python 3.13")
    def test_an_absolute_glob_matches_as_full_match_does(self):
        for path, glob in product((path for path in PATHS if path.startswith("/")), GLOBS):
            if glob.startswith("/"):
                assert matches_any_glob(path, [glob]) is _full_match(path, glob), (path, glob)


def _full_match(path: str, glob: str) -> bool:
    """``PurePath.full_match``, but a trailing ``**`` matches the directory itself too, where it asks for a segment."""
    stripped = glob
    while stripped.endswith("/**"):
        stripped = stripped.removesuffix("/**")
    pure = PurePosixPath(path)
    full_match = pure.full_match  # type: ignore[attr-defined]
    return full_match(glob) or (stripped != glob and stripped not in ("", "/") and full_match(stripped))


def _paths() -> list[str]:
    """Relative and absolute paths of one to four segments, hidden ones included."""
    parts = ("a", "b", ".h")
    relative = ["/".join(chosen) for depth in range(1, 5) for chosen in product(parts, repeat=depth)]
    return [*relative, *(f"/{path}" for path in relative)]


def _globs() -> list[str]:
    """Globs of one to three segments mixing names, wildcards and ``**``, relative and absolute."""
    segments = ("a", "*", "**", "?", "[ab]", ".*", "a**")
    relative = ["/".join(chosen) for depth in range(1, 4) for chosen in product(segments, repeat=depth)]
    return [*relative, *(f"/{glob}" for glob in relative)]


PATHS = _paths()
SHORT_PATHS = [path for path in PATHS if path.count("/") - path.startswith("/") < 3]
GLOBS = _globs()


@pytest.fixture
def dep_tree() -> nx.DiGraph:
    graph = nx.DiGraph()
    graph.add_nodes_from(["pkg.core", "tests.unit.test_a", "tests.unit.deep.test_b", "tests.integration.test_c"])
    return graph


class TestInvalidationFileImpactStrategy:
    def _run(self, strategy, changed_files, dep_tree):
        return strategy.find_impacted_tests(
            changed_files=changed_files,
            impacted_modules=[],
            ns_module="pkg",
            tests_package="tests",
            root_dir=None,
            dep_tree=dep_tree,
        )

    def test_no_patterns_is_a_no_op(self, dep_tree):
        strategy = InvalidationFileImpactStrategy()
        assert self._run(strategy, ["config/settings.json", "uv.lock"], dep_tree) == []

    def test_match_returns_every_test_module(self, dep_tree):
        strategy = InvalidationFileImpactStrategy(("*.json",))
        result = self._run(strategy, ["config/settings.json"], dep_tree)
        assert result == ["tests.integration.test_c", "tests.unit.deep.test_b", "tests.unit.test_a"]

    def test_no_match_returns_nothing(self, dep_tree):
        strategy = InvalidationFileImpactStrategy(("*.json",))
        assert self._run(strategy, ["config/settings.yaml", "pkg/core.py"], dep_tree) == []

    def test_any_of_several_patterns_may_match(self, dep_tree):
        strategy = InvalidationFileImpactStrategy(("*.lock", "config/*.yaml"))
        every_test = ["tests.integration.test_c", "tests.unit.deep.test_b", "tests.unit.test_a"]
        assert self._run(strategy, ["config/settings.yaml"], dep_tree) == every_test
        assert self._run(strategy, ["custom.lock"], dep_tree) == every_test

    def test_notifies_which_files_triggered(self, dep_tree, caplog):
        strategy = InvalidationFileImpactStrategy(("*.lock",))
        with caplog.at_level(logging.INFO, logger="pytest_impacted.display"):
            self._run(strategy, ["custom.lock", "pkg/core.py"], dep_tree)
        assert "custom.lock" in caplog.text
        assert "pkg/core.py" not in caplog.text
        assert "--impacted-invalidate-all" in caplog.text


class TestParseInvalidationPatterns:
    """The globs as given: stripped, with the platform's separator as git's ``/``, and none empty."""

    def test_globs_are_stripped(self):
        assert parse_invalidation_patterns([" *.json ", "config/**"]) == ("*.json", "config/**")

    def test_the_platform_separator_is_git_s(self, monkeypatch):
        """On Windows ``config\\**`` is what a user types for ``config/**``, which is how git spells the path."""
        monkeypatch.setattr("pytest_impacted.globs._SEP", "\\")

        assert parse_invalidation_patterns(["config\\**\\*.yaml"]) == ("config/**/*.yaml",)

    @pytest.mark.parametrize(
        "glob", ["", "   ", ".", "./", " . "], ids=["empty", "blank", "dot", "dot_slash", "spaced"]
    )
    def test_a_glob_that_matches_no_path_is_an_error(self, glob):
        """``PurePath.match`` refuses each with "empty pattern", which surfaced as an INTERNALERROR mid-run."""
        with pytest.raises(ValueError, match=r"impacted-invalidate-all: no path can match it \(empty pattern\)"):
            parse_invalidation_patterns(["*.json", glob])

    def test_a_glob_that_is_no_string_is_read_as_one(self):
        """A TOML list may hold any value: read as the ``impacted-tests`` CLI reads it, not an ``AttributeError``."""
        assert parse_invalidation_patterns([1, "*.json"]) == ("1", "*.json")

    def test_a_lone_string_is_one_glob(self):
        assert parse_invalidation_patterns("Makefile") == ("Makefile",)

    def test_the_error_names_where_the_glob_came_from(self):
        with pytest.raises(ValueError, match=r"in impacted_invalidate_all in pyproject\.toml"):
            parse_invalidation_patterns(["."], "impacted_invalidate_all in pyproject.toml")

    def test_the_strategy_reads_its_globs_so(self, monkeypatch):
        monkeypatch.setattr("pytest_impacted.globs._SEP", "\\")

        assert InvalidationFileImpactStrategy(["config\\x.json"]).patterns == ("config/x.json",)


@pytest.mark.parametrize("pattern", ["*.json", "*.md", "*.lock", "config/**"])
def test_project_scope_ignores_sibling_resources(tmp_path, dep_tree, pattern):
    strategy = InvalidationFileImpactStrategy([pattern], scope="project")
    outside = tmp_path.parent / "client/config/data.json"

    assert (
        strategy.find_impacted_tests(
            [str(outside), str(tmp_path.parent / "client/README.md"), "../client/uv.lock"],
            [],
            "pkg",
            root_dir=tmp_path,
            dep_tree=dep_tree,
        )
        == []
    )


@pytest.mark.parametrize("relative", ["config/data.json", "prompts/system.md", "features/a.feature", "schema.sql"])
def test_project_scope_keeps_own_resources(tmp_path, dep_tree, relative):
    strategy = InvalidationFileImpactStrategy(["*.json", "*.md", "*.feature", "*.sql"], scope="project")

    for path in (relative, str(tmp_path / relative)):
        assert len(strategy.find_impacted_tests([path], [], "pkg", root_dir=tmp_path, dep_tree=dep_tree)) == 3


@pytest.mark.parametrize("absolute_pattern", [False, True])
def test_project_scope_allows_explicit_external_resources(tmp_path, dep_tree, absolute_pattern):
    pattern = str(tmp_path.parent / "shared/**/*.json") if absolute_pattern else "../shared/**/*.json"
    strategy = InvalidationFileImpactStrategy([pattern], scope="project")

    assert (
        len(
            strategy.find_impacted_tests(
                [str(tmp_path.parent / "shared/deep/data.json")],
                [],
                "pkg",
                root_dir=tmp_path,
                dep_tree=dep_tree,
            )
        )
        == 3
    )
    assert (
        strategy.find_impacted_tests(
            [str(tmp_path.parent / "client/deep/data.json")],
            [],
            "pkg",
            root_dir=tmp_path,
            dep_tree=dep_tree,
        )
        == []
    )


def test_repository_scope_keeps_external_basename_matching(tmp_path, dep_tree):
    strategy = InvalidationFileImpactStrategy(["*.md"])

    assert (
        len(
            strategy.find_impacted_tests(
                [str(tmp_path.parent / "client/README.md")],
                [],
                "pkg",
                root_dir=tmp_path,
                dep_tree=dep_tree,
            )
        )
        == 3
    )


def test_project_scope_keeps_a_resource_above_the_project(tmp_path, dep_tree):
    """A file in a directory above the project is as much the project's as a dependency file there."""
    (backend := tmp_path / "backend").mkdir()
    strategy = InvalidationFileImpactStrategy(["*.json"], scope="project")

    changed = [str(tmp_path / "settings.json")]
    assert len(strategy.find_impacted_tests(changed, [], "pkg", root_dir=backend, dep_tree=dep_tree)) == 3


@pytest.mark.parametrize("scope", ["repository", "project"])
@pytest.mark.parametrize("from_the_root", [True, False])
def test_a_glob_naming_a_path_from_the_rootdir_matches_in_either_scope(tmp_path, dep_tree, scope, from_the_root):
    """``../shared/**`` and an absolute glob are paths from the rootdir, whichever scope reads them."""
    (backend := tmp_path / "backend").mkdir()
    glob = "../shared/**/*.json" if from_the_root else str(tmp_path / "shared/**/*.json")
    strategy = InvalidationFileImpactStrategy([glob], scope=scope)

    changed = [str(tmp_path / "shared/deep/data.json")]
    assert len(strategy.find_impacted_tests(changed, [], "pkg", root_dir=backend, dep_tree=dep_tree)) == 3
