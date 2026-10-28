"""LLM probe client implementations for proactive monitoring (TRD §10, A25)."""
from __future__ import annotations

import logging
import os
import re
import time
from typing import Protocol, runtime_checkable

import httpx

logger = logging.getLogger(__name__)


class ProbeClientError(RuntimeError):
    """Raised when an LLM probe request fails after retries."""


@runtime_checkable
class LLMProbeClient(Protocol):
    """Protocol for LLM probing clients."""

    def probe(self, prompt: str, temperature: float = 0.7) -> str:
        """Send prompt to the model and return the generated text response."""
        ...


def get_api_key_for_source(source_name: str) -> str | None:
    """Retrieve API key from environment for a given source name.

    Rule: FALCON_LLM_<NAME upper-cased, non-alphanumeric replaced with underscore>_API_KEY.
    Keys are never stored or logged (TRD §14).
    Fallback: For variant source names (e.g. gemini-flash-lite), fall back to base prefix
    (e.g. FALCON_LLM_GEMINI_API_KEY).
    """
    cleaned = re.sub(r"[^A-Za-z0-9]", "_", source_name).upper()
    env_var = f"FALCON_LLM_{cleaned}_API_KEY"
    val = os.environ.get(env_var)
    if not val and "_" in cleaned:
        prefix = cleaned.split("_")[0]
        val = os.environ.get(f"FALCON_LLM_{prefix}_API_KEY")
    if val is not None:
        val = val.strip().strip("'\"")
    return val


class ReplayClient:
    """Scripted or recorded responses for offline testing without network access."""

    def __init__(
        self,
        responses: dict[str, str] | list[str] | None = None,
        default_response: str = "",
    ) -> None:
        self.responses_dict: dict[str, str] | None = None
        self.responses_list: list[str] | None = None
        self.default_response = default_response
        self._index = 0

        if isinstance(responses, dict):
            self.responses_dict = responses
        elif isinstance(responses, list):
            self.responses_list = responses

    def probe(self, prompt: str, temperature: float = 0.7) -> str:
        """Return next recorded response or matching dict entry."""
        if self.responses_dict is not None:
            return self.responses_dict.get(prompt, self.default_response)
        elif self.responses_list is not None and len(self.responses_list) > 0:
            resp = self.responses_list[self._index % len(self.responses_list)]
            self._index += 1
            return resp
        return self.default_response


class OpenAICompatibleClient:
    """Client for OpenAI-compatible chat completion endpoints (commercial or self-hosted).

    Supports hosted endpoints (e.g. Gemini OpenAI compatibility layer) and local servers.
    Includes per-request timeout, one retry, HTTP 429 backoff with Retry-After,
    and configurable delay between requests.
    """

    def __init__(
        self,
        base_url: str,
        model_id: str,
        api_key: str,
        timeout_s: float = 60.0,
        delay_s: float = 0.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model_id = model_id
        self._api_key = api_key
        self.timeout_s = timeout_s
        self.delay_s = delay_s

    def _sanitize(self, text: str) -> str:
        """Ensure secret keys are never included in error strings or logs (TRD §14)."""
        if self._api_key and len(self._api_key) >= 6:
            return text.replace(self._api_key, "[REDACTED_API_KEY]")
        return text

    def probe(self, prompt: str, temperature: float = 0.7) -> str:
        """Execute chat completion request with one retry on failure."""
        if self.delay_s > 0:
            time.sleep(self.delay_s)

        endpoint = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model_id,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": temperature,
        }

        # Attempt up to 2 times (1 initial attempt + 1 retry)
        last_error: Exception | None = None
        with httpx.Client(timeout=self.timeout_s) as client:
            for attempt in range(2):
                try:
                    resp = client.post(endpoint, headers=headers, json=payload)

                    if resp.status_code == 200:
                        data = resp.json()
                        choices = data.get("choices", [])
                        if choices and isinstance(choices[0], dict):
                            msg = choices[0].get("message", {})
                            content = msg.get("content", "")
                            if isinstance(content, str):
                                return content
                        return ""

                    # Check for rate limiting 429
                    if resp.status_code == 429 and attempt == 0:
                        retry_after = resp.headers.get("Retry-After")
                        wait_time = 1.0
                        if retry_after:
                            try:
                                wait_time = min(max(float(retry_after), 0.01), 60.0)
                            except ValueError:
                                wait_time = 1.0
                        logger.warning(
                            "Rate limited (429) for model %s. Retrying after %.2fs...",
                            self.model_id,
                            wait_time,
                        )
                        time.sleep(wait_time)
                        continue

                    # Server error (5xx) on first attempt: retry once
                    if resp.status_code >= 500 and attempt == 0:
                        logger.warning(
                            "Transient server error %d for model %s. Retrying...",
                            resp.status_code,
                            self.model_id,
                        )
                        time.sleep(0.5)
                        continue

                    # Unsuccessful response: extract server error message
                    err_detail = ""
                    try:
                        err_body = resp.json()
                        err_obj = None
                        if (
                            isinstance(err_body, list)
                            and err_body
                            and isinstance(err_body[0], dict)
                        ):
                            err_obj = err_body[0].get("error", err_body[0])
                        elif isinstance(err_body, dict):
                            err_obj = err_body.get("error", err_body)

                        if isinstance(err_obj, dict):
                            err_detail = err_obj.get("message") or str(err_obj)
                        elif err_obj is not None:
                            err_detail = str(err_obj)
                    except Exception:
                        pass

                    if not err_detail:
                        err_detail = resp.text[:400].strip()

                    err_detail = self._sanitize(err_detail)
                    detail_str = f": {err_detail}" if err_detail else ""
                    msg = (
                        f"LLM request to '{self.model_id}' failed with HTTP "
                        f"{resp.status_code}{detail_str}"
                    )
                    raise ProbeClientError(msg)

                except (httpx.TimeoutException, httpx.NetworkError) as exc:
                    last_error = exc
                    if attempt == 0:
                        logger.warning(
                            "Network/timeout error for model %s: %s. Retrying...",
                            self.model_id,
                            type(exc).__name__,
                        )
                        time.sleep(0.5)
                        continue
                except ProbeClientError:
                    raise
                except Exception as exc:
                    last_error = exc
                    if attempt == 0:
                        time.sleep(0.5)
                        continue

        err_type = type(last_error).__name__ if last_error else "UnknownError"
        err_msg = self._sanitize(str(last_error)) if last_error else ""
        detail = f" ({err_msg})" if err_msg else ""
        raise ProbeClientError(
            f"LLM request to model '{self.model_id}' failed after 1 retry: {err_type}{detail}"
        ) from last_error
