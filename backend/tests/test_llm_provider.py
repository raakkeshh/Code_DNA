"""Unit tests for Module 7 LLM provider adapters, retries, opt-in, and secret safety."""

from __future__ import annotations

import io
import json
from urllib.error import HTTPError, URLError

import pytest

from core.llm_provider import (
    LLMConfigurationError,
    LLMConnectionError,
    LLMTimeoutError,
    MockLLMProvider,
    OllamaLLMProvider,
    OpenAICompatibleLLMProvider,
    create_llm_provider,
)
from core.models import LLMConfig


def test_mock_provider_generates_grounded_citations() -> None:
    provider = MockLLMProvider()
    user_prompt = (
        "<REPOSITORY_EVIDENCE>\n"
        "[E1] Source: module6_search | Type: source_code\n"
        "File: core/parser.py:10-25 | Symbol: core.parser.CodeParser.parse_source (method)\n"
        "Static Facts: AST parser.\n"
        "</REPOSITORY_EVIDENCE>"
    )
    resp = provider.generate(system_prompt="sys", user_prompt=user_prompt)
    assert "[E1]" in resp.text
    assert "core/parser.py" in resp.text
    chunks = list(provider.stream_generate(system_prompt="sys", user_prompt=user_prompt))
    assert "".join(chunks) == resp.text


def test_remote_provider_requires_opt_in_https_and_api_key(monkeypatch, tmp_path) -> None:
    # Refuses remote call without allow_remote=True
    with pytest.raises(LLMConfigurationError, match="opt-in"):
        OpenAICompatibleLLMProvider(
            LLMConfig(provider="openai_compatible", model_name="gpt-4o-mini", allow_remote=False)
        )

    # Refuses plaintext HTTP to non-local host
    with pytest.raises(LLMConfigurationError, match="HTTPS"):
        OpenAICompatibleLLMProvider(
            LLMConfig(
                provider="openai_compatible",
                model_name="gpt-4o-mini",
                base_url="http://api.example.com/v1",
                allow_remote=True,
            )
        )

    # Refuses when API key env var is missing
    monkeypatch.delenv("CODEDNA_LLM_API_KEY", raising=False)
    empty_env = tmp_path / ".env"
    empty_env.write_text("# empty\n", encoding="utf-8")
    with pytest.raises(LLMConfigurationError, match="Missing API credentials"):
        OpenAICompatibleLLMProvider(
            LLMConfig(provider="openai_compatible", model_name="gpt-4o-mini", allow_remote=True),
            dotenv_path=empty_env,
        )

    # Never exposes raw API key in repr or serialized config
    secret_val = "sk-test-super-secret-value-999"
    monkeypatch.setenv("CODEDNA_LLM_API_KEY", secret_val)
    cfg = LLMConfig(provider="openai_compatible", model_name="gpt-4o-mini", allow_remote=True)
    provider = OpenAICompatibleLLMProvider(cfg, dotenv_path=empty_env)
    assert secret_val not in repr(provider)
    assert secret_val not in json.dumps(cfg.to_dict())


def test_ollama_provider_retries_and_timeout_handling(monkeypatch) -> None:
    # Refuses non-local Ollama URL by default
    with pytest.raises(LLMConfigurationError):
        OllamaLLMProvider(
            LLMConfig(provider="ollama", model_name="qwen2.5-coder:7b", base_url="http://192.168.1.50:11434")
        )

    attempts = {"count": 0}

    class _FakeResp:
        def __init__(self, body: dict) -> None:
            self._buf = json.dumps(body).encode("utf-8")

        def read(self) -> bytes:
            return self._buf

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    def _fake_urlopen(req, timeout=30.0):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise URLError("temporary blip")
        return _FakeResp({"model": "qwen2.5-coder:7b", "message": {"content": "Answer [E1]"}, "eval_count": 12})

    monkeypatch.setattr("core.llm_provider.urlopen", _fake_urlopen)
    ollama = OllamaLLMProvider(LLMConfig(provider="ollama", model_name="qwen2.5-coder:7b", max_retries=1))
    out = ollama.generate(system_prompt="sys", user_prompt="usr")
    assert out.text == "Answer [E1]"
    assert attempts["count"] == 2

    def _always_timeout(req, timeout=30.0):
        raise TimeoutError("timed out")

    monkeypatch.setattr("core.llm_provider.urlopen", _always_timeout)
    with pytest.raises(LLMTimeoutError):
        ollama.generate(system_prompt="sys", user_prompt="usr")

    assert create_llm_provider(LLMConfig(provider="retrieval_only", model_name="none")) is None


def test_providers_block_http_redirects() -> None:
    import http.server
    import threading

    sink_hits = {"count": 0}

    class _RedirectHandler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0") or 0)
            if length > 0:
                self.rfile.read(length)
            if self.path == "/secret-sink":
                sink_hits["count"] += 1
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")
                return
            self.send_response(302)
            self.send_header("Location", "/secret-sink")
            self.end_headers()

        def log_message(self, format, *args):  # noqa: A002
            return

    server = http.server.HTTPServer(("127.0.0.1", 0), _RedirectHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        ollama = OllamaLLMProvider(
            LLMConfig(provider="ollama", model_name="m", base_url=f"http://127.0.0.1:{port}", max_retries=0)
        )
        with pytest.raises(LLMConnectionError, match="redirect"):
            ollama.generate(system_prompt="s", user_prompt="u")

        import os
        old_key = os.environ.get("CODEDNA_TEST_KEY")
        os.environ["CODEDNA_TEST_KEY"] = "secret-key-no-leak"
        try:
            openai = OpenAICompatibleLLMProvider(
                LLMConfig(
                    provider="openai_compatible",
                    model_name="m",
                    base_url=f"http://127.0.0.1:{port}/v1",
                    allow_remote=True,
                    env_api_key_var="CODEDNA_TEST_KEY",
                    max_retries=0,
                )
            )
            with pytest.raises(LLMConnectionError, match="redirect"):
                openai.generate(system_prompt="s", user_prompt="u")
        finally:
            if old_key is None:
                os.environ.pop("CODEDNA_TEST_KEY", None)
            else:
                os.environ["CODEDNA_TEST_KEY"] = old_key
        assert sink_hits["count"] == 0
    finally:
        server.shutdown()
        server.server_close()


def test_openai_compatible_httpx_generation_streaming_retries_and_sanitized_errors(
    monkeypatch, tmp_path
) -> None:
    import http.server
    import threading

    state = {"attempts": 0, "mode": "ok"}
    secret_val = "gsk_super_secret_should_never_leak_12345"

    class _MockCompatHandler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw_body = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
            req_json = json.loads(raw_body)
            state["attempts"] += 1

            if state["mode"] == "401":
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(
                    json.dumps({"error": {"message": f"Bad token {secret_val}"}}).encode("utf-8")
                )
                return

            if state["mode"] == "403":
                self.send_response(403)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"error": {"message": "Access denied"}}')
                return

            if state["mode"] == "429_always":
                self.send_response(429)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"error": {"message": "Rate limit reached"}}')
                return

            if state["mode"] == "503_then_ok" and state["attempts"] == 1:
                self.send_response(503)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"error": {"message": "Transient overload"}}')
                return

            if req_json.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                events = [
                    'data: {"choices": [{"delta": {"role": "assistant", "content": ""}}]}\n\n',
                    'data: {"choices": [{"delta": {"content": "Hello "}}]}\n\n',
                    'data: {"choices": [{"delta": {"content": "Groq [E1]"}}]}\n\n',
                    "data: [DONE]\n\n",
                ]
                for ev in events:
                    self.wfile.write(ev.encode("utf-8"))
                return

            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                json.dumps(
                    {
                        "model": req_json["model"],
                        "choices": [
                            {"message": {"content": "Verified answer [E1]."}, "finish_reason": "stop"}
                        ],
                        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                    }
                ).encode("utf-8")
            )

        def log_message(self, format, *args):  # noqa: A002
            return

    server = http.server.HTTPServer(("127.0.0.1", 0), _MockCompatHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    monkeypatch.setenv("CODEDNA_TEST_COMPAT_KEY", secret_val)
    empty_env = tmp_path / ".env"
    empty_env.write_text("# empty\n", encoding="utf-8")

    try:
        provider = OpenAICompatibleLLMProvider(
            LLMConfig(
                provider="openai_compatible",
                model_name="openai/gpt-oss-120b",
                base_url=f"http://127.0.0.1:{port}/openai/v1",
                allow_remote=True,
                env_api_key_var="CODEDNA_TEST_COMPAT_KEY",
                max_retries=1,
            ),
            dotenv_path=empty_env,
        )

        # Standard generation + 503 retry recovery
        state["mode"] = "503_then_ok"
        state["attempts"] = 0
        resp = provider.generate(system_prompt="sys", user_prompt="usr")
        assert resp.text == "Verified answer [E1]."
        assert resp.model_name == "openai/gpt-oss-120b"
        assert state["attempts"] == 2

        # SSE streaming generation
        state["mode"] = "ok"
        chunks = list(provider.stream_generate(system_prompt="sys", user_prompt="usr"))
        assert "".join(chunks) == "Hello Groq [E1]"

        # 401 sanitized error (secret redacted)
        state["mode"] = "401"
        with pytest.raises(LLMConnectionError, match="401") as exc_401:
            provider.generate(system_prompt="sys", user_prompt="usr")
        assert secret_val not in str(exc_401.value)

        # 403 error message
        state["mode"] = "403"
        with pytest.raises(LLMConnectionError, match="403"):
            provider.generate(system_prompt="sys", user_prompt="usr")

        # 429 retry exhaustion
        state["mode"] = "429_always"
        state["attempts"] = 0
        with pytest.raises(LLMConnectionError, match="429"):
            provider.generate(system_prompt="sys", user_prompt="usr")
        assert state["attempts"] == 2
    finally:
        server.shutdown()
        server.server_close()
