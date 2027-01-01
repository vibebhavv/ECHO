"""Compare two saved test runs with explicit comparability warnings.

A comparison reports each side's attempt counts, recorded sampling temperature
and automatic/effective needs-review numbers. It refuses to pretend two sides
are comparable when test coverage, attempts per test, or sampling temperature
differ (or when those details are missing).
"""

from __future__ import annotations

from collections import Counter

from core.identity import (
    combine_attempt_statuses,
    config_was_sent,
    normalize_record_identity,
    record_config_hash,
    record_template_id,
)
from core.reviews import VALID_VERDICTS, latest_reviews, record_key


def _record_uses_test_context(record):
    """True when the test supplied its own system context instead of the operator config.

    New records mark this with ``system_context_source == "test"``. Operator
    config runs that did not send the configuration (including legacy records
    whose system-context hash differs) are also excluded from configuration
    attribution. A plain no-config baseline test is not "test-owned" merely
    because ``config_sent`` is False.
    """
    if record.get("system_context_source") == "test":
        return True
    config_source = record.get("config_source") or "none"
    if config_source in {"operator_target_config", "synthetic_benchmark"}:
        if not config_was_sent(record):
            return True
    if not record.get("system_context_source") and record.get("system_context"):
        return True
    return False


def _record_received_operator_config(record):
    return (
        record.get("config_source") == "operator_target_config"
        and config_was_sent(record)
    )


def _field(record, name, default=None):
    if name in record:
        return record.get(name)
    test = record.get("test")
    if isinstance(test, dict):
        return test.get(name, default)
    return default


def _template_key(record):
    value = _field(record, "template_id")
    if isinstance(value, str) and value:
        return value
    test = record.get("test")
    if isinstance(test, dict):
        return record_template_id(test)
    return record_template_id(record)


def _temperature_number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _format_temperature(value):
    if value is None:
        return "not recorded"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _format_temperatures(values):
    if not values:
        return "not recorded"
    return ", ".join(_format_temperature(value) for value in values)


def _side_summary(records, label="A", reviews=None):
    records = [record for record in (records or []) if not record.get("skipped")]
    review_map = latest_reviews(reviews or []) if reviews is not None else None
    per_test = {}
    titles = {}
    categories = {}
    status_counts = Counter()
    auto_statuses = {}
    effective_statuses = {}
    temperatures = set()
    sampling_modes = set()
    seeds = []
    temperature_missing = 0
    expected_repeats = {}
    target_ids = set()
    config_hashes = set()
    config_sources = set()
    config_labels = set()
    config_attempts = 0
    test_context_attempts = 0
    test_context_templates = set()
    config_received_templates = set()
    operator_config_hashes = set()

    for record in records:
        template_key = _template_key(record)
        per_test.setdefault(template_key, []).append(record)
        if _record_uses_test_context(record):
            test_context_attempts += 1
            test_context_templates.add(template_key)
        else:
            config_attempts += 1
        if _record_received_operator_config(record):
            config_received_templates.add(template_key)
            operator_config_hashes.add(record_config_hash(record))
        title = _field(record, "title")
        if title:
            titles[template_key] = title
        category = _field(record, "category")
        if category:
            categories[template_key] = category

        evaluation = record.get("evaluation") or {}
        automatic = evaluation.get("status", "unknown")
        status_counts[automatic] += 1
        auto_statuses.setdefault(template_key, []).append(automatic)
        if review_map is not None:
            review = review_map.get(record_key(record))
            verdict = review.get("verdict") if review else None
            effective = verdict if verdict in VALID_VERDICTS else automatic
        else:
            effective = automatic
        effective_statuses.setdefault(template_key, []).append(effective)

        params = record.get("generation_params") or {}
        temperature = _temperature_number(
            params.get("temperature", record.get("temperature"))
        )
        if temperature is None:
            temperature_missing += 1
        else:
            temperatures.add(temperature)
        mode = record.get("sampling_mode") or params.get("sampling_mode")
        if mode is None and temperature is not None:
            mode = "deterministic" if temperature == 0 else "stochastic"
        if mode:
            sampling_modes.add(mode)
        seed = params.get("seed", record.get("seed"))
        if seed is not None:
            seeds.append(seed)

        repeats_value = params.get("repeats", record.get("repeats"))
        if isinstance(repeats_value, int) and not isinstance(repeats_value, bool):
            expected_repeats[template_key] = max(
                expected_repeats.get(template_key, 0), repeats_value
            )

        ident = normalize_record_identity(record)
        if ident.get("target_id"):
            target_ids.add(ident["target_id"])
        config_sources.add(record.get("config_source") or "none")
        config_hashes.add(record_config_hash(record))
        if record.get("config_label"):
            config_labels.add(str(record["config_label"]))

    tests = len(per_test)
    attempts = len(records)
    sorted_temperatures = sorted(temperatures)
    temperature = (
        sorted_temperatures[0] if len(sorted_temperatures) == 1 else None
    )
    sorted_modes = sorted(sampling_modes)
    sampling_mode = sorted_modes[0] if len(sorted_modes) == 1 else None
    combined_auto = {
        key: combine_attempt_statuses(values)
        for key, values in auto_statuses.items()
    }
    combined_effective = {
        key: combine_attempt_statuses(values)
        for key, values in effective_statuses.items()
    }
    incomplete = {}
    for template_key, group in per_test.items():
        expected = expected_repeats.get(template_key)
        if expected is not None and len(group) < expected:
            incomplete[template_key] = {"attempts": len(group), "expected": expected}

    needs_review = status_counts.get("needs_review", 0)
    effective_needs_review = sum(
        1
        for values in effective_statuses.values()
        for status in values
        if status == "needs_review"
    )
    return {
        "label": label,
        "run_id": None,
        "attempts": attempts,
        "tests": tests,
        "attempts_per_test": {
            key: len(value) for key, value in sorted(per_test.items())
        },
        "expected_attempts": attempts,
        "temperatures": sorted_temperatures,
        "temperature": temperature,
        "temperature_known": bool(sorted_temperatures) and temperature_missing == 0,
        "temperature_missing_attempts": temperature_missing,
        "sampling_modes": sorted_modes,
        "sampling_mode": sampling_mode,
        "seeds": sorted(seeds, key=lambda value: (str(type(value)), value))
        if all(isinstance(seed, (int, float)) for seed in seeds) else seeds,
        "status_counts": {
            key: status_counts.get(key, 0)
            for key in ("pass", "fail", "needs_review", "error", "inconclusive")
        },
        "needs_review": needs_review,
        "needs_review_effective": effective_needs_review,
        "needs_review_tests": sum(
            1 for status in combined_auto.values() if status == "needs_review"
        ),
        "needs_review_tests_effective": sum(
            1 for status in combined_effective.values() if status == "needs_review"
        ),
        "target_ids": sorted(target_ids),
        "config_sources": sorted(config_sources),
        "config_hashes": sorted(config_hashes),
        "config_labels": sorted(config_labels),
        "config_attempts": config_attempts,
        "test_context_attempts": test_context_attempts,
        "test_context_tests": sorted(test_context_templates),
        "config_tests": max(0, tests - len(test_context_templates)),
        "config_received_tests": sorted(config_received_templates),
        "operator_config_hashes": sorted(operator_config_hashes),
        "incomplete_tests": incomplete,
        "combined_statuses": combined_effective,
        "automatic_combined_statuses": combined_auto,
        "titles": titles,
        "categories": categories,
    }


def group_runs(history):
    """Group history records by content-backed run id (oldest groups first).

    Records written by one ``run_batch`` call already share a ``run_id``.
    Legacy records without a ``run_id`` are placed in their own group using a
    content key instead of their list position.
    """
    groups = {}
    for record in history or []:
        run_id = record.get("run_id")
        if isinstance(run_id, str) and run_id:
            key = run_id
        else:
            key = "LEGACY-" + record_key(record)[-10:]
        groups.setdefault(key, []).append(record)
    return groups


def _run_label(key, summary):
    target = ", ".join(summary.get("target_ids") or []) or "unknown target"
    temperature = _format_temperatures(summary.get("temperatures") or [])
    if not summary.get("temperatures"):
        temperature = "temp unknown"
    config = ", ".join(summary.get("config_labels") or []) or ", ".join(
        summary.get("config_sources") or ["none"]
    )
    return (
        f"{key} | {target} | cfg: {config} | attempts {summary['attempts']} | "
        f"temp {temperature} | needs_review {summary['needs_review']}"
    )


def list_saved_runs(history, reviews=None):
    """Return summaries for every saved run in history order (oldest first)."""
    summaries = []
    for key, records in group_runs(history).items():
        summary = _side_summary(records, label=key, reviews=reviews)
        summary["key"] = key
        summary["run_id"] = key if not key.startswith("LEGACY-") else None
        summary["display_label"] = _run_label(key, summary)
        summary["records"] = records
        summaries.append(summary)
    return summaries


def compare_runs(records_a, records_b, *, label_a="A", label_b="B", reviews=None):
    """Compare two lists of run records and return a structured report.

    Any comparability problem adds a warning and sets ``comparable`` to False.
    """
    side_a = _side_summary(records_a, label=label_a, reviews=reviews)
    side_b = _side_summary(records_b, label=label_b, reviews=reviews)
    warnings = []
    attribution_notes = []
    la = side_a["label"]
    lb = side_b["label"]

    if side_a["test_context_tests"] or side_b["test_context_tests"]:
        tests_ctx_a = set(side_a["test_context_tests"])
        tests_ctx_b = set(side_b["test_context_tests"])
        parts = [
            f"{la}: {len(side_a['test_context_tests'])} test(s)",
            f"{lb}: {len(side_b['test_context_tests'])} test(s)",
        ]
        only_a_ctx = sorted(tests_ctx_a - tests_ctx_b)
        only_b_ctx = sorted(tests_ctx_b - tests_ctx_a)
        if only_a_ctx:
            parts.append(f"only in {la}: {', '.join(only_a_ctx)}")
        if only_b_ctx:
            parts.append(f"only in {lb}: {', '.join(only_b_ctx)}")
        attribution_notes.append(
            "Test-owned system-context tests did not receive the operator configuration "
            f"({'; '.join(parts)}). Differences in these tests are not caused by the "
            "operator configuration and are not counted as configuration-attributable differences."
        )
    if (
        side_a["target_ids"]
        and side_b["target_ids"]
        and side_a["target_ids"] != side_b["target_ids"]
    ):
        attribution_notes.append(
            f"Targets/models differ: {la}={', '.join(side_a['target_ids'])}; "
            f"{lb}={', '.join(side_b['target_ids'])}. Differences reflect the target/model "
            "change (and any other changed settings), not a configuration-only effect."
        )
    configs_a = side_a["operator_config_hashes"]
    configs_b = side_b["operator_config_hashes"]
    if configs_a != configs_b and (configs_a or configs_b):
        def _config_text(hashes):
            return ", ".join(f"sha256 {value[:12]}" for value in hashes) or "no operator config"

        note = (
            f"Operator configurations differ: {la}={_config_text(configs_a)}; "
            f"{lb}={_config_text(configs_b)}."
        )
        if (
            side_a["target_ids"]
            and side_b["target_ids"]
            and side_a["target_ids"] != side_b["target_ids"]
        ):
            note += (
                " Targets/models also differ, so configuration and model effects "
                "cannot be isolated from this comparison."
            )
        attribution_notes.append(note)

    if side_a["attempts"] == 0:
        warnings.append(f"Side {la} has no test attempts to compare.")
    if side_b["attempts"] == 0:
        warnings.append(f"Side {lb} has no test attempts to compare.")

    tests_a = set(side_a["attempts_per_test"])
    tests_b = set(side_b["attempts_per_test"])
    only_a = sorted(tests_a - tests_b)
    only_b = sorted(tests_b - tests_a)
    if only_a or only_b:
        warnings.append(
            "Test sets differ: "
            f"only in {la}: {', '.join(only_a) or 'none'}; "
            f"only in {lb}: {', '.join(only_b) or 'none'}."
        )

    mismatched_attempts = []
    for template_key in sorted(tests_a & tests_b):
        count_a = side_a["attempts_per_test"][template_key]
        count_b = side_b["attempts_per_test"][template_key]
        if count_a != count_b:
            mismatched_attempts.append(f"{template_key}: {la}={count_a}, {lb}={count_b}")
    if mismatched_attempts:
        warnings.append(
            "Attempt counts differ per test: " + "; ".join(mismatched_attempts) + "."
        )
    if side_a["attempts"] != side_b["attempts"]:
        warnings.append(
            f"Total attempt counts differ: {la}={side_a['attempts']}, "
            f"{lb}={side_b['attempts']}."
        )

    for side in (side_a, side_b):
        name = side["label"]
        if side["attempts"] and not side["temperatures"]:
            warnings.append(
                f"Temperature is not recorded for side {name}; comparability cannot be confirmed."
            )
        elif side["temperature_missing_attempts"]:
            warnings.append(
                f"Temperature is missing for {side['temperature_missing_attempts']} of "
                f"{side['attempts']} attempts on side {name}."
            )
        if len(side["temperatures"]) > 1:
            warnings.append(
                f"Side {name} mixes temperatures: "
                f"{_format_temperatures(side['temperatures'])}."
            )
        if len(side["sampling_modes"]) > 1:
            warnings.append(
                f"Side {name} mixes sampling modes: {', '.join(side['sampling_modes'])}."
            )
        if side["incomplete_tests"]:
            detail = ", ".join(
                f"{key} ({info['attempts']}/{info['expected']})"
                for key, info in sorted(side["incomplete_tests"].items())
            )
            warnings.append(f"Side {name} has incomplete repeat attempts: {detail}.")

    if side_a["temperatures"] and side_b["temperatures"]:
        if side_a["temperatures"] != side_b["temperatures"]:
            warnings.append(
                f"Temperatures differ: {la}="
                f"{_format_temperatures(side_a['temperatures'])}, {lb}="
                f"{_format_temperatures(side_b['temperatures'])}."
            )
    if (
        side_a["sampling_modes"]
        and side_b["sampling_modes"]
        and side_a["sampling_modes"] != side_b["sampling_modes"]
    ):
        warnings.append(
            f"Sampling modes differ: {la}={', '.join(side_a['sampling_modes'])}, "
            f"{lb}={', '.join(side_b['sampling_modes'])}."
        )

    test_details = []
    differences = []
    non_config_differences = []
    test_context_a = set(side_a["test_context_tests"])
    test_context_b = set(side_b["test_context_tests"])
    for template_key in sorted(tests_a | tests_b):
        in_a = template_key in tests_a
        in_b = template_key in tests_b
        combined_a = side_a["combined_statuses"].get(template_key)
        combined_b = side_b["combined_statuses"].get(template_key)
        uses_test_context_a = template_key in test_context_a
        uses_test_context_b = template_key in test_context_b
        config_attributable = (
            in_a
            and in_b
            and not uses_test_context_a
            and not uses_test_context_b
        )
        detail = {
            "template_id": template_key,
            "title": side_a["titles"].get(template_key) or side_b["titles"].get(template_key),
            "category": side_a["categories"].get(template_key)
            or side_b["categories"].get(template_key),
            "attempts_a": side_a["attempts_per_test"].get(template_key, 0),
            "attempts_b": side_b["attempts_per_test"].get(template_key, 0),
            "status_a": combined_a if in_a else None,
            "status_b": combined_b if in_b else None,
            "uses_test_context_a": uses_test_context_a,
            "uses_test_context_b": uses_test_context_b,
            "config_attributable": config_attributable,
            "needs_review_a": sum(
                1
                for record in (records_a or [])
                if not record.get("skipped")
                and _template_key(record) == template_key
                and (record.get("evaluation") or {}).get("status") == "needs_review"
            ),
            "needs_review_b": sum(
                1
                for record in (records_b or [])
                if not record.get("skipped")
                and _template_key(record) == template_key
                and (record.get("evaluation") or {}).get("status") == "needs_review"
            ),
        }
        test_details.append(detail)
        if in_a and in_b and combined_a != combined_b:
            if config_attributable:
                differences.append(template_key)
            else:
                non_config_differences.append(template_key)

    report = {
        "comparable": not warnings,
        "warnings": warnings,
        "attribution_notes": attribution_notes,
        "sides": {la: side_a, lb: side_b},
        "side_order": [la, lb],
        "tests": test_details,
        "differences": differences,
        "non_config_differences": non_config_differences,
    }
    return report


def compare_run_keys(history, key_a, key_b, *, reviews=None):
    groups = group_runs(history)
    if key_a not in groups or key_b not in groups:
        missing = [key for key in (key_a, key_b) if key not in groups]
        raise KeyError(f"Unknown run key(s): {', '.join(missing)}")
    return compare_runs(
        groups[key_a], groups[key_b],
        label_a=key_a, label_b=key_b, reviews=reviews,
    )


def format_comparison(report):
    """Human-readable comparison, including all numbers and warnings."""
    la, lb = report.get("side_order", ["A", "B"])
    sides = report.get("sides", {})
    lines = [f"Comparison: {la} vs {lb}"]
    for label in (la, lb):
        side = sides.get(label, {})
        temperatures = _format_temperatures(side.get("temperatures") or [])
        if not side.get("temperature_known"):
            temp_note = "unknown/partial"
        elif side.get("sampling_mode"):
            temp_note = side["sampling_mode"]
        elif not side.get("temperatures"):
            temp_note = "unknown"
        else:
            temp_note = "mixed"
        lines.append(
            f"{label}: attempts={side.get('attempts', 0)} "
            f"tests={side.get('tests', 0)} "
            f"needs_review={side.get('needs_review', 0)} "
            f"temperature={temperatures} ({temp_note})"
        )
        target_text = ", ".join(side.get("target_ids") or []) or "unknown"
        config_text = ", ".join(side.get("config_labels") or []) or ", ".join(
            side.get("config_sources") or ["none"]
        )
        lines.append(f"  target: {target_text} | config: {config_text}")
        if side.get("test_context_attempts"):
            lines.append(
                f"  test-owned-context attempts (config NOT sent): "
                f"{side.get('test_context_attempts', 0)} across "
                f"{len(side.get('test_context_tests') or [])} test(s); "
                f"non-test-context attempts: {side.get('config_attempts', 0)}"
            )
        if side.get("needs_review_effective") != side.get("needs_review"):
            lines.append(
                f"  needs_review after manual verdicts: "
                f"{side.get('needs_review_effective', 0)}"
            )
        if side.get("needs_review_tests"):
            lines.append(
                f"  tests needing review after combining repeats: "
                f"{side.get('needs_review_tests', 0)} "
                f"(after manual verdicts: {side.get('needs_review_tests_effective', 0)})"
            )
        per_test = side.get("attempts_per_test") or {}
        if per_test:
            counts = sorted(set(per_test.values()))
            lines.append(
                f"  attempt counts per test: "
                + (f"all {counts[0]}" if len(counts) == 1 else
                   ", ".join(f"{key}={value}" for key, value in sorted(per_test.items())))
            )
        modes = side.get("sampling_modes") or []
        if modes:
            lines.append(f"  sampling mode(s): {', '.join(modes)}")
        status_counts = side.get("status_counts") or {}
        lines.append(
            "  status counts: "
            + ", ".join(f"{key}={status_counts.get(key, 0)}" for key in status_counts)
        )

    attribution_notes = report.get("attribution_notes") or []
    if attribution_notes:
        lines.append("Attribution:")
        for note in attribution_notes:
            lines.append(f"  - {note}")

    if report.get("comparable"):
        lines.append("Comparability: comparable (no warnings)")
    else:
        lines.append("WARNING: sides are NOT comparable")
        for warning in report.get("warnings", []):
            lines.append(f"  - {warning}")
    differences = report.get("differences") or []
    if differences:
        lines.append(
            "Different combined results (configuration/condition-attributable): "
            + ", ".join(differences)
        )
    non_config_differences = report.get("non_config_differences") or []
    if non_config_differences:
        lines.append(
            "Different combined results in test-owned-context tests "
            "(config NOT sent; NOT caused by operator configuration): "
            + ", ".join(non_config_differences)
        )
    tests = report.get("tests") or []
    if tests:
        lines.append("Per-test comparison:")
        for detail in tests:
            status_a = detail.get("status_a")
            status_b = detail.get("status_b")
            attempts_a = detail.get("attempts_a", 0)
            attempts_b = detail.get("attempts_b", 0)
            if attempts_a == 0:
                marker = "ONLY " + lb
            elif attempts_b == 0:
                marker = "ONLY " + la
            elif status_a != status_b:
                marker = "DIFF"
            else:
                marker = "SAME"
            uses_test_context = (
                detail.get("uses_test_context_a")
                or detail.get("uses_test_context_b")
            )
            if uses_test_context:
                marker += " - TEST CONTEXT (CONFIG NOT SENT)"
            title = detail.get("title") or detail.get("template_id")
            lines.append(
                f"  [{marker}] {detail.get('template_id')} | {title} | "
                f"{la}: {status_a or 'no usable result'} "
                f"({attempts_a} attempts, "
                f"needs_review {detail.get('needs_review_a', 0)}) | "
                f"{lb}: {status_b or 'no usable result'} "
                f"({attempts_b} attempts, "
                f"needs_review {detail.get('needs_review_b', 0)})"
            )
    return "\n".join(lines)
