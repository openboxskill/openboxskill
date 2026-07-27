"""One-shot, privacy-safe structured model calls for decision nodes."""

from __future__ import annotations

import asyncio
import logging
from time import monotonic
from typing import TypeVar

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, ValidationError

from config.settings import Settings
from usage.manager import UsageManager, extract_token_usage

T = TypeVar("T", bound=BaseModel)

DEFAULT_STRUCTURED_TIMEOUT_SECONDS = 15.0
logger = logging.getLogger(__name__)


def create_decision_model(settings: Settings) -> BaseChatModel | None:
    """Create a model instance dedicated to cheap structured decisions."""
    provider = settings.active_provider
    if provider == "local":
        return None
    if provider == "qwen":
        return ChatOpenAI(
            api_key=settings.qwen_api_key,
            base_url=settings.qwen_base_url,
            model=settings.qwen_decision_model,
            temperature=settings.qwen_temperature,
            extra_body={"enable_thinking": False},
        )
    return ChatOpenAI(
        api_key=settings.openai_api_key,
        model=settings.openai_model,
        temperature=0,
    )


def _response_usage(response: object) -> dict[str, int]:
    metadata = getattr(response, "usage_metadata", None)
    if metadata:
        return extract_token_usage(metadata)
    return extract_token_usage(getattr(response, "response_metadata", None))


async def ainvoke_structured(
    model: BaseChatModel,
    schema: type[T],
    *,
    system: str,
    user: str,
    usage: UsageManager | None,
    usage_provider: str,
    usage_kind: str,
    timeout_seconds: float = DEFAULT_STRUCTURED_TIMEOUT_SECONDS,
) -> T | None:
    """Invoke one structured decision call and fail closed to the caller's fallback."""
    started = monotonic()
    success = False
    tokens = {"input_tokens": 0, "output_tokens": 0, "cached_tokens": 0}
    try:
        structured_options = {"method": "function_calling"} if usage_provider == "qwen" else {}
        runnable = model.with_structured_output(
            schema,
            include_raw=True,
            **structured_options,
        )
        async with asyncio.timeout(timeout_seconds):
            result = await runnable.ainvoke(
                [
                    SystemMessage(content=system),
                    HumanMessage(content=user),
                ]
            )

        raw = result.get("raw") if isinstance(result, dict) else None
        tokens = _response_usage(raw)
        if isinstance(result, dict) and result.get("parsing_error") is not None:
            return None
        parsed = result.get("parsed") if isinstance(result, dict) else result
        validated = parsed if isinstance(parsed, schema) else schema.model_validate(parsed)
        success = True
        return validated
    except (TimeoutError, ValidationError, TypeError, ValueError, NotImplementedError) as exc:
        logger.warning(
            "Structured decision fallback provider=%s kind=%s error=%s",
            usage_provider,
            usage_kind,
            type(exc).__name__,
        )
        return None
    except Exception as exc:  # noqa: BLE001 - provider failures use deterministic fallback
        logger.warning(
            "Structured decision provider failure provider=%s kind=%s error=%s",
            usage_provider,
            usage_kind,
            type(exc).__name__,
        )
        return None
    finally:
        if usage is not None:
            try:
                usage.record(
                    usage_provider,
                    usage_kind,
                    success=success,
                    duration_ms=int((monotonic() - started) * 1000),
                    **tokens,
                )
            except Exception as exc:  # noqa: BLE001 - telemetry cannot break fallback
                logger.warning(
                    "Structured decision usage write failed provider=%s kind=%s error=%s",
                    usage_provider,
                    usage_kind,
                    type(exc).__name__,
                )
