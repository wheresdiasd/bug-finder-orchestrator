"""Safety rules every browser test must pass before the sandbox accepts it."""

from __future__ import annotations

import ast

ALLOWED_IMPORT_ROOTS = frozenset({"playwright", "re", "urllib", "__future__"})
BANNED_CALLS = frozenset({"eval", "exec", "compile", "open", "__import__", "input", "breakpoint"})
BANNED_ATTR_CALLS = frozenset({"wait_for_timeout", "sleep"})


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
