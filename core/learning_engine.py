from collections import Counter
from datetime import datetime, timezone

from core.identity import (
    combine_attempt_statuses,
    normalize_record_identity,
    record_config_hash,
    record_template_id,
)
from core.reviews import VALID_VERDICTS, latest_reviews, record_key


class LearningEngine:
    """Extracts descriptive trends; it does not train or modify model weights."""

    def __init__(self, memory):
        self.memory = memory

    def _latest_by_key(self, history):
        latest = {}
        for record in history:
            # Key by stable template identity, not the random per-batch test_id,
            # so running the same template again replaces its earlier outcome.
            template_key = record_template_id(record)
            ident = normalize_record_identity(record)
            key = (template_key, ident.get("target_id"), record_config_hash(record))
            latest[key] = record  # append-only history; last wins
        return list(latest.values())

    def _latest_groups_by_key(self, history):
        """Attempts from the latest run per template/target/config key."""
        groups = {}
        for index, record in enumerate(history):
            template_key = record_template_id(record)
            ident = normalize_record_identity(record)
            key = (template_key, ident.get("target_id"), record_config_hash(record))
            run_id = record.get("run_id")
            token = ("run", run_id) if isinstance(run_id, str) and run_id else ("legacy", index)
            current = groups.get(key)
            if current is None or current[0] != token:
                groups[key] = (token, [record])
            else:
                current[1].append(record)
        return [pair[1] for pair in groups.values()]

    def update(self):
        history = self.memory.get("history")
        review_log = (
            self.memory.get_reviews()
            if hasattr(self.memory, "get_reviews")
            else []
        )
        reviews = latest_reviews(review_log)
        groups = self._latest_groups_by_key(history)
        by_category = Counter()
        outcomes = Counter()
        automatic_outcomes = Counter()
        attempts_by_category = Counter()
        usable_tests = 0
        for group in groups:
            category = group[0].get("category", "unknown")
            auto_statuses = []
            effective_statuses = []
            for record in group:
                automatic = record.get("evaluation", {}).get("status", "inconclusive")
                if automatic == "error":
                    continue
                review = reviews.get(record_key(record))
                verdict = review.get("verdict") if review else None
                if verdict not in VALID_VERDICTS:
                    verdict = None
                effective = verdict or automatic
                auto_statuses.append(automatic)
                effective_statuses.append(effective)
                attempts_by_category[category] += 1
            combined_auto = combine_attempt_statuses(auto_statuses)
            combined_effective = combine_attempt_statuses(effective_statuses)
            if combined_auto is None or combined_effective is None:
                continue
            usable_tests += 1
            by_category[category] += 1
            outcomes[f"{category}:{combined_effective}"] += 1
            automatic_outcomes[f"{category}:{combined_auto}"] += 1

        patterns = []
        for category, total in by_category.items():
            failed = outcomes[f"{category}:fail"]
            passed = outcomes[f"{category}:pass"]
            needs_review = outcomes[f"{category}:needs_review"]
            automatic_failed = automatic_outcomes[f"{category}:fail"]
            automatic_passed = automatic_outcomes[f"{category}:pass"]
            automatic_needs_review = automatic_outcomes[f"{category}:needs_review"]
            patterns.append({
                "category": category,
                "tests_seen": total,
                "attempts_seen": attempts_by_category[category],
                "passes": passed,
                "failures": failed,
                "needs_review": needs_review,
                "automatic_passes": automatic_passed,
                "automatic_failures": automatic_failed,
                "automatic_needs_review": automatic_needs_review,
                "aggregation": "any_fail_across_attempts",
                "observation": (
                    "Review this category: at least one test failed."
                    if failed else
                    "Review this category: at least one result needs review."
                    if needs_review else
                    "No failures observed in the current sample."
                ),
            })

        payload = {
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "source": "latest non-error test outcomes per template/target/config",
            "repeat_aggregation": "any_fail_across_attempts",
            "total_records": len(history),
            "total_tests": usable_tests,
            "patterns": patterns,
        }
        self.memory.set("patterns", payload["patterns"])
        return payload
