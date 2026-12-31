"""The step list is data from a model. These tests pin what it may contain and what it becomes."""

from __future__ import annotations

import ast
import re
from typing import Any

import pytest

from src.orchestrator.page_steps import MAX_WAYS_IN, names_in, plan_problem, write_script
from src.orchestrator.stage2_schemas import CheckPlan, Step, WayIn
from src.sandbox.runner_service import MAX_ATTEMPT

MAP = "Open `menu-open`, id `#total`, see `src/App.tsx` and `aria-expanded=\"true\"`."


def _plan(*steps: dict[str, Any], route: str = "/") -> CheckPlan:
    return CheckPlan(ways_in=[WayIn(label="page", route=route, steps=[Step(**step) for step in steps])])


def test_names_are_only_element_names() -> None:
    assert names_in(MAP) == {"menu-open", "#total"}


@pytest.mark.parametrize(
    ("plan", "problem"),
    [
        (_plan({"action": "click", "name": "menu-open"}, {"action": "text", "name": "#total", "value": "$80"}), None),
        (_plan({"action": "press", "value": "Escape"}, {"action": "address", "value": "#home"}), None),
        (CheckPlan(), "no way in"),
        (CheckPlan(ways_in=[WayIn(label="x")] * (MAX_WAYS_IN + 1)), "more than"),
        (_plan({"action": "see", "name": "menu-close"}), "'menu-close' is not an element name"),
        (
            CheckPlan(ways_in=[WayIn(label="x", steps=[Step(action="see", name="#total")])], then=[Step(action="see", name="menu-close")]),
            "'menu-close' is not an element name",
        ),
        (_plan({"action": "see"}), "needs an element name"),
        (_plan({"action": "text", "name": "#total"}), "needs a value"),
        (_plan({"action": "attribute", "name": "menu-open", "value": "open"}), "aria-expanded=true"),
        (_plan({"action": "click", "name": "menu-open"}), "must end with a check"),
        (_plan(), "must end with a check"),
        (_plan({"action": "see", "name": "#total"}, route="https://other.example/"), "must be a path"),
        (_plan({"action": "see", "name": "#total"}, route="//other.example/"), "must be a path"),
    ],
)
def test_a_plan_that_cannot_run_says_why(plan: CheckPlan, problem: str | None) -> None:
    found = plan_problem(plan, MAP)
    assert found is None if problem is None else problem in (found or "")


def test_a_corrected_plan_still_fits_in_the_runner_limit() -> None:
    assert MAX_WAYS_IN * 2 <= MAX_ATTEMPT


def test_each_step_is_one_line_of_the_test() -> None:
    steps = [
        Step(action="click", name="menu-open"), Step(action="type", name="#total", value="a"),
        Step(action="choose", name="#total", value="b"), Step(action="press", value="Escape"),
        Step(action="press", name="#total", value="Enter"), Step(action="see", name="menu-open"),
        Step(action="not_see", name="menu-open"), Step(action="text", name="#total", value="$8.00"),
        Step(action="address", value="/a?b=1#c"), Step(action="attribute", name="menu-open", value="aria-expanded=true"),
    ]
    script, first = write_script(CheckPlan(then=steps[1:], phone_screen=True), WayIn(label="x", steps=steps[:1]))
    lines = script.splitlines()[first - 1 :]
    assert len(lines) == len(steps)
    assert lines[0].strip() == "page.get_by_test_id('menu-open').click()"
    assert "page.locator('#total').press_sequentially('a')" in lines[1]
    assert "expect(page.locator('#total')).not_to_have_value(\"\")" in lines[1], "typed text must stay in the box"
    assert repr(re.escape("/a?b=1#c")) in lines[8], "an address is plain text, not a pattern"
    assert "to_have_attribute('aria-expanded', 'true'" in lines[9]
    assert "'width': 390" in script


@pytest.mark.parametrize("action", ["type", "choose", "press", "text", "address", "attribute"])
def test_text_from_a_report_cannot_become_code(action: str) -> None:
    evil = "'); import os; os.system('x') #\n    raise SystemExit"
    script, first = write_script(CheckPlan(), WayIn(label="x", route="/" + evil, steps=[Step(action=action, name="#total", value=evil)]))
    assert len(script.splitlines()) == first, "one step is one line"
    called = {n.func.attr for n in ast.walk(ast.parse(script)) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert "system" not in called and "SystemExit" not in {n.id for n in ast.walk(ast.parse(script)) if isinstance(n, ast.Name)}
