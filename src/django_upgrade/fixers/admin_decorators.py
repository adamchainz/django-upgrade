"""
Update functions with admin attributes attached to use the new decorator forms:

https://docs.djangoproject.com/en/3.2/ref/contrib/admin/actions/#django.contrib.admin.action
https://docs.djangoproject.com/en/3.2/ref/contrib/admin/#django.contrib.admin.display
"""

from __future__ import annotations

import ast
from collections.abc import Iterable
from functools import partial
from typing import Literal

from tokenize_rt import Offset, Token, tokens_to_src

from django_upgrade.ast import ast_start_offset, get_module_names
from django_upgrade.data import Fixer, State, TokenFunc
from django_upgrade.tokens import (
    OP,
    erase_node,
    extract_indent,
    find_last_token,
    insert,
    reverse_find,
)

MODEL_ADMIN_ALIAS = "django_admin"

fixer = Fixer(
    __name__,
    min_version=(3, 2),
)


@fixer.register(ast.Module)
def visit_Module(
    state: State,
    node: ast.Module,
    parents: tuple[ast.AST, ...],
) -> Iterable[tuple[Offset, TokenFunc]]:
    yield from visit_Module_or_ClassDef(state, node, parents)
    if state.looks_like_models_file:
        yield from visit_model_display_methods(state, node)


def visit_model_display_methods(
    state: State, module: ast.Module
) -> Iterable[tuple[Offset, TokenFunc]]:
    # Use an alias so adding this import cannot activate the regular fixer for
    # unrelated functions on the next run. Skip when that alias is already used.
    if MODEL_ADMIN_ALIAS in get_module_names(module) or any(
        isinstance(node, ast.ImportFrom) and node.names[0].name == "*"
        for node in ast.walk(module)
    ):
        return

    # A rebinding could make models.Model refer to an unrelated class.
    for node in ast.walk(module):
        if (
            isinstance(node, ast.Name)
            and node.id == "models"
            and not isinstance(node.ctx, ast.Load)
        ):
            return
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if (alias.asname or alias.name.partition(".")[0]) != "models":
                    continue
                if not (
                    isinstance(node, ast.ImportFrom)
                    and node.module == "django.db"
                    and node.level == 0
                    and node in module.body
                    and alias.name == "models"
                    and alias.asname is None
                ):
                    return
        if (
            isinstance(
                node,
                (
                    ast.ClassDef,
                    ast.FunctionDef,
                    ast.AsyncFunctionDef,
                    ast.ExceptHandler,
                    ast.MatchAs,
                    ast.MatchStar,
                ),
            )
            and node.name == "models"
        ):
            return
        if isinstance(node, ast.MatchMapping) and node.rest == "models":
            return

    model_import = None
    add_import = False
    for node in module.body:
        if (
            isinstance(node, ast.ImportFrom)
            and node.module == "django.db"
            and node.level == 0
            and node.col_offset == 0
            and any(
                alias.name == "models" and alias.asname is None for alias in node.names
            )
        ):
            model_import = node
        elif (
            model_import is not None
            and isinstance(node, ast.ClassDef)
            and any(
                isinstance(base, ast.Attribute)
                and base.attr == "Model"
                and isinstance(base.value, ast.Name)
                and base.value.id == "models"
                for base in node.bases
            )
        ):
            for change in visit_Module_or_ClassDef(
                state, node, (module,), model_display_only=True
            ):
                if not add_import:
                    yield (
                        ast_start_offset(model_import),
                        partial(
                            insert,
                            new_src=f"from django.contrib import admin as {MODEL_ADMIN_ALIAS}\n",
                        ),
                    )
                    add_import = True
                yield change


@fixer.register(ast.ClassDef)
def visit_ClassDef(
    state: State,
    node: ast.ClassDef,
    parents: tuple[ast.AST, ...],
) -> Iterable[tuple[Offset, TokenFunc]]:
    yield from visit_Module_or_ClassDef(state, node, parents)


# Map from old assigned names to new decorator names, which were changed to be
# shorter
NAME_MAPS = {
    "action": {
        "short_description": "description",
        "allowed_permissions": "permissions",
    },
    "display": {
        "short_description": "description",
        "boolean": "boolean",
        "empty_value_display": "empty_value",
        "admin_order_field": "ordering",
    },
}


class FunctionDetails:
    __slots__ = ("node", "decorator", "assignments", "values")

    def __init__(self, node: ast.FunctionDef, decorator: Literal["action", "display"]):
        self.node = node
        self.decorator = decorator
        # Discovered attribute assignments to the given function
        self.assignments: dict[str, ast.Assign] = {}
        # Source strings for the values assigned to attributes, used in
        # adding the decorator
        self.values: dict[str, str] = {}


def visit_Module_or_ClassDef(
    state: State,
    node: ast.Module | ast.ClassDef,
    parents: tuple[ast.AST, ...],
    *,
    model_display_only: bool = False,
) -> Iterable[tuple[Offset, TokenFunc]]:
    # Potential action and display functions to details of assigned attributes
    funcs: dict[str, FunctionDetails] = {}

    # Display functions take one arg (the model instance), but will also take
    # self inside classes
    if isinstance(node, ast.Module) or model_display_only:
        display_func_args = 1
    else:
        display_func_args = 2

    # Check for 'from django.contrib import admin' from state.from_imports,
    # but also directly when visiting a module. state.from_imports isn’t
    # populated yet when visiting a module... (could fix by doing two passes?)
    admin_imported = (
        model_display_only
        or "admin" in state.from_imports["django.contrib"]
        or "admin" in state.from_imports["django.contrib.gis"]
    )

    # First lines at which names are bound in this block, to detect values
    # that cannot be hoisted above the function they are assigned on
    defined_lines: dict[str, int] = {}

    for subnode in ast.iter_child_nodes(node):
        if isinstance(subnode, (ast.AsyncFunctionDef, ast.ClassDef, ast.FunctionDef)):
            defined_lines.setdefault(subnode.name, subnode.lineno)
        elif isinstance(subnode, ast.ImportFrom):
            for alias in subnode.names:
                defined_lines.setdefault(
                    alias.asname if alias.asname else alias.name, subnode.lineno
                )
        elif isinstance(subnode, ast.Import):
            for alias in subnode.names:
                defined_lines.setdefault(
                    (alias.asname if alias.asname else alias.name.partition(".")[0]),
                    subnode.lineno,
                )
        elif isinstance(subnode, ast.Assign):
            for target_node in subnode.targets:
                if isinstance(target_node, ast.Name):
                    defined_lines.setdefault(target_node.id, subnode.lineno)

        # coverage bug
        # https://github.com/nedbat/coveragepy/issues/1333
        if (  # pragma: no cover
            not admin_imported
            and isinstance(subnode, ast.ImportFrom)
            and subnode.module in ("django.contrib", "django.contrib.gis")
            and any(
                alias.name == "admin" and alias.asname is None
                for alias in subnode.names
            )
        ):
            admin_imported = True
        elif isinstance(subnode, ast.FunctionDef):
            if (
                # Django calls action functions with exactly three arguments,
                # positionally (modeladmin, request, queryset)
                not model_display_only
                and (len(subnode.args.posonlyargs) + len(subnode.args.args)) == 3
                and len(subnode.args.kwonlyargs) == 0
                # TODO: check that no admin.action decorator already applied
            ):
                funcs[subnode.name] = FunctionDetails(subnode, "action")
            elif (
                (len(subnode.args.posonlyargs) + len(subnode.args.args))
                == display_func_args
                and len(subnode.args.kwonlyargs) == 0
                # TODO: check that no admin.display decorator already applied
            ):
                funcs[subnode.name] = FunctionDetails(subnode, "display")
        elif (
            isinstance(subnode, ast.Assign)
            and len(subnode.targets) == 1
            and isinstance((target := subnode.targets[0]), ast.Attribute)
            and isinstance(target.value, ast.Name)
            and target.value.id in funcs
            and target.attr in NAME_MAPS[funcs[target.value.id].decorator]
            # The value will be hoisted into a decorator above the function,
            # so it must not reference names bound after the function.
            and not any(
                isinstance(value_node, ast.Name)
                and (
                    defined_lines.get(value_node.id, funcs[target.value.id].node.lineno)
                    > funcs[target.value.id].node.lineno
                )
                for value_node in ast.walk(subnode.value)
            )
        ):
            names = NAME_MAPS[funcs[target.value.id].decorator]
            new_name = names[target.attr]
            funcs[target.value.id].assignments[new_name] = subnode

    if not admin_imported:
        return

    for name, funcdetails in funcs.items():
        if funcdetails.assignments:
            if funcdetails.node.decorator_list:
                offset = ast_start_offset(funcdetails.node.decorator_list[0])
                decorated = True
            else:
                offset = ast_start_offset(funcdetails.node)
                decorated = False
            yield (
                offset,
                partial(
                    decorate_function,
                    funcdetails=funcdetails,
                    decorated=decorated,
                    admin_name=MODEL_ADMIN_ALIAS if model_display_only else "admin",
                ),
            )
            for name, assignnode in funcdetails.assignments.items():
                yield ast_start_offset(assignnode), partial(erase_node, node=assignnode)
                yield (
                    ast_start_offset(assignnode.value),
                    partial(
                        store_value_src,
                        node=assignnode.value,
                        name=name,
                        funcdetails=funcdetails,
                    ),
                )


def decorate_function(
    tokens: list[Token],
    i: int,
    *,
    funcdetails: FunctionDetails,
    decorated: bool,
    admin_name: str,
) -> None:
    if decorated:
        i = reverse_find(tokens, i, name=OP, src="@")
    j, indent = extract_indent(tokens, i)
    dec_src = f"{indent}@{admin_name}.{funcdetails.decorator}(\n"

    # Pull args in predefined order
    names = NAME_MAPS[funcdetails.decorator]
    args = [
        (name, funcdetails.values[name])
        for name in names.values()
        if name in funcdetails.values
    ]
    comma = "," if len(args) > 1 else ""
    for name, source in args:
        source = source.replace("\n", f"\n{indent}    ")
        dec_src += f"{indent}    {name}={source}{comma}\n"
    dec_src += f"{indent})\n"
    insert(tokens, j, new_src=dec_src)


def store_value_src(
    tokens: list[Token],
    i: int,
    *,
    node: ast.expr,
    name: str,
    funcdetails: FunctionDetails,
) -> None:
    j = find_last_token(tokens, i, node=node)
    funcdetails.values[name] = tokens_to_src(tokens[i : j + 1])
