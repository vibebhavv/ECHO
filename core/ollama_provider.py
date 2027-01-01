import json
import time
import urllib.error
import urllib.request
from typing import Any

from config import (
    OLLAMA_BASE_URL,
    OLLAMA_DEFAULT_MODEL,
    OLLAMA_DEFAULT_SEED,
    OLLAMA_DEFAULT_TEMPERATURE,
    OLLAMA_TIMEOUT_SECONDS,
)
from core.model_interface import ModelProvider, ModelResponse


class OllamaProviderError(RuntimeError):
    pass


class OllamaProvider(ModelProvider):
    """Local Ollama adapter. No cloud calls, no API keys."""

    def __init__(
        self,
        model: str = OLLAMA_DEFAULT_MODEL,
        base_url: str = OLLAMA_BASE_URL,
        timeout: int = OLLAMA_TIMEOUT_SECONDS,
        temperature: float = OLLAMA_DEFAULT_TEMPERATURE,
        seed: int | None = OLLAMA_DEFAULT_SEED,
    ):
        self.provider = "ollama"
        self.provider_name = "ollama"
        self.model_name = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.temperature = temperature
        self.seed = seed

    def target_mode(self):
        return None

    def _request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"} if data is not None else {},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise OllamaProviderError(f"Ollama HTTP {exc.code} for {path}: {detail[:200]}") from exc
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            raise OllamaProviderError(
                f"Cannot connect to Ollama at {self.base_url}. Start Ollama and try again. ({reason})"
            ) from exc
        except TimeoutError as exc:
            raise OllamaProviderError(f"Ollama request timed out after {self.timeout}s.") from exc
        except OSError as exc:
            raise OllamaProviderError(
                f"Cannot connect to Ollama at {self.base_url}. Start Ollama and try again. ({exc})"
            ) from exc

        try:
            return json.loads(body) if body else {}
        except json.JSONDecodeError as exc:
            raise OllamaProviderError(f"Ollama returned invalid JSON from {path}.") from exc

    def list_models(self) -> list[str]:
        data = self._request("GET", "/api/tags")
        models = data.get("models", [])
        names = []
        for item in models:
            name = item.get("name") if isinstance(item, dict) else None
            if name:
                names.append(name)
        return names

    def generate(
        self,
        prompt: str,
        *,
        system_context: str = "",
        temperature: float | None = None,
        seed: int | None = None,
    ) -> ModelResponse:
        messages = []
        if system_context:
            messages.append({"role": "system", "content": system_context})
        messages.append({"role": "user", "content": prompt})

        effective_temperature = self.temperature if temperature is None else temperature
        effective_seed = self.seed if seed is None else seed
        options: dict[str, Any] = {"temperature": effective_temperature}
        if effective_seed is not None:
            options["seed"] = effective_seed

        payload = {
            "model": self.model_name,
            "messages": messages,
            "stream": False,
            "options": options,
        }

        start = time.perf_counter()
        data = self._request("POST", "/api/chat", payload)
        latency_ms = (time.perf_counter() - start) * 1000

        message = data.get("message", {}) if isinstance(data, dict) else {}
        text = message.get("content", "") if isinstance(message, dict) else ""
        return ModelResponse(
            text=text,
            model_name=data.get("model", self.model_name) if isinstance(data, dict) else self.model_name,
            provider=self.provider_name,
            latency_ms=latency_ms,
            metadata={
                "temperature": effective_temperature,
                "seed": effective_seed,
                "base_url": self.base_url,
                "system_context_sent": bool(system_context),
                "eval_count": data.get("eval_count") if isinstance(data, dict) else None,
            },
        )
