"""Kimi K3.1 on Amazon Bedrock, called through the OpenAI-compatible Chat Completions endpoint.

The client asks for a JSON object, checks it against a Pydantic model and, when the reply is not
valid, asks once more with the error. Network errors and rate limits are retried by the SDK.
Prompts and the key are never logged.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

import openai
from pydantic import BaseModel, ValidationError

from bid_setu.core.config import Settings
from bid_setu.core.exceptions import LlmError, LlmNotConfiguredError

logger = logging.getLogger(__name__)

_MAX_ECHO_CHARS = 3000
_HEAVY_EFFORTS = frozenset({"medium", "high", "xhigh", "max"})


@dataclass
class LlmUsage:
    """Token counts of one or more calls."""

    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0

    def add(self, other: LlmUsage) -> None:
        self.calls += other.calls
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens
        self.reasoning_tokens += other.reasoning_tokens

    def as_dict(self) -> dict[str, int]:
        return {
            "calls": self.calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "reasoning_tokens": self.reasoning_tokens,
        }


@dataclass
class JsonResult[T: BaseModel]:
    """A validated model reply and what it cost."""

    data: T
    usage: LlmUsage = field(default_factory=LlmUsage)


class JsonLlm(Protocol):
    """What the services need from a language model; tests supply a fake with this shape."""

    @property
    def model(self) -> str: ...

    @property
    def configured(self) -> bool: ...

    async def complete_json[T: BaseModel](
        self,
        *,
        system: str,
        user: str,
        schema: type[T],
        effort: str,
        max_output_tokens: int,
        label: str,
    ) -> JsonResult[T]: ...


def extract_json_object(text: str) -> str:
    """The JSON object inside a model reply that may be wrapped in code fences or chatter."""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        first_newline = cleaned.find("\n")
        cleaned = cleaned[first_newline + 1 :] if first_newline != -1 else cleaned[3:]
        if cleaned.rstrip().endswith("```"):
            cleaned = cleaned.rstrip()[:-3]
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end < start:
        return cleaned.strip()
    return cleaned[start : end + 1]


def _usage_of(response: Any) -> LlmUsage:
    usage = getattr(response, "usage", None)
    if usage is None:
        return LlmUsage(calls=1)
    details = getattr(usage, "completion_tokens_details", None)
    reasoning = getattr(details, "reasoning_tokens", 0) if details is not None else 0
    return LlmUsage(
        calls=1,
        prompt_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
        completion_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
        reasoning_tokens=int(reasoning or 0),
    )


class LlmClient:
    """Calls Kimi K3.1 on Bedrock. At most `llm_max_concurrency` calls run at the same time."""

    def __init__(self, settings: Settings, *, client: Any | None = None) -> None:
        self._settings = settings
        self._slots = asyncio.Semaphore(settings.llm_max_concurrency)
        self._client: Any | None = client
        self._model = settings.bedrock_model_id

    @property
    def model(self) -> str:
        return self._model

    @property
    def configured(self) -> bool:
        return self._client is not None or self._settings.llm_configured

    def _sdk(self) -> Any:
        if self._client is None:
            token = self._settings.aws_bearer_token_bedrock
            if token is None or not token.get_secret_value():
                raise LlmNotConfiguredError(
                    "The language model is not configured. Set AWS_BEARER_TOKEN_BEDROCK in .env."
                )
            self._client = openai.AsyncOpenAI(
                api_key=token.get_secret_value(),
                base_url=self._settings.bedrock_base_url,
                timeout=self._settings.llm_timeout_seconds,
                max_retries=self._settings.llm_max_retries,
            )
        return self._client

    async def aclose(self) -> None:
        closer = getattr(self._client, "close", None)
        if closer is not None:
            await closer()

    async def _chat(
        self,
        messages: list[dict[str, str]],
        *,
        effort: str,
        max_output_tokens: int,
        label: str,
    ) -> tuple[str, str | None, LlmUsage]:
        sdk = self._sdk()
        started = time.monotonic()
        try:
            async with self._slots:
                response = await sdk.chat.completions.create(
                    model=self._model,
                    messages=messages,
                    max_tokens=max_output_tokens,
                    response_format={"type": "json_object"},
                    extra_body={"reasoning_effort": effort},
                )
        except openai.AuthenticationError as exc:
            raise LlmError(
                "Bedrock rejected the key (HTTP 401). Check AWS_BEARER_TOKEN_BEDROCK."
            ) from exc
        except openai.PermissionDeniedError as exc:
            raise LlmError(
                "Bedrock denied access (HTTP 403). The key may lack access to the model."
            ) from exc
        except openai.RateLimitError as exc:
            raise LlmError("Bedrock is rate limiting requests. Try again shortly.") from exc
        except openai.APITimeoutError as exc:
            raise LlmError(
                f"The model did not answer within {self._settings.llm_timeout_seconds:g} s."
            ) from exc
        except openai.APIConnectionError as exc:
            raise LlmError("Could not reach Bedrock. Check the network and AWS_REGION.") from exc
        except openai.APIStatusError as exc:
            raise LlmError(f"Bedrock returned HTTP {exc.status_code}.") from exc

        usage = _usage_of(response)
        choice = response.choices[0]
        content = choice.message.content or ""
        finish = getattr(choice, "finish_reason", None)
        logger.info(
            "LLM %s: %.1fs prompt=%d completion=%d reasoning=%d finish=%s",
            label,
            time.monotonic() - started,
            usage.prompt_tokens,
            usage.completion_tokens,
            usage.reasoning_tokens,
            finish,
        )
        return content, finish, usage

    async def complete_json[T: BaseModel](
        self,
        *,
        system: str,
        user: str,
        schema: type[T],
        effort: str,
        max_output_tokens: int,
        label: str,
    ) -> JsonResult[T]:
        """Ask for a JSON object and return it validated; one corrective retry on a bad reply."""
        messages: list[dict[str, str]] = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        total = LlmUsage()
        problem = ""
        current_effort = effort
        for attempt in (1, 2):
            content, finish, usage = await self._chat(
                messages, effort=current_effort, max_output_tokens=max_output_tokens, label=label
            )
            total.add(usage)
            try:
                payload = json.loads(extract_json_object(content))
                if not isinstance(payload, dict):
                    raise ValueError("the reply is not a JSON object")
                return JsonResult(data=schema.model_validate(payload), usage=total)
            except (ValueError, ValidationError) as exc:
                if finish == "length":
                    problem = (
                        "the reply was cut off because it was too long; "
                        "reply again with fewer and shorter items"
                    )
                    # Thinking tokens count toward the limit, so think less on the second try.
                    if current_effort in _HEAVY_EFFORTS:
                        current_effort = "low"
                elif isinstance(exc, ValidationError):
                    problem = "; ".join(
                        f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}"
                        for err in exc.errors()[:6]
                    )
                else:
                    problem = str(exc)[:300]
                logger.warning(
                    "LLM %s attempt %d gave an unusable reply: %s", label, attempt, problem
                )
                if attempt == 2:
                    break
                messages = [
                    *messages,
                    {"role": "assistant", "content": content[:_MAX_ECHO_CHARS]},
                    {
                        "role": "user",
                        "content": (
                            f"That reply could not be used: {problem}. "
                            "Reply again with only the corrected JSON object."
                        ),
                    },
                ]
        raise LlmError(f"The model returned an unusable reply twice ({problem}).")
