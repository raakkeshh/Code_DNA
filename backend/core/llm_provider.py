"""Provider-independent LLM abstraction for local, mock, and remote APIs (Module 7).

Supports:
    1. ``MockLLMProvider``: Deterministic offline test provider grounded strictly
       in the ``[E#]`` evidence blocks supplied in the prompt.
    2. ``OllamaLLMProvider``: Local Ollama REST API (``/api/chat``) with timeout,
       bounded retries, and zero silent remote fallback.
    3. ``OpenAICompatibleLLMProvider``: Remote/compatible ``/v1/chat/completions``
       adapter requiring explicit ``allow_remote=True`` opt-in and environment
       credentials (keys are never persisted, logged, or echoed in exceptions).
"""

from __future__ import annotations

from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import time
from typing import Any, Callable, Iterator, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

import httpx

from core.models import LLMConfig, LLMResponse

_EVIDENCE_HEADER_RE = re.compile(
    r"\[(E\d+)\]\s+Source:\s+([^\s|]+)\s+\|\s+Type:\s+([^\n]+)\n"
    r"File:\s+([^\n:]+):(\d+)-(\d+)\s+\|\s+Symbol:\s+([^\s(]+)"
)
_STATIC_FACTS_RE = re.compile(r"Static Facts:\s+([^\n]+)")


class LLMProviderError(Exception):
    """Base exception for Module 7 LLM provider failures."""


class LLMConfigurationError(LLMProviderError, ValueError):
    """Raised when provider settings, permissions, or credentials are invalid."""


class LLMTimeoutError(LLMProviderError):
    """Raised when an LLM request exceeds the configured timeout."""


class LLMConnectionError(LLMProviderError):
    """Raised when the configured LLM endpoint is unreachable or returns errors."""


_STDLIB_URLOPEN = urlopen


class _NoRedirectHandler(HTTPRedirectHandler):
    """Fail closed on HTTP 3xx redirects so secrets and source code cannot leak."""

    def redirect_request(
        self,
        req: Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> Request | None:
        raise HTTPError(
            req.full_url,
            code,
            f"HTTP redirect ({code}) blocked by provider security policy.",
            headers,
            fp,
        )


def _open_without_redirects(req: Request, *, timeout: float) -> Any:
    """Open an HTTP request using a redirect-blocking opener (preserving test hooks)."""
    if urlopen is not _STDLIB_URLOPEN:
        return urlopen(req, timeout=timeout)
    opener = build_opener(_NoRedirectHandler())
    return opener.open(req, timeout=timeout)


class LLMProvider(Protocol):
    """Protocol implemented by all CodeDNA Module 7 LLM adapters."""

    @property
    def provider_name(self) -> str: ...

    @property
    def model_name(self) -> str: ...

    def generate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse: ...

    def stream_generate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Iterator[str]: ...


def load_dotenv_into_mapping(dotenv_path: str | Path = ".env") -> dict[str, str]:
    """Read key=value settings from an optional local ``.env`` file without executing code."""
    path = Path(dotenv_path)
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        clean_key = key.strip()
        clean_val = val.strip().strip('"').strip("'")
        if clean_key:
            values[clean_key] = clean_val
    return values


def _resolve_secret(env_var_name: str, dotenv_path: str | Path = ".env") -> str | None:
    if env_var_name in os.environ and os.environ[env_var_name].strip():
        return os.environ[env_var_name].strip()
    local_env = load_dotenv_into_mapping(dotenv_path)
    val = local_env.get(env_var_name, "").strip()
    if val:
        return val
    if str(dotenv_path) == ".env":
        repo_root_env = Path(__file__).resolve().parents[2] / ".env"
        if repo_root_env.is_file():
            root_val = load_dotenv_into_mapping(repo_root_env).get(env_var_name, "").strip()
            if root_val:
                return root_val
    return None


def _sanitize_secret_text(text: str, secret: str | None) -> str:
    cleaned = str(text or "")
    if secret:
        cleaned = cleaned.replace(secret, "***REDACTED***")
    return cleaned


def _extract_remote_error_detail(raw_body: str, secret: str | None) -> str:
    snippet = _sanitize_secret_text(raw_body, secret).strip()
    if not snippet:
        return ""
    try:
        parsed = json.loads(snippet)
        if isinstance(parsed, dict):
            err_obj = parsed.get("error")
            if isinstance(err_obj, dict) and err_obj.get("message"):
                snippet = _sanitize_secret_text(str(err_obj["message"]), secret).strip()
            elif isinstance(err_obj, str):
                snippet = _sanitize_secret_text(err_obj, secret).strip()
            elif parsed.get("message"):
                snippet = _sanitize_secret_text(str(parsed["message"]), secret).strip()
    except json.JSONDecodeError:
        pass
    return snippet[:220]


def _format_remote_http_error(status_code: int, reason: str, raw_body: str, secret: str | None) -> str:
    detail = _extract_remote_error_detail(raw_body, secret)
    suffix = f" Details: {detail}" if detail else ""
    if status_code == 401:
        return f"Remote provider authentication failed (HTTP 401 {reason}). Check API key configuration.{suffix}"
    if status_code == 403:
        return f"Remote provider access denied (HTTP 403 {reason}). Verify API key permissions or endpoint policy.{suffix}"
    if status_code == 429:
        return f"Remote provider rate limit exceeded (HTTP 429 {reason}).{suffix}"
    if status_code >= 500:
        return f"Remote provider upstream error (HTTP {status_code} {reason}).{suffix}"
    return f"Remote provider HTTP {status_code} ({reason}).{suffix}"


class MockLLMProvider:
    """Deterministic offline provider grounded solely in supplied ``[E#]`` evidence."""

    def __init__(
        self,
        config: LLMConfig | None = None,
        *,
        response_fn: Callable[[str, str], str] | None = None,
        scripted_responses: list[str] | None = None,
        fail_with: Exception | None = None,
    ) -> None:
        self.config = config or LLMConfig(provider="mock", model_name="mock-codedna-v1")
        self._response_fn = response_fn
        self._scripted = list(scripted_responses) if scripted_responses else []
        self._fail_with = fail_with
        self.calls: list[dict[str, str]] = []

    @property
    def provider_name(self) -> str:
        return "mock"

    @property
    def model_name(self) -> str:
        return self.config.model_name

    def generate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        started = time.perf_counter()
        self.calls.append({"system_prompt": system_prompt, "user_prompt": user_prompt})
        if self._fail_with is not None:
            raise self._fail_with

        if self._scripted:
            text = self._scripted.pop(0)
        elif self._response_fn is not None:
            text = self._response_fn(system_prompt, user_prompt)
        else:
            text = self._synthesize_grounded_response(user_prompt)

        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return LLMResponse(
            text=text,
            provider=self.provider_name,
            model_name=self.model_name,
            finish_reason="stop",
            prompt_tokens=max(1, len(user_prompt.split())),
            completion_tokens=max(1, len(text.split())),
            latency_ms=elapsed_ms,
        )

    def stream_generate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Iterator[str]:
        resp = self.generate(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        for token in resp.text.splitlines(keepends=True):
            yield token

    @staticmethod
    def _synthesize_grounded_response(user_prompt: str) -> str:
        ev_section = user_prompt
        if "<REPOSITORY_EVIDENCE>" in user_prompt and "</REPOSITORY_EVIDENCE>" in user_prompt:
            ev_section = user_prompt.split("<REPOSITORY_EVIDENCE>", 1)[1].split(
                "</REPOSITORY_EVIDENCE>", 1
            )[0]

        matches = _EVIDENCE_HEADER_RE.findall(ev_section)
        if not matches:
            return (
                "CodeDNA could not find sufficient evidence in the supplied repository context "
                "to answer this question reliably."
            )

        blocks = re.split(r"\n(?=\[E\d+\]\s+Source:)", ev_section)
        findings: list[str] = []
        for idx, (ev_id, src_mod, ev_type, fp, s_line, e_line, qname) in enumerate(
            matches[:5]
        ):
            fact_note = ""
            for blk in blocks:
                if blk.lstrip().startswith(f"[{ev_id}]"):
                    m_fact = _STATIC_FACTS_RE.search(blk)
                    if m_fact:
                        fact_note = f" — {m_fact.group(1).strip()}"
                    break
            findings.append(
                f"- `{qname}` (`{fp}:L{s_line}-L{e_line}`, {src_mod}/{ev_type.strip()}) [{ev_id}]{fact_note}"
            )

        primary = matches[0]
        answer_line = (
            f"Based on the retrieved repository evidence, `{primary[6]}` in `{primary[3]}` "
            f"(lines {primary[4]}–{primary[5]}) is the primary relevant component [{primary[0]}]."
        )
        return (
            f"### Answer\n{answer_line}\n\n"
            f"### Verified Findings\n" + "\n".join(findings) + "\n\n"
            f"### Recommendations\n"
            f"- Review the cited source locations above before making changes [{primary[0]}]."
        )


class OllamaLLMProvider:
    """Local Ollama REST API adapter (``/api/chat``) with retries and timeout."""

    DEFAULT_BASE_URL = "http://localhost:11434"

    def __init__(
        self,
        config: LLMConfig,
        *,
        allow_nonlocal_url: bool = False,
    ) -> None:
        self.config = config
        base = (config.base_url or self.DEFAULT_BASE_URL).rstrip("/")
        parsed = urlparse(base)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise LLMConfigurationError(f"Invalid Ollama base_url: {base!r}")
        if not allow_nonlocal_url and parsed.hostname not in ("localhost", "127.0.0.1", "::1"):
            raise LLMConfigurationError(
                f"Refusing non-local Ollama host '{parsed.hostname}' unless explicitly allowed."
            )
        self.base_url = base

    @property
    def provider_name(self) -> str:
        return "ollama"

    @property
    def model_name(self) -> str:
        return self.config.model_name

    def generate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        started = time.perf_counter()
        payload = {
            "model": self.config.model_name,
            "stream": False,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "options": {
                "temperature": (
                    temperature if temperature is not None else self.config.temperature
                ),
                "num_predict": max_tokens if max_tokens is not None else self.config.max_tokens,
            },
        }
        data = self._post_json(f"{self.base_url}/api/chat", payload)
        message = data.get("message") or {}
        text = str(message.get("content", "")).strip()
        if not text:
            raise LLMConnectionError("Ollama returned an empty response body.")
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return LLMResponse(
            text=text,
            provider=self.provider_name,
            model_name=str(data.get("model", self.config.model_name)),
            finish_reason=str(data.get("done_reason", "stop")),
            prompt_tokens=data.get("prompt_eval_count"),
            completion_tokens=data.get("eval_count"),
            latency_ms=elapsed_ms,
        )

    def stream_generate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Iterator[str]:
        payload = {
            "model": self.config.model_name,
            "stream": True,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "options": {
                "temperature": (
                    temperature if temperature is not None else self.config.temperature
                ),
                "num_predict": max_tokens if max_tokens is not None else self.config.max_tokens,
            },
        }
        req = Request(
            f"{self.base_url}/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with _open_without_redirects(req, timeout=self.config.timeout_seconds) as resp:
                for raw_line in resp:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    obj = json.loads(line)
                    content = (obj.get("message") or {}).get("content")
                    if content:
                        yield str(content)
        except TimeoutError as exc:
            raise LLMTimeoutError(f"Ollama streaming timed out after {self.config.timeout_seconds}s.") from exc
        except (HTTPError, URLError, OSError, HTTPException, json.JSONDecodeError) as exc:
            raise LLMConnectionError(f"Ollama streaming error: {exc}") from exc

    def _post_json(self, url: str, payload: dict[str, Any]) -> dict[str, Any]:
        body = json.dumps(payload).encode("utf-8")
        last_exc: Exception | None = None
        for attempt in range(self.config.max_retries + 1):
            req = Request(
                url,
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with _open_without_redirects(req, timeout=self.config.timeout_seconds) as resp:
                    raw = resp.read().decode("utf-8", errors="replace")
                parsed = json.loads(raw)
                if not isinstance(parsed, dict):
                    raise LLMConnectionError("Ollama returned non-object JSON payload.")
                return parsed
            except HTTPError as exc:
                last_exc = exc
                if 300 <= exc.code < 400:
                    raise LLMConnectionError(
                        f"Ollama HTTP redirect ({exc.code}) blocked: {exc.reason}"
                    ) from None
                if exc.code >= 500 and attempt < self.config.max_retries:
                    continue
                raise LLMConnectionError(f"Ollama HTTP {exc.code}: {exc.reason}") from None
            except TimeoutError as exc:
                last_exc = exc
                if attempt < self.config.max_retries:
                    continue
                raise LLMTimeoutError(
                    f"Ollama request timed out after {self.config.timeout_seconds}s."
                ) from exc
            except URLError as exc:
                last_exc = exc
                if attempt < self.config.max_retries:
                    continue
                raise LLMConnectionError(f"Unable to reach local Ollama at {self.base_url}: {exc.reason}") from exc
            except (OSError, HTTPException) as exc:
                last_exc = exc
                if attempt < self.config.max_retries:
                    continue
                raise LLMConnectionError(f"Unable to reach local Ollama at {self.base_url}: {exc}") from exc
            except json.JSONDecodeError as exc:
                raise LLMConnectionError(f"Malformed JSON response from Ollama: {exc}") from exc
        raise LLMConnectionError(f"Ollama request failed: {last_exc}")


class OpenAICompatibleLLMProvider:
    """Remote OpenAI-compatible ``/v1/chat/completions`` adapter with explicit opt-in."""

    DEFAULT_BASE_URL = "https://api.openai.com/v1"

    def __init__(self, config: LLMConfig, *, dotenv_path: str | Path = ".env") -> None:
        self.config = config
        if not config.allow_remote:
            raise LLMConfigurationError(
                "Remote LLM usage requires explicit user opt-in (allow_remote=True / --allow-remote)."
            )
        base = (config.base_url or self.DEFAULT_BASE_URL).rstrip("/")
        parsed = urlparse(base)
        if parsed.scheme not in ("https", "http") or not parsed.hostname:
            raise LLMConfigurationError(f"Invalid OpenAI-compatible base_url: {base!r}")
        if parsed.scheme == "http" and parsed.hostname not in ("localhost", "127.0.0.1", "::1"):
            raise LLMConfigurationError(
                "Refusing plaintext HTTP remote endpoint; use HTTPS for remote API calls."
            )
        self.base_url = base
        api_key = _resolve_secret(config.env_api_key_var, dotenv_path=dotenv_path)
        if not api_key:
            raise LLMConfigurationError(
                f"Missing API credentials in environment variable '{config.env_api_key_var}'."
            )
        self._api_key = api_key

    def __repr__(self) -> str:
        return (
            f"OpenAICompatibleLLMProvider(base_url={self.base_url!r}, "
            f"model={self.config.model_name!r}, api_key='***REDACTED***')"
        )

    @property
    def provider_name(self) -> str:
        return "openai_compatible"

    @property
    def model_name(self) -> str:
        return self.config.model_name

    def generate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        started = time.perf_counter()
        payload = {
            "model": self.config.model_name,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": (
                temperature if temperature is not None else self.config.temperature
            ),
            "max_tokens": max_tokens if max_tokens is not None else self.config.max_tokens,
        }
        data = self._post_json(f"{self.base_url}/chat/completions", payload)
        choices = data.get("choices") or []
        if not choices or not isinstance(choices, list):
            raise LLMConnectionError("Remote provider response missing 'choices'.")
        msg = choices[0].get("message") or {}
        text = str(msg.get("content", "")).strip()
        if not text:
            raise LLMConnectionError("Remote provider returned empty message content.")
        usage = data.get("usage") or {}
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return LLMResponse(
            text=text,
            provider=self.provider_name,
            model_name=str(data.get("model", self.config.model_name)),
            finish_reason=str(choices[0].get("finish_reason", "stop")),
            prompt_tokens=usage.get("prompt_tokens"),
            completion_tokens=usage.get("completion_tokens"),
            latency_ms=elapsed_ms,
        )

    def _build_client(self) -> httpx.Client:
        return httpx.Client(
            timeout=self.config.timeout_seconds,
            follow_redirects=False,
        )

    def _headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Bearer {self._api_key}",
        }

    def stream_generate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> Iterator[str]:
        payload = {
            "model": self.config.model_name,
            "stream": True,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": (
                temperature if temperature is not None else self.config.temperature
            ),
            "max_tokens": max_tokens if max_tokens is not None else self.config.max_tokens,
        }
        url = f"{self.base_url}/chat/completions"
        try:
            with self._build_client() as client:
                with client.stream("POST", url, headers=self._headers(), json=payload) as resp:
                    if 300 <= resp.status_code < 400:
                        raise LLMConnectionError(
                            f"Remote provider HTTP redirect ({resp.status_code}) blocked: {resp.reason_phrase}"
                        )
                    if resp.status_code >= 400:
                        raw_err = resp.read().decode("utf-8", errors="replace")
                        raise LLMConnectionError(
                            _format_remote_http_error(
                                resp.status_code, resp.reason_phrase, raw_err, self._api_key
                            )
                        )
                    for line in resp.iter_lines():
                        clean = line.strip()
                        if not clean:
                            continue
                        if clean.startswith("data:"):
                            data_str = clean[5:].strip()
                        elif clean.startswith("{"):
                            data_str = clean
                        else:
                            continue
                        if data_str == "[DONE]":
                            break
                        obj = json.loads(data_str)
                        choices = obj.get("choices") or []
                        if not choices:
                            continue
                        delta = choices[0].get("delta") or choices[0].get("message") or {}
                        content = delta.get("content")
                        if content:
                            yield str(content)
        except httpx.TimeoutException as exc:
            raise LLMTimeoutError(
                f"Remote provider streaming timed out after {self.config.timeout_seconds}s."
            ) from exc
        except httpx.HTTPError as exc:
            msg = _sanitize_secret_text(str(exc), self._api_key)
            raise LLMConnectionError(
                f"Remote provider streaming failed ({self.base_url}): {msg}"
            ) from None
        except (OSError, json.JSONDecodeError) as exc:
            msg = _sanitize_secret_text(str(exc), self._api_key)
            raise LLMConnectionError(
                f"Remote provider streaming error ({self.base_url}): {msg}"
            ) from None

    def _post_json(self, url: str, payload: dict[str, Any]) -> dict[str, Any]:
        last_exc: Exception | None = None
        for attempt in range(self.config.max_retries + 1):
            try:
                with self._build_client() as client:
                    resp = client.post(url, headers=self._headers(), json=payload)
                if 300 <= resp.status_code < 400:
                    raise LLMConnectionError(
                        f"Remote provider HTTP redirect ({resp.status_code}) blocked: {resp.reason_phrase}"
                    )
                if resp.status_code in (429, 500, 502, 503, 504) and attempt < self.config.max_retries:
                    continue
                if resp.status_code >= 400:
                    raise LLMConnectionError(
                        _format_remote_http_error(
                            resp.status_code, resp.reason_phrase, resp.text, self._api_key
                        )
                    )
                parsed = resp.json()
                if not isinstance(parsed, dict):
                    raise LLMConnectionError("Remote provider returned non-object JSON payload.")
                return parsed
            except httpx.TimeoutException as exc:
                last_exc = exc
                if attempt < self.config.max_retries:
                    continue
                raise LLMTimeoutError(
                    f"Remote provider request timed out after {self.config.timeout_seconds}s."
                ) from exc
            except httpx.HTTPError as exc:
                last_exc = exc
                if attempt < self.config.max_retries:
                    continue
                msg = _sanitize_secret_text(str(exc), self._api_key)
                raise LLMConnectionError(
                    f"Remote provider connection failed ({self.base_url}): {msg}"
                ) from None
            except OSError as exc:
                last_exc = exc
                if attempt < self.config.max_retries:
                    continue
                msg = _sanitize_secret_text(str(exc), self._api_key)
                raise LLMConnectionError(
                    f"Remote provider connection failed ({self.base_url}): {msg}"
                ) from None
            except ValueError as exc:
                msg = _sanitize_secret_text(str(exc), self._api_key)
                raise LLMConnectionError(f"Malformed JSON from remote provider: {msg}") from None
        raise LLMConnectionError(
            f"Remote provider request failed: {_sanitize_secret_text(str(last_exc), self._api_key)}"
        )


def create_llm_provider(
    config: LLMConfig | None = None,
    *,
    dotenv_path: str | Path = ".env",
) -> LLMProvider | None:
    """Instantiate the requested ``LLMProvider`` or return ``None`` for retrieval-only."""
    cfg = config or LLMConfig()
    if cfg.provider == "retrieval_only":
        return None
    if cfg.provider == "mock":
        return MockLLMProvider(config=cfg)
    if cfg.provider == "ollama":
        return OllamaLLMProvider(config=cfg)
    if cfg.provider == "openai_compatible":
        return OpenAICompatibleLLMProvider(config=cfg, dotenv_path=dotenv_path)
    raise LLMConfigurationError(f"Unsupported LLM provider: {cfg.provider!r}")
