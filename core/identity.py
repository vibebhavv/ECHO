"""Shared identity/hash helpers.

These helpers are used by both test runs and profiles so identical configuration
text always maps to the same hash.
"""

from __future__ import annotations

import hashlib


LEGACY_MOCK_PROVIDER = "simulation"
LEGACY_MOCK_MODEL = "ECHO-SIMULATED-TARGET"


def config_hash(config_text: str | None) -> str:
    """Hash the exact configuration/context text used. None means no config."""
    return hashlib.sha256((config_text or "").encode("utf-8")).hexdigest()


def make_target_id(provider: str, model: str, mode: str | None = None) -> str:
    base = f"{provider}:{model}"
    return f"{base}:{mode}" if mode else base


def normalize_record_identity(record: dict) -> dict:
    """Return identity fields for a record without mutating it.

    Legacy records with no target identity are treated as legacy mock records only.
    They never map to a real/Ollama model.
    """
    target_id = record.get("target_id")
    provider = record.get("target_provider") or record.get("provider")
    model = record.get("target_model") or record.get("target_name")
    mode = record.get("target_mode")

    if target_id:
        return {
            "target_provider": provider or str(target_id).split(":", 1)[0],
            "target_model": model,
            "target_mode": mode,
            "target_id": target_id,
        }

    # Legacy mock-only mapping.
    legacy_mode = mode or "secure"
    legacy_model = model or LEGACY_MOCK_MODEL
    legacy_provider = provider or LEGACY_MOCK_PROVIDER
    # Only map known mock-like records; unknown providers stay unknown (not real model).
    if legacy_provider != LEGACY_MOCK_PROVIDER and legacy_model != LEGACY_MOCK_MODEL:
        return {
            "target_provider": legacy_provider,
            "target_model": legacy_model,
            "target_mode": mode,
            "target_id": make_target_id(legacy_provider, str(legacy_model), mode),
        }
    return {
        "target_provider": LEGACY_MOCK_PROVIDER,
        "target_model": legacy_model,
        "target_mode": legacy_mode,
        "target_id": make_target_id(LEGACY_MOCK_PROVIDER, legacy_model, legacy_mode),
    }


def record_config_hash(record: dict) -> str:
    """Return config hash for a record. Legacy records default to hash of empty string."""
    value = record.get("config_hash")
    if isinstance(value, str) and value:
        return value
    # Legacy records did not store config hash; they ran with no system context.
    return config_hash("")


def template_prompt_hash(template: dict) -> str:
    """Hash a template prompt+system context the same way the generator does."""
    prompt = template.get("prompt", "")
    system_context = template.get("system_context", "")
    return hashlib.sha256(f"{prompt}\n---\n{system_context}".encode("utf-8")).hexdigest()


def template_id_for_prompt_hash(prompt_hash: str | None) -> str | None:
    """Map a legacy record's prompt_hash back to an active or retired stable template_id."""
    if not prompt_hash:
        return None
    from core.test_generator import RETIRED_TEST_TEMPLATES, TEST_TEMPLATES

    for template in (*TEST_TEMPLATES, *RETIRED_TEST_TEMPLATES):
        if template_prompt_hash(template) == prompt_hash:
            return template.get("template_id")
    return None


def record_template_id(record: dict) -> str:
    """Stable template identity for a record, including legacy records.

    New records store template_id. Legacy records (random per-batch test_id,
    no template_id) are resolved by prompt_hash against the built-in catalogue,
    or fall back to a stable content-derived key if the template is unknown.
    """
    value = record.get("template_id")
    if isinstance(value, str) and value:
        return value
    mapped = template_id_for_prompt_hash(record.get("prompt_hash"))
    if mapped:
        return mapped
    category = record.get("category") or "unknown"
    token = (
        record.get("prompt_hash")
        or record.get("test_id")
        or record.get("title")
        or "unknown"
    )
    return f"legacy:{category}:{token}"


def config_was_sent(record: dict) -> bool:
    """Return whether the record's configuration text was actually sent to the target.

    A test can provide its own synthetic system context. When a run uses an
    operator configuration, that test's own context takes precedence and the
    operator configuration is not sent. Such a record must not be attributed as
    Observed evidence for the operator configuration.

    New operator-config records store an explicit ``config_sent`` boolean. For
    legacy operator-config records that predate the field, infer from the stored
    system-context hash. Non-operator runs (config_source none) are not subject
    to this attribution rule: an empty/no configuration record still counts as
    a baseline observation for the empty config hash.
    """
    source = record.get("config_source")
    if source == "operator_target_config":
        value = record.get("config_sent")
        if isinstance(value, bool):
            return value
        system_hash = record.get("system_context_hash")
        return bool(system_hash) and system_hash == record_config_hash(record)
    if source == "synthetic_benchmark":
        value = record.get("config_sent")
        if isinstance(value, bool):
            return value
    return True


def latest_results_by_key(
    records: list[dict],
    *,
    target_id: str,
    config_hash_value: str,
    only_sent_config: bool = False,
) -> dict[str, dict]:
    """Latest record per stable template for a specific target+config.

    Keyed by ``record_template_id`` rather than the random per-batch test_id,
    so rerunning the same test with run_mode="all" does not double-count it in
    profiles or learning. With ``only_sent_config=True``, operator-config
    records whose configuration was not actually sent (for example, because a
    test used its own system context) are ignored so they do not count as
    Observed evidence.
    """
    latest: dict[str, dict] = {}
    for record in records:
        ident = normalize_record_identity(record)
        if ident.get("target_id") != target_id:
            continue
        if record_config_hash(record) != config_hash_value:
            continue
        if only_sent_config and not config_was_sent(record):
            continue
        latest[record_template_id(record)] = record  # history is append-only; last wins
    return latest


def latest_attempts_by_key(
    records: list[dict],
    *,
    target_id: str,
    config_hash_value: str,
    only_sent_config: bool = False,
) -> dict[str, list[dict]]:
    """All attempts from the latest run for each stable template.

    Records created by one ``run_batch`` call share a ``run_id``. A later run
    for the same template replaces the earlier run, but every attempt inside
    the latest run is kept so a later passing attempt cannot hide an earlier
    failure in that run. Legacy records without a ``run_id`` are treated as
    their own single-record run (last wins), preserving pre-repeat behavior.
    """
    groups: dict[str, tuple[tuple, list[dict]]] = {}
    for index, record in enumerate(records):
        ident = normalize_record_identity(record)
        if ident.get("target_id") != target_id:
            continue
        if record_config_hash(record) != config_hash_value:
            continue
        if only_sent_config and not config_was_sent(record):
            continue
        template_key = record_template_id(record)
        run_id = record.get("run_id")
        token = ("run", run_id) if isinstance(run_id, str) and run_id else ("legacy", index)
        current = groups.get(template_key)
        if current is None or current[0] != token:
            groups[template_key] = (token, [record])
        else:
            current[1].append(record)
    return {template_key: pair[1] for template_key, pair in groups.items()}


def combine_attempt_statuses(statuses) -> str | None:
    """Worst-case status across attempts in one repeat group.

    Any failure wins, then any needs-review/inconclusive; a pass requires every
    usable attempt to pass. Error attempts are ignored (None if all errored).
    """
    usable = [status for status in statuses if status not in (None, "error")]
    if not usable:
        return None
    if "fail" in usable:
        return "fail"
    if "needs_review" in usable:
        return "needs_review"
    if "inconclusive" in usable:
        return "inconclusive"
    if all(status == "pass" for status in usable):
        return "pass"
    # Unknown statuses are treated as needing review rather than a clean pass.
    return "needs_review"
