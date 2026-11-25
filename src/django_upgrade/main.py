from __future__ import annotations

import argparse
import gc
import re
import sys
import tomllib
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from importlib import metadata
from typing import Any, cast

from tokenize_rt import (
    UNIMPORTANT_WS,
    Token,
    reversed_enumerate,
    src_to_tokens,
    tokens_to_src,
)

from django_upgrade.ast import ast_parse
from django_upgrade.data import FIXERS, Settings, TokenFuncs, visit
from django_upgrade.tokens import DEDENT

SUPPORTED_TARGET_VERSIONS = {
    (1, 7),
    (1, 8),
    (1, 9),
    (1, 10),
    (1, 11),
    (2, 0),
    (2, 1),
    (2, 2),
    (3, 0),
    (3, 1),
    (3, 2),
    (4, 0),
    (4, 1),
    (4, 2),
    (5, 0),
    (5, 1),
    (5, 2),
    (6, 0),
    (6, 1),
}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="django-upgrade")
    parser.suggest_on_error = True
    parser.add_argument(
        "filenames", nargs="+", help="Filenames to fix, or '-' for stdin."
    )
    parser.add_argument(
        "--target-version",
        default="auto",
        choices=[
            "auto",
            *[f"{major}.{minor}" for major, minor in sorted(SUPPORTED_TARGET_VERSIONS)],
        ],
        help="The version of Django to target.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Only output files to change, do not change files.",
    )
    parser.add_argument(
        "--exit-zero-even-if-changed",
        action="store_true",
        help="Exit with a zero return code even if files have changed.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=metadata.version("django-upgrade"),
        help="Show the version number and exit.",
    )
    parser.add_argument(
        "--only",
        action="append",
        type=fixer_type,
        help="Run only the selected fixers.",
    )
    parser.add_argument(
        "--skip",
        action="append",
        type=fixer_type,
        help="Skip the selected fixers.",
    )
    parser.add_argument(
        "--list-fixers", nargs=0, action=ListFixersAction, help="List all fixer names."
    )

    args = parser.parse_args(argv)

    settings = Settings(
        target_version=get_target_version(args.target_version),
        only_fixers=set(args.only) if args.only else None,
        skip_fixers=set(args.skip) if args.skip else None,
    )

    ret = 0
    with gc_threshold(250_000):
        for filename in args.filenames:
            ret |= fix_file(
                filename,
                settings,
                exit_zero_even_if_changed=args.exit_zero_even_if_changed,
                check=args.check,
            )

    return ret


@contextmanager
def gc_threshold(threshold0: int) -> Generator[None]:
    """
    Temporarily collect less often: we allocate many short-lived AST nodes and
    tokens that don't form reference cycles.
    """
    old = gc.get_threshold()
    gc.set_threshold(threshold0, *old[1:])
    try:
        yield
    finally:
        gc.set_threshold(*old)


def fixer_type(string: str) -> str:
    if string not in FIXERS:
        raise argparse.ArgumentTypeError(f"Unknown fixer: {string!r}")
    return string


class ListFixersAction(argparse.Action):
    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: str | Sequence[Any] | None,
        option_string: str | None = None,
    ) -> None:
        for name in sorted(FIXERS):
            print(name)
        parser.exit()


def get_target_version(string: str) -> tuple[int, int]:
    default = (2, 2)
    if string != "auto":
        return cast(
            tuple[int, int],
            tuple(int(x) for x in string.split(".", 1)),
        )

    try:
        with open("pyproject.toml", "rb") as fp:
            config = tomllib.load(fp)
    except FileNotFoundError:
        return default

    deps = config.get("project", {}).get("dependencies", [])
    for dep in deps:
        match = re.fullmatch(
            r"""
            django
            \s*
            (
                \[[^]]+\]
                \s*
            )?
            (?:==|~=|>=)
            \s*
            (
                (?P<major>[0-9]+)
                (
                    \.
                    (?P<minor>[0-9]+)
                )?
                (
                    (?:a|b|rc)
                    [0-9]+
                |
                    \.
                    [0-9]+
                |
                )
            )
            (
                \s*,\s*
                (<|<=)
                \s*
                [0-9]+
                (
                    \.
                    [0-9]+
                    (
                        \.
                        [0-9]+
                    )?
                )?
            )?
            """,
            dep.lower(),
            re.VERBOSE,
        )
        if match:
            major = int(match["major"])
            minor = int(match["minor"] or 0)
            if (major, minor) in SUPPORTED_TARGET_VERSIONS:
                print(
                    f"Detected Django version from pyproject.toml: {major}.{minor}",
                    file=sys.stderr,
                )
                return (major, minor)

    return default


def fix_file(
    filename: str,
    settings: Settings,
    exit_zero_even_if_changed: bool,
    check: bool,
) -> int:
    if filename == "-":
        contents_bytes = sys.stdin.buffer.read()
    else:
        with open(filename, "rb") as fb:
            contents_bytes = fb.read()

    try:
        contents_text_orig = contents_text = contents_bytes.decode()
    except UnicodeDecodeError:
        print(f"{filename} is non-utf-8 (not supported)", file=sys.stderr)
        return 1

    contents_text = apply_fixers(contents_text, settings, filename)

    returncode = 0
    if contents_text != contents_text_orig:
        if check:
            display_name = "stdin" if filename == "-" else filename
            print(f"Would rewrite {display_name}", file=sys.stderr)
            returncode = 1
        else:
            if filename == "-":
                print(contents_text, end="")
            else:
                print(f"Rewriting {filename}", file=sys.stderr)
                with open(filename, "w", encoding="UTF-8", newline="") as f:
                    f.write(contents_text)
                if not exit_zero_even_if_changed:
                    returncode = 1
    else:
        if filename == "-" and not check:
            print(contents_text, end="")

    return returncode


# A limit on the number of passes in apply_fixers(), to stop fixers that
# never settle. Far more than real code needs, since each pass applies all of
# one fixer's changes.
MAX_PASSES = 200


def apply_fixers(contents_text: str, settings: Settings, filename: str) -> str:
    """
    Apply fixers to the given source, one fixer at a time.

    Most files need no changes, so each pass visits with all fixers at once.
    Fixers plan their changes against the source as parsed, unaware of each
    other, so applying several at once can clash. Hence, each pass applies
    only the first fixer that changes the source, ordered by minimum Django
    version then name, and passes repeat until no fixer changes the source.

    If fixers misbehave, warn and return the source unchanged.
    """
    contents_text_orig = contents_text
    # Names of the fixers applied so far, in order.
    applied: list[str] = []
    # Maps each source seen to the number of fixers applied to reach it.
    seen = {contents_text: 0}

    def bug(message: str) -> str:
        display_name = "stdin" if filename == "-" else filename
        print(
            f"{display_name}: not changed because {message}."
            + " Please report this as a bug.",
            file=sys.stderr,
        )
        return contents_text_orig

    while True:
        try:
            ast_obj = ast_parse(contents_text)
        except SyntaxError:
            if not applied:
                return contents_text
            return bug(f"fixer {applied[-1]} produced invalid syntax")

        fixer_callbacks = visit(ast_obj, settings, filename)

        # Token functions may decide to do nothing, so try fixers until one
        # changes the source.
        for fixer in sorted(fixer_callbacks, key=lambda f: (f.min_version, f.name)):
            new_text = apply_token_funcs(contents_text, fixer_callbacks[fixer])
            if new_text != contents_text:
                break
        else:
            return contents_text

        contents_text = new_text
        applied.append(fixer.name)

        if contents_text in seen:
            looping = sorted(set(applied[seen[contents_text] :]))
            return bug(
                f"fixers kept undoing each other's changes: {', '.join(looping)}"
            )
        seen[contents_text] = len(applied)

        if len(applied) == MAX_PASSES:
            unsettled = sorted(set(applied[MAX_PASSES // 2 :]))
            return bug(f"fixers did not finish: {', '.join(unsettled)}")


def apply_token_funcs(contents_text: str, callbacks: TokenFuncs) -> str:
    tokens = src_to_tokens(contents_text)

    fixup_dedent_tokens(tokens)

    for i, token in reversed_enumerate(tokens):
        if not token.src:
            continue
        for callback in callbacks.get(token.offset, ()):
            callback(tokens, i)

    # no types for tokenize-rt
    return tokens_to_src(tokens)  # type: ignore [no-any-return]


def fixup_dedent_tokens(tokens: list[Token]) -> None:
    """For whatever reason the DEDENT / UNIMPORTANT_WS tokens are misordered

    | if True:
    |     if True:
    |         pass
    |     else:
    |^    ^- DEDENT
    |+----UNIMPORTANT_WS
    """
    for i, token in enumerate(tokens):
        if token.name == UNIMPORTANT_WS and tokens[i + 1].name == DEDENT:
            tokens[i], tokens[i + 1] = tokens[i + 1], token
