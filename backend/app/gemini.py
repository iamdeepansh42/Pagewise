from functools import lru_cache

from google import genai
from google.genai import types

from .config import settings
from .models import CostLog

@lru_cache(maxsize=1)
def gemini_client() -> genai.Client:
    if not settings.gemini_enabled:
        raise RuntimeError("GEMINI_API_KEY is not configured")
    return genai.Client(
        api_key=settings.gemini_api_key,
        http_options=types.HttpOptions(
            timeout=settings.gemini_timeout_ms,
            retry_options=types.HttpRetryOptions(
                attempts=settings.gemini_retry_attempts,
                initial_delay=0.5,
                max_delay=2.0,
                exp_base=2.0,
                jitter=0.25,
                http_status_codes=[408, 429, 500, 502, 503, 504, 529],
            ),
        ),
    )


def record_usage(db, user_id: int, model: str, usage) -> None:
    """Persist provider usage without assuming a paid price tier."""
    if usage is None:
        return
    input_tokens = int(getattr(usage, "prompt_token_count", 0) or 0)
    output_tokens = int(getattr(usage, "candidates_token_count", 0) or 0)
    db.add(CostLog(
        user_id=user_id,
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_usd=0.0,
    ))


def generate_text(model: str, prompt: str, contents: str, *, json_output: bool = False):
    config = types.GenerateContentConfig(
        system_instruction=prompt,
        response_mime_type="application/json" if json_output else None,
    )
    return gemini_client().models.generate_content(
        model=model,
        contents=contents,
        config=config,
    )


def failure_reason(exc: Exception) -> str:
    status = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if status == 400:
        return "Gemini rejected the request configuration (HTTP 400)"
    if status == 401:
        return "Gemini rejected the API credentials (HTTP 401)"
    if status == 403:
        return "Gemini denied API access for this project (HTTP 403)"
    if status == 404:
        return "Gemini could not find or enable the configured model (HTTP 404)"
    if status == 429:
        return "Gemini free-tier quota or rate limit was reached (HTTP 429)"
    if isinstance(status, int) and status >= 500:
        return f"Gemini service error (HTTP {status})"
    exception_name = type(exc).__name__
    if exception_name in {"TimeoutError", "APITimeoutError"}:
        return "Gemini request timed out"
    if exception_name in {"APIConnectionError", "ConnectError", "ReadError"}:
        return "Could not connect to the Gemini API"
    return f"Gemini request failed ({exception_name})"


def stream_text(model: str, system_instruction: str, history: list[dict]):
    contents = [
        types.Content(
            role="model" if item["role"] == "assistant" else "user",
            parts=[types.Part(text=item["content"])],
        )
        for item in history
        if item.get("content")
    ]
    return gemini_client().models.generate_content_stream(
        model=model,
        contents=contents,
        config=types.GenerateContentConfig(system_instruction=system_instruction),
    )
