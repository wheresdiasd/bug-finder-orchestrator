"""Load the bug finder's own keys when a command starts.

BF_KEY_SOURCE says where they come from, and there is no default. If one source fails, the command
stops. It never tries the other one, because a run on the wrong keys is hard to notice.
"""

from __future__ import annotations

import base64
import os
import re
import sys
from pathlib import Path

import requests
from dotenv import load_dotenv
from google.auth import exceptions as google_errors
from google.auth import identity_pool
from google.auth.transport.requests import Request

from src.orchestrator.event_logger import print_crash

SOURCE_ENV = "BF_KEY_SOURCE"
CREDENTIALS_ENV = "BF_GOOGLE_CREDENTIALS"

# The only place that names the Google project and its keys. None of this is secret.
# To replace a key, add a new version in Google and change its number here.
PROJECT_ID = "oneup-prod-d6e5a4"
GOOGLE_KEYS: dict[str, tuple[str, int]] = {
    "ANTHROPIC_API_KEY": ("bug-finder-prod-anthropic-api-key", 1),
    "GEMINI_API_KEY": ("bug-finder-prod-gemini-api-key", 1),
    "LANGSMITH_API_KEY": ("bug-finder-prod-langsmith-api-key", 1),
}
PLACEHOLDER = re.compile(r"ONEUP_[A-Z]+_PROJECT_(?:ID|NUMBER)")

SECRET_MANAGER_URL = "https://secretmanager.googleapis.com/v1"
SCOPE = "https://www.googleapis.com/auth/cloud-platform"
TIMEOUT_SECONDS = 20


class KeysUnavailable(SystemExit):
    """Stops the command with a message. Built only from names and status codes, never from an answer's text."""


def load_keys() -> None:
    """Put the keys in this process's environment, where the model and tracing libraries look for them."""
    # From here on this process holds keys, so a crash must not print one.
    sys.excepthook = print_crash
    source = os.environ.get(SOURCE_ENV, "")
    if source == "google":
        _load_from_google()
    elif source == "env":
        load_dotenv()
    else:
        raise KeysUnavailable(
            f"Set {SOURCE_ENV} to say where the keys come from: "
            "`google` for Google Secret Manager, or `env` for the shell and .env."
        )


def _load_from_google() -> None:
    # The Gemini code prefers GOOGLE_API_KEY, so a leftover one would silently replace our key.
    leftover = [name for name in (*GOOGLE_KEYS, "GOOGLE_API_KEY") if name in os.environ]
    if leftover:
        raise KeysUnavailable(f"{SOURCE_ENV} is `google`, but these are already set: {', '.join(leftover)}. Remove them.")
    if PLACEHOLDER.search(PROJECT_ID):
        raise KeysUnavailable(f"Replace the placeholder {PROJECT_ID} in src/orchestrator/keys.py with the Google project ID.")

    token = _sign_in()
    values: dict[str, str] = {}
    problems: list[str] = []
    for name, (secret, version) in GOOGLE_KEYS.items():
        try:
            values[name] = _read_key(token, secret, version)
        except ValueError as exc:
            problems.append(f"{secret} version {version}: {exc}")
    if problems:
        raise KeysUnavailable("Could not read every key from Google.\n" + "\n".join(problems))
    os.environ.update(values)


def _sign_in() -> str:
    """Trade the certificate for a short-lived Google access token."""
    path = os.environ.get(CREDENTIALS_ENV, "")
    if not path:
        raise KeysUnavailable(f"Set {CREDENTIALS_ENV} to the path of the Google credential configuration file.")
    try:
        text = Path(path).read_text(encoding="utf-8")
        if found := PLACEHOLDER.search(text):
            raise KeysUnavailable(f"Replace the placeholder {found[0]} in {path}.")
        # google-auth says it is typed, but this function has no types. So `credentials` is Any until
        # the token is checked below, and nothing but that token leaves this function.
        credentials = identity_pool.Credentials.from_file(path, scopes=[SCOPE])  # type: ignore[no-untyped-call]
    except (OSError, ValueError, google_errors.GoogleAuthError):
        raise KeysUnavailable(f"The Google credential configuration {path} is missing or not valid.") from None

    try:
        credentials.refresh(Request())
    except google_errors.TransportError:
        raise KeysUnavailable(
            "Could not connect to Google to sign in. Check the network, the certificate and its private key."
        ) from None
    except google_errors.OAuthError:
        raise KeysUnavailable(
            "Google refused the certificate. It may have expired, or Google may not be set up to accept it."
        ) from None
    except (OSError, google_errors.GoogleAuthError):
        raise KeysUnavailable("Could not read the certificate or its private key.") from None
    token: object = credentials.token
    if not isinstance(token, str):
        raise KeysUnavailable("Google's sign-in answer held no access token.")
    return token


def _read_key(token: str, secret: str, version: int) -> str:
    """Return one key, or raise ValueError with a reason that is safe to print."""
    try:
        # Plain requests, because Google's own transport can be set to log whole answers.
        answer = requests.get(
            f"{SECRET_MANAGER_URL}/projects/{PROJECT_ID}/secrets/{secret}/versions/{version}:access",
            headers={"Authorization": f"Bearer {token}"},
            timeout=TIMEOUT_SECONDS,
            allow_redirects=False,
        )
    except requests.RequestException:
        raise ValueError("could not connect to Google") from None
    if answer.status_code == 403:
        raise ValueError("access denied")
    if answer.status_code == 404:
        raise ValueError("not found")
    if answer.status_code != 200:
        raise ValueError(f"Google answered with status {answer.status_code}")
    try:
        # A pasted key often ends with a line break, which would break the request header it goes in.
        value = base64.b64decode(answer.json()["payload"].get("data", ""), validate=True).decode("ascii").strip()
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ValueError("Google's answer was not a readable key") from None
    if not value:
        raise ValueError("the key is empty")
    return value
