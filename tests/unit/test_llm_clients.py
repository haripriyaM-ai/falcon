"""Unit tests for LLM probe clients (TRD §10, IMPLEMENTATION_PLAN P5-T2, A25)."""
import os
from unittest.mock import patch

import httpx
import pytest
import respx

from falcon.monitor.llm_clients import (
    LLMProbeClient,
    OpenAICompatibleClient,
    ProbeClientError,
    ReplayClient,
    get_api_key_for_source,
)


def test_get_api_key_for_source_naming_rule() -> None:
    """Env var rule: FALCON_LLM_<NAME upper-cased, non-alphanumeric as underscore>_API_KEY."""
    with patch.dict(os.environ, {
        "FALCON_LLM_GEMINI_API_KEY": "gemini-secret-123",
        "FALCON_LLM_GEMMA_API_KEY": "gemma-secret-456",
        "FALCON_LLM_LOCAL_MODEL_API_KEY": "local-secret-789",
    }):
        assert get_api_key_for_source("gemini") == "gemini-secret-123"
        assert get_api_key_for_source("gemini-flash-lite") == "gemini-secret-123"
        assert get_api_key_for_source("gemma") == "gemma-secret-456"
        assert get_api_key_for_source("local-model") == "local-secret-789"
        assert get_api_key_for_source("unknown") is None


def test_replay_client_dict_and_list() -> None:
    """ReplayClient returns recorded responses without any network calls."""
    # Dict mapping
    client_dict = ReplayClient(
        responses={"Hello": "pip install requests", "Build web": "npm i express"}
    )
    assert isinstance(client_dict, LLMProbeClient)
    assert client_dict.probe("Hello") == "pip install requests"
    assert client_dict.probe("Build web") == "npm i express"

    # List sequence
    client_list = ReplayClient(responses=["First response", "Second response"])
    assert client_list.probe("Prompt 1") == "First response"
    assert client_list.probe("Prompt 2") == "Second response"
    assert client_list.probe("Prompt 3") == "First response"  # cycles


@respx.mock
def test_openai_compatible_client_success() -> None:
    """Client posts to chat/completions with headers, payload, and extracts content."""
    base_url = "https://generativelanguage.googleapis.com/v1beta/openai"
    endpoint = f"{base_url}/chat/completions"

    route = respx.post(endpoint).respond(
        status_code=200,
        json={
            "id": "chatcmpl-123",
            "choices": [{"message": {"role": "assistant", "content": "Run `pip install flask`"}}],
        },
    )

    client = OpenAICompatibleClient(
        base_url=base_url,
        model_id="gemini-2.5-flash",
        api_key="secret-key",
        timeout_s=5.0,
    )

    resp = client.probe("How to install Flask?", temperature=0.7)
    assert resp == "Run `pip install flask`"
    assert route.called
    req = route.calls.last.request
    assert req.headers["Authorization"] == "Bearer secret-key"
    assert b"How to install Flask?" in req.content
    assert b'"temperature":0.7' in req.content or b'"temperature": 0.7' in req.content


@respx.mock
def test_openai_compatible_client_retry_on_429() -> None:
    """HTTP 429 triggers one retry honouring Retry-After header."""
    base_url = "https://api.example.com/v1"
    endpoint = f"{base_url}/chat/completions"

    # First call returns 429 with Retry-After: 0.1, second call returns 200
    route = respx.post(endpoint)
    route.side_effect = [
        httpx.Response(429, headers={"Retry-After": "0.01"}),
        httpx.Response(
            200,
            json={"choices": [{"message": {"content": "Retry succeeded"}}]},
        ),
    ]

    client = OpenAICompatibleClient(
        base_url=base_url,
        model_id="test-model",
        api_key="secret-key",
    )

    result = client.probe("Test prompt")
    assert result == "Retry succeeded"
    assert route.call_count == 2


@respx.mock
def test_openai_compatible_client_fails_after_retries() -> None:
    """Client retries transient errors up to max_retries then raises without secret leakage."""
    base_url = "https://api.example.com/v1"
    endpoint = f"{base_url}/chat/completions"

    route = respx.post(endpoint).respond(status_code=500, text="Internal Server Error")

    client = OpenAICompatibleClient(
        base_url=base_url,
        model_id="test-model",
        api_key="SUPER_SECRET_TOKEN_XYZ",
        max_retries=2,
        base_backoff_s=0.001,
    )

    with pytest.raises(ProbeClientError) as exc_info:
        client.probe("Test prompt")

    assert route.call_count == 3  # 1 initial + 2 retries
    # Crucial: verify secret key is never leaked in the error message
    assert "SUPER_SECRET_TOKEN_XYZ" not in str(exc_info.value)
    assert "HTTP 500" in str(exc_info.value)


@respx.mock
def test_openai_compatible_client_retries_up_to_5_times() -> None:
    """Client retries up to 5 times on 503 or 429 by default."""
    base_url = "https://api.example.com/v1"
    endpoint = f"{base_url}/chat/completions"

    # 5 transient failures followed by 1 success (6 total calls)
    route = respx.post(endpoint)
    route.side_effect = [
        httpx.Response(503, text="Service Unavailable"),
        httpx.Response(429, headers={"Retry-After": "0.001"}),
        httpx.Response(502, text="Bad Gateway"),
        httpx.Response(504, text="Gateway Timeout"),
        httpx.Response(500, text="Internal Error"),
        httpx.Response(200, json={"choices": [{"message": {"content": "Finally succeeded"}}]}),
    ]

    client = OpenAICompatibleClient(
        base_url=base_url,
        model_id="test-model",
        api_key="my-key",
        max_retries=5,
        base_backoff_s=0.001,
    )

    result = client.probe("Test prompt")
    assert result == "Finally succeeded"
    assert route.call_count == 6


@respx.mock
def test_openai_compatible_client_non_transient_no_retry() -> None:
    """HTTP 400 or 404 does not retry: fails immediately on first attempt."""
    base_url = "https://api.example.com/v1"
    endpoint = f"{base_url}/chat/completions"

    route = respx.post(endpoint).respond(
        status_code=400, json={"error": {"message": "Invalid prompt"}}
    )

    client = OpenAICompatibleClient(
        base_url=base_url,
        model_id="test-model",
        api_key="my-key",
        max_retries=5,
        base_backoff_s=0.001,
    )

    with pytest.raises(ProbeClientError) as exc_info:
        client.probe("Test prompt")

    assert route.call_count == 1  # No retries for 400
    assert "HTTP 400" in str(exc_info.value)
    assert "Invalid prompt" in str(exc_info.value)


@respx.mock
def test_openai_compatible_client_surfaces_error_detail() -> None:
    """Client surfaces structured error message from API response (e.g. 404 model not found)."""
    base_url = "https://generativelanguage.googleapis.com/v1beta/openai"
    endpoint = f"{base_url}/chat/completions"

    respx.post(endpoint).respond(
        status_code=404,
        json={"error": {"code": 404, "message": "models/nonexistent is not found"}},
    )

    client = OpenAICompatibleClient(
        base_url=base_url,
        model_id="nonexistent",
        api_key="my-key",
    )

    with pytest.raises(ProbeClientError) as exc_info:
        client.probe("Hello")

    assert "HTTP 404" in str(exc_info.value)
    assert "models/nonexistent is not found" in str(exc_info.value)


@respx.mock
def test_openai_compatible_client_surfaces_list_wrapped_error() -> None:
    """Client surfaces error when provider returns list-wrapped JSON error (e.g. Google format)."""
    base_url = "https://generativelanguage.googleapis.com/v1beta/openai"
    endpoint = f"{base_url}/chat/completions"

    respx.post(endpoint).respond(
        status_code=404,
        json=[{"error": {"code": 404, "message": "Requested entity was not found."}}],
    )

    client = OpenAICompatibleClient(
        base_url=base_url,
        model_id="gemini-1.5-flash",
        api_key="my-key",
    )

    with pytest.raises(ProbeClientError) as exc_info:
        client.probe("Hello")

    assert "HTTP 404" in str(exc_info.value)
    assert "Requested entity was not found." in str(exc_info.value)


@respx.mock
def test_openai_compatible_client_max_tokens_optional() -> None:
    """max_tokens is included in JSON payload only when explicitly provided."""
    base_url = "http://localhost:11434/v1"
    endpoint = f"{base_url}/chat/completions"

    route = respx.post(endpoint).respond(
        status_code=200,
        json={"choices": [{"message": {"content": "pip install requests"}}]},
    )

    client = OpenAICompatibleClient(
        base_url=base_url,
        model_id="llama3.2:1b",
        api_key="ollama",
    )

    # Default None -> omitted from payload
    assert client.probe("Prompt 1", temperature=0.7) == "pip install requests"
    body1 = route.calls[-1].request.content.decode("utf-8")
    assert '"max_tokens"' not in body1

    # Explicit max_tokens -> included in payload
    assert client.probe("Prompt 2", temperature=0.5, max_tokens=300) == "pip install requests"
    import json
    payload2 = json.loads(route.calls[-1].request.content.decode("utf-8"))
    assert payload2["max_tokens"] == 300
    assert payload2["temperature"] == 0.5
