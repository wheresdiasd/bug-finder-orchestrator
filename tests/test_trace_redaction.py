"""Offline wire-level tests proving LangSmith traces redact secrets and image data."""

from __future__ import annotations

import asyncio
import base64
import importlib
import json
import os
import socket
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import langsmith
import pytest
import requests
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableLambda
from langchain_core.tracers.context import tracing_v2_enabled
from langsmith import run_trees as rt
from langsmith import tracing_context
from langsmith import utils as ls_utils

from prompt_checks.checks import check_case, make_langsmith_checkers
from prompt_checks.datasets import CheckCase, sync_langsmith_dataset
from prompt_checks.run_checks import main as checks_main
from src.orchestrator.cli import Stage1Output, _run_pipeline
from src.orchestrator.models import get_model, get_model_by_spec, structured_output
from src.orchestrator.repo_agent import create_repo_agent
from src.orchestrator.schemas import ReportSummary, BugReportInput
from src.orchestrator.stage1_intent import run_stage1
from src.orchestrator.stage2_repro import run_stage2
from src.orchestrator.stage2_schemas import (
    SuspectedCode,
    CodeQuote,
    FailureOpinion,
    CheckPlan,
    ProblemMatch,
    Step,
    StepAction,
    TriageTag,
    WayIn,
)
from src.orchestrator.state import create_initial_state
from src.orchestrator.tracing import IMAGE_HIDDEN
from src.sandbox.docker_runner import run_in_docker
from src.sandbox.results import AttemptOutcome, BrowserRecord, PageEvidence
from src.sandbox.script_validator import ValidatedScript

FAKE_GH_TOKEN = "ghp_" + "AbCd1234EfGh5678IjKl9012MnOp3456QrSt"
FAKE_OPENAI_KEY = "sk-" + "ZyXw9876VuTs5432RqPo1098NmLk7654"
FAKE_AKIA_KEY = "AKIA" + "A1B2C3D4E5F6G7H8"
FAKE_OWN_SECRET = "made-up-runtime-secret-value-98765"
FAKE_LS_KEY = "lsv2_pt_" + "a1b2c3d4" * 4 + "_fake"

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


@pytest.fixture(autouse=True)
def _block_outside_network_sockets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail immediately if any test attempts an outbound network socket connection."""
    orig_connect = socket.socket.connect
    orig_connect_ex = socket.socket.connect_ex

    def _check_addr(sock: socket.socket, address: Any) -> None:
        if sock.family in (socket.AF_INET, socket.AF_INET6) and isinstance(address, tuple) and address:
            host = str(address[0])
            if host not in _LOOPBACK_HOSTS:
                raise AssertionError(f"Blocked outside network connection to {address!r}")

    def _guarded_connect(self: socket.socket, address: Any) -> Any:
        _check_addr(self, address)
        return orig_connect(self, address)

    def _guarded_connect_ex(self: socket.socket, address: Any) -> Any:
        _check_addr(self, address)
        return orig_connect_ex(self, address)

    monkeypatch.setattr(socket.socket, "connect", _guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", _guarded_connect_ex)


@dataclass
class FakeLangSmithTransport:
    """In-process transport capturing every HTTP request the real LangSmith client sends."""

    use_multipart: bool = False
    requests: list[tuple[str, str, bytes]] = field(default_factory=list)
    datasets_response: list[dict[str, Any]] = field(default_factory=list)
    examples_response: list[dict[str, Any]] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def send(self, session: requests.Session, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        body = request.body
        if isinstance(body, bytes):
            body_bytes = body
        elif isinstance(body, str):
            body_bytes = body.encode("utf-8")
        elif body is not None:
            body_bytes = body.read()
        else:
            body_bytes = b""

        url = request.url or ""
        method = request.method or ""
        with self._lock:
            self.requests.append((method, url, body_bytes))

        resp = requests.Response()
        resp.request = request
        resp.url = url
        resp.status_code = 200
        if url.endswith("/info"):
            resp._content = json.dumps(
                {
                    "version": "0.10.0",
                    "batch_ingest_config": {
                        "use_multipart_endpoint": self.use_multipart,
                        "size_limit": 100,
                        "scale_up_nthreads_limit": 1,
                        "scale_up_qsize_trigger": 1000,
                        "scale_down_nempty_trigger": 4,
                    },
                    "instance_flags": {
                        "zstd_compression_enabled": False,
                        "dataset_examples_multipart_enabled": False,
                    },
                }
            ).encode("utf-8")
        elif method == "GET" and "/datasets" in url and "/examples" not in url:
            resp._content = json.dumps(self.datasets_response).encode("utf-8")
        elif method == "POST" and url.rstrip("/").endswith("/datasets"):
            ds_id = str(uuid4())
            payload = json.loads(body_bytes.decode("utf-8"))
            ds = {
                "id": ds_id,
                "name": payload["name"],
                "data_type": "kv",
                "tenant_id": str(uuid4()),
                "created_at": "2026-12-29T12:00:00Z",
                "modified_at": "2026-12-29T12:00:00Z",
            }
            self.datasets_response = [ds]
            resp._content = json.dumps(ds).encode("utf-8")
        elif method == "GET" and "/examples/" in url:
            resp._content = json.dumps(self.examples_response[0]).encode("utf-8")
        elif method == "GET" and "/examples" in url:
            resp._content = json.dumps(self.examples_response).encode("utf-8")
        elif method == "POST" and url.rstrip("/").endswith("/examples"):
            payload = json.loads(body_bytes.decode("utf-8"))
            ex = {
                "id": payload.get("id") or str(uuid4()),
                "dataset_id": payload["dataset_id"],
                "inputs": payload["inputs"],
                "outputs": payload.get("outputs") or payload.get("reference_outputs"),
                "metadata": payload.get("metadata") or {},
                "created_at": "2026-12-29T12:00:00Z",
                "modified_at": "2026-12-29T12:00:00Z",
            }
            self.examples_response.append(ex)
            resp._content = json.dumps(ex).encode("utf-8")
        elif method == "PATCH" and "/examples/" in url:
            resp._content = json.dumps({"message": "updated"}).encode("utf-8")
        elif method in ("POST", "PATCH") and "/sessions" in url:
            payload = json.loads(body_bytes.decode("utf-8"))
            resp._content = json.dumps(
                {
                    "id": payload.get("id") or str(uuid4()),
                    "name": payload.get("name") or "exp",
                    "tenant_id": str(uuid4()),
                    "start_time": "2026-12-29T12:00:00Z",
                    "reference_dataset_id": payload.get("reference_dataset_id"),
                    "extra": payload.get("extra"),
                }
            ).encode("utf-8")
        else:
            resp._content = b"{}"
        return resp

    def flush(self) -> None:
        if rt._CLIENT is not None:
            rt._CLIENT.flush(timeout=5)

    def trace_posts(self) -> list[tuple[str, str, str]]:
        self.flush()
        with self._lock:
            return [
                (method, url, body.decode("utf-8", errors="replace"))
                for method, url, body in self.requests
                if method == "POST"
            ]

    def all_trace_text(self) -> str:
        return "\n".join(body for _, _, body in self.trace_posts())

    def all_runs(self) -> list[dict[str, Any]]:
        runs: list[dict[str, Any]] = []
        for _, _, body in self.trace_posts():
            data = json.loads(body)
            for key in ("post", "patch"):
                runs.extend(data.get(key, []))
        return runs


@pytest.fixture()
def langsmith_wire(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeLangSmithTransport]:
    """Enable LangSmith tracing against an in-process fake transport with zero network calls."""
    if rt._CLIENT is not None:
        rt._CLIENT.cleanup(timeout=5)
    langsmith.configure(client=None)

    transport = FakeLangSmithTransport()
    monkeypatch.setattr(
        requests.Session,
        "send",
        lambda session, request, **kwargs: transport.send(session, request, **kwargs),
    )
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", FAKE_LS_KEY)
    monkeypatch.setenv("LANGSMITH_ENDPOINT", "https://langsmith.invalid")
    monkeypatch.setenv("LANGSMITH_PROJECT", "trace-redaction-test")
    monkeypatch.setenv("TEST_RUNTIME_SECRET", FAKE_OWN_SECRET)
    ls_utils.get_env_var.cache_clear()
    try:
        yield transport
    finally:
        if rt._CLIENT is not None:
            rt._CLIENT.cleanup(timeout=5)
        langsmith.configure(client=None)
        monkeypatch.undo()
        ls_utils.get_env_var.cache_clear()


class _TracingFakeChatModel(BaseChatModel):
    """Fake BaseChatModel that triggers real LangChainTracer callbacks without network calls."""

    structured_handler: Callable[[type[Any], Any], Any] | None = None
    reply_text: str = "ok"
    raise_error: str | None = None
    tool_calls_once: list[dict[str, Any]] = []
    seen_messages: list[list[BaseMessage]] = []
    _tool_called: bool = False
    _tools_bound: bool = False

    @property
    def _llm_type(self) -> str:
        return "fake-tracing-chat"

    def bind_tools(self, tools: Any, **kwargs: Any) -> _TracingFakeChatModel:
        self._tools_bound = True
        return self

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.seen_messages.append(list(messages))
        if self.raise_error is not None:
            raise RuntimeError(self.raise_error)
        if self._tools_bound and self.tool_calls_once and not self._tool_called:
            self._tool_called = True
            return ChatResult(
                generations=[ChatGeneration(message=AIMessage(content="", tool_calls=self.tool_calls_once))]
            )
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=self.reply_text))])

    def with_structured_output(self, schema: type[Any], **kwargs: Any) -> Any:
        def _invoke(messages: Any, config: Any = None) -> Any:
            self.invoke(messages, config=config)
            assert self.structured_handler is not None
            return self.structured_handler(schema, messages)

        return RunnableLambda(_invoke)


def test_stage1_traceable_nested_model_and_metadata_redact_secrets(langsmith_wire: FakeLangSmithTransport) -> None:
    """@traceable stage, nested chat model runs, inputs, outputs, and metadata all redact secrets."""
    model = _TracingFakeChatModel(
        reply_text=f"Model saw {FAKE_GH_TOKEN} and {FAKE_OWN_SECRET}",
        structured_handler=lambda schema, _msgs: schema(
            is_bug_report=True,
            page="/checkout",
            expected_behavior="Discount applies",
            actual_behavior=f"Fails with {FAKE_GH_TOKEN} and {FAKE_OWN_SECRET}",
            possible_failure=f"Broken handler using {FAKE_OPENAI_KEY}",
        ),
    )
    state = create_initial_state(
        BugReportInput(text=f"Checkout fails when header has {FAKE_GH_TOKEN} and {FAKE_OWN_SECRET}")
    )

    with tracing_context(
        metadata={"secret_tag": f"meta {FAKE_GH_TOKEN} {FAKE_OWN_SECRET}"},
        tags=[f"tag-{FAKE_OPENAI_KEY}"],
    ):
        result = run_stage1(state, model=model)

    assert result.proceed_to_stage2 is True

    runs = langsmith_wire.all_runs()
    names = {r.get("name") for r in runs}
    run_types = {r.get("run_type") for r in runs}
    assert "stage1_extract_intent" in names
    assert "llm" in run_types

    wire_text = langsmith_wire.all_trace_text()
    assert FAKE_GH_TOKEN not in wire_text
    assert FAKE_OWN_SECRET not in wire_text
    assert FAKE_OPENAI_KEY not in wire_text
    assert "[hidden]" in wire_text

    # Verify metadata and tags on emitted runs were redacted rather than dropped or raw.
    metas = [json.dumps((r.get("extra") or {}).get("metadata") or {}) for r in runs]
    assert any("secret_tag" in m and "[hidden]" in m for m in metas)
    tags = [t for r in runs for t in (r.get("tags") or [])]
    assert any(t == "tag-[hidden]" for t in tags)


def test_error_path_redacts_secrets_in_nested_model_and_traceable_errors(
    langsmith_wire: FakeLangSmithTransport,
) -> None:
    """Exceptions carrying secrets are redacted in both nested LLM and outer @traceable error fields."""
    model = _TracingFakeChatModel(
        raise_error=f"Upstream 401 echoing {FAKE_GH_TOKEN} and {FAKE_OWN_SECRET}",
    )
    state = create_initial_state(BugReportInput(text=f"Trigger error with {FAKE_OPENAI_KEY}"))

    with pytest.raises(RuntimeError, match="Upstream 401"):
        run_stage1(state, model=model)

    runs = langsmith_wire.all_runs()
    error_runs = [r for r in runs if r.get("error")]
    assert error_runs, "Expected error runs to be captured on the wire"
    assert any(r.get("name") == "stage1_extract_intent" for r in error_runs)
    assert any(r.get("run_type") == "llm" for r in error_runs)

    wire_text = langsmith_wire.all_trace_text()
    assert FAKE_GH_TOKEN not in wire_text
    assert FAKE_OWN_SECRET not in wire_text
    assert FAKE_OPENAI_KEY not in wire_text
    assert all("[hidden]" in str(r["error"]) for r in error_runs)


def test_stage1_screenshot_reaches_model_but_not_langsmith_traces(
    langsmith_wire: FakeLangSmithTransport, tmp_path: Path
) -> None:
    """Vision model still receives the real base64 screenshot, while traces omit all image bytes."""
    image_bytes = b"\x89PNG\r\n\x1a\n" + b"SENSITIVE_SCREENSHOT_PIXELS_12345" * 8
    image_b64 = base64.b64encode(image_bytes).decode("ascii")
    image_path = tmp_path / "report.png"
    image_path.write_bytes(image_bytes)

    model = _TracingFakeChatModel(
        reply_text="Saw screenshot",
        structured_handler=lambda schema, _msgs: schema(
            is_bug_report=True,
            page="/settings",
            expected_behavior="Button works",
            actual_behavior="Button does nothing",
            possible_failure="Missing handler",
        ),
    )
    state = create_initial_state(BugReportInput(text="Button broken", image_path=str(image_path)))
    run_stage1(state, model=model)

    # The model itself must still receive the real screenshot data URI.
    assert model.seen_messages
    human_content = model.seen_messages[0][1].content
    assert isinstance(human_content, list)
    assert any(
        isinstance(block, dict)
        and block.get("type") == "image_url"
        and image_b64 in str((block.get("image_url") or {}).get("url", ""))
        for block in human_content
    )

    # Traces sent to LangSmith must contain zero bytes of the screenshot.
    wire_text = langsmith_wire.all_trace_text()
    assert wire_text, "Expected traces to be emitted"
    assert image_b64 not in wire_text
    assert "data:image/png;base64," not in wire_text
    assert "[image hidden]" in wire_text


def test_stage2_page_evidence_response_bodies_and_repo_source_redact_secrets(
    langsmith_wire: FakeLangSmithTransport, tmp_path: Path
) -> None:
    """Stage 2 traces redact secrets across page evidence, response bodies, sandbox tool, and read_file tool."""
    (tmp_path / "feature_map.md").write_text(
        "# Feature map\n- Route `/`: button `#pay` (`Pay`), text `#status`\n",
        encoding="utf-8",
    )
    secret_source_line = f'const API_SECRET = "{FAKE_GH_TOKEN}"; // {FAKE_OWN_SECRET}'
    (tmp_path / "pay.js").write_text(
        f"{secret_source_line}\nfunction onPayClick() {{ return null; }}\n",
        encoding="utf-8",
    )

    def _structured(schema: type[Any], _msgs: Any) -> Any:
        if schema is CheckPlan:
            return CheckPlan(
                ways_in=[WayIn(label="direct", route="/", steps=[])],
                then=[
                    Step(action=StepAction.CLICK, name="#pay"),
                    Step(action=StepAction.TEXT, name="#status", value="Paid"),
                ],
            )
        if schema is FailureOpinion:
            return FailureOpinion(
                problem_match=ProblemMatch.SAME_PROBLEM,
                triage_tag=TriageTag.UI_FUNCTIONAL,
                confidence=0.95,
                evidence_summary=f"API echoed {FAKE_OPENAI_KEY} and {FAKE_OWN_SECRET}",
            )
        if schema is SuspectedCode:
            return SuspectedCode(
                causes=[CodeQuote(file="pay.js", quote="function onPayClick() { return null; }", why="No-op click")]
            )
        raise AssertionError(f"Unexpected schema {schema}")

    model = _TracingFakeChatModel(
        reply_text=f"Inspected pay.js containing {FAKE_GH_TOKEN}",
        structured_handler=_structured,
        tool_calls_once=[
            {"name": "read_file", "args": {"file_path": "/pay.js"}, "id": "call_read_pay", "type": "tool_call"}
        ],
    )

    def _fake_runner(target_url: str, attempt_dir: Path, script: ValidatedScript) -> BrowserRecord:
        return BrowserRecord(
            outcome=AttemptOutcome.ASSERTION_FAILED,
            exit_code=1,
            error=f"AssertionError with {FAKE_GH_TOKEN}",
            repro_script_path=str(attempt_dir / "repro.py"),
            artifacts_dir=str(attempt_dir / "artifacts"),
            console_errors=[{"type": "error", "text": f"console leaked {FAKE_OWN_SECRET}"}],
            network_errors=[{"status": 500, "url": f"/api/pay?key={FAKE_OPENAI_KEY}"}],
            page_evidence=PageEvidence(
                page_url=target_url,
                network_responses=[
                    {
                        "status": 500,
                        "url": "/api/pay",
                        "body_snippet": json.dumps({"token": FAKE_GH_TOKEN, "secret": FAKE_OWN_SECRET}),
                    }
                ],
                aria_snapshot=f"- alert: token {FAKE_OPENAI_KEY}",
            ),
            failing_line=len(str(script).splitlines()),
            failing_statement='expect(page.locator("#status")).to_contain_text("Paid")',
        )

    state = create_initial_state(BugReportInput(text=f"Pay fails with {FAKE_GH_TOKEN}"))
    state["summary"] = ReportSummary(
        is_bug_report=True,
        page="/",
        expected_behavior="Status shows Paid",
        actual_behavior=f"Fails with {FAKE_OWN_SECRET}",
        possible_failure="Broken click handler",
    )

    result = run_stage2(
        state,
        repo_root=tmp_path,
        target_url="http://127.0.0.1:5173/",
        artifacts_dir=tmp_path / "artifacts",
        model=model,
        runner_fn=_fake_runner,
    )
    assert result.stop_reason is None

    runs = langsmith_wire.all_runs()
    names = {r.get("name") for r in runs}
    assert {"stage2_repro_classify", "stage2_reproduce", "stage2_classify", "stage2_investigate", "read_file"} <= names

    wire_text = langsmith_wire.all_trace_text()
    assert FAKE_GH_TOKEN not in wire_text
    assert FAKE_OWN_SECRET not in wire_text
    assert FAKE_OPENAI_KEY not in wire_text
    assert "[hidden]" in wire_text
    assert "docker_playwright_sandbox" in names


def test_multipart_ingestion_also_redacts_secrets(langsmith_wire: FakeLangSmithTransport) -> None:
    """Redaction applies equally when the LangSmith server advertises multipart ingestion."""
    langsmith_wire.use_multipart = True
    model = _TracingFakeChatModel(
        reply_text=f"Reply {FAKE_GH_TOKEN}",
        structured_handler=lambda schema, _msgs: schema(
            is_bug_report=True,
            page="/",
            expected_behavior="Works",
            actual_behavior=f"Broken {FAKE_OWN_SECRET}",
            possible_failure="Bug",
        ),
    )
    state = create_initial_state(BugReportInput(text=f"Report with {FAKE_GH_TOKEN} and {FAKE_OWN_SECRET}"))
    run_stage1(state, model=model)

    posts = langsmith_wire.trace_posts()
    assert any("/runs/multipart" in url for _, url, _ in posts)
    wire_text = "\n".join(body for _, _, body in posts)
    assert FAKE_GH_TOKEN not in wire_text
    assert FAKE_OWN_SECRET not in wire_text
    assert "[hidden]" in wire_text


def test_prompt_checks_local_uploads_nothing_even_when_tracing_is_enabled(
    langsmith_wire: FakeLangSmithTransport,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`prompt_checks --local` emits zero HTTP requests to LangSmith even when LANGSMITH_TRACING=true."""
    model = _TracingFakeChatModel(
        reply_text="ok",
        structured_handler=lambda schema, _msgs: schema(
            is_bug_report=True,
            page="/checkout",
            expected_behavior="Discount applies",
            actual_behavior="Total stays $100",
            possible_failure="Promo bug",
        ),
    )
    monkeypatch.setattr("prompt_checks.run_checks.get_model_by_spec", lambda _spec: model)

    rc = checks_main(["--prompt", "extract_bug_intent", "--local", "--limit", "1", "--model", "openai:fake"])
    assert rc == 0

    plan_model = _TracingFakeChatModel(
        reply_text="ok",
        structured_handler=lambda schema, _msgs: schema(ways_in=[], then=[], cannot_test="Not in map"),
    )
    monkeypatch.setattr("prompt_checks.run_checks.get_model_by_spec", lambda _spec: plan_model)
    rc_plan = checks_main(["--prompt", "plan_page_steps", "--local", "--limit", "1", "--model", "openai:fake"])
    assert rc_plan == 0

    langsmith_wire.flush()
    assert langsmith_wire.requests == []


def test_cli_pipeline_redacts_top_level_and_nested_runs(
    langsmith_wire: FakeLangSmithTransport, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Top-level bug_finder_run trace and nested Stage 1 model runs redact secrets on the wire."""
    model = _TracingFakeChatModel(
        reply_text=f"saw {FAKE_OWN_SECRET}",
        structured_handler=lambda schema, _msgs: schema(
            is_bug_report=False,
            page="/",
            expected_behavior="N/A",
            actual_behavior=f"Question with {FAKE_GH_TOKEN}",
            possible_failure="",
        ),
    )
    monkeypatch.setattr("src.orchestrator.stage1_intent.get_model", lambda *_a, **_kw: model)
    state = create_initial_state(BugReportInput(text=f"Help with {FAKE_GH_TOKEN} and {FAKE_OWN_SECRET}"))

    output = _run_pipeline(state, repo_path=None, target_url=None, artifacts_dir=".artifacts", logger=None)
    assert isinstance(output, Stage1Output)

    runs = langsmith_wire.all_runs()
    assert {"bug_finder_run", "stage1_extract_intent"} <= {r.get("name") for r in runs}
    wire_text = langsmith_wire.all_trace_text()
    assert FAKE_GH_TOKEN not in wire_text
    assert FAKE_OWN_SECRET not in wire_text
    assert "[hidden]" in wire_text


def test_eval_mode_redacts_dataset_examples_project_metadata_and_feedback_bytes(
    langsmith_wire: FakeLangSmithTransport,
) -> None:
    """Dataset example create/update, project metadata, and feedback comments redact secrets on the wire."""
    client = langsmith.Client(auto_batch_tracing=False)
    case1 = CheckCase(
        id="case_secret_1",
        inputs={"text": f"Checkout fails with {FAKE_GH_TOKEN} and tag_{FAKE_AKIA_KEY}"},
        expected={"is_bug_report": True, "expected_status": "complete", "note": f"env {FAKE_OWN_SECRET}"},
        tags=[f"tag_{FAKE_OPENAI_KEY}"],
    )
    ds_name = sync_langsmith_dataset("extract_bug_intent", [case1], client)

    # Update the example with another secret.
    case1_updated = CheckCase(
        id="case_secret_1",
        inputs={"text": f"Updated failure with {FAKE_OPENAI_KEY} and {FAKE_OWN_SECRET}"},
        expected={"is_bug_report": True, "expected_status": "complete"},
        tags=["smoke"],
    )
    sync_langsmith_dataset("extract_bug_intent", [case1_updated], client)

    # Project metadata upload (create_project + update_project).
    project = client.create_project(
        f"exp-{ds_name}",
        metadata={"prompt_ref": f"v1-{FAKE_GH_TOKEN}", "env_secret": FAKE_OWN_SECRET},
    )
    client.update_project(project.id, metadata={"updated": f"tag_{FAKE_AKIA_KEY}"})

    # Feedback comment carrying raw run error & stack trace from make_langsmith_checkers.
    checker = make_langsmith_checkers("extract_bug_intent")[0]
    raw_trace = f'Traceback:\n  RuntimeError: failed with {FAKE_GH_TOKEN} and {FAKE_OWN_SECRET}'
    eval_res = checker(SimpleNamespace(error=raw_trace, outputs=None), SimpleNamespace(outputs={}))
    comment = eval_res["results"][0]["comment"]
    client.create_feedback(run_id=uuid4(), session_id=project.id, key="pass", score=0.0, comment=comment)

    # Also test multipart/batched feedback path (trace_id set + use_multipart=True).
    langsmith_wire.use_multipart = True
    mp_client = langsmith.Client()
    try:
        mp_client.create_feedback(
            run_id=uuid4(), trace_id=uuid4(), session_id=project.id, key="pass", score=0.0, comment=comment
        )
        mp_client.flush(timeout=5)
    finally:
        mp_client.cleanup(timeout=5)

    all_sent = b"\n".join(body for method, _, body in langsmith_wire.requests if method in ("POST", "PATCH"))
    sent_text = all_sent.decode("utf-8", errors="replace")
    assert all_sent, "Expected dataset/project/feedback HTTP writes"
    for secret in (FAKE_GH_TOKEN, FAKE_OPENAI_KEY, FAKE_AKIA_KEY, FAKE_OWN_SECRET):
        assert secret not in sent_text
    assert "[hidden]" in sent_text

    # Uploaded examples must remain valid, usable eval cases.
    create_posts = [
        json.loads(body.decode("utf-8"))
        for method, url, body in langsmith_wire.requests
        if method == "POST" and url.rstrip("/").endswith("/examples")
    ]
    assert len(create_posts) == 1
    uploaded_inputs = create_posts[0]["inputs"]
    uploaded_outputs = create_posts[0]["outputs"]
    assert "text" in uploaded_inputs and "[hidden]" in uploaded_inputs["text"]
    assert uploaded_outputs["is_bug_report"] is True
    assert uploaded_outputs["expected_status"] == "complete"
    checked = check_case(
        "extract_bug_intent",
        {"status": "complete", "summary": {"is_bug_report": True, "page": "", "expected_behavior": "", "actual_behavior": "", "possible_failure": ""}},
        uploaded_outputs,
    )
    assert checked.passed is True


def test_order_independent_models_and_repo_agent_sync_async_stream_redact_secrets(
    langsmith_wire: FakeLangSmithTransport,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """get_model, get_model_by_spec, and create_repo_agent redact secrets before any @traceable runs (sync/async/stream)."""
    monkeypatch.setattr("src.orchestrator.models.init_chat_model", lambda *_a, **_kw: _TracingFakeChatModel(
        reply_text=f"reply {FAKE_GH_TOKEN} {FAKE_OWN_SECRET}",
    ))
    monkeypatch.setenv("OPENAI_API_KEY", FAKE_OPENAI_KEY)

    m1 = get_model("extract_intent")
    m1.invoke([HumanMessage(content=f"sync invoke {FAKE_GH_TOKEN} {FAKE_OWN_SECRET}")])

    m2 = get_model_by_spec("openai:fake")
    asyncio.run(m2.ainvoke([HumanMessage(content=f"async invoke {FAKE_GH_TOKEN} {FAKE_OPENAI_KEY}")]))
    list(m2.stream([HumanMessage(content=f"stream invoke {FAKE_OWN_SECRET} tag_{FAKE_AKIA_KEY}")]))

    (tmp_path / "secret.py").write_text(f'TOKEN = "{FAKE_GH_TOKEN}"\n', encoding="utf-8")
    agent_model = _TracingFakeChatModel(
        reply_text=f"agent done {FAKE_OWN_SECRET}",
        tool_calls_once=[{"name": "read_file", "args": {"file_path": "/secret.py"}, "id": "call_s1", "type": "tool_call"}],
    )
    agent = create_repo_agent(tmp_path, agent_model, system_prompt=f"System hint {FAKE_OWN_SECRET}")
    agent.invoke({"messages": [("user", f"check {FAKE_GH_TOKEN}")]})

    agent_model2 = _TracingFakeChatModel(reply_text=f"async agent {FAKE_GH_TOKEN}")
    agent2 = create_repo_agent(tmp_path, agent_model2, system_prompt="System")
    asyncio.run(agent2.ainvoke({"messages": [("user", f"async check {FAKE_OWN_SECRET}")]}))
    list(agent2.stream({"messages": [("user", f"stream check {FAKE_OPENAI_KEY}")]}))

    wire_text = langsmith_wire.all_trace_text()
    assert wire_text, "Expected traces on the wire"
    for secret in (FAKE_GH_TOKEN, FAKE_OPENAI_KEY, FAKE_AKIA_KEY, FAKE_OWN_SECRET):
        assert secret not in wire_text
    assert "[hidden]" in wire_text


def test_tracing_v2_enabled_without_env_vars_redacts_secrets_and_screenshots(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LangChain tracing_v2_enabled() with no tracing env vars still redacts secrets and screenshots."""
    if rt._CLIENT is not None:
        rt._CLIENT.cleanup(timeout=5)
    langsmith.configure(client=None)

    transport = FakeLangSmithTransport()
    monkeypatch.setattr(
        requests.Session,
        "send",
        lambda session, request, **kwargs: transport.send(session, request, **kwargs),
    )
    for var in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2", "LANGCHAIN_TRACING", "LANGCHAIN_HANDLER"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("LANGSMITH_API_KEY", FAKE_LS_KEY)
    monkeypatch.setenv("LANGSMITH_ENDPOINT", "https://langsmith.invalid")
    monkeypatch.setenv("TEST_V2_SECRET", FAKE_OWN_SECRET)
    ls_utils.get_env_var.cache_clear()

    image_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"V2_SECRET_PIXELS" * 8).decode("ascii")
    model = _TracingFakeChatModel(reply_text=f"saw {FAKE_GH_TOKEN}")
    msg = HumanMessage(
        content=[
            {"type": "text", "text": f"v2 report {FAKE_GH_TOKEN} {FAKE_OWN_SECRET}"},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{image_b64}"}},
        ]
    )
    try:
        with tracing_v2_enabled(project_name="v2-no-env"):
            model.invoke([msg])
        wire_text = transport.all_trace_text()
        assert wire_text, "Expected tracing_v2_enabled() to emit trace bytes"
        assert FAKE_GH_TOKEN not in wire_text
        assert FAKE_OWN_SECRET not in wire_text
        assert image_b64 not in wire_text
        assert "[hidden]" in wire_text
        assert IMAGE_HIDDEN in wire_text
        # Model still received the original unredacted message.
        assert image_b64 in str(model.seen_messages[0][0].content)
    finally:
        if rt._CLIENT is not None:
            rt._CLIENT.cleanup(timeout=5)
        langsmith.configure(client=None)
        monkeypatch.undo()
        ls_utils.get_env_var.cache_clear()


def test_bytes_and_path_values_including_in_events_are_redacted_before_serialization(
    langsmith_wire: FakeLangSmithTransport,
) -> None:
    """bytes, bytearray, raw image bytes, and Path values in inputs/outputs/events never leak secrets or base64 secrets."""
    client = langsmith.Client(auto_batch_tracing=False)
    secret_bytes = f"header {FAKE_GH_TOKEN} {FAKE_OWN_SECRET}".encode("utf-8")
    secret_bytes_b64 = base64.b64encode(secret_bytes).decode("ascii")
    token_b64 = base64.b64encode(FAKE_GH_TOKEN.encode("utf-8")).decode("ascii")
    png_bytes = b"\x89PNG\r\n\x1a\n" + b"RAW_EVENT_PNG_BYTES" * 4
    png_b64 = base64.b64encode(png_bytes).decode("ascii")
    secret_path = Path(f"/tmp/{FAKE_OWN_SECRET}/tag_{FAKE_AKIA_KEY}.txt")

    run_id = uuid4()
    client.create_run(
        id=run_id,
        name="bytes_and_path_run",
        run_type="chain",
        inputs={"raw": secret_bytes, "buf": bytearray(secret_bytes), "file": secret_path, "img": png_bytes},
        events=[
            {
                "name": "debug",
                "time": "2026-12-29T12:00:00Z",
                "kwargs": {"payload": secret_bytes, "path": secret_path, "png": png_bytes},
            }
        ],
    )
    client.update_run(run_id, outputs={"out_bytes": secret_bytes, "out_path": secret_path})

    wire_text = langsmith_wire.all_trace_text()
    assert wire_text
    for forbidden in (FAKE_GH_TOKEN, FAKE_OWN_SECRET, FAKE_AKIA_KEY, secret_bytes_b64, token_b64, png_b64):
        assert forbidden not in wire_text
    assert "[hidden]" in wire_text
    assert IMAGE_HIDDEN in wire_text


def test_all_inline_image_block_shapes_and_line_wrapped_uris_are_stripped(
    langsmith_wire: FakeLangSmithTransport,
) -> None:
    """OpenAI, Anthropic, Gemini, LangChain v1, media, line-wrapped data URIs, and typeless image sources never leak."""
    chunk1 = "QUFBQUFBQUFBQUFBQUFB"
    chunk2 = "QkJCQkJCQkJCQkJCQkJC"
    chunk3 = "Q0NDQ0NDQ0NDQ0NDQ0ND"
    wrapped_uri = f"data:image/png;base64,{chunk1}\n{chunk2}\r\n{chunk3}=="
    model = _TracingFakeChatModel(reply_text="done")
    msg = HumanMessage(
        content=[
            {"type": "image_url", "image_url": {"url": wrapped_uri}},
            {"type": "image_url", "image_url": f"data:image/webp;base64,{chunk1}"},
            {"type": "image", "base64": chunk2, "mime_type": "image/jpeg"},
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": chunk3}},
            {"inline_data": {"mime_type": "image/png", "data": chunk1 + chunk3}},
            {"type": "media", "data": chunk1 + chunk2, "mime_type": "image/png"},
            {"type": "text", "text": f"Inline html <img src='{wrapped_uri}'> end"},
            {"type": "image", "source": {"media_type": "image/png", "data": chunk2 + chunk3}},
            {"source": {"media_type": "image/jpeg", "data": chunk3 + chunk1}},
        ]
    )
    model.invoke([msg])

    wire_text = langsmith_wire.all_trace_text()
    assert wire_text
    for chunk in (chunk1, chunk2, chunk3):
        assert chunk not in wire_text
    assert IMAGE_HIDDEN in wire_text


def test_prompt_checks_local_works_and_sends_nothing_when_only_langchain_tracing_is_set(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`prompt_checks --local` passes and uploads zero bytes when only LANGCHAIN_TRACING=true is set."""
    if rt._CLIENT is not None:
        rt._CLIENT.cleanup(timeout=5)
    langsmith.configure(client=None)

    transport = FakeLangSmithTransport()
    monkeypatch.setattr(
        requests.Session,
        "send",
        lambda session, request, **kwargs: transport.send(session, request, **kwargs),
    )
    for var in ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2", "LANGCHAIN_HANDLER"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("LANGCHAIN_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", FAKE_LS_KEY)
    monkeypatch.setenv("LANGSMITH_ENDPOINT", "https://langsmith.invalid")
    ls_utils.get_env_var.cache_clear()

    model = _TracingFakeChatModel(
        reply_text="ok",
        structured_handler=lambda schema, _msgs: schema(
            is_bug_report=True,
            page="/checkout",
            expected_behavior="Discount applies",
            actual_behavior="Total stays $100",
            possible_failure="Promo bug",
        ),
    )
    monkeypatch.setattr("prompt_checks.run_checks.get_model_by_spec", lambda _spec: model)
    out_file = tmp_path / "local.json"

    try:
        rc = checks_main(
            [
                "--prompt", "extract_bug_intent",
                "--local",
                "--limit", "1",
                "--model", "openai:fake",
                "--output", str(out_file),
            ]
        )
        assert rc == 0
        summary = json.loads(out_file.read_text(encoding="utf-8"))
        assert summary["pass_rate"] == 1.0
        assert len(summary["cases"]) == 1 and summary["cases"][0]["passed"] is True
        assert summary["cases"][0]["error"] is None
        assert transport.requests == []
        assert os.environ.get("LANGCHAIN_TRACING") == "true"
    finally:
        if rt._CLIENT is not None:
            rt._CLIENT.cleanup(timeout=5)
        langsmith.configure(client=None)
        monkeypatch.undo()
        ls_utils.get_env_var.cache_clear()


def test_preexisting_unredacted_client_and_direct_structured_output_still_redact(
    langsmith_wire: FakeLangSmithTransport,
) -> None:
    """Even a pre-existing bare Client() or direct structured_output() call redacts secrets on the wire."""
    langsmith.configure(client=langsmith.Client(auto_batch_tracing=False))
    plain_model = _TracingFakeChatModel(reply_text=f"preexisting {FAKE_OPENAI_KEY}")
    plain_model.invoke([HumanMessage(content=f"Preexisting client {FAKE_GH_TOKEN}")])

    model = _TracingFakeChatModel(
        reply_text=f"direct {FAKE_GH_TOKEN}",
        structured_handler=lambda schema, _msgs: schema(
            is_bug_report=True,
            page="/",
            expected_behavior="Works",
            actual_behavior=f"Broken {FAKE_OWN_SECRET}",
            possible_failure="Bug",
        ),
    )
    structured_output(model, ReportSummary).invoke([HumanMessage(content=f"Direct {FAKE_GH_TOKEN} {FAKE_OWN_SECRET}")])

    wire_text = langsmith_wire.all_trace_text()
    assert wire_text
    assert FAKE_GH_TOKEN not in wire_text
    assert FAKE_OPENAI_KEY not in wire_text
    assert FAKE_OWN_SECRET not in wire_text
    assert "[hidden]" in wire_text


def test_redaction_failure_is_fail_closed_and_sends_no_raw_bytes(
    langsmith_wire: FakeLangSmithTransport, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If redaction raises an error, raw data is never serialized or transmitted to LangSmith."""
    import src.orchestrator.tracing as tracing_mod

    monkeypatch.setattr(tracing_mod, "redact_trace", lambda _v: (_ for _ in ()).throw(RuntimeError("redactor boom")))
    client = langsmith.Client(auto_batch_tracing=False)
    with pytest.raises(RuntimeError, match="redactor boom"):
        client.create_run(
            id=uuid4(),
            name="fail_closed_run",
            run_type="chain",
            inputs={"secret": FAKE_GH_TOKEN},
        )
    all_sent = b"\n".join(body for _, _, body in langsmith_wire.requests)
    assert FAKE_GH_TOKEN.encode("utf-8") not in all_sent
    assert not any(method == "POST" for method, _, _ in langsmith_wire.requests)


def test_secret_set_in_env_after_import_is_still_redacted(
    langsmith_wire: FakeLangSmithTransport, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Adding a new secret env var after module import is immediately redacted on the wire."""
    late_secret = "late-dynamic-secret-after-import-4242"
    monkeypatch.setenv("LATE_DYNAMIC_SECRET", late_secret)
    model = _TracingFakeChatModel(reply_text=f"late {late_secret}")
    model.invoke([HumanMessage(content=f"input {late_secret}")])

    wire_text = langsmith_wire.all_trace_text()
    assert wire_text
    assert late_secret not in wire_text
    assert "[hidden]" in wire_text


def test_untested_langsmith_version_or_missing_hook_raises_clear_error_at_import() -> None:
    """An untested langsmith version or any missing replaced attribute raises a clear RuntimeError at import."""
    repo_root = Path(__file__).resolve().parent.parent
    cases = [
        ("langsmith.__version__ = '0.99.0'", "0.99.0", None),
        ("delattr(ls_serde, 'dumps_json')", None, "dumps_json"),
        ("delattr(ls_ops, '_dumps_json')", None, "_dumps_json"),
        ("delattr(ls_client.Client, 'request_with_retries')", None, "request_with_retries"),
    ]
    for tamper, expected_version, expected_missing in cases:
        code = f"""
import json, socket, requests, langsmith
from langsmith import client as ls_client, run_trees as ls_run_trees
from langsmith._internal import _operations as ls_ops, _serde as ls_serde

orig_connect = socket.socket.connect
def _no_net(self, addr):
    if self.family in (socket.AF_INET, socket.AF_INET6):
        raise AssertionError(f"Blocked socket {{addr!r}}")
    return orig_connect(self, addr)
socket.socket.connect = _no_net

sent = []
requests.Session.send = lambda self, req, **kw: (sent.append(req.url), None)[1]

{tamper}

try:
    import src.orchestrator  # noqa: F401
except Exception as exc:
    print(json.dumps({{"exc_type": type(exc).__name__, "message": str(exc), "sent": sent}}))
else:
    raise AssertionError("Expected import to fail with RuntimeError")
"""
        env = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": os.environ.get("HOME", ""),
            "LANGSMITH_TRACING": "true",
            "LANGSMITH_API_KEY": FAKE_LS_KEY,
            "LANGSMITH_ENDPOINT": "https://langsmith.invalid",
            "LANGSMITH_PROJECT": "guard-test",
        }
        done = subprocess.run(
            [sys.executable, "-c", code], cwd=repo_root, env=env, capture_output=True, text=True, timeout=30
        )
        assert done.returncode == 0, f"Subprocess failed:\nSTDOUT:\n{done.stdout}\nSTDERR:\n{done.stderr}"
        info = json.loads(done.stdout.strip().splitlines()[-1])
        assert info["exc_type"] == "RuntimeError", f"Expected RuntimeError, got {info}"
        assert info["sent"] == []
        msg = info["message"]
        assert ">=0.18.0,<=0.18.3" in msg
        assert "uv sync" in msg
        assert (expected_version or langsmith.__version__) in msg
        if expected_missing:
            assert expected_missing in msg


@pytest.mark.parametrize(
    "secret",
    [
        'made-up"quote"trace-secret',
        "made-up\\backslash\\trace-secret",
        "made-up\nnewline\ntrace-secret",
        "made-up\ttab\ttrace-secret",
    ],
    ids=["quote", "backslash", "newline", "tab"],
)
def test_json_escaped_env_secrets_are_redacted_on_trace_wire(
    langsmith_wire: FakeLangSmithTransport, monkeypatch: pytest.MonkeyPatch, secret: str
) -> None:
    """Env secrets with quotes, backslashes, newlines, or tabs cannot leak in JSON-escaped form."""
    monkeypatch.setenv("ESCAPED_TRACE_SECRET", secret)
    embedded = json.dumps({"token": secret})
    escaped = json.dumps(secret)[1:-1]

    client = langsmith.Client(auto_batch_tracing=False)
    client.create_run(
        id=uuid4(),
        name="escaped_secret_run",
        run_type="chain",
        inputs={"embedded_str": embedded, "embedded_bytes": embedded.encode("utf-8")},
    )

    wire_text = langsmith_wire.all_trace_text()
    assert wire_text
    assert secret not in wire_text
    assert escaped not in wire_text
    assert json.dumps(escaped)[1:-1] not in wire_text
    assert "[hidden]" in wire_text


def test_numeric_env_secrets_are_redacted_in_traces(
    langsmith_wire: FakeLangSmithTransport, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Numeric secrets stored as int or float values are redacted on the wire while ordinary numbers stay."""
    monkeypatch.setenv("NUMERIC_INT_SECRET", "987654321098")
    monkeypatch.setenv("NUMERIC_FLOAT_SECRET", "123456.789012")

    client = langsmith.Client(auto_batch_tracing=False)
    client.create_run(
        id=uuid4(),
        name="numeric_secret_run",
        run_type="chain",
        inputs={"secret_int": 987654321098, "secret_float": 123456.789012, "normal_int": 42, "flag": True},
    )

    wire_text = langsmith_wire.all_trace_text()
    assert wire_text
    assert "987654321098" not in wire_text
    assert "123456.789012" not in wire_text
    assert "[hidden]" in wire_text
    assert '"normal_int":42' in wire_text
    assert '"flag":true' in wire_text


def test_dict_with_tuple_and_frozenset_keys_keeps_run_and_redacts_keys(
    langsmith_wire: FakeLangSmithTransport,
) -> None:
    """Runs containing dicts with tuple or frozenset keys are still uploaded, with keys redacted."""
    client = langsmith.Client(auto_batch_tracing=False)
    client.create_run(
        id=uuid4(),
        name="non_str_key_run",
        run_type="chain",
        inputs={
            "nested": {
                ("user", FAKE_GH_TOKEN): f"val {FAKE_OPENAI_KEY}",
                frozenset({"env", FAKE_OWN_SECRET}): "val2",
            }
        },
    )

    posts = langsmith_wire.trace_posts()
    assert posts, "Run with tuple/frozenset dict keys vanished instead of being uploaded"
    wire_text = "\n".join(body for _, _, body in posts)
    assert "non_str_key_run" in wire_text
    assert FAKE_GH_TOKEN not in wire_text
    assert FAKE_OPENAI_KEY not in wire_text
    assert FAKE_OWN_SECRET not in wire_text
    assert "[hidden]" in wire_text


def test_importlib_reload_tracing_is_safe_and_keeps_redacting(
    langsmith_wire: FakeLangSmithTransport,
) -> None:
    """Reloading src.orchestrator.tracing repeatedly causes no recursion and preserves redaction."""
    import src.orchestrator.tracing as tracing_mod

    importlib.reload(tracing_mod)
    importlib.reload(tracing_mod)

    model = _TracingFakeChatModel(reply_text=f"after reload {FAKE_GH_TOKEN}")
    model.invoke([HumanMessage(content=f"reload input {FAKE_OWN_SECRET}")])

    wire_text = langsmith_wire.all_trace_text()
    assert wire_text
    assert FAKE_GH_TOKEN not in wire_text
    assert FAKE_OWN_SECRET not in wire_text
    assert "[hidden]" in wire_text


def test_fresh_process_importing_only_normal_entrypoints_redacts_without_importing_tracing() -> None:
    """Fresh Python processes importing only normal entrypoints (never tracing) still redact all uploads."""
    repo_root = Path(__file__).resolve().parent.parent
    base_env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", ""),
        "LANGSMITH_TRACING": "true",
        "LANGSMITH_API_KEY": FAKE_LS_KEY,
        "LANGSMITH_ENDPOINT": "https://langsmith.invalid",
        "LANGSMITH_PROJECT": "fresh-proc-test",
    }

    # 1. Orchestrator entrypoint only (src.orchestrator.models), never importing tracing directly.
    orch_code = r"""
import json, socket, requests
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult

orig_connect = socket.socket.connect
def _no_net(self, addr):
    if self.family in (socket.AF_INET, socket.AF_INET6):
        raise AssertionError(f"Blocked socket {addr!r}")
    return orig_connect(self, addr)
socket.socket.connect = _no_net

sent = []
def _fake_send(self, req, **kw):
    body = req.body if isinstance(req.body, bytes) else (req.body.encode() if isinstance(req.body, str) else b"")
    sent.append((req.method, req.url, body))
    r = requests.Response(); r.request = req; r.url = req.url; r.status_code = 200
    if req.url.endswith("/info"):
        r._content = json.dumps({"version": "0.10.0", "batch_ingest_config": {"use_multipart_endpoint": False, "size_limit": 100, "scale_up_nthreads_limit": 1, "scale_up_qsize_trigger": 1000, "scale_down_nempty_trigger": 4}, "instance_flags": {"zstd_compression_enabled": False}}).encode()
    else:
        r._content = b"{}"
    return r
requests.Session.send = _fake_send

from src.orchestrator.models import resolve_model_name
assert resolve_model_name("extract_intent")

secret = "ghp_" + "FreshProcessOrchSecret1234567890ab"
class _M(BaseChatModel):
    @property
    def _llm_type(self): return "fake"
    def _generate(self, messages, stop=None, run_manager=None, **kw):
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=f"out {secret}"))])

_M().invoke([HumanMessage(content=f"in {secret}")])
from langsmith import run_trees as rt
rt._CLIENT.flush(timeout=5)
rt._CLIENT.cleanup(timeout=5)
posts = b"\n".join(b for m, _, b in sent if m == "POST")
assert posts, "expected trace POST"
assert secret.encode() not in posts, "raw secret leaked in fresh orchestrator process"
assert b"[hidden]" in posts
print("ORCH_OK")
"""
    done_orch = subprocess.run(
        [sys.executable, "-c", orch_code],
        cwd=repo_root,
        env=base_env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert done_orch.returncode == 0 and "ORCH_OK" in done_orch.stdout, (
        f"Orchestrator fresh-process check failed:\nSTDOUT:\n{done_orch.stdout}\nSTDERR:\n{done_orch.stderr}"
    )

    # 2. prompt_checks entrypoint only (prompt_checks.datasets), never importing tracing directly.
    checks_code = r"""
import json, socket, uuid, requests

orig_connect = socket.socket.connect
def _no_net(self, addr):
    if self.family in (socket.AF_INET, socket.AF_INET6):
        raise AssertionError(f"Blocked socket {addr!r}")
    return orig_connect(self, addr)
socket.socket.connect = _no_net

sent = []
datasets = []
def _fake_send(self, req, **kw):
    body = req.body if isinstance(req.body, bytes) else (req.body.encode() if isinstance(req.body, str) else b"")
    sent.append((req.method, req.url, body))
    r = requests.Response(); r.request = req; r.url = req.url; r.status_code = 200
    if req.url.endswith("/info"):
        r._content = json.dumps({"version": "0.10.0", "batch_ingest_config": {"use_multipart_endpoint": False, "size_limit": 100, "scale_up_nthreads_limit": 1, "scale_up_qsize_trigger": 1000, "scale_down_nempty_trigger": 4}, "instance_flags": {"zstd_compression_enabled": False, "dataset_examples_multipart_enabled": False}}).encode()
    elif req.method == "GET" and "/datasets" in req.url and "/examples" not in req.url:
        r._content = json.dumps(datasets).encode()
    elif req.method == "POST" and req.url.rstrip("/").endswith("/datasets"):
        ds = {"id": str(uuid.uuid4()), "name": json.loads(body)["name"], "data_type": "kv", "tenant_id": str(uuid.uuid4()), "created_at": "2026-12-29T12:00:00Z", "modified_at": "2026-12-29T12:00:00Z"}
        datasets.append(ds)
        r._content = json.dumps(ds).encode()
    elif req.method == "GET" and "/examples" in req.url:
        r._content = b"[]"
    elif req.method == "POST" and req.url.rstrip("/").endswith("/examples"):
        p = json.loads(body)
        r._content = json.dumps({"id": str(uuid.uuid4()), "dataset_id": p["dataset_id"], "inputs": p["inputs"], "outputs": p.get("outputs"), "metadata": p.get("metadata") or {}, "created_at": "2026-12-29T12:00:00Z", "modified_at": "2026-12-29T12:00:00Z"}).encode()
    else:
        r._content = b"{}"
    return r
requests.Session.send = _fake_send

from prompt_checks.datasets import CheckCase, sync_langsmith_dataset
import langsmith

secret = "ghp_" + "FreshProcessChecksSecret1234567890"
client = langsmith.Client(auto_batch_tracing=False)
sync_langsmith_dataset("extract_bug_intent", [CheckCase(id="c1", inputs={"text": f"bug {secret}"}, expected={"is_bug_report": True})], client)
posts = b"\n".join(b for m, _, b in sent if m == "POST")
assert posts
assert secret.encode() not in posts, "raw secret leaked in fresh prompt_checks process"
assert b"[hidden]" in posts
print("CHECKS_OK")
"""
    done_checks = subprocess.run(
        [sys.executable, "-c", checks_code],
        cwd=repo_root,
        env=base_env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert done_checks.returncode == 0 and "CHECKS_OK" in done_checks.stdout, (
        f"prompt_checks fresh-process check failed:\nSTDOUT:\n{done_checks.stdout}\nSTDERR:\n{done_checks.stderr}"
    )


def test_request_with_retries_redacts_json_and_params_and_preserves_dataset_lookup(
    langsmith_wire: FakeLangSmithTransport,
) -> None:
    """request_with_retries redacts json= and params= while normal dataset lookup queries remain intact."""
    client = langsmith.Client(auto_batch_tracing=False)
    ds_name = "bug-finder-checks-extract_bug_intent"
    client.create_dataset(dataset_name=ds_name)
    assert client.has_dataset(dataset_name=ds_name) is True

    client.request_with_retries(
        "POST",
        "/feedback-configs",
        json={"key": f"cfg-{FAKE_GH_TOKEN}", "note": FAKE_OWN_SECRET},
    )
    client.request_with_retries(
        "GET",
        "/runs",
        params={"filter": f"eq({FAKE_OPENAI_KEY})", "extra": FAKE_OWN_SECRET},
    )

    # Normal dataset lookup must still query the exact dataset name.
    dataset_gets = [url for method, url, _ in langsmith_wire.requests if method == "GET" and "/datasets" in url]
    assert any(f"name={ds_name}" in url for url in dataset_gets)

    all_urls = "\n".join(url for _, url, _ in langsmith_wire.requests)
    all_bodies = b"\n".join(body for _, _, body in langsmith_wire.requests).decode("utf-8", errors="replace")
    combined = all_urls + "\n" + all_bodies
    for secret in (FAKE_GH_TOKEN, FAKE_OPENAI_KEY, FAKE_OWN_SECRET):
        assert secret not in combined
    assert "[hidden]" in all_bodies
    assert "%5Bhidden%5D" in all_urls or "[hidden]" in all_urls


def test_run_tree_to_headers_redacts_metadata(langsmith_wire: FakeLangSmithTransport) -> None:
    """RunTree.to_headers() redacts secrets in serialized baggage metadata."""
    tree = rt.RunTree(
        name="distributed_root",
        run_type="chain",
        extra={"metadata": {"user_token": FAKE_GH_TOKEN, "env_secret": FAKE_OWN_SECRET}},
    )
    headers = tree.to_headers()
    header_text = json.dumps(headers)
    assert "baggage" in headers
    assert FAKE_GH_TOKEN not in header_text
    assert FAKE_OWN_SECRET not in header_text
    assert "hidden" in header_text


def test_standalone_run_in_docker_emits_no_langsmith_traces(
    langsmith_wire: FakeLangSmithTransport, tmp_path: Path
) -> None:
    """Calling sandbox run_in_docker directly never uploads unredacted traces to LangSmith."""
    attempt_dir = tmp_path / "attempt_1"

    def _fake_cmd(cmd: list[str], **kwargs: Any) -> Any:
        artifacts = attempt_dir / "artifacts"
        (artifacts / "result.json").write_text('{"exit_code": 1}', encoding="utf-8")
        (artifacts / "error.txt").write_text(f"AssertionError {FAKE_GH_TOKEN}", encoding="utf-8")
        return SimpleNamespace(returncode=1, stdout="", stderr="")

    record = run_in_docker(
        "http://127.0.0.1:5173/",
        attempt_dir,
        ValidatedScript("def repro(page, target_url):\n    pass\n"),
        run_cmd=_fake_cmd,
    )
    assert record.outcome == AttemptOutcome.ASSERTION_FAILED
    langsmith_wire.flush()
    assert langsmith_wire.requests == []
