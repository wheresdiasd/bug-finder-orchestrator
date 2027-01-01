"""Check a plan of checks against the feature map, and turn each way in into a browser test."""

from __future__ import annotations

import re
from typing import NamedTuple

from src.orchestrator.stage2_schemas import CheckPlan, Step, StepAction, WayIn
from src.sandbox.script_validator import ValidatedScript

# The runner accepts 10 tests per run, and a plan may be corrected once.
MAX_WAYS_IN = 5
_CHECK_TIMEOUT_MS = 10_000

# Hydration and first requests must finish, or a click on a ready-looking button is lost.
# Pages that never go quiet are used as they are after the timeout.
_HEADER = """import re
from urllib.parse import urljoin
from playwright.sync_api import TimeoutError, expect


def repro(page, target_url):
    page.emulate_media(reduced_motion="reduce")
    page.set_viewport_size({size})
    page.goto(urljoin(target_url, {route!r}))
    try:
        page.wait_for_load_state("networkidle", timeout=8000)
    except TimeoutError:
        pass
"""


class ActionRule(NamedTuple):
    """What a step with this action is and needs."""

    is_check: bool
    needs_name: bool
    needs_value: bool


def rule_for(action: StepAction) -> ActionRule:
    """Return the rule of one action. mypy reports a missing return here when a new action has no rule."""
    match action:
        case StepAction.CLICK:
            return ActionRule(is_check=False, needs_name=True, needs_value=False)
        case StepAction.TYPE | StepAction.CHOOSE:
            return ActionRule(is_check=False, needs_name=True, needs_value=True)
        case StepAction.PRESS:
            return ActionRule(is_check=False, needs_name=False, needs_value=True)
        case StepAction.SEE | StepAction.NOT_SEE:
            return ActionRule(is_check=True, needs_name=True, needs_value=False)
        case StepAction.TEXT | StepAction.ATTRIBUTE:
            return ActionRule(is_check=True, needs_name=True, needs_value=True)
        case StepAction.ADDRESS:
            return ActionRule(is_check=True, needs_name=False, needs_value=True)


def names_in(feature_map: str) -> set[str]:
    """Return every element name the feature map gives in backticks."""
    return {name for name in re.findall(r"`([^`\n]+)`", feature_map) if re.fullmatch(r"#?[\w-]+", name)}


def _step_problem(step: Step, known: set[str]) -> str | None:
    rule = rule_for(step.action)
    if step.name:
        if step.name not in known:
            return f"'{step.name}' is not an element name in the feature map"
    elif rule.needs_name:
        return f"'{step.action.value}' needs an element name"
    if not step.value and rule.needs_value:
        return f"'{step.action.value}' needs a value"
    if step.action == StepAction.ATTRIBUTE and "=" not in step.value:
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
        if not steps or not rule_for(steps[-1].action).is_check:
            problems.append(f"'{way.label}' must end with a check")
        problems.extend(p for step in steps if (p := _step_problem(step, known)))
    return "; ".join(dict.fromkeys(problems)) or None


def _code(step: Step) -> str:
    element = f"page.locator({step.name!r})" if step.name.startswith("#") else f"page.get_by_test_id({step.name!r})"
    value, wait = repr(step.value), f"timeout={_CHECK_TIMEOUT_MS}"
    match step.action:
        case StepAction.CLICK:
            return f"{element}.click()"
        case StepAction.TYPE:
            # Real key presses, then a look at the box, because a broken box loses what the user types.
            return f'{element}.clear(); {element}.press_sequentially({value}); expect({element}).not_to_have_value("")'
        case StepAction.CHOOSE:
            return f"{element}.select_option({value})"
        case StepAction.PRESS:
            return f"{element}.press({value})" if step.name else f"page.keyboard.press({value})"
        case StepAction.SEE:
            return f"expect({element}).to_be_visible({wait})"
        case StepAction.NOT_SEE:
            return f"expect({element}).to_be_hidden({wait})"
        case StepAction.TEXT:
            return f"expect({element}).to_contain_text({value}, {wait})"
        case StepAction.ADDRESS:
            return f"expect(page).to_have_url(re.compile({re.escape(step.value)!r}), {wait})"
        case StepAction.ATTRIBUTE:
            attribute, _, expected = step.value.partition("=")
            return f"expect({element}).to_have_attribute({attribute!r}, {expected!r}, {wait})"


def write_script(plan: CheckPlan, way: WayIn) -> tuple[ValidatedScript, int]:
    """Return the browser test for one way in, and the line of its first step. Each step is one line."""
    size = {"width": 390, "height": 844} if plan.phone_screen else {"width": 1280, "height": 800}
    header = _HEADER.format(size=size, route=way.route)
    lines = [f"    {_code(step)}" for step in way.steps + plan.then]
    return ValidatedScript(header + "\n".join(lines) + "\n"), header.count("\n") + 1
