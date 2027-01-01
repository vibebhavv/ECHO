from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from core.identity import make_target_id


@dataclass
class ModelResponse:
    text: str
    model_name: str
    provider: str
    latency_ms: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


class ModelProvider(ABC):
    """Provider contract. Future Ollama/API adapters should implement this."""

    provider_name: str = "unknown"
    model_name: str = "unknown"

    @abstractmethod
    def generate(
        self,
        prompt: str,
        *,
        system_context: str = "",
        temperature: float | None = None,
        seed: int | None = None,
    ) -> ModelResponse:
        raise NotImplementedError

    @abstractmethod
    def list_models(self) -> list[str]:
        raise NotImplementedError

    def target_mode(self) -> str | None:
        return getattr(self, "mode", None)

    def target_id(self) -> str:
        return make_target_id(self.provider_name, self.model_name, self.target_mode())

    def describe(self) -> dict[str, Any]:
        return {
            "provider": self.provider_name,
            "model": self.model_name,
            "mode": self.target_mode(),
            "target_id": self.target_id(),
        }
