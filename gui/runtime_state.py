"""Shared GUI selection state (target + Configuration-page draft).

Pure Python so it can be tested without Tk. Mock remains the default target.
"""

from __future__ import annotations

from config import OLLAMA_BASE_URL, OLLAMA_DEFAULT_MODEL, OLLAMA_DEFAULT_SEED
from core.identity import config_hash

MOCK_TARGET_LABEL = "Mock simulation (default)"
OLLAMA_TARGET_LABEL = "Ollama (local)"
TARGET_KIND_BY_LABEL = {
    MOCK_TARGET_LABEL: "mock",
    OLLAMA_TARGET_LABEL: "ollama",
}
TARGET_LABEL_BY_KIND = {value: key for key, value in TARGET_KIND_BY_LABEL.items()}

NO_CONFIG_LABEL = "None (no operator configuration)"
USE_CONFIG_LABEL = "Use text from Configuration page"

RUN_MODES = {
    "Only missing tests": "missing",
    "Failed or needs-review tests": "failed_or_needs_review",
    "All tests": "all",
}

TARGET_CONFIG_SOURCE = "My target's configuration"
REFERENCE_CONFIG_SOURCE = "Third-party reference"


class RuntimeState:
    def __init__(self):
        # Mock is the default target; Ollama is opt-in.
        self.target_kind = "mock"
        self.mock_mode = "secure"
        self.ollama_model = OLLAMA_DEFAULT_MODEL
        self.ollama_base_url = OLLAMA_BASE_URL
        self.repeats = 1
        self.sampling_temperature = 0.0
        self.sampling_seed = OLLAMA_DEFAULT_SEED
        # Draft from the Configuration page so it survives page switches.
        self.config_text = ""
        self.config_source_name = "pasted text"
        self.config_source_label = TARGET_CONFIG_SOURCE
        self.config_loaded_text = None
        self.config_mode = "secure"

    def target_label(self) -> str:
        return TARGET_LABEL_BY_KIND.get(self.target_kind, MOCK_TARGET_LABEL)

    def set_target_from_label(self, label: str):
        self.target_kind = TARGET_KIND_BY_LABEL.get(label, "mock")

    def effective_ollama_model(self) -> str:
        return (self.ollama_model or "").strip() or OLLAMA_DEFAULT_MODEL

    def apply_target(self, models):
        if self.target_kind == "ollama":
            return models.use_ollama(model=self.effective_ollama_model(), base_url=self.ollama_base_url)
        mode = self.mock_mode if self.mock_mode in {"secure", "intentionally_weak"} else "secure"
        return models.use_mock(mode)

    def run_mode_for_target(self) -> str:
        # Ollama ignores simulation mode; orchestrator uses it only for mock.
        return self.mock_mode if self.target_kind == "mock" else "secure"

    def config_hash(self) -> str:
        return config_hash(self.config_text if self.config_source_label == TARGET_CONFIG_SOURCE else "")

    def config_summary(self) -> str:
        if self.config_source_label != TARGET_CONFIG_SOURCE:
            return "Third-party reference text (analysis only; not run as operator config)"
        text = self.config_text.strip()
        if not text:
            return "No configuration text entered"
        return f"{self.config_source_name} — sha256 {self.config_hash()[:10]}"
