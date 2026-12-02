"""Impact analysis strategies."""

from __future__ import annotations
import logging
import os
from abc import ABC, abstractmethod
from collections.abc import Iterable, Sequence
from copy import deepcopy
from functools import cache, lru_cache
from pathlib import Path, PurePosixPath
from typing import Any, ClassVar

import networkx as nx

from pytest_impacted.display import describe, notify, warn
from pytest_impacted.extensions import ConfigOption, StrategyProtocol

# Every public name of globs.py, used here or not: they lived here, and extensions import them from this path.
from pytest_impacted.globs import (  # noqa: F401
    DEFAULT_DEPENDENCY_FILE_PATTERNS,
    DEFAULT_DEPENDENCY_GLOB_PATTERNS,
    glob_refusal,
    has_dependency_file_changes,
    matches_any_glob,
    matches_dependency_file,
    normalise_glob,
    parse_invalidation_patterns,
)
from pytest_impacted.graph import (
    build_dep_tree,
    is_test_node,
    nodes_named,
    nodes_under,
    reached_from,
    resolve_impacted_tests,
)
from pytest_impacted.graph_keys import Graph, Node, may_hold_reach_only_edges, only_reaches
from pytest_impacted.modes import InvalidationScope
from pytest_impacted.parsing import is_conftest_module, normalize_path
from pytest_impacted.traversal import (
    canonical_root,
    clear_discovery_cache,
    discover_application_files,
    pythonpath_roots,
    real_path,
)


logger = logging.getLogger(__name__)


@lru_cache(maxsize=8)
def _cached_build_dep_tree(
    ns_module: str,
    tests_package: str | None,
    root: Path,
    pythonpath: tuple[str, ...] = (),
    ignore_type_checking_imports: bool = False,
    backend: str = "auto",
    package_imports: bool = False,
) -> nx.DiGraph:
    """Cached graph construction, keyed on the canonical *root*, the resolved *pythonpath* and the options.

    Note:
        A run's graph, for its strategies and extensions: ``get_impacted_tests`` clears the cache as it starts,
        so a later run in the process (``pytest.main`` again, pytester) never sees the files as an earlier one
        found them. maxsize=8 bounds what calls with other options keep within a run.
    """
    return build_dep_tree(
        ns_module,
        tests_package=tests_package,
        root_dir=root,
        pythonpath=pythonpath,
        ignore_type_checking_imports=ignore_type_checking_imports,
        backend=backend,
        package_imports=package_imports,
    )


def cached_build_dep_tree(
    ns_module: str,
    tests_package: str | None = None,
    root_dir: str | Path | None = None,
    pythonpath: str | Path | Iterable[str | Path] = (),
    ignore_type_checking_imports: bool = False,
    backend: str | None = "auto",
    package_imports: bool = False,
) -> nx.DiGraph:
    """Cached version of build_dep_tree to avoid redundant graph construction.

    Args:
        ns_module: The namespace module being analyzed
        tests_package: Optional tests package name
        root_dir: Project root the package paths are relative to; defaults to
            the current directory.
        pythonpath: pytest's ``pythonpath`` entries, absolute or relative to the root:
            each inside it or above it is an import root (see :func:`~pytest_impacted.graph.build_dep_tree`).
        ignore_type_checking_imports: Leave out the type-only imports (see :mod:`pytest_impacted.type_only`).
        backend: Which parser reads the imports (see :mod:`pytest_impacted.backends`): ``auto`` or ``python``.

    Returns:
        NetworkX dependency graph. Do not mutate it — it is shared by every
        caller until the next run clears the cache; callers take a :func:`run_copy`.

    Note:
        The root is canonicalized *before* the cache lookup, so the default
        never collapses two projects onto one entry the way a bare ``None``
        key would.
    """
    root = canonical_root(root_dir)
    # Resolved before the lookup, as the root is, and only those the graph may read (inside the root or
    # above it, once each): two spellings of one entry, or one elsewhere, change nothing, so they share one.
    entries = tuple(str(entry) for entry in pythonpath_roots(pythonpath, root))
    return _cached_build_dep_tree(
        ns_module,
        tests_package,
        root,
        entries,
        bool(ignore_type_checking_imports),
        backend or "auto",
        bool(package_imports),
    )


def run_copy(dep_tree: nx.DiGraph) -> nx.DiGraph:
    """A copy of *dep_tree* that a run may mutate without touching the cached graph.

    ``DiGraph.copy()`` copies nodes, edges and their attribute dicts, but shares
    graph-level values such as ``graph["aliases"]``, so those are copied too, and a
    graph built without aliases gets an empty dict. Node and edge attribute *values*
    are still shared: keep them immutable (strings, booleans).
    """
    copy = dep_tree.copy()
    copy.graph = deepcopy(dep_tree.graph)
    copy.graph.setdefault(Graph.ALIASES, {})
    return copy


def clear_dep_tree_cache() -> None:
    """Clear the dependency tree cache.

    This is useful for testing or when you want to ensure fresh analysis
    after code changes during development. Also clears discovery caches
    since stale submodule data would produce stale dependency trees.
    """
    _cached_build_dep_tree.cache_clear()
    clear_discovery_cache()


def _loaded_config_file(session: Any) -> Path | None:
    """The config file this pytest run loaded (``config.inipath``), or ``None``.

    ``None`` too when pytest found no config file, or when there is no pytest
    session at all (the standalone CLI).
    """
    inipath = getattr(getattr(session, "config", None), "inipath", None)
    return real_path(inipath) if isinstance(inipath, str | os.PathLike) else None


def _resolve_changed_file(changed_file: str, root_dir: Path | None) -> Path | None:
    """Absolute, resolved path of a changed file; ``None`` if it is relative and there is no root."""
    path = Path(changed_file)
    if not path.is_absolute():
        if root_dir is None:
            return None
        path = Path(root_dir) / path
    return real_path(path)  # git reports an untracked symlink loop like any file, conftest.py included


def _resolve_changed_file_dir(changed_file: str, root_dir: Path) -> Path | None:
    """Return the absolute directory containing *changed_file*, or None if unresolvable."""
    path = _resolve_changed_file(changed_file, root_dir)
    return path.parent if path is not None else None


def _test_module_path(test_module: str, root_dir: Path) -> Path | None:
    """Locate the source file for a dotted module name under *root_dir* (fallback for nodes without a ``path``)."""
    module_path = "/".join(test_module.split("."))
    root_path = normalize_path(root_dir)
    for candidate in (root_path / (module_path + ".py"), root_path / module_path / "__init__.py"):
        # os.path, not Path.exists(): a file in an unsearchable directory is missing, rather than raising.
        if os.path.isfile(candidate):
            return candidate
    return None


def _module_path(module: str, dep_tree: nx.DiGraph, root_dir: Path) -> Path | None:
    """The source file of graph node *module*.

    Prefers the ``path`` recorded by :func:`~pytest_impacted.graph.build_dep_tree`,
    which is right for src-layout too. A node an extension added may lack it, or carry a
    ``path`` that is no path: then it is placed by its dotted name — unless the node is not a
    string (any hashable), which places nothing.
    """
    path = dep_tree.nodes[module].get(Node.PATH)
    if path and isinstance(path, str | os.PathLike):
        return Path(path)
    return _test_module_path(module, root_dir) if isinstance(module, str) else None


def find_test_modules_under(directory: Path, dep_tree: nx.DiGraph, *, root_dir: Path) -> list[str]:
    """Return the sorted test modules whose files live in *directory* or any subdirectory.

    This is the "same directory and below" impact rule used for every conftest that
    was edited or imports changed test code (:class:`PytestImpactStrategy`) and, when
    opted in, every conftest that imports changed application code too
    (:class:`ConftestImportImpactStrategy`).
    """
    return _test_modules_under({directory}, dep_tree, root_dir)


def _test_modules_under(directories: set[Path], dep_tree: nx.DiGraph, root_dir: Path) -> list[str]:
    """The sorted test modules in any of *directories* or below, each test module's file resolved once."""
    if not directories:  # most runs: no scan of every test module's file
        return []
    paths = {
        node: os.path.realpath(path)
        for node in dep_tree.nodes
        if is_test_node(dep_tree, node) and (path := _module_path(node, dep_tree, root_dir)) is not None
    }
    return sorted(nodes_under({real_path(directory) for directory in directories}, paths))


def _conftest_dirs(nodes: Iterable[str], dep_tree: nx.DiGraph, root_dir: Path) -> set[Path]:
    """Directories of the conftests among *nodes*."""
    return {
        path.parent
        for node in nodes
        # The name is a cheap pre-filter; the file name decides, as for changed
        # files, so a package named ``conftest`` is not one.
        if isinstance(node, str) and is_conftest_module(node)
        if (path := _module_path(node, dep_tree, root_dir)) is not None and path.name == "conftest.py"
    }


def _changed_conftest_dirs(changed_files: list[str], root_dir: Path) -> set[Path]:
    """Directories of the changed files named exactly ``conftest.py`` (the only name pytest loads)."""
    return {
        conftest_dir
        for changed_file in changed_files
        if PurePosixPath(changed_file).name == "conftest.py"
        # None: the path could not be normalized
        if (conftest_dir := _resolve_changed_file_dir(changed_file, root_dir)) is not None
    }


def _tests_under_conftests(conftest_dirs: set[Path], dep_tree: nx.DiGraph, root_dir: Path) -> list[str]:
    """The test modules in each conftest directory and below (see :func:`find_test_modules_under`)."""
    return _test_modules_under(conftest_dirs, dep_tree, root_dir)


class _CodeRoles:
    """Tells application code (the code under test) from test code.

    Application code is what :func:`~pytest_impacted.traversal.discover_application_files`
    finds — the ``--impacted-module`` walk, less the ``--impacted-tests-dir`` walk — and
    is never a conftest. Everything else walked is test code; a module no walk names is
    placed by :func:`_changes_by_role`.
    """

    def __init__(self, *, ns_module: str, tests_package: str | None, root_dir: Path):
        self.application = discover_application_files(ns_module, tests_package, root_dir=root_dir)

    def is_application_code(self, path: Path) -> bool:
        return path.name != "conftest.py" and str(path) in self.application


def _relative(path: Path, root_dir: Path) -> str:
    """*path* relative to the project root, for messages."""
    root = canonical_root(root_dir)
    resolved = real_path(path)
    return resolved.relative_to(root).as_posix() if resolved.is_relative_to(root) else str(path)


def _every_test(dep_tree: nx.DiGraph, reason: str, session: Any) -> list[str]:
    """All test modules, announcing *reason* — the answer when a change can reach any test."""
    all_test_modules = sorted(node for node in dep_tree.nodes if is_test_node(dep_tree, node))
    notify(f"{reason}. Marking all {len(all_test_modules)} test modules as impacted.", session)
    return all_test_modules


def _session_wide_changes(reached: set[str], dep_tree: nx.DiGraph, session: Any) -> list[str]:
    """Reached modules that pytest loads as plugins, whose fixtures and hooks reach every test.

    - a ``pytest_plugins`` target (flagged in the graph) — reached when it, or anything it imports, changed
    - a plugin loaded with ``-p`` (command line or ``addopts``) or ``PYTEST_PLUGINS``
    """
    session_plugins = nodes_named(_session_plugins(session), dep_tree)
    plugins = {node for node in reached if dep_tree.nodes[node].get(Node.PYTEST_PLUGIN)} | (session_plugins & reached)
    return sorted(plugins, key=str)  # an extension may add nodes that are not strings


def _session_plugins(session: Any) -> set[str]:
    """Modules loaded with ``-p`` or ``PYTEST_PLUGINS``; ``-p no:name`` disables one and loads nothing."""
    names = getattr(getattr(getattr(session, "config", None), "option", None), "plugins", None)
    from_options = [name for name in names if isinstance(name, str)] if isinstance(names, list) else []
    from_env = os.environ.get("PYTEST_PLUGINS", "").split(",")
    return {name.strip() for name in [*from_options, *from_env] if name.strip() and not name.startswith("no:")}


class ImpactStrategy(ABC):
    """Abstract base class for impact analysis strategies.

    Third-party extensions can subclass this and register via entry points.
    See :mod:`pytest_impacted.extensions` for the plugin system.

    Class-level attributes for extensions:
        config_options: Declare configuration options the strategy accepts.
        priority: Ordering weight (lower = runs earlier, default = 100).

    Lifecycle:
        :meth:`enrich_dep_tree` runs first, once per pytest run, on a per-run
        copy of the dependency graph. It is the only hook permitted to mutate
        the graph.

        :meth:`setup` runs once per pytest run, before any
        :meth:`find_impacted_tests` call. Strategies can use it to build
        expensive indices, read config files, or warm caches — work that
        would otherwise have to live in a lazy-init guard inside
        :meth:`find_impacted_tests`.

        :meth:`teardown` runs once per pytest run, after all
        :meth:`find_impacted_tests` calls have completed. It fires even if
        :meth:`find_impacted_tests` raises. Strategies can use it to release
        resources or reset per-run state.

        All three hooks have no-op default implementations, so existing
        strategies need no changes to adopt the lifecycle.
    """

    config_options: ClassVar[list[ConfigOption]] = []
    priority: ClassVar[int] = 100

    def enrich_dep_tree(  # noqa: B027  — intentional no-op default
        self,
        dep_tree: nx.DiGraph,
        *,
        ns_module: str,
        tests_package: str | None = None,
        root_dir: Path | None = None,
        session: Any = None,
    ) -> None:
        """Add nodes or edges to the dependency graph before impact analysis runs.

        Called exactly once per :func:`~pytest_impacted.api.get_impacted_tests`
        invocation, **before** :meth:`setup` and any :meth:`find_impacted_tests`
        call, on a per-run copy of the graph (the cached base graph is never
        mutated). Strategies use this hook to add synthetic edges that
        represent relationships not visible to static import analysis —
        e.g. dependency-injection bindings, codegen outputs, plugin
        discovery, config-driven wiring.

        The hook receives the same context kwargs as :meth:`setup`
        (``ns_module``, ``tests_package``, ``root_dir``, ``session``) so
        that scan-based enrichers can scan the source tree — every node carries
        its file in ``path``, and ``dep_tree.graph["aliases"]`` maps the other
        names the walks or the graph's own lookups found (for any other,
        :func:`~pytest_impacted.graph.nodes_named` looks on disk as well)
        — with :func:`~pytest_impacted.parsing.parse_file_imports` before
        deciding which edges to add.

        Once all strategies have enriched the graph, the final graph is
        passed by reference to every :meth:`setup` and :meth:`find_impacted_tests`
        call. This means edges added by one strategy are visible to every
        later strategy in the pipeline — including the built-in AST
        strategy, which will traverse them normally.

        Default implementation is a no-op. Override to mutate *dep_tree*
        in place with :meth:`networkx.DiGraph.add_edge` and similar.

        Args:
            dep_tree: The per-run dependency graph, mutable. A :func:`run_copy`
                of the LRU-cached base graph produced by
                :func:`~pytest_impacted.strategies.cached_build_dep_tree`, so
                mutations do not persist across pytest runs.
            ns_module: The namespace module being analyzed.
            tests_package: Optional tests package name.
            root_dir: Project root (the pytest rootdir); may be below the git root.
            session: Optional pytest session object.
        """

    def setup(  # noqa: B027  — intentional no-op default; subclasses override if needed
        self,
        *,
        ns_module: str,
        tests_package: str | None = None,
        root_dir: Path | None = None,
        session: Any = None,
        dep_tree: nx.DiGraph,
    ) -> None:
        """Prepare the strategy for a pytest run.

        Called exactly once per :func:`~pytest_impacted.api.get_impacted_tests`
        invocation, before any :meth:`find_impacted_tests` call. Default
        implementation is a no-op — override when you need to build per-run
        indices or warm caches. Receives the same context kwargs as
        :meth:`find_impacted_tests` except ``changed_files`` /
        ``impacted_modules``, which it is not passed (both are final by then).

        Args:
            ns_module: The namespace module being analyzed.
            tests_package: Optional tests package name.
            root_dir: Project root (the pytest rootdir); may be below the git root.
            session: Optional pytest session object.
            dep_tree: The pre-built dependency graph for this run. Safe to
                inspect; do not mutate here — :meth:`enrich_dep_tree`, which
                runs before :meth:`setup`, is the sanctioned mutation hook.
        """

    def teardown(self) -> None:  # noqa: B027  — intentional no-op default
        """Release any state built during :meth:`setup`.

        Called exactly once per run after all :meth:`find_impacted_tests`
        calls have completed, even if one of them raises. Default
        implementation is a no-op.
        """

    @abstractmethod
    def find_impacted_tests(
        self,
        changed_files: list[str],
        impacted_modules: list[str],
        ns_module: str,
        tests_package: str | None = None,
        root_dir: Path | None = None,
        session: Any = None,
        *,
        dep_tree: nx.DiGraph,
    ) -> list[str]:
        """Find test modules impacted by the given changed files and modules.

        Args:
            changed_files: List of file paths that have changed
            impacted_modules: The ``dep_tree`` nodes the changed ``.py`` files resolve to,
                by node ``path``, before enrichment (conftests above the packages included),
                in the order of ``changed_files``; then, sorted and found after enrichment,
                every other module inside the package of a changed ``__init__.py`` —
                importing any of them runs it (:func:`~pytest_impacted.graph.package_members`)
            ns_module: The namespace module being analyzed
            tests_package: Optional tests package name
            root_dir: Project root (the pytest rootdir); may be below the git root
            session: Optional pytest session object
            dep_tree: Pre-built dependency graph (NetworkX DiGraph). Built once
                per run by :func:`~pytest_impacted.api.get_impacted_tests` (via
                :func:`cached_build_dep_tree`) and shared across all strategies
                in the pipeline. Use :func:`~pytest_impacted.graph.resolve_impacted_tests`
                for standard graph traversal.

        Returns:
            List of impacted test module names
        """


class ASTImpactStrategy(ImpactStrategy):
    """Strategy that uses AST parsing and dependency graph analysis."""

    def find_impacted_tests(
        self,
        changed_files: list[str],
        impacted_modules: list[str],
        ns_module: str,
        tests_package: str | None = None,
        root_dir: Path | None = None,
        session: Any = None,
        *,
        dep_tree: nx.DiGraph,
    ) -> list[str]:
        """Find impacted tests using AST dependency graph analysis."""
        return resolve_impacted_tests(impacted_modules, dep_tree)


class PytestImpactStrategy(ImpactStrategy):
    """Strategy that handles pytest-specific dependencies like conftest.py files.

    A conftest impacts every test in its directory and below when it is edited, or
    when it imports changed *test code* (another conftest, a fixture module in the tests
    dir). A conftest importing changed *application* code is
    :class:`ConftestImportImpactStrategy`'s business. A change reaching a pytest plugin
    impacts every test.
    """

    def find_impacted_tests(
        self,
        changed_files: list[str],
        impacted_modules: list[str],
        ns_module: str,
        tests_package: str | None = None,
        root_dir: Path | None = None,
        session: Any = None,
        *,
        dep_tree: nx.DiGraph,
    ) -> list[str]:
        """Find impacted tests including pytest-specific dependencies."""
        reached = reached_from(impacted_modules, dep_tree)
        if session_wide := _session_wide_changes(reached, dep_tree, session):
            # pytest registers plugins for the whole session: their fixtures and
            # hooks are visible to every test, wherever they were declared.
            return _every_test(dep_tree, f"pytest plugin changes detected: {session_wide}", session)

        # AST-based analysis, from the same traversal; modules outside the graph
        # keep resolve_impacted_tests' conservative handling.
        impacted_tests = [node for node in reached if is_test_node(dep_tree, node)]
        impacted_tests += resolve_impacted_tests([m for m in impacted_modules if m not in dep_tree], dep_tree)

        if root_dir is not None:
            # Tests never import their conftest — pytest injects its fixtures — so a
            # conftest that changed, or imports changed test code, impacts its directory.
            test_code = _changes_by_role(
                impacted_modules, dep_tree, ns_module, tests_package, root_dir, application=False
            )
            conftest_dirs = _changed_conftest_dirs(changed_files, root_dir)
            conftest_dirs |= _conftest_dirs(reached_from(test_code, dep_tree), dep_tree, root_dir)
            impacted_tests += _tests_under_conftests(conftest_dirs, dep_tree, root_dir)
        return sorted(set(impacted_tests))


class ConftestImportImpactStrategy(ImpactStrategy):
    """Strategy for conftests that import changed *application* code, directly or transitively.

    Tests never import their conftest, so a fixture built on changed code is invisible
    to test-side import analysis. This strategy treats such a conftest like an edited
    one: every test in its directory and below is impacted. It is safe but coarse — a
    top-level conftest importing the application selects almost every test on almost
    every change — so the default pipeline runs it with ``report_only=True``: it names
    those conftests instead, and ``--impacted-conftest-imports`` makes it select.
    (Conftests importing changed *test* code are :class:`PytestImpactStrategy`'s, always.)
    """

    def __init__(self, *, report_only: bool = False):
        self.report_only = report_only

    def find_impacted_tests(
        self,
        changed_files: list[str],
        impacted_modules: list[str],
        ns_module: str,
        tests_package: str | None = None,
        root_dir: Path | None = None,
        session: Any = None,
        *,
        dep_tree: nx.DiGraph,
    ) -> list[str]:
        """Return the tests under every conftest the changed application code reaches."""
        if root_dir is None:
            return []
        application = _changes_by_role(impacted_modules, dep_tree, ns_module, tests_package, root_dir, application=True)
        conftest_dirs = _conftest_dirs(reached_from(application, dep_tree), dep_tree, root_dir)
        if not self.report_only:
            return _tests_under_conftests(conftest_dirs, dep_tree, root_dir)
        if conftest_dirs:
            conftests = sorted(_relative(directory / "conftest.py", root_dir) for directory in conftest_dirs)
            notify(
                f"Changed application code is imported by {conftests}. Tests beneath them that use it only "
                + "through fixtures are not selected unless another rule selects them; pass "
                + "--impacted-conftest-imports (impacted-tests CLI: --conftest-imports) to select them all.",
                session,
            )
        return []


def _changes_by_role(
    impacted_modules: list[str],
    dep_tree: nx.DiGraph,
    ns_module: str,
    tests_package: str | None,
    root_dir: Path,
    *,
    application: bool,
) -> list[str]:
    """The changed graph modules that are application code — or, with ``application=False``, test code.

    A module no walk names (``external``: a shared library, a fixture helper, a deleted
    module) is application code when application code depends on it — through an import
    found under a root the project's names imply, not one only assumed
    (:func:`~pytest_impacted.traversal.split_import_roots`): that may be a coincidence of
    names, and test code is the side that is followed.
    """
    roles = _CodeRoles(ns_module=ns_module, tests_package=tests_package, root_dir=root_dir)

    def is_application_file(module: str) -> bool:
        # A node without a file cannot be placed: it counts as test code, which is followed.
        path = _module_path(module, dep_tree, root_dir)
        return path is not None and roles.is_application_code(path)

    @cache
    def application_depends_on() -> set[str]:
        # Everything application code reaches through its imports, in one walk up the graph —
        # its sure imports alone. Three kinds of edge only reach, never place: a changed __init__'s
        # ``runs_init`` link, an import found only under an assumed import root, and one through
        # pytest's test basedirs (``basedir``: which file it means depends on the collection order).
        sources = [
            node for node in dep_tree if not dep_tree.nodes[node].get(Node.EXTERNAL) and is_application_file(node)
        ]
        imports = dep_tree
        graph = dep_tree.graph
        if may_hold_reach_only_edges(graph):  # few have any to skip
            # Found once, then hidden by a set lookup: a filter reading every edge's attributes was the walk's cost.
            imports = nx.restricted_view(
                dep_tree, [], [(u, v) for u, v, data in dep_tree.edges(data=True) if only_reaches(data)]
            )
        return set().union(*nx.bfs_layers(nx.reverse_view(imports), sources))

    def is_application_code(module: str) -> bool:
        if not dep_tree.nodes[module].get(Node.EXTERNAL):
            return is_application_file(module)
        return module in application_depends_on()

    return [module for module in impacted_modules if module in dep_tree and is_application_code(module) == application]


def _project_owns(file: str, root: Path) -> bool:
    """Whether ``--impacted-invalidation-scope=project`` lets the name and glob rules see *file*, a changed file.

    One in the rootdir or below it, or in a directory above it, is the project's: a uv workspace's one ``uv.lock``, at
    its root, pins every member's dependencies. One beside it is another project's. Lexical, as the strategies get
    paths spelled from the resolved rootdir and git root: a project's own symlink counts wherever it points.
    """
    path = Path(os.path.abspath(root / file))
    return path.is_relative_to(root) or root.is_relative_to(path.parent)


def _names_a_path_from_root(glob: str) -> bool:
    """An absolute glob, or one starting ``../``, names files by their path from the rootdir, in either scope."""
    return Path(glob).is_absolute() or glob.startswith("../")


def _absolute(file: str, root: Path) -> str:
    """*file*, as the strategies get it (rootdir-relative, or absolute outside the rootdir), as an absolute path."""
    return os.path.abspath(root / file).replace(os.sep, "/")


class DependencyFileImpactStrategy(ImpactStrategy):
    """Strategy that triggers all tests when dependency or test-config files change.

    When files like uv.lock, requirements*.txt, pyproject.toml or pytest.ini
    are modified, any test could potentially be affected. This strategy
    conservatively marks all discovered test modules as impacted. Besides
    the name patterns, the config file the running pytest actually loaded
    (``config.inipath``, e.g. from ``-c ci.ini``) always counts. With *scope*
    ``project``, the name patterns see only the project's files (:func:`_project_owns`).
    """

    def __init__(
        self,
        patterns: tuple[str, ...] = DEFAULT_DEPENDENCY_FILE_PATTERNS,
        glob_patterns: tuple[str, ...] = DEFAULT_DEPENDENCY_GLOB_PATTERNS,
        config_file: Path | None = None,
        *,
        scope: str = "repository",
    ):
        """*config_file* is the one the ``impacted-tests`` CLI read, which has no pytest session."""
        self.scope = InvalidationScope(scope)
        self.patterns = patterns
        self.glob_patterns = glob_patterns
        self.config_file = real_path(config_file) if config_file else None

    def find_impacted_tests(
        self,
        changed_files: list[str],
        impacted_modules: list[str],
        ns_module: str,
        tests_package: str | None = None,
        root_dir: Path | None = None,
        session: Any = None,
        *,
        dep_tree: nx.DiGraph,
    ) -> list[str]:
        """Return all test modules if dependency files have changed."""
        loaded_config = _loaded_config_file(session) or self.config_file
        root = canonical_root(root_dir)
        dep_files = [
            f
            for f in changed_files
            if (
                (self.scope == InvalidationScope.REPOSITORY or _project_owns(f, root))
                and matches_dependency_file(f, self.patterns, self.glob_patterns)
            )
            # File name first: resolving every changed path would stat each one.
            or (
                loaded_config is not None
                and PurePosixPath(f).name == loaded_config.name
                and _resolve_changed_file(f, root_dir) == loaded_config
            )
        ]
        if not dep_files:
            return []
        return _every_test(dep_tree, f"Dependency file changes detected: {dep_files}", session)


class InvalidationFileImpactStrategy(ImpactStrategy):
    """Strategy driven by user-supplied glob patterns for non-Python files.

    Static import analysis cannot see that a test depends on a JSON fixture,
    a SQL schema, or a YAML config. This strategy lets users declare those
    relationships themselves: a change to any file matching one of
    *patterns* marks **every** test module as impacted, exactly as a change
    to ``pyproject.toml`` does. See :func:`matches_any_glob` for the
    matching rules.

    It is the user-extensible counterpart to
    :class:`DependencyFileImpactStrategy`, configured via
    ``--impacted-invalidate-all`` (or the ``impacted_invalidate_all`` ini
    setting) in the pytest plugin, and ``--invalidate-all`` in the
    ``impacted-tests`` CLI. With *scope* ``project``, the globs see only the
    project's files (:func:`_project_owns`), but for a glob naming a path
    from the rootdir (absolute, or starting ``../``), which sees any file in
    either scope.
    """

    def __init__(self, patterns: Sequence[str] = (), *, scope: str = "repository"):
        self.scope = InvalidationScope(scope)
        self.patterns = parse_invalidation_patterns(patterns)

    def find_impacted_tests(
        self,
        changed_files: list[str],
        impacted_modules: list[str],
        ns_module: str,
        tests_package: str | None = None,
        root_dir: Path | None = None,
        session: Any = None,
        *,
        dep_tree: nx.DiGraph,
    ) -> list[str]:
        """Return all test modules if any changed file matches a configured pattern."""
        root = canonical_root(root_dir)
        from_root = [
            os.path.normpath(root / glob).replace(os.sep, "/")
            for glob in self.patterns
            if _names_a_path_from_root(glob)
        ]
        hits = [
            f
            for f in changed_files
            if (
                (self.scope == InvalidationScope.REPOSITORY or _project_owns(f, root))
                and matches_any_glob(f, self.patterns)
            )
            or (from_root and matches_any_glob(_absolute(f, root), from_root))
        ]
        if not hits:
            return []

        return _every_test(
            dep_tree, f"Invalidation file changes detected: {hits} (matched --impacted-invalidate-all)", session
        )


def get_default_strategies(
    *,
    watch_dep_files: bool = True,
    invalidate_all_patterns: Sequence[str] = (),
    invalidation_scope: str = "repository",
    conftest_imports: bool = False,
    config_file: Path | None = None,
) -> list[ImpactStrategy]:
    """Return the default (built-in) strategy list for impact analysis.

    This centralizes the knowledge of which built-in strategies form the
    default pipeline. Third-party extensions are added separately via
    :func:`~pytest_impacted.api.build_strategy_with_extensions`.

    Args:
        watch_dep_files: Include :class:`DependencyFileImpactStrategy`.
        invalidate_all_patterns: Globs for :class:`InvalidationFileImpactStrategy`,
            whose matches impact every test. The strategy is only added to the
            pipeline when at least one pattern is given.
        invalidation_scope: ``project`` leaves out changed files beside the rootdir, another project's, from the
            dependency names and the invalidation globs (but those naming a path from the rootdir).
        conftest_imports: Let :class:`ConftestImportImpactStrategy` select, so a
            conftest importing changed *application* code impacts every test beneath
            it too (one importing changed test code always does). Without it, the
            strategy only names such conftests.
        config_file: The pytest configuration file read without a pytest session (the
            ``impacted-tests`` CLI), which :class:`DependencyFileImpactStrategy` watches.
    """
    strategies: list[ImpactStrategy] = [
        ASTImpactStrategy(),
        PytestImpactStrategy(),
        ConftestImportImpactStrategy(report_only=not conftest_imports),
    ]
    if watch_dep_files:
        strategies.append(DependencyFileImpactStrategy(config_file=config_file, scope=invalidation_scope))
    if invalidate_all_patterns:
        strategies.append(InvalidationFileImpactStrategy(invalidate_all_patterns, scope=invalidation_scope))
    return strategies


def _hook_failed(strategy: object, hook: str, err: Exception, consequence: str, session: Any) -> None:
    """Say on the terminal that *strategy* raised in *hook*, and what that costs; the traceback goes to the log.

    A log record alone is swallowed during collection: a broken extension then meant fewer tests, exit 0, unseen.
    """
    name = f"{type(strategy).__module__}.{type(strategy).__qualname__}"
    logger.debug("Strategy %s raised in %s()", name, hook, exc_info=err)
    warn(f"pytest-impacted: strategy {name} raised in {hook}() ({describe(err)}); {consequence}.", session)


class CompositeImpactStrategy(ImpactStrategy):
    """Strategy that combines multiple strategies."""

    def __init__(self, strategies: Sequence[ImpactStrategy | StrategyProtocol]):
        """Initialize with a list of strategies to apply."""
        self.strategies = strategies

    def enrich_dep_tree(
        self,
        dep_tree: nx.DiGraph,
        *,
        ns_module: str,
        tests_package: str | None = None,
        root_dir: Path | None = None,
        session: Any = None,
    ) -> None:
        """Propagate :meth:`enrich_dep_tree` to every sub-strategy in list order.

        Because the graph is mutated in place, edges added by one
        sub-strategy are visible to every later sub-strategy's
        :meth:`enrich_dep_tree` call — and, once enrichment is complete,
        to every sub-strategy's :meth:`find_impacted_tests` call.
        Exceptions are logged and swallowed so one misbehaving extension
        cannot block the others.

        All context kwargs are forwarded unchanged so that scan-based
        enrichers have the same information available as :meth:`setup`
        and :meth:`find_impacted_tests`.
        """
        for strategy in self.strategies:
            # Duck-typed extensions need only find_impacted_tests; the hooks are optional.
            if (enrich := getattr(strategy, "enrich_dep_tree", None)) is None:
                continue
            try:
                enrich(
                    dep_tree,
                    ns_module=ns_module,
                    tests_package=tests_package,
                    root_dir=root_dir,
                    session=session,
                )
            except Exception as err:  # noqa: BLE001 — one misbehaving extension must not block the others
                _hook_failed(strategy, "enrich_dep_tree", err, "the edges it adds are missing", session)

    def setup(
        self,
        *,
        ns_module: str,
        tests_package: str | None = None,
        root_dir: Path | None = None,
        session: Any = None,
        dep_tree: nx.DiGraph,
    ) -> None:
        """Propagate :meth:`setup` to every sub-strategy in list order.

        Exceptions raised by individual sub-strategies are logged at WARNING
        level and swallowed — one misbehaving extension must not prevent the
        others from running. This matches the fault-tolerance applied to
        entry-point discovery in :mod:`pytest_impacted.extensions`.
        """
        self._session = session  # for teardown, which gets none
        for strategy in self.strategies:
            if (strategy_setup := getattr(strategy, "setup", None)) is None:
                continue
            try:
                strategy_setup(
                    ns_module=ns_module,
                    tests_package=tests_package,
                    root_dir=root_dir,
                    session=session,
                    dep_tree=dep_tree,
                )
            except Exception as err:  # noqa: BLE001 — one misbehaving extension must not block the others
                consequence = "its find_impacted_tests() still runs, without what setup() prepares"
                _hook_failed(strategy, "setup", err, consequence, session)

    def teardown(self) -> None:
        """Propagate :meth:`teardown` to every sub-strategy in reverse order.

        Reverse order follows the LIFO convention used by context managers
        and ``ExitStack``: the last strategy set up is the first torn down.
        Exceptions are logged and swallowed for the same fault-tolerance
        reason as :meth:`setup`.
        """
        session, self._session = getattr(self, "_session", None), None  # this run's, and never kept past it
        for strategy in reversed(self.strategies):
            if (strategy_teardown := getattr(strategy, "teardown", None)) is None:
                continue
            try:
                strategy_teardown()
            except Exception as err:  # noqa: BLE001 — every strategy gets its teardown
                _hook_failed(strategy, "teardown", err, "the others still tear down", session)

    def find_impacted_tests(
        self,
        changed_files: list[str],
        impacted_modules: list[str],
        ns_module: str,
        tests_package: str | None = None,
        root_dir: Path | None = None,
        session: Any = None,
        *,
        dep_tree: nx.DiGraph,
    ) -> list[str]:
        """Find impacted tests by applying all strategies and combining results.

        Passes the shared ``dep_tree`` to all sub-strategies so the expensive
        graph construction happens only once in the pipeline.
        """
        all_impacted = []

        for strategy in self.strategies:
            strategy_results = strategy.find_impacted_tests(
                changed_files=changed_files,
                impacted_modules=impacted_modules,
                ns_module=ns_module,
                tests_package=tests_package,
                root_dir=root_dir,
                session=session,
                dep_tree=dep_tree,
            )
            all_impacted.extend(strategy_results)

        # Remove duplicates and sort
        return sorted(set(all_impacted))
