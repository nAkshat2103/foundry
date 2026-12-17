from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import cast

import pytest
from openai import OpenAI

from foundry_orchestrator.llm import LLMRequest, LLMResult, LLMWrapper, recording_path
from foundry_orchestrator.specs import IssueSpec


class FakeCompletions:
    def create(self, **kwargs: object) -> SimpleNamespace:
        assert kwargs["model"] == "openai/gpt-oss-20b"
        response_format = kwargs["response_format"]
        assert isinstance(response_format, dict)
        assert response_format["type"] == "json_schema"
        json_schema = response_format["json_schema"]
        assert isinstance(json_schema, dict)
        assert json_schema["strict"] is True
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=(
                            '{"summary":"Add a sample feature.",'
                            '"acceptance_criteria":["The feature works."],'
                            '"open_questions":[]}'
                        )
                    )
                )
            ],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=3),
        )


class FakeClient:
    def __init__(self) -> None:
        self.chat = SimpleNamespace(completions=FakeCompletions())


def test_live_wrapper_tracks_usage_and_writes_recording(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("FOUNDRY_LLM_MODE", "live")
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    monkeypatch.setenv("FOUNDRY_LLM_RECORDINGS_DIR", str(tmp_path))
    request = LLMRequest(
        run_id="test-run",
        step_key="issue_spec_generated",
        system_prompt="Be concise.",
        user_prompt="Issue title: Example",
        response_schema=IssueSpec.model_json_schema(),
        response_schema_name="issue_spec",
    )

    result = LLMWrapper(client=cast(OpenAI, FakeClient())).complete(request)

    parsed = IssueSpec.model_validate_json(result.text)
    assert parsed.summary == "Add a sample feature."
    assert result.tokens_in == 10
    assert result.tokens_out == 3
    assert result.cost_usd == Decimal("0.00000278")
    assert recording_path(request, tmp_path).exists()


def test_replay_returns_saved_response_without_api_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("FOUNDRY_LLM_MODE", "replay")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setenv("FOUNDRY_LLM_RECORDINGS_DIR", str(tmp_path))
    request = LLMRequest(
        run_id="test-run",
        step_key="issue_spec_generated",
        system_prompt="Be concise.",
        user_prompt="Issue title: Example",
        response_schema=IssueSpec.model_json_schema(),
        response_schema_name="issue_spec",
    )
    path = recording_path(request, tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        LLMResult(
            text=(
                '{"summary":"Replayed spec.","acceptance_criteria":[], '
                '"open_questions":[]}'
            ),
            model="openai/gpt-oss-20b",
            tokens_in=10,
            tokens_out=3,
            cost_usd=Decimal("0.00000278"),
            latency_ms=4,
        ).model_dump_json(),
        encoding="utf-8",
    )

    replay_request = request.model_copy(update={"run_id": "another-run"})
    result = LLMWrapper().complete(replay_request)

    assert IssueSpec.model_validate_json(result.text).summary == "Replayed spec."


def test_recording_fingerprint_includes_response_schema() -> None:
    request = LLMRequest(
        run_id="test-run",
        step_key="issue_spec_generated",
        system_prompt="Be concise.",
        user_prompt="Issue title: Example",
        response_schema=IssueSpec.model_json_schema(),
        response_schema_name="issue_spec",
    )
    changed_schema = request.model_copy(
        update={"response_schema": {"type": "object", "properties": {}}}
    )

    assert recording_path(request) != recording_path(changed_schema)
