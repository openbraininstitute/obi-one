"""Check that a distance function means the same in the exported HOC as in Python.

The optimisation evaluates a distance function with Python. The export then writes the same text
into ``model.hoc``: BluePyOpt drops ``math.``, turns ``&`` into ``&&`` and leaves the rest as it is,
and the template fills ``{distance}`` with NEURON's ``sprint``. Anything HOC reads differently
would only show after the optimisation, as an e-model that does not load or has other
conductances, so the function is limited to what gives the same value in both.
"""

import ast

# HOC functions with the same name and meaning as in Python, with their number of arguments.
# ``float`` is not a HOC function, but it is dropped before the export.
_HOC_FUNCTIONS = {
    "abs": 1,
    "float": 1,
    "exp": 1,
    "log": 1,
    "log10": 1,
    "sqrt": 1,
    "sin": 1,
    "cos": 1,
    "tanh": 1,
    "atan": 1,
    "atan2": 2,
    "erf": 1,
    "erfc": 1,
}
# The HOC template passes the distance to ``sprint`` twice.
MAX_DISTANCE_PLACEHOLDERS = 2

_NOT_IN_HOC = "which the exported HOC model does not support"
_FUNCTION_ALTERNATIVES = {
    "min": "(a + b - abs(a - b))/2.",
    "max": "(a + b + abs(a - b))/2.",
    "pow": "a product, math.sqrt(x), or math.exp(y*math.log(x)) for x > 0",
    "fabs": "abs(x)",
    "tan": "math.sin(x)/math.cos(x)",
    "asin": "math.atan2(x, math.sqrt(1. - x*x))",
    "acos": "math.atan2(math.sqrt(1. - x*x), x)",
    "sinh": "(math.exp(x) - math.exp(-x))/2.",
    "cosh": "(math.exp(x) + math.exp(-x))/2.",
    "log2": "math.log(x)/0.6931471805599453",
    "log1p": "math.log(1. + x)",
    "expm1": "math.exp(x) - 1.",
    "hypot": "math.sqrt(x*x + y*y)",
    "degrees": "x*57.29577951308232",
    "radians": "x*0.017453292519943295",
}
_CONSTANT_ALTERNATIVES = {
    "pi": "3.141592653589793",
    "e": "2.718281828459045",
    "tau": "6.283185307179586",
}
_OPERATOR_ALTERNATIVES: dict[type[ast.AST], tuple[str, str | None]] = {
    ast.FloorDiv: ("'//'", None),
    ast.Mod: ("'%'", None),
    ast.BitOr: ("'|'", "((a) + (b) > 0.)"),
    ast.Or: ("'or'", "((a) + (b) > 0.)"),
    ast.And: ("'and'", "(a) & (b)"),
    ast.Not: ("'not'", "(1. - (a))"),
    ast.UAdd: ("a leading '+'", None),
}


def _unsupported(what: str, alternative: str | None) -> str:
    reason = f"{what}, {_NOT_IN_HOC}"
    return f"{reason}; use {alternative} instead" if alternative else reason


def _call_error(node: ast.Call, source: str) -> str | None:
    name = node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id  # ty:ignore[unresolved-attribute]
    n_arguments = _HOC_FUNCTIONS.get(name)
    if n_arguments is None:
        return _unsupported(f"{name}()", _FUNCTION_ALTERNATIVES.get(name))
    if len(node.args) != n_arguments:
        return f"{name}() with {len(node.args)} arguments; it takes {n_arguments} here"
    if source.removesuffix(")").rstrip().endswith(","):
        return _unsupported("a comma after the last argument", None)
    return None


def _compare_error(node: ast.Compare) -> str | None:
    if len(node.ops) > 1:
        # HOC reads ``a < x < b`` as ``(a < x) < b``.
        return _unsupported("a chained comparison", "(a < x) & (x < b)")
    if any(_is_and(operand) for operand in (node.left, *node.comparators)):
        # ``&`` binds tighter than a comparison in Python, and looser in HOC.
        return "a comparison with an '&' result; put float(...) around the '&' part"
    return None


def _constant_error(node: ast.Constant, source: str) -> str | None:
    if isinstance(node.value, bool):
        return _unsupported(str(node.value), "1." if node.value else "0.")
    if "_" in source and not source.startswith("{"):
        return _unsupported("'_' inside a number", None)
    return None


def _is_and(node: ast.AST) -> bool:
    return isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitAnd)


def _bin_op_error(node: ast.BinOp) -> str | None:
    # ``&`` is a bitwise operator in Python and a logical one in HOC: equal only for conditions.
    if _is_and(node) and not all(
        isinstance(operand, ast.Compare) or _is_and(operand) for operand in (node.left, node.right)
    ):
        return "'&' between values that are not comparisons; write (a > b) & (c < d)"
    return None


def _operator_error(node: ast.AST) -> str | None:
    alternative = _OPERATOR_ALTERNATIVES.get(type(node))
    return _unsupported(*alternative) if alternative else None


def _name_error(node: ast.Attribute | ast.Name, source: str, *, is_called: bool) -> str | None:
    if isinstance(node, ast.Name):
        return None if is_called or node.id == "math" else f"{node.id} without arguments"
    if not source.startswith("math."):
        return "a space between 'math' and '.'"
    return None if is_called else _unsupported(source, _CONSTANT_ALTERNATIVES.get(node.attr))


def _node_error(node: ast.AST, source: str, *, is_called: bool) -> str | None:
    match node:
        case ast.Call():
            return _call_error(node, source)
        case ast.Attribute() | ast.Name():
            return _name_error(node, source, is_called=is_called)
        case ast.Compare():
            return _compare_error(node)
        case ast.BinOp():
            return _bin_op_error(node)
        case ast.Constant():
            return _constant_error(node, source)
        case _:
            return _operator_error(node)


def hoc_compatibility_error(function: str, tree: ast.Expression) -> tuple[str, int, int] | None:
    """Return ``(reason, from, to)`` for the first part HOC would read differently, or None.

    ``tree`` is the parsed ``function`` after the security check, with every placeholder replaced
    by a number of the same length, so the offsets are those of ``function``.
    """
    line_break = next((i for i, char in enumerate(function) if char in "\r\n\f"), None)
    if line_break is not None:
        return ("a line break; write it on one line", line_break, line_break + 1)

    nodes = list(ast.walk(tree))
    called: set[ast.AST] = {node.func for node in nodes if isinstance(node, ast.Call)}
    parents: dict[ast.AST, ast.AST] = {
        child: parent for parent in nodes for child in ast.iter_child_nodes(parent)
    }
    for node in nodes:
        # Operators have no position of their own: mark the expression they are in.
        located = node if hasattr(node, "col_offset") else parents.get(node, tree.body)
        start = getattr(located, "col_offset", 0)
        end = getattr(located, "end_col_offset", None) or len(function)
        reason = _node_error(node, function[start:end], is_called=node in called)
        if reason is not None:
            return (reason, start, end)

    placeholder = "{distance}"
    parts = function.split(placeholder)
    if len(parts) - 1 > MAX_DISTANCE_PLACEHOLDERS:
        start = len(placeholder.join(parts[: MAX_DISTANCE_PLACEHOLDERS + 1]))
        reason = (
            f"{placeholder} {len(parts) - 1} times; the exported HOC model supports at most "
            f"{MAX_DISTANCE_PLACEHOLDERS}"
        )
        return (reason, start, start + len(placeholder))
    return None
