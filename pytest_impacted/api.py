"""Public entry point and composition root for impact analysis.

Assembles the strategy pipeline from the built-ins and any registered
extensions, then drives it: git state -> changed files -> impacted modules ->
impacted test files.
"""

import functools
import os
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

import networkx as nx

from pytest_impacted.backends import backend_for
from pytest_impacted.display import notify, warn
from pytest_impacted.extensions import StrategyProtocol, load_extensions
from pytest_impacted.file_map import map_changed_files
from pytest_impacted.git import GitMode, find_impacted_files_in_repo
from pytest_impacted.graph import (
    is_test_node,
    link_changed_files,
    nodes_named_each,
    package_members,
    reached_from,
    resolve_files_to_nodes,
)
from pytest_impacted.graph_keys import Node
from pytest_impacted.strategies import (
    CompositeImpactStrategy,
    ImpactStrategy,
    cached_build_dep_tree,
    clear_dep_tree_cache,
    get_default_strategies,
    run_copy,
)
from pytest_impacted.traversal import (
    canonical_root,
    path_to_package_name,
    resolve_modules_to_files,
)
from pytest_impacted.validation import normalized_module


def matches_impacted_tests(item_path: str, *, impacted_tests: list[str]) -> bool:
    """Check if the item path matches any of the impacted tests.

    Public API. The plugin uses this rule as the legacy path-suffix match on ``item.location``,
    alongside matching ``item.path`` and the resolved location (see ``plugin._impacted_items``).
    Separators are normalized because pytest, git and extension paths may use different
    spellings, including on Windows. Each call reads every impacted test: to match many item
    paths against one list, build ``impacted_test_matcher`` once, as the plugin does.
    """
    return impacted_test_matcher(impacted_tests)(item_path)


def impacted_test_matcher(impacted_tests: Iterable[str]) -> Callable[[str], bool]:
    """``matches_impacted_tests`` for many item paths: each impacted test and each item path is read once.

    An item path matches an impacted test it equals or ends, at a component boundary. Both are compared as
    lexical POSIX spellings: ``\\`` read as ``/`` and ``.`` components dropped, while ``..`` is kept, since
    collapsing it may cross a symlink. Per item, a set lookup: scanning every impacted test made a narrow run
    (most items match nothing) seconds slower.
    """
    suffixes: set[str] = set()
    for test in impacted_tests:
        parts = _normalized_match_path(test).split("/")
        suffixes.update("/".join(parts[start:]) for start in range(len(parts)))

    @functools.cache
    def matches(item_path: str) -> bool:
        return _normalized_match_path(item_path) in suffixes

    return matches


def _normalized_match_path(path: str) -> str:
    """Return a lexical POSIX spelling without redundant path components."""
    return str(PurePosixPath(path.replace("\\", "/")))


def build_strategy_with_extensions(
    *,
    watch_dep_files: bool = True,
    invalidate_all_patterns: Sequence[str] = (),
    invalidation_scope: str = "repository",
    conftest_imports: bool = False,
    disabled: Sequence[str] = (),
    ext_config: dict[str, Any] | None = None,
    config_file: Path | None = None,
    session: Any = None,
) -> ImpactStrategy:
    """Build a composite strategy combining built-in and extension strategies.

    This is the composition root for the analysis pipeline: it is the one place
    that knows about both the built-in strategies and the entry-point
    extensions, which is why it lives here rather than in either of those
    modules. Built-in strategies come first, then extensions by priority.

    Args:
        watch_dep_files: Whether to include DependencyFileImpactStrategy.
        invalidate_all_patterns: User globs whose matches impact every test
            (see :class:`~pytest_impacted.strategies.InvalidationFileImpactStrategy`).
        invalidation_scope: ``project`` leaves out changed files beside the rootdir, another project's, from the
            dependency names and the invalidation globs (but those naming a path from the rootdir).
        conftest_imports: Whether a conftest importing changed *application* code
            impacts every test beneath it, as one importing changed test code always does
            (see :class:`~pytest_impacted.strategies.ConftestImportImpactStrategy`).
        disabled: Extension names to exclude.
        ext_config: Configuration values for extensions.
        config_file: The pytest configuration file read without a pytest session
            (the ``impacted-tests`` CLI), whose edits impact every test.
        session: The pytest session, whose terminal is told of an extension skipped on loading.

    Returns:
        A CompositeImpactStrategy wrapping all strategies.
    """
    builtin_strategies = get_default_strategies(
        watch_dep_files=watch_dep_files,
        invalidate_all_patterns=invalidate_all_patterns,
        invalidation_scope=invalidation_scope,
        conftest_imports=conftest_imports,
        config_file=config_file,
    )
    # To pytest's terminal; without a session (the CLI) to the log, which shows it, traceback and all.
    on_skip = (lambda message: warn(message, session)) if session is not None else None
    ext_strategies = load_extensions(disabled=disabled, ext_config=ext_config, on_skip=on_skip)

    # Sort extensions by priority (built-ins keep their fixed order)
    ext_strategies.sort(key=lambda s: getattr(s, "priority", 100))

    return CompositeImpactStrategy(builtin_strategies + ext_strategies)


def _notify_untested(linked: dict[str, str], dep_tree: nx.DiGraph, root_dir: str | Path, session: Any) -> None:
    """Name the changed files linked in for the run (``{node: file}``) that no test depends on, themselves included.

    Only that: import analysis selects no tests for them, but another strategy still may
    (``setup.py`` is a dependency file, a changed ``conftest.py`` selects its directory).
    Judged on the enriched graph, where an extension may have removed a linked node.
    """
    root = canonical_root(root_dir)

    def tested(node: str, file: str) -> bool:
        # An ``__init__.py`` changes its whole package: ``backend/__init__.py`` above the walks.
        changed = [node, *package_members([file], dep_tree, root)]
        return any(is_test_node(dep_tree, reached) for reached in reached_from(changed, dep_tree))

    untested = sorted(file for node, file in linked.items() if node in dep_tree and not tested(node, file))
    if untested:
        pronoun = "it" if len(untested) == 1 else "them"
        notify(f"Import analysis selects no tests for {untested}: no test depends on {pronoun}.", session)


def _test_files(
    modules: list[str], dep_tree: nx.DiGraph, ns_module: str, tests_package: str | None, root_dir: str | Path
) -> list[str]:
    """The file of each impacted test module: its node's ``path``, or discovery's for a node without one.

    Through the graph first, like the changed files: a test module no walk finds — one an
    extension added with its ``path`` — would otherwise be dropped. A name that is no node
    may be another spelling of one (:func:`~pytest_impacted.graph.nodes_named`).
    """
    paths = [dep_tree.nodes[module].get(Node.PATH) if module in dep_tree else None for module in modules]
    unplaced = [module for module, path in zip(modules, paths, strict=True) if not path]
    if not unplaced:
        return [path for path in paths if path]
    # Another spelling of a node first: ``app.tests.test_x`` for ``src.app.tests.test_x``.
    named = nodes_named_each((module for module in unplaced if module not in dep_tree), dep_tree)
    files = {
        module: [
            path for node in sorted(named[module], key=str) if _is_file(path := dep_tree.nodes[node].get(Node.PATH))
        ]
        for module in named
    }
    found = [path for module in named for path in files[module]]
    unknown = [module for module in unplaced if not files.get(module)]
    found += resolve_modules_to_files(unknown, ns_module=ns_module, tests_package=tests_package, root_dir=root_dir)
    return _once([path for path in paths if path] + found)


def _is_file(path: object) -> bool:
    """Whether a node's ``path`` names a file: an extension may set anything."""
    return isinstance(path, str | os.PathLike) and bool(os.fspath(path))


def _once(paths: list) -> list:
    """*paths* with a file named twice kept once; a value that names no file is passed on as it is."""
    seen: set[str] = set()
    kept = []
    for path in paths:
        if _is_file(path):
            if (key := os.fspath(path)) in seen:
                continue
            seen.add(key)
        kept.append(path)
    return kept


def get_impacted_tests(
    impacted_git_mode: GitMode,
    impacted_base_branch: str,
    root_dir: Path,
    ns_module: str,
    tests_dir: str | None = None,
    session=None,
    strategy: ImpactStrategy | StrategyProtocol | None = None,
    watch_dep_files: bool = True,
    invalidate_all_patterns: Sequence[str] = (),
    use_merge_base: bool = True,
    conftest_imports: bool = False,
    file_map: Sequence[tuple[str, str]] = (),
    pythonpath: str | Path | Sequence[str | Path] = (),
    ignore_type_checking_imports: bool = False,
    backend: str | None = "auto",
    package_imports: bool = False,
    invalidation_scope: str = "repository",
) -> list[str] | None:
    """Get the list of impacted tests based on the git state and static analysis.

    Each call analyses the project afresh, as it is then: the dependency graph and discovery cached by an earlier
    call in the process are dropped first (files may have changed since), so a caller in a loop pays a build a call.

    ``watch_dep_files``, ``invalidate_all_patterns``, ``invalidation_scope`` and ``conftest_imports`` configure
    the default pipeline and are ignored when an explicit ``strategy`` is supplied.
    ``use_merge_base`` makes branch mode diff from the fork point (the default)
    rather than the base branch's tip. ``file_map`` holds ``(glob, path)`` pairs (see
    :mod:`pytest_impacted.file_map`): a changed file a glob matches counts as a change
    to its path too, for every strategy. ``pythonpath`` holds pytest's ``pythonpath`` entries
    (absolute, or relative to ``root_dir``): each inside the root or above it is an import root, as
    pytest puts it on ``sys.path``. Like ``ns_module`` and ``tests_dir``, it is never read from
    the pytest configuration here: pass ``config.getini("pythonpath")`` (before pytest 8.4 it raises
    ``ValueError`` under ``-p no:python_path``: no entries then), or
    ``find_pytest_config(root).paths("pythonpath")`` from :mod:`pytest_impacted.ini`, or bare
    imports of the modules in those directories match nothing. ``backend`` picks the parser (``auto`` or ``python``,
    see :mod:`~pytest_impacted.backends`): the same imports either way. ``ignore_type_checking_imports``
    leaves application code's type-only imports out of the graph: those under ``if TYPE_CHECKING:`` whose
    names only annotations use (see :mod:`pytest_impacted.type_only`); test code and package ``__init__.py``
    files keep theirs. With ``package_imports``, dependencies loaded by enclosing package initializers
    reach their submodules too; this is conservative but can broaden selection substantially for eager facades.
    Both options shape the graph, not the pipeline, so they hold with an explicit ``strategy`` too.

    Returns ``None`` when nothing is impacted, and raises
    :class:`~pytest_impacted.git.GitUnavailableError` when that cannot be known
    because git cannot run — callers must not treat the two alike — and
    :class:`~pytest_impacted.git.GitError` when git runs but refuses (no repository, an unknown base branch).
    """
    git_mode = impacted_git_mode
    base_branch = impacted_base_branch
    ns_module = normalized_module(ns_module)  # ``./app/`` names ``app``: the analysis reads dots as separators
    backend_for(ignore_type_checking_imports, backend)  # an unknown name fails here, before git runs
    # Each run analyses the project as it is now: an earlier run in this process (``pytest.main`` again, an IDE
    # runner, a watch tool) built its graph and listings before files were edited, added or committed.
    clear_dep_tree_cache()

    # Use default strategy if none provided
    if strategy is None:
        strategy = CompositeImpactStrategy(
            get_default_strategies(
                watch_dep_files=watch_dep_files,
                invalidate_all_patterns=invalidate_all_patterns,
                invalidation_scope=invalidation_scope,
                conftest_imports=conftest_imports,
            )
        )
    elif not isinstance(strategy, ImpactStrategy):
        # A duck-typed strategy need only have find_impacted_tests; the composite
        # skips the lifecycle hooks it lacks.
        strategy = CompositeImpactStrategy([strategy])

    tests_package = None
    if tests_dir:
        tests_package = path_to_package_name(tests_dir)

    impacted_files = find_impacted_files_in_repo(
        root_dir,
        git_mode=git_mode,
        base_branch=base_branch,
        use_merge_base=use_merge_base,
        on_fallback=lambda reason: warn(reason, session),
    )
    if not impacted_files:
        notify(
            "No modified files found in the repository. "
            + "Please check your git state and the value supplied to --impacted-git-mode if you expected otherwise.",
            session,
        )
        return None

    notify(
        f"Impacted files in the repository: {impacted_files}",
        session,
    )
    # --impacted-map: the mapped paths count as changed, for every rule below (pytest_impacted.file_map).
    impacted_files = map_changed_files(impacted_files, file_map, root_dir, session)

    # Build the dependency graph once and pass it to the strategy pipeline.
    # The result is cached for this run (an extension calling cached_build_dep_tree gets it) and must not be
    # mutated, so the run takes a copy. Strategies that implement enrich_dep_tree() mutate the copy,
    # leaving the cached graph pristine for the rest of the run.
    cached = cached_build_dep_tree(
        ns_module,
        tests_package=tests_package,
        root_dir=canonical_root(root_dir),
        pythonpath=pythonpath,
        ignore_type_checking_imports=ignore_type_checking_imports,
        backend=backend,
        package_imports=package_imports,
    )
    dep_tree = run_copy(cached)

    # A changed file the graph lacks — deleted, or no walk reaches it — joins the run's copy,
    # linked to whatever still imports it (a changed __init__.py, to importers of missing names in it).
    # Named now, from the run's own paths (all inside the rootdir): an extension may move them.
    linked = {
        node: Path(dep_tree.nodes[node][Node.PATH]).relative_to(canonical_root(root_dir)).as_posix()
        for node in link_changed_files(impacted_files, dep_tree, root_dir=root_dir)
    }

    # Resolved through the graph, before enrichment, so every changed module is one of its nodes.
    changed_modules = resolve_files_to_nodes(impacted_files, dep_tree, root_dir=root_dir)

    # Enrichment phase — runs before setup so that setup and find_impacted_tests
    # both see the final graph (with any synthetic edges added by extensions).
    # Receives the full context so scan-based enrichers can walk the source tree.
    strategy.enrich_dep_tree(
        dep_tree,
        ns_module=ns_module,
        tests_package=tests_package,
        root_dir=root_dir,
        session=session,
    )

    # Importing any module of a package runs its __init__.py first: a changed one changes them
    # all — after enrichment, so a node an extension added inside the package counts too.
    changed = set(changed_modules)
    inside = [module for module in package_members(impacted_files, dep_tree, root_dir) if module not in changed]
    impacted_modules = changed_modules + inside
    # Say so for a linked file no test depends on — judged on the enriched graph.
    _notify_untested(linked, dep_tree, root_dir, session)
    if not impacted_modules:
        notify(
            f"No impacted Python modules detected. Impacted files were: {impacted_files}. "
            "Continuing to strategy pipeline.",
            session,
        )

    # Lifecycle: setup → find_impacted_tests → teardown. The try/finally
    # guarantees teardown runs even if find_impacted_tests raises, so
    # strategies that allocated resources in setup always get a chance to
    # release them.
    strategy.setup(
        ns_module=ns_module,
        tests_package=tests_package,
        root_dir=root_dir,
        session=session,
        dep_tree=dep_tree,
    )
    try:
        impacted_test_modules = strategy.find_impacted_tests(
            changed_files=impacted_files,
            impacted_modules=impacted_modules,
            ns_module=ns_module,
            tests_package=tests_package,
            root_dir=root_dir,
            session=session,
            dep_tree=dep_tree,
        )
    finally:
        strategy.teardown()

    if not impacted_test_modules:
        warn(
            "No unit-test modules impacted by the changes could be detected. "
            + f"Impacted Python modules were: {changed_modules}"
            + (
                f" and {len(inside)} {'module' if len(inside) == 1 else 'modules'} inside the changed packages"
                if inside
                else ""
            ),
            session,
        )
        return None

    impacted_test_files = _test_files(impacted_test_modules, dep_tree, ns_module, tests_package, root_dir)
    if not impacted_test_files:
        warn(
            "No unit-test file paths impacted by the changes could be found. "
            + f"impacted test modules were: {impacted_test_modules}",
            session,
        )
        return None

    notify(
        f"impacted unit-test files in the repository: {impacted_test_files}",
        session,
    )

    return impacted_test_files
