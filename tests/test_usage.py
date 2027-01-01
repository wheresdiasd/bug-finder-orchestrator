"""Every run records how many tokens each model used, so its real cost can be worked out."""

import json

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage

from src.orchestrator import cli
from src.orchestrator.gates import ReadingResult
from src.orchestrator.schemas import ReportSummary


@pytest.mark.parametrize("fails", [False, True])
def test_usage_is_logged_even_when_the_run_fails(tmp_path, monkeypatch, fails: bool) -> None:
    def fake_pipeline(state, **_):
        reply = AIMessage(
            content="ok",
            usage_metadata={"input_tokens": 120, "output_tokens": 30, "total_tokens": 150},
            response_metadata={"model_name": "some-model"},
        )
        GenericFakeChatModel(messages=iter([reply])).invoke("hello")
        if fails:
            raise RuntimeError("stopped halfway")
        return cli.Stage1Output(
            stage1=ReadingResult(
                summary=ReportSummary(
                    page="/",
                    expected_behavior="works",
                    actual_behavior="broken",
                    possible_failure="bug",
                )
            )
        )

    monkeypatch.setattr(cli, "_run_pipeline", fake_pipeline)
    log = tmp_path / "events.jsonl"
    args = ["--text", "It is broken", "--log-file", str(log)]
    if fails:
        with pytest.raises(RuntimeError, match="stopped halfway"):
            cli.main(args)
    else:
        assert cli.main(args) == 0

    event = json.loads(log.read_text().splitlines()[-1])
    assert event["event"] == "usage"
    assert event["payload"]["models"]["some-model"]["input_tokens"] == 120
    assert event["payload"]["models"]["some-model"]["output_tokens"] == 30
