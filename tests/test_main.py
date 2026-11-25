from __future__ import annotations

import ast
import gc
import io
import re
import subprocess
import sys
from collections.abc import Callable, Generator, Iterable
from contextlib import chdir
from textwrap import dedent
from unittest import mock

import pytest
from tokenize_rt import UNIMPORTANT_WS, Offset, Token, src_to_tokens

from django_upgrade import __main__  # noqa: F401
from django_upgrade.ast import ast_start_offset
from django_upgrade.data import FIXERS, Fixer, Settings, State, TokenFunc
from django_upgrade.main import (
    apply_fixers,
    fixup_dedent_tokens,
    gc_threshold,
    get_target_version,
    main,
)
from django_upgrade.tokens import DEDENT


def test_main_no_files(capsys):
    """
    Main should fail without any files as argument
    """
    with pytest.raises(SystemExit) as excinfo:
        main([])

    assert excinfo.value.code == 2
    out, err = capsys.readouterr()
    assert "error: the following arguments are required: filenames\n" in err
    assert out == ""


def test_main_help():
    with pytest.raises(SystemExit) as excinfo:
        main(["--help"])

    assert excinfo.value.code == 0


def test_main_help_subprocess():
    proc = subprocess.run(
        [sys.executable, "-m", "django_upgrade", "--help"],
        check=True,
        capture_output=True,
    )

    assert proc.stdout.startswith(b"usage: django-upgrade ")


def test_main_version(capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(["--version"])

    out, err = capsys.readouterr()

    assert excinfo.value.code == 0
    assert re.fullmatch(r"\d+\.\d+\.\d+\n", out)
    assert err == ""


def test_main_syntax_error(tmp_path):
    path = tmp_path / "example.py"
    path.write_text("print 1\n")

    result = main([str(path)])

    assert result == 0


def test_main_non_utf8_bytes(tmp_path, capsys):
    path = tmp_path / "example.py"
    path.write_bytes("# -*- coding: cp1252 -*-\nx = €\n".encode("cp1252"))

    result = main([str(path)])

    assert result == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert err == f"{path} is non-utf-8 (not supported)\n"


def test_main_file(tmp_path, capsys):
    path = tmp_path / "example.py"
    path.write_text("from django.core.paginator import QuerySetPaginator\n")

    result = main([str(path)])

    assert result == 1
    out, err = capsys.readouterr()
    assert err == f"Rewriting {path}\n"
    assert path.read_text() == "from django.core.paginator import Paginator\n"


def test_main_restores_gc_threshold(tmp_path):
    path = tmp_path / "example.py"
    path.write_text("x = 1\n")
    before = gc.get_threshold()

    main([str(path)])

    assert gc.get_threshold() == before


def test_gc_threshold():
    before = gc.get_threshold()

    with gc_threshold(12_345):
        assert gc.get_threshold() == (12_345, *before[1:])

    assert gc.get_threshold() == before


def test_gc_threshold_exception():
    before = gc.get_threshold()

    with pytest.raises(ValueError), gc_threshold(12_345):
        raise ValueError()

    assert gc.get_threshold() == before


def test_main_check(tmp_path, capsys):
    initial_contents = "from django.core.paginator import QuerySetPaginator\n"
    path = tmp_path / "example.py"
    path.write_text(initial_contents)

    result = main(["--check", str(path)])

    assert result == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert err == f"Would rewrite {path}\n"
    # Contents should be unchanged:
    assert path.read_text() == initial_contents


def test_main_check_stdin(capsys):
    contents = b"from django.core.paginator import QuerySetPaginator\n"
    stdin = io.TextIOWrapper(io.BytesIO(contents), "UTF-8")

    with mock.patch.object(sys, "stdin", stdin):
        result = main(["--check", "-"])

    assert result == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert err == "Would rewrite stdin\n"


def test_main_exit_zero_even_if_changed(tmp_path, capsys):
    path = tmp_path / "example.py"
    path.write_text("from django.core.paginator import QuerySetPaginator\n")

    result = main(["--exit-zero-even-if-changed", str(path)])

    assert result == 0
    out, err = capsys.readouterr()
    assert err == f"Rewriting {path}\n"
    assert path.read_text() == "from django.core.paginator import Paginator\n"


def test_main_stdin_no_changes(capsys):
    stdin = io.TextIOWrapper(io.BytesIO(b'print("hi")\n'), "UTF-8")

    with mock.patch.object(sys, "stdin", stdin):
        result = main(["-"])

    assert result == 0
    out, err = capsys.readouterr()
    assert out == 'print("hi")\n'
    assert err == ""


def test_main_stdin_with_changes(capsys):
    input_ = "from django.core.paginator import QuerySetPaginator\n"
    stdin = io.TextIOWrapper(io.BytesIO(input_.encode()), "UTF-8")

    with mock.patch.object(sys, "stdin", stdin):
        result = main(["-"])

    assert result == 0
    out, err = capsys.readouterr()
    assert out == "from django.core.paginator import Paginator\n"
    assert err == ""


@pytest.mark.parametrize(
    "string,expected",
    [
        ("1.7", (1, 7)),
        ("2.2", (2, 2)),
        ("3.2", (3, 2)),
        ("5.2", (5, 2)),
    ],
)
def test_get_target_version_explicit(capsys, string, expected):
    assert get_target_version(string) == expected
    out, err = capsys.readouterr()
    assert out == ""
    assert err == ""


def test_get_target_version_auto_no_pyproject_toml(tmp_path, capsys):
    with chdir(tmp_path):
        assert get_target_version("auto") == (2, 2)

    out, err = capsys.readouterr()
    assert out == ""
    assert err == ""


@pytest.mark.parametrize(
    "deps_line,expected",
    [
        ("django>=3.2", (3, 2)),
        ("DJANGO>=3.2", (3, 2)),
        ("Django==4.0", (4, 0)),
        ("django~=4.1.3", (4, 1)),
        ("django>=3.2,<4.0", (3, 2)),
        ("django >= 2.2, <= 3.1", (2, 2)),
        ("django[argon2] >= 5.2", (5, 2)),
        ("django[argon2] >= 5.2, <6", (5, 2)),
        ("django[argon2]>=6,<6.1", (6, 0)),
    ],
)
def test_get_target_version_auto_matched(tmp_path, capsys, deps_line, expected):
    pyproject_content = f"""[project]
dependencies = [
    "{deps_line}",
]
"""
    (tmp_path / "pyproject.toml").write_text(pyproject_content)

    with chdir(tmp_path):
        assert get_target_version("auto") == expected

    out, err = capsys.readouterr()
    assert out == ""
    assert (
        err
        == f"Detected Django version from pyproject.toml: {expected[0]}.{expected[1]}\n"
    )


@pytest.mark.parametrize(
    "deps_line",
    [
        "django-upgrade>=1.0.0",
        "Django>=5.2 ; sys_platform == 'linux'",
        "Django>=5.2, <6.0, !=5.2.1",
        "Django>=0.0",
        "DJANGO[argon2]>=0.0",
    ],
)
def test_get_target_version_auto_unmatched(tmp_path, capsys, deps_line):
    pyproject_content = f"""[project]
dependencies = [
    "{deps_line}",
]
"""
    (tmp_path / "pyproject.toml").write_text(pyproject_content)

    with chdir(tmp_path):
        assert get_target_version("auto") == (2, 2)

    out, err = capsys.readouterr()
    assert out == ""
    assert err == ""


def test_fixup_dedent_tokens():
    code = dedent(
        """\
        if True:
            if True:
                pass
            else:
                pass
        """
    )
    tokens = src_to_tokens(code)

    assert tokens[14].name == UNIMPORTANT_WS
    assert tokens[15].name == DEDENT

    fixup_dedent_tokens(tokens)

    assert tokens[14].name == DEDENT
    assert tokens[15].name == UNIMPORTANT_WS


def test_main_only(tmp_path, capsys):
    """
    Main with --only runs that fixer only.
    """
    path = tmp_path / "example.py"
    path.write_text(
        # For queryset_paginator, will change
        "from django.core.paginator import QuerySetPaginator\n"
        # For request_headers, will not change
        "request.META['HTTP_ACCEPT_ENCODING']\n"
    )

    result = main(["--only", "queryset_paginator", str(path)])

    assert result == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert err == f"Rewriting {path}\n"
    assert path.read_text() == (
        "from django.core.paginator import Paginator\n"
        "request.META['HTTP_ACCEPT_ENCODING']\n"
    )


def test_main_only_multiple(tmp_path, capsys):
    """
    Main with multiple --only options selects multiple fixers.
    """
    path = tmp_path / "example.py"
    path.write_text(
        # For queryset_paginator, will change
        "from django.core.paginator import QuerySetPaginator\n"
        # For request_headers, will change
        "request.META['HTTP_ACCEPT_ENCODING']\n"
        # For timezone_fixedoffset, will not change
        "from django.utils.timezone import FixedOffset\n"
        'FixedOffset(120, "Super time")\n'
    )

    result = main(
        ["--only", "queryset_paginator", "--only", "request_headers", str(path)]
    )

    assert result == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert err == f"Rewriting {path}\n"
    assert path.read_text() == (
        "from django.core.paginator import Paginator\n"
        "request.headers['accept-encoding']\n"
        "from django.utils.timezone import FixedOffset\n"
        'FixedOffset(120, "Super time")\n'
    )


def test_main_only_nonexistent_fixer(capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(["--only", "nonexistent", "example.py"])

    assert excinfo.value.code == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert "error: argument --only: Unknown fixer: 'nonexistent'\n" in err


def test_main_skip(tmp_path, capsys):
    """
    Main with --skip does not run that fixer.
    """
    path = tmp_path / "example.py"
    source = "from django.core.paginator import QuerySetPaginator\n"
    path.write_text(source)

    result = main(["--skip", "queryset_paginator", str(path)])

    assert result == 0
    out, err = capsys.readouterr()
    assert out == ""
    assert err == ""
    assert path.read_text() == source


def test_main_skip_multiple(tmp_path, capsys):
    """
    Main with multiple --skip options does not run those fixers.
    """
    path = tmp_path / "example.py"
    path.write_text(
        # For queryset_paginator, will not change
        "from django.core.paginator import QuerySetPaginator\n"
        # For request_headers, will not change
        "request.META['HTTP_ACCEPT_ENCODING']\n"
        # For timezone_fixedoffset, will change
        "from django.utils.timezone import FixedOffset\n"
        'FixedOffset(120, "Super time")\n'
    )

    result = main(
        ["--skip", "queryset_paginator", "--skip", "request_headers", str(path)]
    )

    assert result == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert err == f"Rewriting {path}\n"
    assert path.read_text() == (
        "from django.core.paginator import QuerySetPaginator\n"
        "request.META['HTTP_ACCEPT_ENCODING']\n"
        "from datetime import timedelta, timezone\n"
        'timezone(timedelta(minutes=120), "Super time")\n'
    )


def test_main_skip_nonexistent_fixer(capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(["--skip", "nonexistent", "example.py"])

    assert excinfo.value.code == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert "error: argument --skip: Unknown fixer: 'nonexistent'\n" in err


def test_main_list_fixers(tmp_path, capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(["--list-fixers"])

    assert excinfo.value.code == 0
    out, err = capsys.readouterr()
    assert out.startswith("admin_allow_tags\n")
    assert err == ""


def test_main_list_fixers_filename(tmp_path, capsys):
    """
    Main with --list-fixers does not change files.
    """
    path = tmp_path / "example.py"
    source = "from django.core.paginator import QuerySetPaginator\n"
    path.write_text(source)

    with pytest.raises(SystemExit) as excinfo:
        main(["--list-fixers", str(path)])

    assert excinfo.value.code == 0
    # No change
    assert path.read_text() == source


@pytest.fixture
def make_fixer() -> Generator[Callable[..., Fixer]]:
    """
    Make temporary fixers that rewrite names per the given mapping, where
    mapping a name to itself enqueues a token function that changes nothing.
    """
    made: list[Fixer] = []

    def make(name: str, min_version: tuple[int, int], renames: dict[str, str]) -> Fixer:
        fixer = Fixer(f"tests.{name}", min_version=min_version)
        made.append(fixer)

        @fixer.register(ast.Name, names=renames)
        def visit_Name(
            state: State, node: ast.Name, parents: tuple[ast.AST, ...]
        ) -> Iterable[tuple[Offset, TokenFunc]]:
            def rename(tokens: list[Token], i: int) -> None:
                tokens[i] = tokens[i]._replace(src=renames[node.id])

            yield ast_start_offset(node), rename

        return fixer

    try:
        yield make
    finally:
        for fixer in made:
            del FIXERS[fixer.name]


def test_apply_fixers_order(make_fixer):
    """
    When several fixers have changes, the one with the lowest minimum
    version, then name, applies first.
    """
    make_fixer("c_fixer", (2, 0), {"x": "by_c"})
    make_fixer("b_fixer", (2, 0), {"x": "by_b"})
    make_fixer("a_fixer", (3, 0), {"x": "by_a"})
    settings = Settings(
        target_version=(5, 0), only_fixers={"a_fixer", "b_fixer", "c_fixer"}
    )

    result = apply_fixers("x\n", settings, "example.py")

    assert result == "by_b\n"


def test_apply_fixers_multiple_passes(make_fixer):
    """
    When several fixers have changes, they apply in separate passes, each
    seeing the output of the previous ones.
    """
    make_fixer("a_fixer", (1, 0), {"a": "b", "x": "x2"})
    make_fixer("b_fixer", (2, 0), {"b": "c", "y": "y2"})
    make_fixer("c_fixer", (3, 0), {"c": "d", "z": "z2"})
    settings = Settings(
        target_version=(5, 0), only_fixers={"a_fixer", "b_fixer", "c_fixer"}
    )

    result = apply_fixers("a\nx\ny\nz\n", settings, "example.py")

    assert result == "d\nx2\ny2\nz2\n"


def test_apply_fixers_revisits_after_sole_fixer(make_fixer):
    """
    Changes from one fixer can lead to changes from another, even when it
    initially had none.
    """
    make_fixer("a_fixer", (2, 0), {"a": "b"})
    make_fixer("b_fixer", (1, 0), {"b": "c"})
    settings = Settings(target_version=(5, 0), only_fixers={"a_fixer", "b_fixer"})

    result = apply_fixers("a\n", settings, "example.py")

    assert result == "c\n"


def test_apply_fixers_skips_fixer_without_changes(make_fixer):
    """
    A fixer whose token functions change nothing does not block later fixers.
    """
    make_fixer("a_fixer", (1, 0), {"a": "a"})
    make_fixer("b_fixer", (2, 0), {"b": "c"})
    make_fixer("c_fixer", (3, 0), {"a": "a"})
    settings = Settings(
        target_version=(5, 0), only_fixers={"a_fixer", "b_fixer", "c_fixer"}
    )

    result = apply_fixers("a\nb\n", settings, "example.py")

    assert result == "a\nc\n"


def test_apply_fixers_no_fixer_changes(make_fixer, capsys):
    make_fixer("a_fixer", (1, 0), {"a": "a"})
    make_fixer("b_fixer", (2, 0), {"a": "a"})
    settings = Settings(target_version=(5, 0), only_fixers={"a_fixer", "b_fixer"})

    result = apply_fixers("a\n", settings, "example.py")

    assert result == "a\n"
    assert capsys.readouterr() == ("", "")


def test_apply_fixers_loop(make_fixer, capsys):
    """
    Fixers that undo each other's changes leave the source unchanged, with a
    warning naming them.
    """
    make_fixer("a_fixer", (1, 0), {"a": "b"})
    make_fixer("b_fixer", (2, 0), {"b": "c"})
    make_fixer("c_fixer", (3, 0), {"c": "b"})
    settings = Settings(
        target_version=(5, 0), only_fixers={"a_fixer", "b_fixer", "c_fixer"}
    )

    result = apply_fixers("a\n", settings, "example.py")

    assert result == "a\n"
    assert capsys.readouterr() == (
        "",
        "example.py: not changed because fixers kept undoing each other's"
        + " changes: b_fixer, c_fixer. Please report this as a bug.\n",
    )


def test_apply_fixers_invalid_syntax(make_fixer, capsys):
    """
    A fixer that produces invalid syntax leaves the source unchanged, with a
    warning naming it.
    """
    make_fixer("a_fixer", (1, 0), {"a": "b"})
    make_fixer("b_fixer", (2, 0), {"b": "("})
    settings = Settings(target_version=(5, 0), only_fixers={"a_fixer", "b_fixer"})

    result = apply_fixers("a\n", settings, "example.py")

    assert result == "a\n"
    assert capsys.readouterr() == (
        "",
        "example.py: not changed because fixer b_fixer produced invalid syntax."
        + " Please report this as a bug.\n",
    )


def test_apply_fixers_never_finishing(make_fixer, capsys):
    """
    Fixers that keep making changes leave the source unchanged, with a
    warning naming them.
    """
    make_fixer("a_fixer", (1, 0), {"a": "b"})
    fixer = make_fixer("b_fixer", (2, 0), {})

    @fixer.register(ast.Name)
    def visit_Name(
        state: State, node: ast.Name, parents: tuple[ast.AST, ...]
    ) -> Iterable[tuple[Offset, TokenFunc]]:
        def extend(tokens: list[Token], i: int) -> None:
            tokens[i] = tokens[i]._replace(src=tokens[i].src + "_")

        yield ast_start_offset(node), extend

    settings = Settings(target_version=(5, 0), only_fixers={"a_fixer", "b_fixer"})

    result = apply_fixers("a\n", settings, "example.py")

    assert result == "a\n"
    assert capsys.readouterr() == (
        "",
        "example.py: not changed because fixers did not finish: b_fixer."
        + " Please report this as a bug.\n",
    )


def test_main_loop_stdin(make_fixer, capsys):
    make_fixer("a_fixer", (1, 0), {"a": "b"})
    make_fixer("b_fixer", (2, 0), {"b": "a"})
    stdin = io.TextIOWrapper(io.BytesIO(b"a\n"), "UTF-8")

    with mock.patch.object(sys, "stdin", stdin):
        result = main(["--only", "a_fixer", "--only", "b_fixer", "-"])

    assert result == 0
    assert capsys.readouterr() == (
        "a\n",
        "stdin: not changed because fixers kept undoing each other's changes:"
        + " a_fixer, b_fixer. Please report this as a bug.\n",
    )
