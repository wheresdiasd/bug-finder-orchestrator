"""The bug finder reads its own keys from Google, and stops when it can't."""

from __future__ import annotations

import base64
import json
import logging
import os
import ssl
import subprocess
import sys
import threading
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from src.orchestrator import keys
from src.sandbox.launch import _kill, _run_with_heartbeat

ROOT = Path(__file__).parent.parent
FAKE_TOKEN = "fake-access-token"
FAKE_KEYS = {
    "bug-finder-prod-anthropic-api-key": "fake-anthropic-value",
    "bug-finder-prod-gemini-api-key": "fake-gemini-value",
    "bug-finder-prod-langsmith-api-key": "fake-langsmith-value",
}
NAMES = ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "LANGSMITH_API_KEY")


class FakeGoogle:
    """Sign-in and Secret Manager on this computer. Sign-in needs a certificate, as Google's does."""

    def __init__(self, certificate: Path, private_key: Path) -> None:
        self.values: dict[str, str] = dict(FAKE_KEYS)
        self.status: dict[str, int] = {}
        self.sign_in_status = 200
        self.sign_in_answer: dict[str, object] = {"access_token": FAKE_TOKEN}
        self.paths: list[str] = []
        google = self

        class Handler(BaseHTTPRequestHandler):
            def _answer(self, status: int, body: dict[str, object]) -> None:
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self) -> None:
                self.rfile.read(int(self.headers["Content-Length"]))
                has_certificate = bool(self.connection.getpeercert())  # type: ignore[attr-defined]
                if google.sign_in_status != 200 or not has_certificate:
                    self._answer(400, {"error": "invalid_grant", "error_description": FAKE_TOKEN})
                else:
                    self._answer(200, {**google.sign_in_answer, "expires_in": 3600, "token_type": "Bearer"})

            def do_GET(self) -> None:
                google.paths.append(self.path)
                secret = self.path.split("/secrets/")[1].split("/")[0]
                value = google.values.get(secret)
                status = google.status.get(secret, 404 if value is None else 200)
                if self.headers["Authorization"] != f"Bearer {FAKE_TOKEN}":
                    status = 401
                if status != 200:
                    # A real refusal holds no key. This one does, to prove the text is never repeated.
                    self._answer(status, {"error": {"message": f"refused {value}"}})
                    return
                payload = {"data": base64.b64encode(value.encode()).decode()} if value else {}
                self._answer(200, {"name": secret, "payload": payload})

            def log_message(self, *args: object) -> None:
                pass

        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certificate, private_key)
        context.load_verify_locations(certificate)
        context.verify_mode = ssl.CERT_OPTIONAL
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.url = f"https://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture(scope="module")
def identity(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A throwaway certificate, used here for both the client and the fake server."""
    folder = tmp_path_factory.mktemp("identity")
    private_key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "bug-finder-test")])
    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address("127.0.0.1"))]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(private_key, hashes.SHA256())
    )
    (folder / "certificate.pem").write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    (folder / "private-key.pem").write_bytes(
        private_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    paths = {"cert_path": str(folder / "certificate.pem"), "key_path": str(folder / "private-key.pem")}
    (folder / "certificate-config.json").write_text(json.dumps({"cert_configs": {"workload": paths}}))
    return folder


def _write_credentials(folder: Path, url: str, project: str = "123456") -> Path:
    path = folder / "credential-config.json"
    provider = f"projects/{project}/locations/global/workloadIdentityPools/bug-finder/providers/certificate"
    path.write_text(
        json.dumps(
            {
                "type": "external_account",
                "audience": f"//iam.googleapis.com/{provider}",
                "subject_token_type": "urn:ietf:params:oauth:token-type:mtls",
                "token_url": f"{url}/v1/token",
                "credential_source": {
                    "certificate": {"certificate_config_location": str(folder / "certificate-config.json")}
                },
            }
        )
    )
    return path


@pytest.fixture
def google(identity: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeGoogle]:
    # Change the real environment, not a copy: a child process started without `env=` inherits the real one.
    saved = dict(os.environ)
    for name in (*NAMES, "GOOGLE_API_KEY"):
        os.environ.pop(name, None)
    fake = FakeGoogle(identity / "certificate.pem", identity / "private-key.pem")
    os.environ["BF_KEY_SOURCE"] = "google"
    os.environ["BF_GOOGLE_CREDENTIALS"] = str(_write_credentials(identity, fake.url))
    os.environ["REQUESTS_CA_BUNDLE"] = str(identity / "certificate.pem")
    monkeypatch.setattr(keys, "SECRET_MANAGER_URL", f"{fake.url}/v1")
    monkeypatch.setattr(keys, "PROJECT_ID", "fake-project")
    yield fake
    fake.stop()
    os.environ.clear()
    os.environ.update(saved)


def _refusal() -> str:
    with pytest.raises(keys.KeysUnavailable) as stopped:
        keys.load_keys()
    assert not any(name in os.environ for name in NAMES), "a failed start must not leave some keys behind"
    message = str(stopped.value)
    assert FAKE_TOKEN not in message and not any(value in message for value in FAKE_KEYS.values())
    return message


def test_all_keys_come_from_google_at_the_pinned_versions(google: FakeGoogle) -> None:
    google.values["bug-finder-prod-gemini-api-key"] += "\n"
    keys.load_keys()
    assert [os.environ[name] for name in NAMES] == list(FAKE_KEYS.values())
    assert google.paths == [f"/v1/projects/fake-project/secrets/{name}/versions/1:access" for name in FAKE_KEYS]


def test_a_missing_key_stops_the_start(google: FakeGoogle) -> None:
    del google.values["bug-finder-prod-gemini-api-key"]
    assert "bug-finder-prod-gemini-api-key version 1: not found" in _refusal()


@pytest.mark.parametrize("value", ["", " \n"])
def test_an_empty_key_stops_the_start(google: FakeGoogle, value: str) -> None:
    google.values["bug-finder-prod-langsmith-api-key"] = value
    assert "bug-finder-prod-langsmith-api-key version 1: the key is empty" in _refusal()


def test_access_denied_stops_the_start(google: FakeGoogle) -> None:
    google.status["bug-finder-prod-anthropic-api-key"] = 403
    assert "bug-finder-prod-anthropic-api-key version 1: access denied" in _refusal()


def test_a_refused_certificate_stops_the_start(google: FakeGoogle) -> None:
    google.sign_in_status = 400
    assert "Google refused the certificate" in _refusal()
    assert google.paths == []


@pytest.mark.parametrize("answer", [{}, {"access_token": None}, {"access_token": 12345}])
def test_a_sign_in_answer_without_a_token_stops_the_start(google: FakeGoogle, answer: dict[str, object]) -> None:
    """Without the check, the text `None` went to Google as the token, once for each key."""
    google.sign_in_answer = answer
    assert "Google's sign-in answer held no access token." in _refusal()
    assert google.paths == []


def test_google_unreachable_stops_the_start(
    google: FakeGoogle, identity: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(keys, "SECRET_MANAGER_URL", "https://127.0.0.1:1/v1")
    assert "could not connect to Google" in _refusal()
    _write_credentials(identity, "https://127.0.0.1:1")
    assert "Could not connect to Google to sign in" in _refusal()


def test_missing_certificate_files_stop_the_start(google: FakeGoogle, tmp_path: Path) -> None:
    os.environ["BF_GOOGLE_CREDENTIALS"] = str(tmp_path / "absent.json")
    assert "missing or not valid" in _refusal()
    paths = {"cert_path": str(tmp_path / "absent.pem"), "key_path": str(tmp_path / "absent.key")}
    (tmp_path / "certificate-config.json").write_text(json.dumps({"cert_configs": {"workload": paths}}))
    os.environ["BF_GOOGLE_CREDENTIALS"] = str(_write_credentials(tmp_path, google.url))
    assert "Could not read the certificate" in _refusal()


def test_placeholders_stop_the_start(
    google: FakeGoogle, identity: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_credentials(identity, google.url, project="ONEUP_PROD_PROJECT_NUMBER")
    assert "ONEUP_PROD_PROJECT_NUMBER" in _refusal()
    monkeypatch.setattr(keys, "PROJECT_ID", "ONEUP_PROD_PROJECT_ID")
    assert "ONEUP_PROD_PROJECT_ID" in _refusal()


def test_a_leftover_google_api_key_is_not_used(google: FakeGoogle) -> None:
    """The Gemini code reads GOOGLE_API_KEY first, so it would silently win over our key."""
    os.environ["GOOGLE_API_KEY"] = "fake-leftover-value"
    message = _refusal()
    assert "GOOGLE_API_KEY" in message and "fake-leftover-value" not in message


@pytest.mark.parametrize("source", [None, "", "gogle"])
def test_the_source_must_be_chosen(google: FakeGoogle, monkeypatch: pytest.MonkeyPatch, source: str | None) -> None:
    monkeypatch.setattr(keys, "load_dotenv", lambda: pytest.fail("fell back to .env"))
    os.environ.pop("BF_KEY_SOURCE")
    if source is not None:
        os.environ["BF_KEY_SOURCE"] = source
    assert "BF_KEY_SOURCE" in _refusal()
    assert google.paths == []


def test_google_never_falls_back_to_env_and_env_never_asks_google(
    google: FakeGoogle, monkeypatch: pytest.MonkeyPatch
) -> None:
    loaded: list[bool] = []
    monkeypatch.setattr(keys, "load_dotenv", lambda: loaded.append(True))
    google.sign_in_status = 400
    _refusal()
    assert loaded == []
    os.environ["BF_KEY_SOURCE"] = "env"
    keys.load_keys()
    assert loaded == [True] and google.paths == []


def test_no_value_reaches_the_logs(
    google: FakeGoogle, caplog: pytest.LogCaptureFixture, capfd: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level(logging.DEBUG)
    keys.load_keys()
    google.status["bug-finder-prod-gemini-api-key"] = 500
    for name in NAMES:
        del os.environ[name]
    _refusal()
    out, err = capfd.readouterr()
    written = caplog.text + out + err
    assert "secretmanager" in written or "/v1/projects/" in written, "debug logging was not on"
    assert not any(value in written for value in (FAKE_TOKEN, *FAKE_KEYS.values()))


def test_the_docker_command_does_not_inherit_keys(google: FakeGoogle, tmp_path: Path) -> None:
    keys.load_keys()
    os.environ["DOCKER_HOST"] = "unix:///fake.sock"
    code = "import json, os; print(json.dumps(dict(os.environ)))"
    _, stdout, _, _ = _run_with_heartbeat([sys.executable, "-c", code], tmp_path, "x", 5, 10, 0.05)
    child = json.loads(stdout)
    assert child["PATH"] == os.environ["PATH"] and child["DOCKER_HOST"] == "unix:///fake.sock"
    assert not [name for name in child if name.startswith("BF_") or name.endswith("_API_KEY")]


def test_stopping_a_container_does_not_pass_on_keys(google: FakeGoogle, tmp_path: Path) -> None:
    keys.load_keys()
    (tmp_path / "docker").write_text(f"#!/bin/sh\nenv > {tmp_path}/seen\n", encoding="utf-8")
    (tmp_path / "docker").chmod(0o755)
    os.environ["PATH"] = f"{tmp_path}:{os.environ['PATH']}"
    _kill(subprocess.Popen(["sleep", "30"]), "x")
    seen = (tmp_path / "seen").read_text(encoding="utf-8")
    assert "PATH=" in seen and "_API_KEY" not in seen


def test_tracing_and_models_see_keys_loaded_after_import() -> None:
    """LangSmith remembers the first value it reads, so an import must not read a key before load_keys runs."""
    code = (
        "import os\n"
        "from src.orchestrator import cli\n"
        "from langsmith.utils import get_api_key\n"
        "from src.orchestrator.models import get_model_by_spec\n"
        "os.environ.update(ANTHROPIC_API_KEY='fake-a', GEMINI_API_KEY='fake-g', LANGSMITH_API_KEY='fake-l')\n"
        "claude = get_model_by_spec('anthropic:claude-haiku-5-5')\n"
        "gemini = get_model_by_spec('google_genai:gemini-3.5-flash-lite')\n"
        "print(get_api_key(None), claude.anthropic_api_key.get_secret_value(), gemini.google_api_key.get_secret_value())\n"
    )
    env = {name: os.environ[name] for name in ("PATH", "HOME") if name in os.environ}
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert done.stdout.split() == ["fake-l", "fake-a", "fake-g"], done.stderr


def test_the_command_stops_with_a_message_and_no_traceback() -> None:
    env = {name: os.environ[name] for name in ("PATH", "HOME") if name in os.environ}
    command = [sys.executable, "-m", "src.orchestrator.cli", "--text", "x"]
    done = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 1
    assert "Set BF_KEY_SOURCE" in done.stderr and "Traceback" not in done.stderr
