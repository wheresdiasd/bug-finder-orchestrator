"""Structured browser check specification validated at both the runner and sandbox seams.

Standard library only so both the runner image and the Playwright sandbox image can import it directly.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import json
import re
from typing import NamedTuple

ELEMENT_NAME_RE = r"#?[A-Za-z0-9_-]+"
_ELEMENT_NAME_PATTERN = re.compile(ELEMENT_NAME_RE)

MAX_CHECK_BYTES = 64 * 1024
MAX_STEPS = 50
MAX_ROUTE_CHARS = 2048
MAX_NAME_CHARS = 256
MAX_VALUE_CHARS = 4096

_SPEC_KEYS = frozenset({"route", "phone_screen", "steps"})
_STEP_KEYS = frozenset({"action", "name", "value"})


class StepAction(str, Enum):
    """Everything a page step can do. The first four act like a user, the others check the page."""

    CLICK = "click"
    TYPE = "type"
    CHOOSE = "choose"
    PRESS = "press"
    SEE = "see"
    NOT_SEE = "not_see"
    TEXT = "text"
    ADDRESS = "address"
    ATTRIBUTE = "attribute"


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


CHECKS = frozenset(action for action in StepAction if rule_for(action).is_check)


class InvalidCheckSpecError(ValueError):
    """The check specification breaks a structural or safety rule."""


@dataclass(frozen=True, slots=True)
class CheckStep:
    """One validated user action or page assertion inside a CheckSpec."""

    action: StepAction
    name: str = ""
    value: str = ""

    def describe(self) -> str:
        """Return the step as short plain text."""
        return " ".join(part for part in (self.action.value, self.name, repr(self.value) if self.value else "") if part)


@dataclass(frozen=True, slots=True)
class CheckSpec:
    """One validated browser check specification: route, viewport mode, and ordered steps."""

    route: str
    phone_screen: bool
    steps: tuple[CheckStep, ...]


def check_spec_to_dict(spec: CheckSpec) -> dict[str, object]:
    """Return the canonical JSON-serializable dictionary for a CheckSpec."""
    return {
        "route": spec.route,
        "phone_screen": spec.phone_screen,
        "steps": [
            {"action": step.action.value, "name": step.name, "value": step.value}
            for step in spec.steps
        ],
    }


def dump_check_spec(spec: CheckSpec) -> str:
    """Serialize a CheckSpec to canonical formatted JSON."""
    return json.dumps(check_spec_to_dict(spec), indent=2, allow_nan=False) + "\n"


def _require_utf8(text: str, label: str) -> None:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise InvalidCheckSpecError(f"{label} contains invalid UTF-8 characters") from None


def _parse_step(raw: object, index: int) -> CheckStep:
    if not isinstance(raw, dict) or set(raw) != _STEP_KEYS:
        raise InvalidCheckSpecError(f"step {index} must have exact keys action, name, value")
    entry: dict[str, object] = raw
    raw_action, raw_name, raw_value = entry["action"], entry["name"], entry["value"]

    if not isinstance(raw_action, str):
        raise InvalidCheckSpecError(f"step {index} action must be a string")
    try:
        action = StepAction(raw_action)
    except ValueError:
        raise InvalidCheckSpecError(f"step {index} has unsupported action {raw_action!r}") from None

    rule = rule_for(action)

    if not isinstance(raw_name, str) or len(raw_name) > MAX_NAME_CHARS:
        raise InvalidCheckSpecError(f"step {index} has invalid name")
    _require_utf8(raw_name, f"step {index} name")
    if raw_name:
        if action == StepAction.ADDRESS:
            raise InvalidCheckSpecError(f"step {index} 'address' must not set an element name")
        if _ELEMENT_NAME_PATTERN.fullmatch(raw_name) is None:
            raise InvalidCheckSpecError(f"step {index} name {raw_name!r} is not a valid element name")
    elif rule.needs_name:
        raise InvalidCheckSpecError(f"step {index} '{action.value}' needs an element name")

    if not isinstance(raw_value, str) or len(raw_value) > MAX_VALUE_CHARS:
        raise InvalidCheckSpecError(f"step {index} has invalid value")
    _require_utf8(raw_value, f"step {index} value")
    if not rule.needs_value:
        if raw_value:
            raise InvalidCheckSpecError(f"step {index} '{action.value}' must not set a value")
    elif not raw_value:
        raise InvalidCheckSpecError(f"step {index} '{action.value}' needs a value")
    elif action == StepAction.ATTRIBUTE:
        attr_name, sep, _ = raw_value.partition("=")
        if not sep or not attr_name:
            raise InvalidCheckSpecError(f"step {index} 'attribute' needs a value such as aria-expanded=true")

    return CheckStep(action=action, name=raw_name, value=raw_value)


def parse_check_spec(raw: object) -> CheckSpec:
    """Validate an untrusted decoded JSON value and return a frozen CheckSpec."""
    if not isinstance(raw, dict) or set(raw) != _SPEC_KEYS:
        raise InvalidCheckSpecError("check spec must be an object with exact keys route, phone_screen, steps")
    data: dict[str, object] = raw

    route = data["route"]
    if not isinstance(route, str) or not route or len(route) > MAX_ROUTE_CHARS:
        raise InvalidCheckSpecError("route must be a non-empty string within length limit")
    _require_utf8(route, "route")
    if not route.startswith("/") or route.startswith("//"):
        raise InvalidCheckSpecError(f"route {route!r} must be a same-origin path starting with '/'")

    phone_screen = data["phone_screen"]
    if not isinstance(phone_screen, bool):
        raise InvalidCheckSpecError("phone_screen must be a boolean")

    raw_steps = data["steps"]
    if not isinstance(raw_steps, list) or not 1 <= len(raw_steps) <= MAX_STEPS:
        raise InvalidCheckSpecError(f"steps must be a list of 1 to {MAX_STEPS} steps")

    steps = tuple(_parse_step(item, idx) for idx, item in enumerate(raw_steps))
    if not rule_for(steps[-1].action).is_check:
        raise InvalidCheckSpecError("check spec must end with a check step")

    spec = CheckSpec(route=route, phone_screen=phone_screen, steps=steps)
    try:
        encoded = dump_check_spec(spec).encode("utf-8")
    except UnicodeEncodeError:
        raise InvalidCheckSpecError("check spec contains invalid UTF-8 characters") from None
    if len(encoded) > MAX_CHECK_BYTES:
        raise InvalidCheckSpecError(f"check spec exceeds {MAX_CHECK_BYTES} bytes")
    return spec
