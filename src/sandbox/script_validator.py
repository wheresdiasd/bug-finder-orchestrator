"""Pre-execution AST validator for LLM-generated Playwright repro.py scripts."""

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
        elif isinstance(node, ast.While):
            issues.append("while loops are not allowed; use Playwright expect(...) auto-waiting.")
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in BANNED_CALLS:
                issues.append(f"Disallowed call '{node.func.id}()'.")
            elif isinstance(node.func, ast.Attribute) and node.func.attr in BANNED_ATTR_CALLS:
                issues.append(f"Disallowed call '.{node.func.attr}()'; use web-first expect(...).")

    return "; ".join(dict.fromkeys(issues)) if issues else None
