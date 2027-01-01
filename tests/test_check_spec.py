"""Unit tests for the structured CheckSpec parser and serializer."""

from __future__ import annotations

import json
from typing import Any

import pytest

from src.sandbox.check_spec import (
    CHECKS,
    MAX_CHECK_BYTES,
    MAX_NAME_CHARS,
    MAX_ROUTE_CHARS,
    MAX_STEPS,
    MAX_VALUE_CHARS,
    CheckSpec,
    CheckStep,
    InvalidCheckSpecError,
    StepAction,
    check_spec_to_dict,
    dump_check_spec,
    parse_check_spec,
)


def _step(action: str = "see", name: str = "#total", value: str = "") -> dict[str, Any]:
    return {"action": action, "name": name, "value": value}


def _spec(**changes: Any) -> dict[str, Any]:
    return {"route": "/", "phone_screen": False, "steps": [_step()], **changes}


def test_parse_check_spec_accepts_all_nine_actions_and_round_trips() -> None:
    raw = _spec(
        route="/checkout?promo=1#top",
        phone_screen=True,
        steps=[
            _step("click", "menu-open"),
            _step("type", "#promo-code", "SAVE20"),
            _step("choose", "#country", "IE"),
            _step("press", "", "Escape"),
            _step("press", "#promo-code", "Enter"),
            _step("see", "menu-open"),
            _step("not_see", "#spinner"),
            _step("text", "#total", "$80.00"),
            _step("address", "", "/checkout?promo=1"),
            _step("attribute", "menu-open", "aria-expanded=true"),
        ],
    )
    spec = parse_check_spec(raw)
    assert isinstance(spec, CheckSpec)
    assert spec.route == "/checkout?promo=1#top"
    assert spec.phone_screen is True
    assert len(spec.steps) == 10
    assert spec.steps[0] == CheckStep(action=StepAction.CLICK, name="menu-open", value="")
    assert spec.steps[-1].describe() == "attribute menu-open 'aria-expanded=true'"
    assert check_spec_to_dict(spec) == raw
    assert parse_check_spec(json.loads(dump_check_spec(spec))) == spec


@pytest.mark.parametrize(
    "bad",
    [
        None,
        "def repro(page, target_url): pass",
        [],
        {},
        {"route": "/", "phone_screen": False},
        _spec(extra=1),
        _spec(route=""),
        _spec(route="https://evil.example/"),
        _spec(route="//evil.example/"),
        _spec(route="checkout"),
        _spec(route="/" + "a" * MAX_ROUTE_CHARS),
        _spec(phone_screen=1),
        _spec(phone_screen="false"),
        _spec(steps=[]),
        _spec(steps="not-a-list"),
        _spec(steps=[_step()] * (MAX_STEPS + 1)),
        _spec(steps=[_step("click", "btn")]),
        _spec(steps=[{"action": "see", "name": "#x"}]),
        _spec(steps=[{"action": "see", "name": "#x", "value": "", "extra": True}]),
        _spec(steps=[_step("evaluate", "#x", "alert(1)"), _step()]),
        _spec(steps=[_step(123, "#x")]),
        _spec(steps=[_step("see", "")]),
        _spec(steps=[_step("click", "")]),
        _spec(steps=[_step("see", ".css-class")]),
        _spec(steps=[_step("see", "#bad selector")]),
        _spec(steps=[_step("see", "#caf\u00e9")]),
        _spec(steps=[_step("see", "#" + "a" * MAX_NAME_CHARS)]),
        _spec(steps=[_step("address", "#total", "/home")]),
        _spec(steps=[_step("click", "#btn", "unexpected"), _step()]),
        _spec(steps=[_step("see", "#x", "unexpected")]),
        _spec(steps=[_step("not_see", "#x", "unexpected")]),
        _spec(steps=[_step("type", "#x", ""), _step()]),
        _spec(steps=[_step("text", "#x", "")]),
        _spec(steps=[_step("address", "", "")]),
        _spec(steps=[_step("attribute", "#x", "aria-expanded")]),
        _spec(steps=[_step("attribute", "#x", "=true")]),
        _spec(steps=[_step("text", "#x", "v" * (MAX_VALUE_CHARS + 1))]),
        _spec(steps=[_step("text", "#x", "\ud800")]),
    ],
)
def test_parse_check_spec_rejects_invalid_specs(bad: Any) -> None:
    with pytest.raises(InvalidCheckSpecError):
        parse_check_spec(bad)


def test_parse_check_spec_enforces_byte_limit() -> None:
    big_steps = [_step("type", "#x", "a" * MAX_VALUE_CHARS) for _ in range(20)] + [_step()]
    assert len(big_steps) <= MAX_STEPS
    with pytest.raises(InvalidCheckSpecError, match=str(MAX_CHECK_BYTES)):
        parse_check_spec(_spec(steps=big_steps))


def test_checks_set_contains_only_observation_actions() -> None:
    assert CHECKS == frozenset(
        {StepAction.SEE, StepAction.NOT_SEE, StepAction.TEXT, StepAction.ADDRESS, StepAction.ATTRIBUTE}
    )
