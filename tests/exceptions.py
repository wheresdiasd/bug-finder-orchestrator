"""An exception to a rule: a reason, an end date within a year and the person who approved it, on that line.

    traceback.print_exc()  # allowed: <why this line needs it>; until 2027-03-31; approved by <name>

The private details test and the error output test accept it. The pr-human-review scan flags its file, so a person looks.
"""

import re
from datetime import date, timedelta

ALLOWED = re.compile(r"(?<!\w)allowed: \S.{9,}; until (\d{4}-\d\d-\d\d); approved by [A-Za-z]")
HOW = "Or ask a person to approve an exception, and write it on the line as tests/exceptions.py shows"


def is_allowed(line: str, today: date | None = None) -> bool:
    """Return True when the line holds a complete exception that has not ended."""
    found = ALLOWED.search(line)
    if found is None:
        return False
    try:
        end = date.fromisoformat(found[1])
    except ValueError:
        return False
    start = today or date.today()
    return start <= end <= start + timedelta(days=366)
