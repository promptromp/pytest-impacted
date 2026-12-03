"""Sources nested beyond what a parser's recursion takes: generated code with a long ``a + b + ...``, deep nesting.

Neither backend may crash the run — the Rust extension once killed the whole pytest process, no traceback — and
neither may find fewer imports than the other could: the extension hands back what its parser cannot read, one ruff
rejects or one nested deeper than its stack takes (``rust/src/depth.rs``: ruff 0.17 dropped the parser's recursion
limit).
"""

import subprocess
import sys
import textwrap

import pytest

from pytest_impacted import _rust, graph, parsing

from .git_helpers import write_files


needs_each = pytest.mark.skipif(not _rust.RUST_PARSES_EACH, reason="pytest-impacted-rs predates parse_imports_each")


@pytest.fixture
def backend_handing_back(import_backend):
    """``import_backend``, but an extension that cannot hand a file back (before 0.41) is not tested here."""
    if import_backend == "rust" and not _rust.RUST_PARSES_EACH:
        pytest.skip("pytest-impacted-rs predates parse_imports_each")
    return import_backend


#: Names a loader too, or the imports-by-name pass's pre-filter would never parse the file.
HEADER = "import os\nimport importlib\nimportlib.import_module('app.core')\n"


def chain(terms: int, joiner: str = " + ") -> str:
    """A module importing ``os`` whose one expression is a left-deep chain of *terms*."""
    return HEADER + "x = " + joiner.join(["a"] * terms) + "\n"


def calls(terms: int) -> str:
    return HEADER + "x = f" + "()" * terms + "\n"


CRASHERS = [
    pytest.param(chain(60_000), id="a 60,000-term + chain"),
    pytest.param(chain(60_000, "."), id="a 60,000-link attribute chain"),
    pytest.param(calls(60_000), id="60,000 chained calls"),
    pytest.param(chain(12_000), id="a 12,000-term + chain"),  # what crashed the type-only walk on Linux
]

#: Each extension function the graph calls, with the arguments past the modules: none must crash the process.
FUNCTIONS = [
    ("rust_parse_all_imports", ""),
    ("rust_parse_all_imports_split", ""),
    ("rust_parse_imports_each", ", True"),
    ("rust_parse_all_dynamic_imports", ", TABLE"),
]


@pytest.mark.skipif(not _rust.RUST_PARSES_EACH, reason="pytest-impacted-rs is not installed, or predates the fix")
@pytest.mark.parametrize(("function", "rest"), FUNCTIONS, ids=[function for function, _ in FUNCTIONS])
@pytest.mark.parametrize("source", CRASHERS)
def test_no_extension_function_crashes_on_a_deep_source(tmp_path, function, rest, source):
    """In a subprocess: a stack overflow kills the process. A batch of several files ran on rayon's threads, where
    the overflow happened (a one-file batch ran on the caller's larger stack, which hid it from earlier tests)."""
    paths = []
    for index in range(4):
        (tmp_path / f"deep{index}.py").write_text(source)
        paths.append(str(tmp_path / f"deep{index}.py"))
    script = textwrap.dedent(f"""
        from pytest_impacted import _rust
        from pytest_impacted.dynamic_imports import TABLE
        modules = [(path, f"app.deep{{index}}", False) for index, path in enumerate({paths!r})]
        print(repr(_rust.{function}(modules{rest})))
    """)

    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=120, check=False)

    assert result.returncode == 0, f"exit {result.returncode}: {result.stderr[-2000:]}"


#: The deepest a logical line may nest in the extension's pool (``depth::IN_POOL``), counted as ``depth.rs`` does.
IN_POOL = 4_096

#: Each binary operator, in ascending precedence: between two counted tokens, ruff's parser climbs each once.
LADDER = "a or a and a == a | a ^ a & a << a + a * "


def nested(levels: int, opening: str = "(", closing: str = ")", body: str = "a") -> str:
    """A module importing ``os`` whose one statement nests *levels* deep (``x = (((a)))``: the ``=`` counts too)."""
    return f"import os\nx = {opening * levels}{body}{closing * levels}\n"


def indented(levels: int) -> str:
    """``nested``, one block in: the indent counts a level."""
    return "import os\nif a:\n    x = " + "(" * levels + "a" + ")" * levels + "\n"


#: Each way ruff's parser recurses, about a million levels deep (under the 4 MiB cap): each overflowed the pool's
#: 256 MiB stack, from 84,000 levels (f-strings) to 540,000 (``**``), once ruff 0.17 dropped its recursion limit.
#: A ruff bump may add another: add it here, with the measurement in CLAUDE.md.
NESTINGS = {
    "brackets": "x = " + "[" * 600_000 + "]" * 600_000,
    "calls": "x = " + "f(" * 400_000 + ")" * 400_000,
    "subscripts": "x = " + "a[" * 400_000 + "0" + "]" * 400_000,
    "a dict": "x = " + "{1:" * 300_000 + "1" + "}" * 300_000,
    "prefix -": "x = " + "-" * 1_000_000 + "a",
    "prefix not": "x = " + "not " * 600_000 + "a",
    "**": "x = " + "a**" * 800_000 + "a",
    "lambda": "x = " + "lambda:" * 500_000 + "0",
    "await": "async def g():\n    x = " + "await (" * 300_000 + "a" + ")" * 300_000,
    "yield": "def g():\n    x = " + "(yield " * 250_000 + "a" + ")" * 250_000,
    "star": "x = " + "[*" * 400_000 + "a" + "]" * 400_000,
    "f-strings": "x = " + 'f"{' * 250_000 + "a" + '}"' * 250_000,
    "t-strings": "x = " + 't"{' * 250_000 + "a" + '}"' * 250_000,
    "patterns": "match x:\n case " + "[" * 600_000 + "a" + "]" * 600_000 + ": pass",
    "unclosed": "x = " + "(" * 1_000_000,
    "precedence": "x = " + ("(" + LADDER) * 60_000 + "a" + ")" * 60_000,
    "keywords": "x = " + "f(a=" * 300_000 + "0" + ")" * 300_000,
    "comprehensions": "x = " + "[x for x in " * 200_000 + "y" + "]" * 200_000,
}

#: Each extension function, as a call on ``modules``, the older single-file one included (an older pytest-impacted
#: calls it; it ran on the caller's thread).
CALLS = {
    "parse_imports_each": "_rust.rust_parse_imports_each(modules, True)",
    "parse_all_dynamic_imports": "_rust.rust_parse_all_dynamic_imports(modules, TABLE)",
    "parse_all_imports": "_rust.rust_parse_all_imports(modules)",
    "parse_all_imports_split": "_rust.rust_parse_all_imports_split(modules)",
    "parse_file_imports": "[pytest_impacted_rs.parse_file_imports(*module) for module in modules]",
}


@pytest.mark.skipif(not _rust.RUST_PARSES_EACH, reason="pytest-impacted-rs is not installed, or predates the fix")
@pytest.mark.parametrize("call", CALLS.values(), ids=CALLS.keys())
def test_no_extension_function_crashes_on_deep_nesting(tmp_path, call):
    """Every nesting, in one batch (several files, so rayon's threads run it), in a subprocess: an overflow kills the
    process. The functions that can hand a file back hand back each (``None``)."""
    paths = []
    for name, source in [*NESTINGS.items(), ("plain", "")]:
        path = tmp_path / f"{name.replace(' ', '_')}.py"
        path.write_text(HEADER + source + "\n")
        paths.append(str(path))
    script = textwrap.dedent(f"""
        import pytest_impacted_rs
        from pytest_impacted import _rust
        from pytest_impacted.dynamic_imports import TABLE
        modules = [(path, f"app.m{{index}}", False) for index, path in enumerate({paths!r})]
        print(repr({call}))
    """)

    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=300, check=False)

    assert result.returncode == 0, f"exit {result.returncode}: {result.stderr[-2000:]}"
    if "each" in call or "dynamic" in call:
        assert result.stdout.count("None") == len(NESTINGS), result.stdout[-500:]


@needs_each
def test_the_extension_hands_back_what_it_will_not_parse(tmp_path):
    """``None`` for the Python backend to read: a source nested too deep, one ruff rejects, one not UTF-8, one too
    large, one unreadable."""
    files = {
        "plain.py": b"import os\n",
        "deep.py": nested(IN_POOL).encode(),
        "invalid.py": b"import os\nx = (\n",
        "latin1.py": b"# -*- coding: latin-1 -*-\nimport os  # caf\xe9\n",
        "large.py": b"import os\n" + b"# padding padding padding padding padding padding\n" * 90_000,  # over 4 MiB
    }
    for name, content in files.items():
        (tmp_path / name).write_bytes(content)
    modules = [(str(tmp_path / name), name.removesuffix(".py"), False) for name in [*files, "missing.py"]]

    each = _rust.rust_parse_imports_each(modules, False)

    assert each == [(["os"], []), None, None, None, None, None]


@needs_each
@pytest.mark.parametrize(
    "source",
    [
        pytest.param("import os\nf(a=1, a=2)\n", id="a repeated keyword"),
        pytest.param("import os\nclass C(metaclass=a, metaclass=b): pass\n", id="a repeated metaclass"),
        pytest.param("import os\nx = " + "a if c else " * 203 + "a\n", id="203 nested conditionals"),
        pytest.param(nested(IN_POOL - 1), id="as deep as the pool takes"),
        pytest.param(indented(IN_POOL - 2), id="indented"),
        pytest.param(nested(IN_POOL - 1, "(" + LADDER, ")"), id="climbing every precedence level at each"),
        pytest.param(nested(1, "(", ")", " + ".join(["a"] * 60_000)), id="a binary chain counts once"),
        pytest.param("import os\nx = f" + "()" * 60_000 + "\n", id="a closed bracket counts no more"),
        pytest.param(nested(IN_POOL - 1, "-", ""), id="prefix operators count each"),
    ],
)
def test_the_extension_reads_what_its_stack_takes(tmp_path, source):
    """What ruff 0.16 refused (its parser's recursion stopped at 202 levels, and it rejected the compiler's errors)
    the extension reads, up to the deepest ``depth.rs`` lets its pool parse. The deepest of 10,260 files across
    sympy, Django, pydantic, textual, numpy and the standard library counted 1,625 (sympy's generated tables)."""
    (tmp_path / "deep.py").write_text(source)

    assert _rust.rust_parse_imports_each([(str(tmp_path / "deep.py"), "app.deep", False)], False) == [(["os"], [])]


@needs_each
@pytest.mark.parametrize(
    "source",
    [
        pytest.param(nested(IN_POOL), id="one level too deep"),
        pytest.param(indented(IN_POOL - 1), id="indented"),
        pytest.param(nested(IN_POOL, "a ** ", ""), id="** nests to the right"),
        pytest.param("import os\nx = [" + "-1, " * IN_POOL + "]\n", id="a long list of negative numbers"),
    ],
)
def test_the_extension_hands_back_a_line_nested_deeper(tmp_path, source):
    """One level past the limit, or a count that overstates the nesting (a prefix operator stays counted to the end
    of its line): handed back, which only costs speed — the Python backend reads it."""
    (tmp_path / "deep.py").write_text(source)

    assert _rust.rust_parse_imports_each([(str(tmp_path / "deep.py"), "app.deep", False)], False) == [None]


FILES = {
    "app/__init__.py": "",
    "app/core.py": "def f():\n    return 1\n",
}


@pytest.mark.parametrize(
    "source",
    [
        pytest.param("x = " + "a if c else " * 203 + "a\n", id="203 nested conditionals (ruff 0.16 refused them)"),
        pytest.param("x = [" + "-1, " * 5_000 + "]\n", id="5,000 negative numbers (the extension hands them back)"),
        pytest.param("x = " + " + ".join(["a"] * 2_500) + "\n", id="a 2,500-term + chain (astroid gave up at 500)"),
        pytest.param("x = f" + ".a" * 2_500 + "\n", id="a 2,500-link attribute chain"),
    ],
)
@pytest.mark.parametrize("ignore_type_checking_imports", [False, True], ids=["", "type-only ignored"])
@pytest.mark.usefixtures("backend_handing_back")
def test_a_source_one_parser_gives_up_on_keeps_its_imports(tmp_path, source, ignore_type_checking_imports):
    """CPython compiles each of these: its imports are real, so neither backend may lose them, nor crash."""
    write_files(tmp_path, {**FILES, "tests/test_deep.py": f"from app.core import f\n{source}"})

    dep_tree = graph.build_dep_tree(
        "app", tests_package="tests", root_dir=tmp_path, ignore_type_checking_imports=ignore_type_checking_imports
    )

    assert dep_tree.has_edge("app.core", "tests.test_deep")


@pytest.mark.skipif(_rust.RUST_AVAILABLE and not _rust.RUST_PARSES_EACH, reason="an extension before 0.41 crashes")
@pytest.mark.parametrize("ignore_type_checking_imports", [False, True], ids=["", "type-only ignored"])
def test_a_deep_module_through_the_whole_run(tmp_path, ignore_type_checking_imports):
    """End to end in a subprocess, with whichever backend is installed: no crash, and the plain module still links."""
    write_files(
        tmp_path,
        {
            **FILES,
            "app/generated.py": chain(60_000),
            "tests/test_core.py": "from app.core import f\n",
            "tests/test_generated.py": "import app.generated\n",
        },
    )
    script = textwrap.dedent(f"""
        from pytest_impacted import graph
        tree = graph.build_dep_tree("app", tests_package="tests", root_dir={str(tmp_path)!r},
                                    ignore_type_checking_imports={ignore_type_checking_imports})
        assert tree.has_edge("app.core", "tests.test_core"), sorted(tree.edges)
        assert tree.has_edge("app.generated", "tests.test_generated"), sorted(tree.edges)
    """)

    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=300, check=False)

    assert result.returncode == 0, f"exit {result.returncode}: {result.stderr[-2000:]}"


@pytest.mark.usefixtures("backend_handing_back")
def test_a_source_in_a_declared_encoding_keeps_its_imports(tmp_path):
    """PEP 263: a latin-1 file declaring so is valid Python. The extension reads UTF-8 only, and hands it back."""
    write_files(tmp_path, FILES)
    (tmp_path / "tests").mkdir()
    legacy = b"# -*- coding: latin-1 -*-\nfrom app.core import f  # caf\xe9\n"
    (tmp_path / "tests" / "test_legacy.py").write_bytes(legacy)

    dep_tree = graph.build_dep_tree("app", tests_package="tests", root_dir=tmp_path)

    assert dep_tree.has_edge("app.core", "tests.test_legacy")


@pytest.mark.parametrize(
    ("deepest", "terms", "type_only"),
    [
        ("a", 800, True),
        ("a", 2_000, True),
        ("a", 2_001, False),
        # A placeholder is no expression to ruff, nor its format spec: ``b`` is one level below the f-string.
        ("f'{b}'", 1_999, True),
        ("f'{b}'", 2_000, False),
        ("f'{c:{b}}'", 1_999, True),
        ("f'{c:{b}}'", 2_000, False),
    ],
)
@pytest.mark.parametrize("import_backend", ["rust", "python"], indirect=True)
def test_a_type_only_import_in_a_deep_source(tmp_path, import_backend, deepest, terms, type_only):
    """Both backends tell type-only imports apart down to the same depth (``DEEPEST``, 2,000 nested expressions:
    a chain of 2,001 terms nests its first one 2,000 deep), and past it keep every import, the safe side. astroid
    gave up near 500, which kept a 500 to 2,000-deep file's type-only edges in Python alone."""
    source = (
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from app.core import f\n\n"
        "def g(h: 'f'):\n    pass\n\nx = " + " + ".join([deepest] + ["a"] * (terms - 1)) + "\n"
    )
    write_files(tmp_path, {**FILES, "app/user.py": source, "tests/test_user.py": "import app.user\n"})

    dep_tree = graph.build_dep_tree("app", tests_package="tests", root_dir=tmp_path, ignore_type_checking_imports=True)

    assert dep_tree.has_edge("app.core", "app.user") is not type_only


@pytest.mark.skipif(not _rust.RUST_AVAILABLE, reason="pytest-impacted-rs is not installed")
@pytest.mark.parametrize("function", ["rust_parse_all_imports", "rust_parse_all_imports_split"])
def test_the_older_functions_still_read_a_large_file(tmp_path, function):
    """An older pytest-impacted calls these, and cannot read a file handed back: they read it, however large."""
    (tmp_path / "generated.py").write_bytes(b"import os\n" + b"x = 1\n" * 800_000)  # 4.8 MB, over the cap

    found = getattr(_rust, function)([(str(tmp_path / "generated.py"), "app.generated", False)])

    imports = found["app.generated"]
    assert (imports if function == "rust_parse_all_imports" else imports[0]) == ["os"]


@pytest.mark.parametrize("codec", ["punycode", "nosuch"])
def test_a_source_declaring_a_codec_it_cannot_be_read_with_imports_nothing(tmp_path, codec):
    """A cookie naming a codec that fails, or none Python knows: unreadable, logged — never a failed run."""
    (tmp_path / "odd.py").write_bytes(f"# -*- coding: {codec} -*-\nimport os  # \xe9\n".encode("latin-1"))

    assert parsing.parse_file_imports(str(tmp_path / "odd.py"), "app.odd") == []
