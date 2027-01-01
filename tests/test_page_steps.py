"""The step list is data from a model. These tests pin what it may contain and what it becomes."""

from __future__ import annotations

import json
from typing import Any

import pytest

from src.orchestrator.page_steps import MAX_WAYS_IN, build_check_spec, names_in, plan_problem
from src.orchestrator.stage2_schemas import CheckPlan, Step, StepAction, WayIn
from src.sandbox.check_spec import MAX_STEPS, CheckStep, dump_check_spec, parse_check_spec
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
        (_plan(*([{"action": "see", "name": "#total"}] * (MAX_STEPS + 1))), f"more than {MAX_STEPS}"),
        (_plan({"action": "see", "name": "menu-close"}), "'menu-close' is not an element name"),
        (
            CheckPlan(ways_in=[WayIn(label="x", steps=[Step(action="see", name="#total")])], then=[Step(action="see", name="menu-close")]),
            "'menu-close' is not an element name",
        ),
        (_plan({"action": "see"}), "needs an element name"),
        (_plan({"action": "text", "name": "#total"}), "needs a value"),
        (_plan({"action": "attribute", "name": "menu-open", "value": "open"}), "aria-expanded=true"),
        (_plan({"action": "attribute", "name": "menu-open", "value": "=true"}), "aria-expanded=true"),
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


def test_each_step_becomes_a_check_spec_step() -> None:
    steps = [
        Step(action="click", name="menu-open"), Step(action="type", name="#total", value="a"),
        Step(action="choose", name="#total", value="b"), Step(action="press", value="Escape"),
        Step(action="press", name="#total", value="Enter"), Step(action="see", name="menu-open"),
        Step(action="not_see", name="menu-open"), Step(action="text", name="#total", value="$8.00"),
        Step(action="address", value="/a?b=1#c"), Step(action="attribute", name="menu-open", value="aria-expanded=true"),
    ]
    spec = build_check_spec(CheckPlan(then=steps[1:], phone_screen=True), WayIn(label="x", steps=steps[:1]))
    assert spec.route == "/"
    assert spec.phone_screen is True
    assert len(spec.steps) == len(steps)
    assert spec.steps[0] == CheckStep(action=StepAction.CLICK, name="menu-open", value="")
    assert spec.steps[1] == CheckStep(action=StepAction.TYPE, name="#total", value="a")
    assert spec.steps[8] == CheckStep(action=StepAction.ADDRESS, name="", value="/a?b=1#c")
    assert spec.steps[9] == CheckStep(action=StepAction.ATTRIBUTE, name="menu-open", value="aria-expanded=true")
    assert parse_check_spec(json.loads(dump_check_spec(spec))) == spec


@pytest.mark.parametrize("action", ["type", "choose", "press", "text", "address", "attribute"])
def test_text_from_a_report_stays_data_in_check_spec(action: str) -> None:
    evil = "'); import os; os.system('x') #\n    raise SystemExit"
    value = f"data-x={evil}" if action == "attribute" else evil
    spec = build_check_spec(
        CheckPlan(then=[Step(action="see", name="#total")]),
        WayIn(label="x", route="/" + evil, steps=[Step(action=action, name="#total", value=value)]),
    )
    round_tripped = parse_check_spec(json.loads(dump_check_spec(spec)))
    assert round_tripped == spec
    assert round_tripped.route == "/" + evil
    assert round_tripped.steps[0].value == value
