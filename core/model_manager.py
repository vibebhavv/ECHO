from config import OLLAMA_BASE_URL, OLLAMA_DEFAULT_MODEL
from core.ollama_provider import OllamaProvider
from simulation.mock_target import MockTarget


class ModelManager:
    """Central registry for generator and target providers."""

    def __init__(self):
        self.mock = MockTarget()
        self.ollama = OllamaProvider(model=OLLAMA_DEFAULT_MODEL, base_url=OLLAMA_BASE_URL)
        self.target = self.mock
        self.generator_name = "Built-in deterministic test generator"

    def available_targets(self):
        # Backward-compatible: mock target names/modes.
        return self.mock.list_models()

    def get_target(self):
        return self.target

    def use_mock(self, mode="secure"):
        self.mock.set_mode(mode)
        self.target = self.mock
        return self.target

    def use_ollama(self, model: str | None = None, base_url: str | None = None):
        if model:
            self.ollama.model_name = model
        if base_url:
            self.ollama.base_url = base_url.rstrip("/")
        self.target = self.ollama
        return self.target

    def set_target_mode(self, mode: str):
        # Backward-compatible for GUI/mock.
        if hasattr(self.target, "set_mode"):
            self.target.set_mode(mode)
        return self.target

    def describe_target(self):
        return self.target.describe()
