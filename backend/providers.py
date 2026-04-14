from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Any

import requests


class ProviderError(RuntimeError):
    """Raised when the configured model provider request fails."""


@dataclass(slots=True)
class ProviderRequest:
    provider: str
    model_id: str
    api_url: str = ""
    api_key: str = ""
    local_mode: str = "ollama"
    openrouter_mode: str = "auto"
    timeout_seconds: int = 120


def call_model(config: ProviderRequest, system_prompt: str, user_prompt: str) -> tuple[str, int]:
    provider = (config.provider or "").strip().lower()
    if provider == "local":
        return _call_local(config, system_prompt, user_prompt)
    if provider == "gemini":
        return _call_gemini(config, system_prompt, user_prompt)
    if provider == "openrouter":
        return _call_openrouter(config, system_prompt, user_prompt)
    if provider == "deepseek":
        return _call_deepseek(config, system_prompt, user_prompt)
    raise ProviderError(f"Unsupported provider: {config.provider}")


def debug_jan_connection(api_url: str, api_key: str, model_id: str, timeout_seconds: int = 30) -> dict[str, Any]:
    timeout_seconds = max(5, min(120, int(timeout_seconds)))
    chat_endpoints = _build_jan_candidate_endpoints(api_url)
    model_endpoints = _build_jan_model_probe_urls(api_url)

    headers = {"Content-Type": "application/json"}
    if (api_key or "").strip():
        headers["Authorization"] = f"Bearer {(api_key or '').strip()}"

    chat_payload = {
        "model": (model_id or "").strip() or "__missing_model_id__",
        "messages": [{"role": "user", "content": "Reply with exactly: OK"}],
        "temperature": 0,
        "max_tokens": 8,
    }

    chat_tests: list[dict[str, Any]] = []
    for endpoint in chat_endpoints:
        started = time.perf_counter()
        try:
            response = requests.post(endpoint, json=chat_payload, headers=headers, timeout=timeout_seconds)
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            body_excerpt = _safe_text(response)
            has_choices = False
            response_model = ""
            if response.status_code < 400:
                try:
                    data = response.json()
                    choices = data.get("choices") or []
                    has_choices = bool(choices)
                    response_model = str(data.get("model") or "")
                except ValueError:
                    has_choices = False
            chat_tests.append(
                {
                    "endpoint": endpoint,
                    "statusCode": response.status_code,
                    "ok": response.status_code < 400,
                    "hasChoices": has_choices,
                    "responseModel": response_model,
                    "body": body_excerpt,
                    "elapsedMs": elapsed_ms,
                }
            )
        except requests.RequestException as exc:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            chat_tests.append(
                {
                    "endpoint": endpoint,
                    "statusCode": None,
                    "ok": False,
                    "hasChoices": False,
                    "responseModel": "",
                    "body": str(exc),
                    "elapsedMs": elapsed_ms,
                }
            )

    model_tests: list[dict[str, Any]] = []
    for endpoint in model_endpoints:
        started = time.perf_counter()
        try:
            response = requests.get(endpoint, headers=headers, timeout=timeout_seconds)
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            model_count = None
            if response.status_code < 400:
                try:
                    data = response.json()
                    model_count = len(data.get("data") or [])
                except ValueError:
                    model_count = None
            model_tests.append(
                {
                    "endpoint": endpoint,
                    "statusCode": response.status_code,
                    "ok": response.status_code < 400,
                    "modelCount": model_count,
                    "body": _safe_text(response),
                    "elapsedMs": elapsed_ms,
                }
            )
        except requests.RequestException as exc:
            elapsed_ms = int((time.perf_counter() - started) * 1000)
            model_tests.append(
                {
                    "endpoint": endpoint,
                    "statusCode": None,
                    "ok": False,
                    "modelCount": None,
                    "body": str(exc),
                    "elapsedMs": elapsed_ms,
                }
            )

    suggestion = _jan_debug_suggestion(chat_tests, model_tests)

    return {
        "input": {
            "apiUrl": api_url,
            "modelId": model_id,
            "timeoutSeconds": timeout_seconds,
            "apiKeyProvided": bool((api_key or "").strip()),
        },
        "chatTests": chat_tests,
        "modelsTests": model_tests,
        "suggestion": suggestion,
    }


def _call_local(config: ProviderRequest, system_prompt: str, user_prompt: str) -> tuple[str, int]:
    local_mode = (config.local_mode or "ollama").strip().lower()
    if local_mode == "ollama":
        return _call_ollama(config, system_prompt, user_prompt)
    if local_mode == "jan":
        return _call_jan(config, system_prompt, user_prompt)
    raise ProviderError(f"Unsupported local mode: {config.local_mode}")


def _call_jan(config: ProviderRequest, system_prompt: str, user_prompt: str) -> tuple[str, int]:
    model_id = config.model_id.strip()
    if not model_id:
        raise ProviderError("Model ID is required for Jan API Server.")

    errors: list[str] = []
    for endpoint in _build_jan_candidate_endpoints(config.api_url):
        try:
            return _call_openai_compatible(
                endpoint=endpoint,
                api_key=config.api_key,
                model_id=model_id,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                timeout_seconds=config.timeout_seconds,
            )
        except ProviderError as exc:
            detail = str(exc)
            if _is_invalid_host_header_error(detail):
                raise ProviderError(
                    "Jan rejected the request with 'Invalid host header'. "
                    "This is a Jan Trusted Hosts configuration issue, not an API key issue. "
                    "Add the LAN host/IP used by the client or backend, for example "
                    "'192.168.17.188', to Jan's Trusted Hosts and restart Jan API Server. "
                    f"Endpoint: {endpoint}. Detail: {detail}"
                ) from exc
            if "returned 401" in detail or "returned 403" in detail:
                raise ProviderError(
                    "Jan authentication failed. Check API key in Portal and Jan settings. "
                    f"Endpoint: {endpoint}. Detail: {detail}"
                ) from exc
            errors.append(f"{endpoint} -> {detail}")

    if not errors:
        raise ProviderError("Jan request failed before sending HTTP request.")

    joined = "\n".join(errors)
    raise ProviderError(
        "Jan request failed on all known endpoint variants. "
        "This usually means Jan cannot proxy to its model server, or endpoint path mismatch.\n"
        f"Tried:\n{joined}"
    )


def _build_jan_candidate_endpoints(api_url: str) -> list[str]:
    raw = (api_url or "").strip().rstrip("/")
    if raw:
        bases = [raw]
    else:
        bases = [
            "http://127.0.0.1:1927",
            "http://localhost:1927",
            "http://127.0.0.1:1337",
            "http://localhost:1337",
        ]

    candidates: list[str] = []
    for base in bases:
        lower = base.lower()
        if lower.endswith("/v1/chat/completions"):
            root = base[: -len("/v1/chat/completions")]
            candidates.append(base)
            candidates.append(f"{root}/chat/completions")
            continue
        if lower.endswith("/chat/completions"):
            root = base[: -len("/chat/completions")]
            candidates.append(base)
            candidates.append(f"{root}/v1/chat/completions")
            continue
        if lower.endswith("/v1"):
            root = base[: -len("/v1")]
            candidates.append(f"{base}/chat/completions")
            candidates.append(f"{root}/chat/completions")
            continue
        candidates.append(f"{base}/v1/chat/completions")
        candidates.append(f"{base}/chat/completions")

    return _unique(candidates)


def _build_jan_model_probe_urls(api_url: str) -> list[str]:
    urls: list[str] = []
    for endpoint in _build_jan_candidate_endpoints(api_url):
        if "/chat/completions" not in endpoint:
            continue
        root = endpoint.rsplit("/chat/completions", 1)[0]
        lower = root.lower()
        if lower.endswith("/v1"):
            urls.append(f"{root}/models")
            urls.append(f"{root[:-3]}/models")
        else:
            urls.append(f"{root}/models")
            urls.append(f"{root}/v1/models")
    return _unique(urls)


def _jan_debug_suggestion(chat_tests: list[dict[str, Any]], model_tests: list[dict[str, Any]]) -> str:
    bodies = [str(row.get("body") or "") for row in chat_tests + model_tests]
    if any(_is_invalid_host_header_error(body) for body in bodies):
        return (
            "Jan is rejecting the request because the Host header is not trusted. "
            "Add the LAN host/IP you are using, for example 192.168.17.188, to Jan's Trusted Hosts "
            "and restart Jan API Server. This is separate from API key auth."
        )
    statuses = [row.get("statusCode") for row in chat_tests if row.get("statusCode") is not None]
    if any(status in (401, 403) for status in statuses):
        return "Jan API key/auth failed (401/403). Check API key consistency between Portal and Jan."
    if any(row.get("ok") and row.get("hasChoices") for row in chat_tests):
        return "Jan chat endpoint is reachable and returns choices. Provider path is working."
    if statuses and all(status == 502 for status in statuses):
        return (
            "Jan received request but its internal proxy to model server failed (all 502). "
            "Check Jan model session base URL; it should usually be .../v1, not .../v1/chat/completions."
        )
    if statuses and all(status == 404 for status in statuses):
        return "Endpoint path mismatch (404). Try Jan base URL without extra path, e.g. http://127.0.0.1:1927."

    model_ok = [row for row in model_tests if row.get("ok")]
    if not statuses and not model_ok:
        return "Cannot reach Jan API server. Verify Jan is running and URL/port is correct."

    return "Jan connectivity is partial. Inspect chatTests/modelsTests details to locate exact failure point."


def _call_ollama(config: ProviderRequest, system_prompt: str, user_prompt: str) -> tuple[str, int]:
    endpoint = config.api_url.strip() or "http://localhost:11434/api/generate"
    payload = {
        "model": config.model_id.strip(),
        "prompt": f"{system_prompt.strip()}\n\n{user_prompt.strip()}",
        "stream": False,
    }
    if not payload["model"]:
        raise ProviderError("Model ID is required for Local/Ollama.")

    try:
        response = requests.post(endpoint, json=payload, timeout=config.timeout_seconds)
    except requests.RequestException as exc:
        raise ProviderError(f"Ollama request failed: {exc}") from exc

    if response.status_code >= 400:
        raise ProviderError(f"Ollama returned {response.status_code}: {_safe_text(response)}")

    try:
        data = response.json()
    except ValueError as exc:
        raise ProviderError(f"Ollama returned non-JSON response: {_safe_text(response)}") from exc

    text = (data.get("response") or "").strip()
    if not text:
        raise ProviderError("Ollama response is empty.")

    prompt_eval_count = _to_int(data.get("prompt_eval_count"))
    eval_count = _to_int(data.get("eval_count"))
    usage = prompt_eval_count + eval_count
    if usage <= 0:
        usage = _estimate_tokens(system_prompt, user_prompt, text)
    return text, usage


def _call_gemini(config: ProviderRequest, system_prompt: str, user_prompt: str) -> tuple[str, int]:
    api_key = config.api_key.strip()
    model_id = config.model_id.strip()
    if not api_key:
        raise ProviderError("API Key is required for Google Gemini.")
    if not model_id:
        raise ProviderError("Model ID is required for Google Gemini.")

    endpoint = (
        config.api_url.strip()
        or f"https://generativelanguage.googleapis.com/v1beta/models/{model_id}:generateContent?key={api_key}"
    )
    payload = {
        "system_instruction": {"parts": [{"text": system_prompt}]},
        "contents": [{"parts": [{"text": user_prompt}]}],
        "generationConfig": {"temperature": 0.2},
    }
    headers = {"Content-Type": "application/json"}

    try:
        response = requests.post(endpoint, json=payload, headers=headers, timeout=config.timeout_seconds)
    except requests.RequestException as exc:
        raise ProviderError(f"Gemini request failed: {exc}") from exc

    if response.status_code >= 400:
        raise ProviderError(f"Gemini returned {response.status_code}: {_safe_text(response)}")

    try:
        data = response.json()
    except ValueError as exc:
        raise ProviderError(f"Gemini returned non-JSON response: {_safe_text(response)}") from exc

    candidates = data.get("candidates") or []
    if not candidates:
        raise ProviderError("Gemini response has no candidates.")

    parts = ((candidates[0] or {}).get("content") or {}).get("parts") or []
    text_parts = [str(part.get("text", "")) for part in parts if isinstance(part, dict)]
    text = "\n".join(part for part in text_parts if part).strip()
    if not text:
        raise ProviderError("Gemini response text is empty.")

    usage_data = data.get("usageMetadata") or {}
    usage = _to_int(usage_data.get("totalTokenCount"))
    if usage <= 0:
        usage = _estimate_tokens(system_prompt, user_prompt, text)
    return text, usage



def _call_deepseek(config: ProviderRequest, system_prompt: str, user_prompt: str) -> tuple[str, int]:
    api_key = config.api_key.strip()
    model_id = config.model_id.strip()
    if not api_key:
        raise ProviderError("API Key is required for DeepSeek.")
    if not model_id:
        raise ProviderError("Model ID is required for DeepSeek.")

    errors: list[str] = []
    for endpoint in _build_deepseek_candidate_endpoints(config.api_url):
        try:
            return _call_openai_compatible(
                endpoint=endpoint,
                api_key=api_key,
                model_id=model_id,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                timeout_seconds=config.timeout_seconds,
            )
        except ProviderError as exc:
            errors.append(f"{endpoint} -> {exc}")

    raise ProviderError("DeepSeek request failed on all endpoint variants:\n" + "\n".join(errors))


def _build_deepseek_candidate_endpoints(api_url: str) -> list[str]:
    raw = (api_url or "").strip().rstrip("/")
    if not raw:
        return ["https://api.deepseek.com/v1/chat/completions", "https://api.deepseek.com/chat/completions"]

    lower = raw.lower()
    if lower.endswith("/v1/chat/completions"):
        root = raw[: -len("/v1/chat/completions")]
        return _unique([raw, f"{root}/chat/completions"])
    if lower.endswith("/chat/completions"):
        root = raw[: -len("/chat/completions")]
        return _unique([raw, f"{root}/v1/chat/completions"])
    if lower.endswith("/v1"):
        root = raw[: -len("/v1")]
        return _unique([f"{raw}/chat/completions", f"{root}/chat/completions"])
    return _unique([f"{raw}/v1/chat/completions", f"{raw}/chat/completions"])


def _call_openrouter(config: ProviderRequest, system_prompt: str, user_prompt: str) -> tuple[str, int]:
    api_key = config.api_key.strip()
    if not api_key:
        raise ProviderError("API Key is required for OpenRouter.")

    endpoint = _normalize_openai_compatible_endpoint(config.api_url, "https://openrouter.ai/api/v1/chat/completions")
    mode = (config.openrouter_mode or "auto").strip().lower()
    model_id = "openrouter/auto" if mode == "auto" else config.model_id.strip()
    if not model_id:
        raise ProviderError("Model ID is required for OpenRouter custom mode.")

    return _call_openai_compatible(
        endpoint=endpoint,
        api_key=api_key,
        model_id=model_id,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        timeout_seconds=config.timeout_seconds,
        extra_headers={"HTTP-Referer": "http://localhost", "X-Title": "AI Reviewer Portal"},
    )


def _call_openai_compatible(
    endpoint: str,
    api_key: str,
    model_id: str,
    system_prompt: str,
    user_prompt: str,
    timeout_seconds: int,
    extra_headers: dict[str, str] | None = None,
) -> tuple[str, int]:
    headers = {"Content-Type": "application/json"}
    if api_key.strip():
        headers["Authorization"] = f"Bearer {api_key.strip()}"
    if extra_headers:
        headers.update(extra_headers)

    payload = {
        "model": model_id,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.2,
    }
    try:
        response = requests.post(endpoint, json=payload, headers=headers, timeout=timeout_seconds)
    except requests.RequestException as exc:
        raise ProviderError(f"OpenAI-compatible request failed at {endpoint}: {exc}") from exc

    if response.status_code >= 400:
        raise ProviderError(f"Provider returned {response.status_code} at {endpoint}: {_safe_text(response)}")

    try:
        data = response.json()
    except ValueError as exc:
        raise ProviderError(f"Provider returned non-JSON response at {endpoint}: {_safe_text(response)}") from exc

    choices = data.get("choices") or []
    if not choices:
        raise ProviderError("Provider response has no choices.")

    message = choices[0].get("message") or {}
    text = _extract_message_content(message).strip()
    if not text:
        raise ProviderError("Provider response text is empty.")

    usage = _to_int((data.get("usage") or {}).get("total_tokens"))
    if usage <= 0:
        usage = _estimate_tokens(system_prompt, user_prompt, text)
    return text, usage


def _extract_message_content(message: dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        chunks: list[str] = []
        for part in content:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "text":
                chunks.append(str(part.get("text", "")))
        return "\n".join(text for text in chunks if text)
    return ""


def _normalize_openai_compatible_endpoint(api_url: str, fallback: str) -> str:
    raw = api_url.strip()
    if not raw:
        return fallback
    if raw.endswith("/chat/completions"):
        return raw
    if raw.endswith("/v1"):
        return f"{raw}/chat/completions"
    if raw.endswith("/v1/"):
        return f"{raw}chat/completions"
    return f"{raw.rstrip('/')}/v1/chat/completions"


def _safe_text(response: requests.Response) -> str:
    body = (response.text or "").strip()
    if body:
        return body[:500]
    reason = getattr(response, "reason", "")
    return f"<empty response>{f' reason={reason}' if reason else ''}"


def _estimate_tokens(system_prompt: str, user_prompt: str, completion: str) -> int:
    return max(1, math.ceil((len(system_prompt) + len(user_prompt) + len(completion)) / 4))


def _to_int(value: Any) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return 0


def _unique(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            result.append(item)
    return result


def _is_invalid_host_header_error(value: str) -> bool:
    return "invalid host header" in (value or "").strip().lower()
