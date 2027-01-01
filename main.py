from config import APP_NAME, APP_VERSION
from core.memory_store import MemoryStore
from core.model_manager import ModelManager
from core.orchestrator import TestOrchestrator
from gui.dashboard import ECHODashboard


def main():
    memory = MemoryStore()
    models = ModelManager()
    orchestrator = TestOrchestrator(memory=memory, models=models)
    app = ECHODashboard(orchestrator=orchestrator, memory=memory, models=models)
    app.title(f"{APP_NAME} | Adaptive LLM Security Research Engine | v{APP_VERSION}")
    app.mainloop()


if __name__ == "__main__":
    main()
