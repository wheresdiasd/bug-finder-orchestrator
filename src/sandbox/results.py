"""Result types the sandbox produces from a containerized Playwright attempt."""

from enum import Enum
from pydantic import BaseModel, Field

# One entry of evidence, as the browser test wrote it. Nothing about its values is promised, so a
# reader must check a value before it uses it, and pydantic stores the entry without looking inside.
JsonObject = dict[str, object]


class SetupProblem(str, Enum):
    """What in the setup, outside the website's own code, stopped a step."""

    APP_TO_THIRD_PARTY = "app_to_third_party"
    APP_TO_ENVIRONMENT = "app_to_environment"


class AttemptOutcome(str, Enum):
    """Strict outcomes of one attempt, mapped from container exit codes (0/1/2/3/4)."""

    PASSED = "passed"
    ASSERTION_FAILED = "assertion_failed"
    SCRIPT_ERROR = "script_error"
    ENV_ERROR = "env_error"
    SETUP_BLOCKED = "setup_blocked"


class PageEvidence(BaseModel):
    """Generic DOM, accessibility, and network snapshot captured on a failed repro attempt."""

    page_url: str | None = None
    page_title: str | None = None
    aria_snapshot: str | None = None
    interactive_controls: list[JsonObject] = Field(default_factory=list)
    status_and_alerts: list[JsonObject] = Field(default_factory=list)
    failed_requests: list[JsonObject] = Field(default_factory=list)
    network_responses: list[JsonObject] = Field(default_factory=list)


def is_visible(entry: JsonObject) -> bool:
    """Return True unless the entry says it is hidden."""
    return entry.get("visible", True) is True


class BrowserRecord(BaseModel):
    """What the browser did in a single containerized Playwright attempt."""

    outcome: AttemptOutcome
    exit_code: int
    error: str | None = None
    attempt: int = Field(default=1, ge=1)
    repro_script_path: str
    artifacts_dir: str
    failure_screenshot_path: str | None = None
    trace_path: str | None = None
    console_errors: list[JsonObject] = Field(default_factory=list)
    network_errors: list[JsonObject] = Field(default_factory=list)
    page_evidence: PageEvidence | None = None
    failing_line: int | None = None
    failing_statement: str | None = None
    setup_problem: SetupProblem | None = None

    # A copy with a changed field is only made through the methods below, where the checker sees the
    # field's name and type. model_copy(update=...) takes any name and any value.
    def numbered(self, attempt: int) -> "BrowserRecord":
        """Return this record as the result of the given attempt."""
        return self.model_copy(update={"attempt": attempt})

    def with_outcome(self, outcome: AttemptOutcome) -> "BrowserRecord":
        """Return this record with the outcome our own code decided on."""
        return self.model_copy(update={"outcome": outcome})

    def blocked_by(self, problem: SetupProblem, error: str) -> "BrowserRecord":
        """Return this record as stopped by the given setup problem."""
        return self.model_copy(
            update={"outcome": AttemptOutcome.SETUP_BLOCKED, "setup_problem": problem, "error": error}
        )
