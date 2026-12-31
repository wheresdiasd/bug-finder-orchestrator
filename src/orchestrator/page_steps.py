"""Check a plan of checks against the feature map, and turn each way in into a structured CheckSpec."""

from __future__ import annotations

import re

from src.orchestrator.stage2_schemas import CheckPlan, Step, StepAction, WayIn
from src.sandbox.check_spec import (
    CHECKS as CHECKS,
    ELEMENT_NAME_RE,
    MAX_STEPS,
    CheckSpec,
    parse_check_spec,
)

# The runner accepts 10 tests per run, and a plan may be corrected once.
MAX_WAYS_IN = 5
_NAME_OPTIONAL = frozenset({StepAction.PRESS, StepAction.ADDRESS})
_NO_VALUE = frozenset({StepAction.CLICK, StepAction.SEE, StepAction.NOT_SEE})


def names_in(feature_map: str) -> set[str]:
    """Return every element name the feature map gives in backticks."""
    return {name for name in re.findall(r"`([^`\n]+)`", feature_map) if re.fullmatch(ELEMENT_NAME_RE, name)}


def _step_problem(step: Step, known: set[str]) -> str | None:
    if step.name:
        if step.name not in known:
            return f"'{step.name}' is not an element name in the feature map"
    elif step.action not in _NAME_OPTIONAL:
        return f"'{step.action.value}' needs an element name"
    if not step.value and step.action not in _NO_VALUE:
        return f"'{step.action.value}' needs a value"
    if step.action == StepAction.ATTRIBUTE:
        attr_name, sep, _ = step.value.partition("=")
        if not sep or not attr_name:
            return "'attribute' needs a value such as aria-expanded=true"
    return None


def plan_problem(plan: CheckPlan, feature_map: str) -> str | None:
    """Return what is wrong with the plan, or None when it can run."""
    if not plan.ways_in:
        return "there is no way in"
    if len(plan.ways_in) > MAX_WAYS_IN:
        return f"there are more than {MAX_WAYS_IN} ways in"
    known = names_in(feature_map)
    problems: list[str] = []
    for way in plan.ways_in:
        steps = way.steps + plan.then
        if not way.route.startswith("/") or way.route.startswith("//"):
            problems.append(f"route '{way.route}' must be a path on this site")
        if len(steps) > MAX_STEPS:
            problems.append(f"'{way.label}' has more than {MAX_STEPS} steps")
        if not steps or steps[-1].action not in CHECKS:
            problems.append(f"'{way.label}' must end with a check")
        problems.extend(p for step in steps if (p := _step_problem(step, known)))
    return "; ".join(dict.fromkeys(problems)) or None


def build_check_spec(plan: CheckPlan, way: WayIn) -> CheckSpec:
    """Return the validated structured check specification for one way in."""
    steps = [
        {
            "action": step.action.value,
            "name": "" if step.action == StepAction.ADDRESS else step.name,
            "value": "" if step.action in _NO_VALUE else step.value,
        }
        for step in way.steps + plan.then
    ]
    return parse_check_spec({
        "route": way.route,
        "phone_screen": plan.phone_screen,
        "steps": steps,
    })
