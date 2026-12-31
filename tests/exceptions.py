"""The one way to let a line break a rule: a reason, an end date and the person who approved it, on that line.

    traceback.print_exc()  # allowed: <why this line needs it>; until 2027-03-31; approved by <name>

The pr-human-review scan lists every new one, so a person sees it.
"""

import re
from datetime import date

ALLOWED = re.compile(r"allowed: \S.{9,}; until (\d{4}-\d\d-\d\d); approved by [A-Za-z]")
HOW = "Or ask a person to approve an exception, and write it on the line as tests/exceptions.py shows"


def is_allowed(line: str, today: date | None = None) -> bool:
    """Return True when the line holds a complete exception that has not ended."""
    found = ALLOWED.search(line)
    return found is not None and date.fromisoformat(found[1]) >= (today or date.today())
