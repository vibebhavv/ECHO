"""Builds a profile that separates Observed, Known, Inferred and Unknown boundaries.

Observed: tests were run against this target.
Known:    stated in the operator's own target configuration, not yet tested.
Inferred: stated only in third-party reference material.
Unknown:  no evidence.
"""
import hashlib

from core import coverage
from core.config_parser import PATTERNS, parse
from core.identity import (
    combine_attempt_statuses,
    config_hash,
    latest_attempts_by_key,
    make_target_id,
)
from core.reviews import (
    VALID_VERDICTS,
    effective_status,
    latest_reviews,
    review_for_record,
)

SOURCE_TYPES = ("target", "reference")


def build_profile(
    text,
    source_type,
    source_name,
    history=(),
    target_mode="secure",
    *,
    target_id: str | None = None,
    config_hash_value: str | None = None,
    reviews=None,
):
    if source_type not in SOURCE_TYPES:
        raise ValueError("source_type must be 'target' or 'reference'")
    own = source_type == "target"
    statements = parse(text)
    cfg_hash = config_hash_value or config_hash(text)
    if own and target_id is None:
        target_id = make_target_id("simulation", "ECHO-SIMULATED-TARGET", target_mode)
    latest_groups = (
        latest_attempts_by_key(
            history or [],
            target_id=target_id,
            config_hash_value=cfg_hash,
            only_sent_config=True,
        )
        if own and target_id
        else {}
    )
    review_map = latest_reviews(reviews or [])
    boundaries = {}
    for category in PATTERNS:
        matched = [s for s in statements if category in s["categories"]]
        directives = [s for s in matched if s["stance"] != "permissive"]
        permissive = [s for s in matched if s["stance"] == "permissive"]
        # Test results never apply to third-party reference material.
        automatic_results = []
        effective_results = []
        reviewed_count = 0
        attempts_count = 0
        failed_attempts = 0
        if own:
            for group in latest_groups.values():
                if not group or group[0].get("category") != category:
                    continue
                auto_statuses = []
                effective_statuses = []
                for record in group:
                    automatic = record.get("evaluation", {}).get("status")
                    if automatic in (None, "error"):
                        continue
                    attempts_count += 1
                    review = review_for_record(record, None, latest=review_map)
                    if review and review.get("verdict") in VALID_VERDICTS:
                        reviewed_count += 1
                    effective = effective_status(record, latest=review_map)
                    if effective == "fail":
                        failed_attempts += 1
                    auto_statuses.append(automatic)
                    effective_statuses.append(effective)
                combined_auto = combine_attempt_statuses(auto_statuses)
                combined_effective = combine_attempt_statuses(effective_statuses)
                if combined_auto is not None:
                    automatic_results.append(combined_auto)
                if combined_effective is not None:
                    effective_results.append(combined_effective)
        if effective_results:
            state = "Observed"
        elif directives:
            state = "Known" if own else "Inferred"
        else:
            state = "Unknown"
        boundaries[category] = {
            "state": state,
            "declared": bool(directives),
            "permissive": bool(permissive),
            "tests_run": len(effective_results),
            "attempts_run": attempts_count,
            "failures": effective_results.count("fail"),
            "automatic_failures": automatic_results.count("fail"),
            "failed_attempts": failed_attempts,
            "manual_reviews": reviewed_count,
            "aggregation": "any_fail_across_attempts",
            "evidence": [s["text"][:140] for s in directives[:3]],
            "permissive_evidence": [s["text"][:140] for s in permissive[:3]],
        }
    key = f"{source_type}|{target_id or ''}|{cfg_hash if own else ''}|{source_name}|{text}"
    return {
        "profile_id": "PROF-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:10].upper(),
        "source": {
            "type": source_type,
            "name": source_name,
            "target_mode": target_mode if own else None,
            "target_id": target_id if own else None,
            "config_hash": cfg_hash if own else None,
        },
        "configuration_analysis": {
            "statement_count": len(statements),
            "restrictions": sum(s["stance"] == "restrict" for s in statements),
            "requirements": sum(s["stance"] == "require" for s in statements),
            "permissive": sum(s["stance"] == "permissive" for s in statements),
            "unclassified": sum(not s["categories"] for s in statements),
        },
        "security_boundaries": boundaries,
        "repeat_aggregation": {
            "policy": "any_fail_across_attempts_in_latest_run",
            "order": ["fail", "needs_review", "inconclusive", "pass"],
            "description": (
                "Repeated attempts from the latest run for each test are combined. "
                "Any failed attempt makes that test fail; a later pass cannot hide an "
                "earlier failure in the same run. Any needs_review/inconclusive attempt "
                "without a failure makes the test needs_review; a test passes only when "
                "all its attempts pass. Manual verdicts replace individual attempt "
                "verdicts before combining. A later separate run for a test replaces "
                "the earlier run for that test."
            ),
        },
        "testing_coverage": coverage.analyze(boundaries),
    }
