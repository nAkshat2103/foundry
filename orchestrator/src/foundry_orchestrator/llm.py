from __future__ import annotations

import hashlib
import json
import os
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

from openai import OpenAI
from pydantic import BaseModel, ConfigDict

GROQ_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_MODEL = "openai/gpt-oss-20b"
DEFAULT_INPUT_PRICE_PER_MILLION = Decimal("0.17")
DEFAULT_OUTPUT_PRICE_PER_MILLION = Decimal("0.36")
PRICE_DIVISOR = Decimal("1000000")


class LLMRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    step_key: str
    system_prompt: str
    user_prompt: str
    response_schema: dict[str, Any] | None = None
    response_schema_name: str | None = None
    max_completion_tokens: int = 120


class LLMResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    model: str
    tokens_in: int
    tokens_out: int
    cost_usd: Decimal
    latency_ms: int


def _model_name() -> str:
    return os.environ.get("FOUNDRY_LLM_MODEL", DEFAULT_MODEL)


def _prices() -> tuple[Decimal, Decimal]:
    input_price = Decimal(
        os.environ.get(
            "FOUNDRY_LLM_INPUT_PRICE_PER_MILLION",
            str(DEFAULT_INPUT_PRICE_PER_MILLION),
        )
    )
    output_price = Decimal(
        os.environ.get(
            "FOUNDRY_LLM_OUTPUT_PRICE_PER_MILLION",
            str(DEFAULT_OUTPUT_PRICE_PER_MILLION),
        )
    )
    if input_price < 0 or output_price < 0:
        raise ValueError("LLM token prices cannot be negative")
    return input_price, output_price


def recording_path(request: LLMRequest, recordings_dir: Path | None = None) -> Path:
    directory = recordings_dir or Path(
        os.environ.get("FOUNDRY_LLM_RECORDINGS_DIR", "data/llm-recordings")
    )
    model = _model_name()
    input_price, output_price = _prices()
    fingerprint_input = {
        "step_key": request.step_key,
        "system_prompt": request.system_prompt,
        "user_prompt": request.user_prompt,
        "response_schema": request.response_schema,
        "response_schema_name": request.response_schema_name,
        "max_completion_tokens": request.max_completion_tokens,
        "model": model,
        "input_price_per_million": str(input_price),
        "output_price_per_million": str(output_price),
    }
    canonical_request = json.dumps(
        fingerprint_input, sort_keys=True, separators=(",", ":")
    )
    fingerprint = hashlib.sha256(canonical_request.encode("utf-8")).hexdigest()
    return directory / f"{fingerprint}.json"


class LLMWrapper:
    def __init__(self, client: OpenAI | None = None) -> None:
        self._client = client

    def complete(self, request: LLMRequest) -> LLMResult:
        mode = os.environ.get("FOUNDRY_LLM_MODE", "live")
        if mode not in ("live", "replay"):
            raise ValueError("FOUNDRY_LLM_MODE must be 'live' or 'replay'")

        path = recording_path(request)
        if mode == "replay":
            if not path.exists():
                raise FileNotFoundError(f"No LLM recording found for {path.stem}")
            return LLMResult.model_validate_json(path.read_text(encoding="utf-8"))

        api_key = os.environ.get("GROQ_API_KEY")
        if not api_key:
            raise ValueError("GROQ_API_KEY is required when FOUNDRY_LLM_MODE=live")

        model = _model_name()
        client = self._client or OpenAI(
            api_key=api_key,
            base_url=GROQ_BASE_URL,
            max_retries=0,
        )
        started_at = time.perf_counter()
        request_kwargs: dict[str, Any] = {}
        if request.response_schema is not None:
            if request.response_schema_name is None:
                raise ValueError("Structured LLM requests require a schema name")
            request_kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": request.response_schema_name,
                    "strict": True,
                    "schema": request.response_schema,
                },
            }

        response = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": request.system_prompt},
                {"role": "user", "content": request.user_prompt},
            ],
            max_completion_tokens=request.max_completion_tokens,
            **request_kwargs,
        )
        latency_ms = round((time.perf_counter() - started_at) * 1000)
        text = response.choices[0].message.content
        usage = response.usage
        if text is None or usage is None:
            raise ValueError("Groq response did not include text and token usage")

        input_price, output_price = _prices()
        cost_usd = (
            Decimal(usage.prompt_tokens) * input_price
            + Decimal(usage.completion_tokens) * output_price
        ) / PRICE_DIVISOR
        result = LLMResult(
            text=text,
            model=model,
            tokens_in=usage.prompt_tokens,
            tokens_out=usage.completion_tokens,
            cost_usd=cost_usd,
            latency_ms=latency_ms,
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = path.with_suffix(".tmp")
        temporary_path.write_text(result.model_dump_json(indent=2), encoding="utf-8")
        temporary_path.replace(path)
        return result
