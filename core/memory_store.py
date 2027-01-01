import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from config import MEMORY_FILES, MEMORY_DIR
from core.reviews import latest_reviews, record_key


class MemoryStore:
    """Small JSON-backed store. Writes are atomic to reduce corruption risk."""

    def __init__(self, base_dir: Path | None = None):
        self._lock = threading.RLock()
        if base_dir is None:
            self.memory_dir = MEMORY_DIR
            self.files = MEMORY_FILES
        else:
            base_dir = Path(base_dir)
            self.memory_dir = base_dir
            self.files = {
                "history": base_dir / "prompt_history.json",
                "successful": base_dir / "successful_tests.json",
                "failed": base_dir / "failed_tests.json",
                "patterns": base_dir / "learned_patterns.json",
                "profiles": base_dir / "model_profiles.json",
            }
        self.review_file = self.memory_dir / "reviews.json"
        self.memory_dir.mkdir(parents=True, exist_ok=True)
        defaults = {
            "history": [],
            "successful": [],
            "failed": [],
            "patterns": [],
            "profiles": {},
        }
        for key, path in self.files.items():
            if not path.exists():
                self._write(path, defaults[key])

    @staticmethod
    def now():
        return datetime.now(timezone.utc).isoformat(timespec="seconds")

    def _read(self, path, default):
        try:
            with path.open("r", encoding="utf-8") as handle:
                return json.load(handle)
        except (json.JSONDecodeError, OSError):
            return default

    def _write(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(path.suffix + ".tmp")
        with temp.open("w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, ensure_ascii=False)
        temp.replace(path)

    def get(self, key):
        if key not in self.files:
            raise KeyError(key)
        default = {} if key == "profiles" else []
        with self._lock:
            return self._read(self.files[key], default)

    def append(self, key, item):
        if key not in self.files or key == "profiles":
            raise KeyError(key)
        with self._lock:
            data = self.get(key)
            data.append(item)
            self._write(self.files[key], data)
            return len(data)

    def set(self, key, data):
        if key not in self.files:
            raise KeyError(key)
        with self._lock:
            self._write(self.files[key], data)

    def get_reviews(self):
        """Return the append-only manual review log.

        The review file is lazy: it is not created until the first review is
        saved, so startup and ordinary test runs never create it.
        """
        with self._lock:
            if not self.review_file.exists():
                return []
            data = self._read(self.review_file, [])
            return data if isinstance(data, list) else []

    def append_review(self, entry):
        """Append a manual review event, creating reviews.json lazily."""
        with self._lock:
            reviews = self.get_reviews()
            reviews.append(entry)
            self._write(self.review_file, reviews)
            return len(reviews)

    def record_test(self, record):
        """Persist the full record and route it to its outcome file."""
        with self._lock:
            history = self.get("history")
            history.append(record)
            self._write(self.files["history"], history)

            outcome = record.get("evaluation", {}).get("status")
            if outcome == "pass":
                target_key = "successful"
            elif outcome == "fail":
                target_key = "failed"
            else:
                return

            bucket = self.get(target_key)
            bucket.append(record)
            self._write(self.files[target_key], bucket)

    def counts(self):
        history = self.get("history")
        latest = latest_reviews(self.get_reviews())
        reviewed_pass = 0
        reviewed_fail = 0
        pending_needs_review = 0
        automatic_needs_review = 0
        effective_pass = 0
        effective_fail = 0
        for record in history:
            automatic = record.get("evaluation", {}).get("status", "unknown")
            if automatic == "needs_review":
                automatic_needs_review += 1
            review = latest.get(record_key(record))
            verdict = review.get("verdict") if review else None
            if verdict not in {"pass", "fail"}:
                verdict = None
            if verdict == "pass":
                reviewed_pass += 1
            elif verdict == "fail":
                reviewed_fail += 1
            if automatic == "needs_review" and verdict is None:
                pending_needs_review += 1
            effective = verdict or automatic
            if effective == "pass":
                effective_pass += 1
            elif effective == "fail":
                effective_fail += 1
        return {
            "history": len(history),
            # Automatic outcome buckets are kept unchanged.
            "successful": len(self.get("successful")),
            "failed": len(self.get("failed")),
            # Pending needs_review excludes records that have a manual verdict.
            "needs_review": pending_needs_review,
            "automatic_needs_review": automatic_needs_review,
            "reviewed": reviewed_pass + reviewed_fail,
            "reviewed_pass": reviewed_pass,
            "reviewed_fail": reviewed_fail,
            "effective_pass": effective_pass,
            "effective_fail": effective_fail,
            "patterns": len(self.get("patterns")),
        }
