"""The Bedrock client: JSON replies, one corrective retry, error mapping, no secrets in errors."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import openai
import pytest
from pydantic import BaseModel, SecretStr

from bid_setu.core.config import Settings
from bid_setu.core.exceptions import LlmError, LlmNotConfiguredError
from bid_setu.llm.client import LlmClient, extract_json_object


class Answer(BaseModel):
    value: int
    label: str = ""


def _reply(
    content: str, finish: str = "stop", prompt: int = 100, completion: int = 20, reasoning: int = 5
):
    message = SimpleNamespace(content=content)
    choice = SimpleNamespace(message=message, finish_reason=finish)
    usage = SimpleNamespace(
        prompt_tokens=prompt,
        completion_tokens=completion,
        completion_tokens_details=SimpleNamespace(reasoning_tokens=reasoning),
    )
    return SimpleNamespace(choices=[choice], usage=usage)


class FakeSdk:
    """Stands in for AsyncOpenAI: returns or raises the queued items."""

    def __init__(self, items: list[Any]) -> None:
        self.items = list(items)
        self.requests: list[dict[str, Any]] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **kwargs: Any) -> Any:
        self.requests.append(kwargs)
        item = self.items.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


def _settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "mongodb_uri": SecretStr("mongodb://localhost:27017"),
        "aws_bearer_token_bedrock": SecretStr("test-token-123"),
        "_env_file": None,
    }
    return Settings(**{**base, **overrides})


async def _call(client: LlmClient, **kwargs: Any):
    return await client.complete_json(
        system="sys",
        user="user",
        schema=Answer,
        effort=kwargs.pop("effort", "low"),
        max_output_tokens=1000,
        label="test",
        **kwargs,
    )


def _status_error(cls: type[openai.APIStatusError], status: int) -> openai.APIStatusError:
    request = httpx.Request("POST", "https://bedrock.example/openai/v1/chat/completions")
    return cls(
        "boom with secret test-token-123",
        response=httpx.Response(status, request=request),
        body=None,
    )


def test_extract_json_object_handles_fences_and_chatter():
    assert extract_json_object('```json\n{"a": 1}\n```') == '{"a": 1}'
    assert extract_json_object('Here you go: {"a": {"b": 2}} Thanks') == '{"a": {"b": 2}}'
    assert extract_json_object('{"a": 1}') == '{"a": 1}'
    assert extract_json_object("no json") == "no json"


async def test_returns_validated_data_and_token_counts_and_sends_the_right_request():
    sdk = FakeSdk([_reply('{"value": 7, "label": "x"}', prompt=500, completion=40, reasoning=12)])
    client = LlmClient(_settings(), client=sdk)
    result = await _call(client, effort="medium")
    assert result.data == Answer(value=7, label="x")
    assert result.usage.as_dict() == {
        "calls": 1,
        "prompt_tokens": 500,
        "completion_tokens": 40,
        "reasoning_tokens": 12,
    }
    request = sdk.requests[0]
    assert request["model"] == "global.moonshotai.kimi-k3.1"
    assert request["response_format"] == {"type": "json_object"}
    assert request["extra_body"] == {"reasoning_effort": "medium"}
    assert request["messages"][0] == {"role": "system", "content": "sys"}


async def test_retries_once_with_the_error_when_the_reply_is_not_valid():
    sdk = FakeSdk([_reply('{"value": "not a number"}'), _reply('{"value": 3}')])
    result = await _call(LlmClient(_settings(), client=sdk))
    assert result.data.value == 3
    assert result.usage.calls == 2
    follow_up = sdk.requests[1]["messages"]
    assert follow_up[-2]["role"] == "assistant"
    assert "value" in follow_up[-1]["content"]


async def test_gives_up_after_two_unusable_replies():
    sdk = FakeSdk([_reply("not json at all"), _reply("{broken")])
    with pytest.raises(LlmError) as raised:
        await _call(LlmClient(_settings(), client=sdk))
    assert "twice" in raised.value.message
    assert len(sdk.requests) == 2


async def test_a_cut_off_reply_asks_for_a_shorter_one_and_thinks_less_the_second_time():
    sdk = FakeSdk([_reply('{"value": 1, "label": "abc', finish="length"), _reply('{"value": 1}')])
    await _call(LlmClient(_settings(), client=sdk), effort="medium")
    assert "cut off" in sdk.requests[1]["messages"][-1]["content"]
    assert sdk.requests[0]["extra_body"] == {"reasoning_effort": "medium"}
    assert sdk.requests[1]["extra_body"] == {"reasoning_effort": "low"}


async def test_effort_is_kept_when_a_reply_is_unusable_for_another_reason():
    sdk = FakeSdk([_reply("not json"), _reply('{"value": 1}')])
    await _call(LlmClient(_settings(), client=sdk), effort="medium")
    assert sdk.requests[1]["extra_body"] == {"reasoning_effort": "medium"}


async def test_accepts_a_reply_wrapped_in_code_fences():
    sdk = FakeSdk([_reply('```json\n{"value": 9}\n```')])
    assert (await _call(LlmClient(_settings(), client=sdk))).data.value == 9


async def test_not_configured_without_a_key():
    client = LlmClient(_settings(aws_bearer_token_bedrock=None))
    assert client.configured is False
    with pytest.raises(LlmNotConfiguredError):
        await _call(client)


@pytest.mark.parametrize(
    ("error", "needle"),
    [
        (_status_error(openai.AuthenticationError, 401), "rejected the key"),
        (_status_error(openai.PermissionDeniedError, 403), "denied access"),
        (_status_error(openai.RateLimitError, 429), "rate limiting"),
        (_status_error(openai.InternalServerError, 500), "HTTP 500"),
        (openai.APITimeoutError(httpx.Request("POST", "https://x")), "did not answer"),
        (openai.APIConnectionError(request=httpx.Request("POST", "https://x")), "Could not reach"),
    ],
)
async def test_network_and_api_errors_become_clear_messages_without_the_key(error, needle):
    client = LlmClient(_settings(), client=FakeSdk([error]))
    with pytest.raises(LlmError) as raised:
        await _call(client)
    assert needle in raised.value.message
    assert "test-token-123" not in raised.value.message


def test_settings_build_the_bedrock_endpoint_from_the_region():
    assert _settings(aws_region="us-west-2").bedrock_base_url == (
        "https://bedrock-runtime.us-west-2.amazonaws.com/openai/v1"
    )
    assert _settings().llm_configured is True
    assert _settings(aws_bearer_token_bedrock=SecretStr("")).llm_configured is False


def test_chunk_overlap_must_be_smaller_than_the_chunk_size():
    with pytest.raises(ValueError):
        _settings(chunk_max_words=200, chunk_overlap_words=200)
