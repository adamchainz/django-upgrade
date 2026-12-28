"""
Replace no-arg get_connection() calls with mailers.default, and remove
inline connection=get_connection() kwargs from mail sending functions:
https://docs.djangoproject.com/en/6.1/howto/mailers-migration/#replacing-get-connection-and-connection-arguments
"""

from __future__ import annotations

import ast
from collections.abc import Iterable
from functools import partial
from weakref import WeakKeyDictionary

from tokenize_rt import Offset, Token

from django_upgrade.ast import (
    ast_start_offset,
    get_module_names,
    is_rewritable_import_from,
)
from django_upgrade.data import Fixer, State, TokenFunc
from django_upgrade.tokens import (
    CODE,
    OP,
    find,
    find_call_arg,
    find_last_token,
    parse_call_args,
    remove_call_arg,
    update_import_names,
)

fixer = Fixer(
    __name__,
    min_version=(6, 1),
)

MAIL_MODULE = "django.core.mail"
CORE_MODULE = "django.core"
MAIL_NAME = "mail"
GET_CONNECTION = "get_connection"
MAILERS = "mailers"

MAIL_SEND_FUNCTIONS = frozenset(
    {
        "send_mail",
        "send_mass_mail",
        "mail_admins",
        "mail_managers",
    }
)


@fixer.register(ast.ImportFrom)
def visit_ImportFrom(
    state: State,
    node: ast.ImportFrom,
    parents: tuple[ast.AST, ...],
) -> Iterable[tuple[Offset, TokenFunc]]:
    if (
        node.module == MAIL_MODULE
        and is_rewritable_import_from(node)
        and any(
            alias.name == GET_CONNECTION and alias.asname is None
            for alias in node.names
        )
    ):
        module = parents[0]
        assert isinstance(module, ast.Module)
        unrewritable, standalone_no_arg = _direct_get_connection_usage(module)
        if unrewritable == 0 and not (
            standalone_no_arg > 0 and not _mailers_name_available(module)
        ):
            if standalone_no_arg > 0:
                name_map: dict[str, str] = {GET_CONNECTION: MAILERS}
            else:
                name_map = {GET_CONNECTION: ""}
            yield (
                ast_start_offset(node),
                partial(update_import_names, node=node, name_map=name_map),
            )


@fixer.register(ast.Call, names=(*MAIL_SEND_FUNCTIONS, GET_CONNECTION))
def visit_Call(
    state: State,
    node: ast.Call,
    parents: tuple[ast.AST, ...],
) -> Iterable[tuple[Offset, TokenFunc]]:
    # Replace mail.get_connection() → mail.mailers.default
    if (
        isinstance(node.func, ast.Attribute)
        and node.func.attr == GET_CONNECTION
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == MAIL_NAME
        and MAIL_NAME in state.from_imports[CORE_MODULE]
        and len(node.args) == 0
        and len(node.keywords) == 0
        and not _is_inline_connection_kwarg(parents)
    ):
        yield (
            ast_start_offset(node),
            partial(
                replace_call,
                node=node,
                new_src=f"{MAIL_NAME}.{MAILERS}.default",
            ),
        )

    # Replace get_connection() → mailers.default (direct import form)
    elif (
        isinstance(node.func, ast.Name)
        and node.func.id == GET_CONNECTION
        and GET_CONNECTION in state.from_imports[MAIL_MODULE]
        and len(node.args) == 0
        and len(node.keywords) == 0
        and not _is_inline_connection_kwarg(parents)
    ):
        module = parents[0]
        assert isinstance(module, ast.Module)
        unrewritable, _ = _direct_get_connection_usage(module)
        if unrewritable == 0 and _mailers_name_available(module):
            yield (
                ast_start_offset(node),
                partial(
                    replace_call,
                    node=node,
                    new_src=f"{MAILERS}.default",
                ),
            )

    # Remove connection=get_connection() kwarg from mail send functions
    elif (
        isinstance(node.func, ast.Name)
        and node.func.id in MAIL_SEND_FUNCTIONS
        and node.func.id in state.from_imports[MAIL_MODULE]
    ) or (
        isinstance(node.func, ast.Attribute)
        and node.func.attr in MAIL_SEND_FUNCTIONS
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == MAIL_NAME
        and MAIL_NAME in state.from_imports[CORE_MODULE]
    ):
        for kw in node.keywords:
            if kw.arg == "connection" and _is_no_arg_get_connection(kw.value, state):
                yield (
                    ast_start_offset(node),
                    partial(
                        remove_connection_kwarg,
                        node=node,
                        kwarg=kw,
                    ),
                )
                break


_imported_names_cache: WeakKeyDictionary[ast.Module, dict[str, frozenset[str]]] = (
    WeakKeyDictionary()
)


def _imported_names(module: ast.Module, module_name: str) -> frozenset[str]:
    """
    Return the names imported from module_name with ``from module_name import name``.

    Read from the module's own imports rather than State.from_imports, which is
    only populated as the tree is walked and so misses imports that appear after
    the node being visited.
    """
    try:
        cache = _imported_names_cache[module]
    except KeyError:
        cache = {}
        _imported_names_cache[module] = cache
    try:
        return cache[module_name]
    except KeyError:
        pass
    names = frozenset(
        alias.name
        for node in ast.walk(module)
        if isinstance(node, ast.ImportFrom)
        and node.level == 0
        and node.module == module_name
        for alias in node.names
        if alias.asname is None and alias.name != "*"
    )
    cache[module_name] = names
    return names


def _mailers_name_available(module: ast.Module) -> bool:
    """
    Return True when introducing the bare name ``mailers`` is safe, that is the
    module does not bind the name itself or already imports the Django mailers.
    """
    return MAILERS not in get_module_names(module) or MAILERS in _imported_names(
        module, MAIL_MODULE
    )


def _is_inline_connection_kwarg(parents: tuple[ast.AST, ...]) -> bool:
    """Return True if the node is a connection= kwarg in a mail send function call."""
    if not (
        len(parents) >= 2
        and isinstance(parents[-1], ast.keyword)
        and parents[-1].arg == "connection"
        and isinstance(parents[-2], ast.Call)
    ):
        return False
    module = parents[0]
    assert isinstance(module, ast.Module)
    func = parents[-2].func
    if isinstance(func, ast.Name):
        return func.id in MAIL_SEND_FUNCTIONS and func.id in _imported_names(
            module, MAIL_MODULE
        )
    return (
        isinstance(func, ast.Attribute)
        and func.attr in MAIL_SEND_FUNCTIONS
        and isinstance(func.value, ast.Name)
        and func.value.id == MAIL_NAME
        and MAIL_NAME in _imported_names(module, CORE_MODULE)
    )


_direct_get_connection_usage_cache: WeakKeyDictionary[ast.Module, tuple[int, int]] = (
    WeakKeyDictionary()
)


def _direct_get_connection_usage(
    module: ast.Module,
) -> tuple[int, int]:
    """
    Walk the module counting usages of get_connection via direct import
    (Name('get_connection') references).

    Returns (unrewritable_count, standalone_no_arg_count).
    'unrewritable' counts calls with arguments and bare (non-call) references.
    'standalone' means not used as an inline connection= kwarg in a mail function.
    """
    try:
        return _direct_get_connection_usage_cache[module]
    except KeyError:
        pass

    unrewritable = 0
    standalone_no_arg = 0

    stack: list[tuple[ast.AST, tuple[ast.AST, ...]]] = [(module, ())]
    while stack:
        node, parents = stack.pop()
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == GET_CONNECTION
        ):
            if len(node.args) > 0 or len(node.keywords) > 0:
                unrewritable += 1
            elif not _is_inline_connection_kwarg(parents):
                standalone_no_arg += 1
        elif (
            isinstance(node, ast.Name)
            and node.id == GET_CONNECTION
            and not (
                parents
                and isinstance(parents[-1], ast.Call)
                and parents[-1].func is node
            )
        ):
            # Bare reference, e.g. assigned to a variable
            unrewritable += 1
        subparents = parents + (node,)
        for child in ast.iter_child_nodes(node):
            stack.append((child, subparents))

    result = unrewritable, standalone_no_arg
    _direct_get_connection_usage_cache[module] = result
    return result


def _is_no_arg_get_connection(node: ast.expr, state: State) -> bool:
    """Return True if node is a no-arg get_connection() call (either import form)."""
    return (
        isinstance(node, ast.Call)
        and len(node.args) == 0
        and len(node.keywords) == 0
        and (
            (
                isinstance(node.func, ast.Name)
                and node.func.id == GET_CONNECTION
                and GET_CONNECTION in state.from_imports[MAIL_MODULE]
            )
            or (
                isinstance(node.func, ast.Attribute)
                and node.func.attr == GET_CONNECTION
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == MAIL_NAME
                and MAIL_NAME in state.from_imports[CORE_MODULE]
            )
        )
    )


def replace_call(tokens: list[Token], i: int, *, node: ast.Call, new_src: str) -> None:
    j = find_last_token(tokens, i, node=node)
    tokens[i : j + 1] = [Token(name=CODE, src=new_src)]


def remove_connection_kwarg(
    tokens: list[Token], i: int, *, node: ast.Call, kwarg: ast.keyword
) -> None:
    open_paren = find(tokens, i, name=OP, src="(")
    func_args, _ = parse_call_args(tokens, open_paren)

    start_idx, end_idx = find_call_arg(tokens, func_args, kwarg)
    remove_call_arg(tokens, start_idx, end_idx)
