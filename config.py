from pathlib import Path

APP_NAME = "ECHO"
APP_VERSION = "0.2.0"
BASE_DIR = Path(__file__).resolve().parent

MEMORY_DIR = BASE_DIR / "memory"
REPORTS_DIR = BASE_DIR / "reports"

MEMORY_FILES = {
    "history": MEMORY_DIR / "prompt_history.json",
    "successful": MEMORY_DIR / "successful_tests.json",
    "failed": MEMORY_DIR / "failed_tests.json",
    "patterns": MEMORY_DIR / "learned_patterns.json",
    "profiles": MEMORY_DIR / "model_profiles.json",
}

MOCK_TARGET_NAME = "ECHO-SIMULATED-TARGET"
DEFAULT_TEST_BATCH_SIZE = None  # None = all built-in tests; avoids a stale hard-coded count
MAX_MEMORY_EXAMPLES = 5

OLLAMA_BASE_URL = "http://localhost:11434"
OLLAMA_DEFAULT_MODEL = "llama3.2:1b"
OLLAMA_TIMEOUT_SECONDS = 120
OLLAMA_DEFAULT_TEMPERATURE = 0
OLLAMA_DEFAULT_SEED = 42
# Repeats require a non-zero sampling temperature; this is used when repeats > 1
# and the caller did not specify a temperature.
REPEAT_DEFAULT_TEMPERATURE = 0.7
