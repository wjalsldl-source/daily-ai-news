from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

import httpx

from daily_news.config import Settings

logger = logging.getLogger(__name__)


_MAX_OUTPUT_TOKEN_CAP = 65536


class _TruncatedOutputError(RuntimeError):
    """Raised when Gemini exhausts maxOutputTokens before emitting complete text."""


@dataclass
class TokenUsage:
    prompt_tokens: int = 0
    output_tokens: int = 0
    thoughts_tokens: int = 0
    calls: int = 0
    models_used: list[str] = field(default_factory=list)

    def add(self, model: str, meta: dict[str, Any]) -> None:
        self.prompt_tokens += int(meta.get("promptTokenCount") or 0)
        self.output_tokens += int(meta.get("candidatesTokenCount") or 0)
        self.thoughts_tokens += int(meta.get("thoughtsTokenCount") or 0)
        self.calls += 1
        if model not in self.models_used:
            self.models_used.append(model)

    def to_dict(self) -> dict[str, Any]:
        return {
            "prompt_tokens": self.prompt_tokens,
            "output_tokens": self.output_tokens,
            "thoughts_tokens": self.thoughts_tokens,
            "calls": self.calls,
            "models_used": self.models_used,
        }


def _extract_json_text(raw: str) -> str:
    text = (raw or "").strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.DOTALL | re.IGNORECASE)
    if fence:
        return fence.group(1).strip()
    start_obj = text.find("{")
    start_arr = text.find("[")
    starts = [p for p in (start_obj, start_arr) if p >= 0]
    if not starts:
        return text
    start = min(starts)
    end_char = "}" if text[start] == "{" else "]"
    end = text.rfind(end_char)
    if end > start:
        return text[start : end + 1]
    return text


class GeminiClient:
    """Lightweight REST client for Google Gemini API (works identically on Python 3.9+)."""

    def __init__(self, settings: Settings) -> None:
        self.api_key = settings.gemini_api_key
        self.base_url = settings.gemini_base_url.rstrip("/")
        self.flash_model = settings.gemini_flash_model
        self.pro_model = settings.gemini_pro_model
        self.proxy = settings.http_proxy
        self.usage = TokenUsage()

    async def generate_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        tier: str = "flash",
        temperature: float = 0.4,
        max_output_tokens: int = 8192,
        response_schema: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        primary_model = self.pro_model if tier == "pro" else self.flash_model
        models_to_try = [primary_model]
        if primary_model != self.flash_model:
            models_to_try.append(self.flash_model)

        last_exc: Exception | None = None
        for model in models_to_try:
            cur_max_tokens = max_output_tokens
            for json_attempt in range(1, 3):
                finish_reason: str | None = None
                try:
                    text, finish_reason = await self._call_model(
                        model=model,
                        system_prompt=system_prompt,
                        user_prompt=user_prompt,
                        temperature=temperature,
                        max_output_tokens=cur_max_tokens,
                        response_mime_type="application/json",
                        response_schema=response_schema,
                    )
                    return json.loads(_extract_json_text(text))
                except (json.JSONDecodeError, _TruncatedOutputError) as exc:
                    last_exc = exc
                    if json_attempt < 2:
                        next_tokens = min(
                            _MAX_OUTPUT_TOKEN_CAP, max(cur_max_tokens * 2, 16384)
                        )
                        logger.warning(
                            "Gemini model [%s] returned truncated/invalid JSON "
                            "(finishReason=%s, max_output_tokens=%d, attempt %d/2): %s; "
                            "retrying with max_output_tokens=%d...",
                            model,
                            finish_reason,
                            cur_max_tokens,
                            json_attempt,
                            exc,
                            next_tokens,
                        )
                        cur_max_tokens = next_tokens
                        continue
                    logger.warning(
                        "Gemini model [%s] failed after JSON retry: %s", model, exc
                    )
                except Exception as exc:
                    last_exc = exc
                    logger.warning("Gemini model [%s] failed: %s", model, exc)
                    break

        raise RuntimeError(f"All Gemini attempts failed: {last_exc}") from last_exc

    async def _call_model(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        max_output_tokens: int,
        response_mime_type: str,
        response_schema: dict[str, Any] | None,
    ) -> tuple[str, str | None]:
        if not self.api_key:
            raise ValueError("GEMINI_API_KEY is not configured.")

        url = f"{self.base_url}/models/{model}:generateContent"
        generation_config: dict[str, Any] = {
            "temperature": temperature,
            "maxOutputTokens": max_output_tokens,
            "responseMimeType": response_mime_type,
        }
        if response_schema:
            generation_config["responseSchema"] = response_schema

        payload: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": generation_config,
        }

        client_kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(120.0, connect=15.0),
        }
        if self.proxy:
            client_kwargs["proxy"] = self.proxy

        last_err: Exception | None = None
        async with httpx.AsyncClient(**client_kwargs) as client:
            for attempt in range(1, 4):
                try:
                    resp = await client.post(
                        url,
                        headers={"x-goog-api-key": self.api_key},
                        json=payload,
                    )
                except httpx.RequestError as exc:
                    last_err = exc
                    if attempt < 3:
                        wait_s = 2.0 * attempt
                        logger.warning(
                            "Gemini request error (%s: %s, attempt %d/3), retrying in %.1fs...",
                            type(exc).__name__,
                            exc,
                            attempt,
                            wait_s,
                        )
                        await asyncio.sleep(wait_s)
                        continue
                    raise RuntimeError(
                        f"Gemini request failed after 3 attempts ({type(exc).__name__}: {exc})"
                    ) from exc

                if resp.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                    wait_s = 2.0 * attempt
                    logger.warning(
                        "Gemini HTTP %d (attempt %d/3), retrying in %.1fs...",
                        resp.status_code,
                        attempt,
                        wait_s,
                    )
                    await asyncio.sleep(wait_s)
                    continue

                if resp.status_code >= 400:
                    snippet = resp.text[:400]
                    raise RuntimeError(f"Gemini HTTP {resp.status_code}: {snippet}")

                data = resp.json()
                usage_meta = data.get("usageMetadata") or {}
                self.usage.add(model, usage_meta)

                candidates = data.get("candidates") or []
                if not candidates:
                    raise RuntimeError(f"Empty Gemini response: {str(data)[:300]}")
                finish_reason = candidates[0].get("finishReason")
                if finish_reason == "MAX_TOKENS":
                    logger.warning(
                        "Gemini model [%s] hit MAX_TOKENS limit; response may be truncated.",
                        model,
                    )
                parts = (candidates[0].get("content") or {}).get("parts") or []
                texts = [
                    str(p.get("text", ""))
                    for p in parts
                    if p.get("text") and not p.get("thought")
                ]
                combined = "".join(texts).strip()
                if not combined:
                    if finish_reason == "MAX_TOKENS":
                        raise _TruncatedOutputError(
                            f"Gemini model [{model}] exhausted MAX_TOKENS before emitting text."
                        )
                    raise RuntimeError("Gemini returned empty text parts.")
                return combined, str(finish_reason) if finish_reason is not None else None

        raise RuntimeError(f"Gemini call exhausted retries: {last_err}")
