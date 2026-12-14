import json
import re
import time
from typing import Any

import httpx

from app.config import settings

_LAST_CALL_TS = 0.0
_MIN_CALL_INTERVAL_SEC = 1.2
_RETRYABLE_STATUS = {429, 500, 502, 503, 504}


def _strip_json_fences(text: str) -> str:
    cleaned = text.strip()
    match = re.search(r"```(?:json)?\s*(.*?)```", cleaned, re.DOTALL)
    if match:
        cleaned = match.group(1).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        return cleaned[start : end + 1]
    return cleaned


def _valid_key(val: str) -> bool:
    return bool(val and "your_" not in val and val.strip())


def has_api_key(provider: str | None = None) -> bool:
    p = (provider or settings.neo_llm_provider).lower().strip()
    if p == "gemini":
        return _valid_key(settings.gemini_api_key)
    if p == "groq":
        return _valid_key(settings.groq_api_key)
    if p == "openrouter":
        return _valid_key(settings.openrouter_api_key)
    return False


def _provider_order() -> list[str]:
    primary = settings.neo_llm_provider.lower().strip()
    candidates = [primary, "gemini", "groq", "openrouter"]
    seen: list[str] = []
    for p in candidates:
        if p not in seen and has_api_key(p):
            seen.append(p)
    return seen


def _pace_calls() -> None:
    global _LAST_CALL_TS
    now = time.monotonic()
    elapsed = now - _LAST_CALL_TS
    if _LAST_CALL_TS > 0 and elapsed < _MIN_CALL_INTERVAL_SEC:
        time.sleep(_MIN_CALL_INTERVAL_SEC - elapsed)
    _LAST_CALL_TS = time.monotonic()


def _post_with_backoff(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    max_attempts: int = 3,
) -> httpx.Response:
    last_exc: Exception | None = None
    for attempt in range(max_attempts):
        _pace_calls()
        resp = httpx.post(url, headers=headers, json=payload, timeout=90)
        if resp.status_code in _RETRYABLE_STATUS and attempt < max_attempts - 1:
            retry_after = resp.headers.get("Retry-After")
            try:
                delay = float(retry_after) if retry_after else (2.5 * (2 ** attempt))
            except ValueError:
                delay = 2.5 * (2 ** attempt)
            time.sleep(min(delay, 20.0))
            continue
        try:
            resp.raise_for_status()
            return resp
        except httpx.HTTPStatusError as exc:
            last_exc = exc
            raise
    if last_exc:
        raise last_exc
    raise RuntimeError("LLM request failed after retries")


def _call_single_provider(
    provider: str,
    system_prompt: str,
    user_prompt: str,
    json_mode: bool = False,
) -> str:
    use_custom_model = (provider == settings.neo_llm_provider.lower().strip()) and bool(settings.neo_llm_model)

    if provider == "gemini":
        model = settings.neo_llm_model if use_custom_model else "gemini-3.5-flash-lite"
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        payload: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {"temperature": 0.2, "maxOutputTokens": 8192},
        }
        if json_mode:
            payload["generationConfig"]["responseMimeType"] = "application/json"
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": settings.gemini_api_key,
        }
        resp = _post_with_backoff(url, headers=headers, payload=payload)
        data = resp.json()
        return data["candidates"][0]["content"]["parts"][0]["text"]

    if provider in ("groq", "openrouter"):
        if provider == "groq":
            url = "https://api.groq.com/openai/v1/chat/completions"
            api_key = settings.groq_api_key
            model = settings.neo_llm_model if use_custom_model else "openai/gpt-oss-120b"
        else:
            url = "https://openrouter.ai/api/v1/chat/completions"
            api_key = settings.openrouter_api_key
            model = settings.neo_llm_model if use_custom_model else "google/gemini-2.5-flash"

        payload = {
            "model": model,
            "temperature": 0.2,
            "max_tokens": 8192,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        headers = {"Authorization": f"Bearer {api_key}"}
        resp = _post_with_backoff(url, headers=headers, payload=payload)
        return resp.json()["choices"][0]["message"]["content"]

    raise ValueError(f"Unsupported NEO_LLM_PROVIDER: {provider}")


def call_llm(system_prompt: str, user_prompt: str, json_mode: bool = False) -> str:
    providers = _provider_order()
    if not providers:
        raise RuntimeError("No valid LLM API key configured in .env")

    errors: list[str] = []
    for provider in providers:
        try:
            return _call_single_provider(provider, system_prompt, user_prompt, json_mode=json_mode)
        except Exception as exc:
            errors.append(f"{provider}: {exc}")
            continue

    raise RuntimeError("All configured LLM providers failed -> " + " | ".join(errors))


def call_llm_json(system_prompt: str, user_prompt: str) -> dict[str, Any]:
    last_err: Exception | None = None
    for _ in range(2):
        raw = call_llm(system_prompt, user_prompt, json_mode=True)
        cleaned = _strip_json_fences(raw)
        if not cleaned:
            last_err = ValueError("Empty response from LLM")
            continue
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError as exc:
            last_err = exc
    raise last_err or ValueError("Invalid JSON response from LLM")