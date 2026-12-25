"""Pre-execution AST validator for LLM-generated Playwright repro.py scripts."""

from __future__ import annotations

import ast

ALLOWED_IMPORT_ROOTS = frozenset({"playwright", "re", "urllib", "__future__"})
BANNED_CALLS = frozenset({"eval", "exec", "compile", "open", "__import__", "input", "breakpoint"})
BANNED_ATTR_CALLS = frozenset({"wait_for_timeout", "sleep"})

PRIMARY_USER_ACTIONS = frozenset({
    "click",
    "dblclick",
    "fill",
    "press",
    "type",
    "check",
    "uncheck",
    "select_option",
    "submit",
    "dispatch_event",
})
EXPLICIT_PRECONDITION_MATCHERS = frozenset({
    "to_be_enabled",
    "to_be_editable",
    "to_be_attached",
})
DISABLED_ATTR_NAMES = frozenset({"disabled", "aria-disabled"})


def validate_repro_script(code: str) -> str | None:
    """Return an error summary if repro.py violates static safety rules, else None."""
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return f"SyntaxError on line {exc.lineno}: {exc.msg}"

    issues: list[str] = []

    repro_fns = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "repro"]
    if not repro_fns or len(repro_fns[0].args.args) != 2:
        issues.append("Script must define def repro(page, target_url).")

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                if root not in ALLOWED_IMPORT_ROOTS:
                    issues.append(f"Disallowed import '{alias.name}'.")
        elif isinstance(node, ast.ImportFrom):
            root = (node.module or "").split(".", 1)[0]
            if root not in ALLOWED_IMPORT_ROOTS:
                issues.append(f"Disallowed import from '{node.module}'.")
        elif isinstance(node, (ast.Assert, ast.Raise)):
            issues.append("Use expect(...) only; assert and raise are not allowed.")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node not in repro_fns:
            issues.append("Put every step inside repro(); other functions and classes are not allowed.")
        elif isinstance(node, ast.While):
            issues.append("while loops are not allowed; use Playwright expect(...) auto-waiting.")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in BANNED_CALLS:
                issues.append(f"Disallowed call '{node.func.id}()'.")
            elif isinstance(node.func, ast.Attribute) and node.func.attr in BANNED_ATTR_CALLS:
                issues.append(f"Disallowed call '.{node.func.attr}()'; use web-first expect(...).")

    return "; ".join(dict.fromkeys(issues)) if issues else None


class InvalidScriptError(ValueError):
    """The script breaks a static safety rule."""


class ValidatedScript(str):
    """A repro.py that passed the safety rules. The sandbox accepts nothing else."""

    __slots__ = ()

    def __new__(cls, code: str) -> ValidatedScript:
        """Check the code, and raise InvalidScriptError when it breaks a rule."""
        problem = validate_repro_script(code)
        if problem:
            raise InvalidScriptError(problem)
        return super().__new__(cls, code)


def _is_expect_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    if isinstance(node.func, ast.Name) and node.func.id == "expect":
        return True
    return isinstance(node.func, ast.Attribute) and node.func.attr == "expect"


def _unwrap_expect_matcher(call: ast.Call) -> str | None:
    """Return the matcher method name if call is rooted in expect(...), else None."""
    if not isinstance(call.func, ast.Attribute):
        return None
    matcher = call.func.attr
    cur: ast.AST = call.func.value
    while isinstance(cur, ast.Attribute):
        cur = cur.value
    if _is_expect_call(cur):
        return matcher
    return None


def _is_explicit_precondition_matcher(call: ast.Call, matcher: str) -> bool:
    base = matcher.removeprefix("not_")
    if base in EXPLICIT_PRECONDITION_MATCHERS:
        return True
    if base == "to_have_attribute":
        attr_node: ast.AST | None = call.args[0] if call.args else None
        if attr_node is None:
            for kw in call.keywords:
                if kw.arg == "name":
                    attr_node = kw.value
                    break
        if isinstance(attr_node, ast.Constant) and isinstance(attr_node.value, str):
            return attr_node.value.lower() in DISABLED_ATTR_NAMES
    return False


def is_precondition_assertion(code: str, failing_line: int | None) -> bool:
    """Return True if failing_line falls on a precondition expect(...) assertion."""
    if failing_line is None:
        return False
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return False

    repro_fns = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "repro"]
    scope_nodes: list[ast.AST] = list(repro_fns[0].body) if repro_fns else list(tree.body)

    first_action_line: int | None = None
    expect_calls: list[tuple[int, int, ast.Call, str]] = []

    for root in scope_nodes:
        for node in ast.walk(root):
            if not isinstance(node, ast.Call):
                continue
            if isinstance(node.func, ast.Attribute) and node.func.attr in PRIMARY_USER_ACTIONS:
                if hasattr(node, "lineno"):
                    if first_action_line is None or node.lineno < first_action_line:
                        first_action_line = node.lineno
            matcher = _unwrap_expect_matcher(node)
            if matcher is not None and hasattr(node, "lineno"):
                end_line = getattr(node, "end_lineno", None) or node.lineno
                expect_calls.append((node.lineno, end_line, node, matcher))

    for start_line, end_line, call, matcher in expect_calls:
        if not (start_line <= failing_line <= end_line):
            continue
        if first_action_line is not None:
            if end_line < first_action_line:
                return True
        elif _is_explicit_precondition_matcher(call, matcher):
            return True

    return False
