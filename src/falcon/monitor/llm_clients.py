"""LLM probe client implementations for proactive monitoring (TRD §10, A25)."""
from __future__ import annotations

import logging
import os
import random
import re
import time
from typing import Protocol, runtime_checkable

import httpx

logger = logging.getLogger(__name__)

TRANSIENT_STATUS_CODES = {429, 500, 502, 503, 504}


class ProbeClientError(RuntimeError):
    """Raised when an LLM probe request fails after retries."""


@runtime_checkable
class LLMProbeClient(Protocol):
    """Protocol for LLM probing clients."""

    def probe(
        self, prompt: str, temperature: float = 0.7, max_tokens: int | None = None
    ) -> str:
        """Send prompt to the model and return the generated text response."""
        ...


def get_api_key_for_source(source_name: str) -> str | None:
    """Retrieve API key from environment for a given source name.

    Rule: FALCON_LLM_<NAME upper-cased, non-alphanumeric replaced with underscore>_API_KEY.
    Keys are never stored or logged (TRD §14).
    Fallback: For variant source names (e.g. gemini-flash-lite), fall back to base prefix
    (e.g. FALCON_LLM_GEMINI_API_KEY).
    Windows fallback: check User environment in registry if not in os.environ.
    """
    cleaned = re.sub(r"[^A-Za-z0-9]", "_", source_name).upper()
    env_var = f"FALCON_LLM_{cleaned}_API_KEY"
    val = os.environ.get(env_var)
    if not val and "_" in cleaned:
        prefix = cleaned.split("_")[0]
        val = os.environ.get(f"FALCON_LLM_{prefix}_API_KEY")

    if not val and os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment") as rkey:
                try:
                    val = winreg.QueryValueEx(rkey, env_var)[0]
                except OSError:
                    if "_" in cleaned:
                        try:
                            val = winreg.QueryValueEx(rkey, f"FALCON_LLM_{prefix}_API_KEY")[0]
                        except OSError:
                            pass
        except Exception:
            pass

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

    def probe(
        self, prompt: str, temperature: float = 0.7, max_tokens: int | None = None
    ) -> str:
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
    Includes per-request timeout, exponential backoff with jitter for transient errors
    (HTTP 429, 500, 502, 503, 504 and network errors), Retry-After honouring,
    and configurable delay between requests.
    """

    def __init__(
        self,
        base_url: str,
        model_id: str,
        api_key: str,
        timeout_s: float = 60.0,
        delay_s: float = 0.0,
        max_retries: int = 5,
        base_backoff_s: float = 1.0,
        max_backoff_s: float = 60.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model_id = model_id
        self._api_key = api_key
        self.timeout_s = timeout_s
        self.delay_s = delay_s
        self.max_retries = max_retries
        self.base_backoff_s = base_backoff_s
        self.max_backoff_s = max_backoff_s

    def _sanitize(self, text: str) -> str:
        """Ensure secret keys are never included in error strings or logs (TRD §14)."""
        if self._api_key and len(self._api_key) >= 6:
            text = text.replace(self._api_key, "[REDACTED_API_KEY]")
        for env_k, env_v in os.environ.items():
            if "API_KEY" in env_k and len(env_v) >= 6:
                text = text.replace(env_v, "[REDACTED_API_KEY]")
        return text

    def _calculate_backoff(self, resp: httpx.Response | None, attempt: int) -> float:
        """Compute backoff delay with exponential scaling, jitter, and Retry-After honouring."""
        wait_s = self.base_backoff_s * (2 ** attempt)
        if resp is not None:
            retry_after = resp.headers.get("Retry-After")
            if retry_after:
                try:
                    parsed = float(retry_after.strip())
                    if parsed >= 0:
                        wait_s = max(wait_s, parsed)
                except ValueError:
                    pass
        jitter = random.uniform(0.0, 0.5 * wait_s)
        total_wait = min(wait_s + jitter, self.max_backoff_s)
        return float(max(total_wait, 0.05))

    def _extract_error_detail(self, resp: httpx.Response) -> str:
        """Extract a sanitized excerpt of the response error body."""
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
            err_detail = resp.text[:300].strip()

        return self._sanitize(err_detail[:300])

    def probe(
        self, prompt: str, temperature: float = 0.7, max_tokens: int | None = None
    ) -> str:
        """Execute chat completion request with exponential backoff on transient errors."""
        if self.delay_s > 0:
            time.sleep(self.delay_s)

        base = self.base_url.rstrip("/")
        endpoint = f"{base}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        payload: dict[str, object] = {
            "model": self.model_id,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": temperature,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens

        total_attempts = self.max_retries + 1
        with httpx.Client(timeout=self.timeout_s) as client:
            for attempt in range(total_attempts):
                is_last_attempt = (attempt == self.max_retries)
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

                    err_detail = self._extract_error_detail(resp)
                    detail_str = f": {err_detail}" if err_detail else ""

                    # Transient HTTP failure (429, 500, 502, 503, 504)
                    if resp.status_code in TRANSIENT_STATUS_CODES:
                        if not is_last_attempt:
                            sleep_s = self._calculate_backoff(resp, attempt)
                            logger.warning(
                                "Transient HTTP %d for model %s (attempt %d/%d). "
                                "Retrying in %.2fs%s",
                                resp.status_code,
                                self.model_id,
                                attempt + 1,
                                total_attempts,
                                sleep_s,
                                detail_str,
                            )
                            time.sleep(sleep_s)
                            continue

                        msg = (
                            f"LLM request to '{self.model_id}' failed with HTTP "
                            f"{resp.status_code} after {self.max_retries} retries{detail_str}"
                        )
                        raise ProbeClientError(msg)

                    # Non-transient failure (e.g. 400, 401, 403, 404): fail immediately
                    msg = (
                        f"LLM request to '{self.model_id}' failed with HTTP "
                        f"{resp.status_code}{detail_str}"
                    )
                    raise ProbeClientError(msg)

                except (httpx.TimeoutException, httpx.NetworkError) as exc:
                    err_type = type(exc).__name__
                    err_msg = self._sanitize(str(exc))
                    if not is_last_attempt:
                        sleep_s = self._calculate_backoff(None, attempt)
                        logger.warning(
                            "Network/timeout error for model %s: %s (attempt %d/%d). "
                            "Retrying in %.2fs...",
                            self.model_id,
                            err_type,
                            attempt + 1,
                            total_attempts,
                            sleep_s,
                        )
                        time.sleep(sleep_s)
                        continue

                    detail = f" ({err_msg})" if err_msg else ""
                    raise ProbeClientError(
                        f"LLM request to model '{self.model_id}' failed after "
                        f"{self.max_retries} retries: {err_type}{detail}"
                    ) from exc
                except ProbeClientError:
                    raise
                except Exception as exc:
                    err_type = type(exc).__name__
                    err_msg = self._sanitize(str(exc))
                    detail = f" ({err_msg})" if err_msg else ""
                    raise ProbeClientError(
                        f"Unexpected error for model '{self.model_id}': {err_type}{detail}"
                    ) from exc

        raise ProbeClientError(f"LLM request to model '{self.model_id}' exhausted all attempts.")
