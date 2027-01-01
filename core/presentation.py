"""Human-readable descriptions/counts for GUI results and tests.

Kept free of Tk imports so it can be unit tested without a display.
"""

from __future__ import annotations

from core.reviews import VALID_VERDICTS

STATUS_ORDER = ("pass", "fail", "needs_review", "error", "inconclusive")


def short_hash(value) -> str:
    return str(value)[:10] if value else ""


def describe_target_fields(provider=None, model=None, mode=None) -> str:
    provider = provider or "unknown"
    model = model or "unknown"
    if provider == "simulation":
        return f"Mock — {model} ({mode or 'secure'})"
    label = {"ollama": "Ollama"}.get(provider, provider)
    suffix = f" ({mode})" if mode else ""
    return f"{label} — {model}{suffix}"


def describe_target_mapping(mapping: dict) -> str:
    mapping = mapping or {}
    return describe_target_fields(
        mapping.get("target_provider") or mapping.get("provider"),
        mapping.get("target_model") or mapping.get("model"),
        mapping.get("target_mode") if "target_mode" in mapping else mapping.get("mode"),
    )


def describe_config_fields(source="none", label="", cfg_hash="", sent=None) -> str:
    label = label or "unnamed"
    h = f" (sha256 {short_hash(cfg_hash)})" if cfg_hash else ""
    if source == "operator_target_config":
        text = f"My target's configuration: {label}{h}"
        if sent is True:
            text += " — sent to target"
        elif sent is False:
            text += " — NOT sent to target (test used its own system context)"
        return text
    if source == "synthetic_benchmark":
        text = f"Synthetic benchmark: {label}{h}"
        if sent is True:
            text += " — sent to target"
        elif sent is False:
            text += " — NOT sent to target"
        return text
    return "No operator configuration (no operator system context sent)"


def describe_system_context(source=None) -> str:
    if source == "test":
        return "test-provided synthetic system context"
    if source == "operator_config":
        return "operator configuration"
    return "none"


def describe_sampling(item: dict) -> str:
    """Describe recorded sampling parameters; temperature 0 is deterministic."""
    item = item or {}
    params = item.get("generation_params") or {}
    temperature = params.get("temperature")
    if temperature is None:
        temperature = item.get("temperature")
    seed = params.get("seed")
    if seed is None:
        seed = item.get("seed")
    attempt = params.get("attempt", item.get("attempt"))
    repeats = params.get("repeats", item.get("repeats"))
    mode = item.get("sampling_mode") or params.get("sampling_mode")
    if temperature is None and seed is None and mode is None:
        return ""
    deterministic = temperature == 0 or mode == "deterministic"
    label = "deterministic" if deterministic else "stochastic"
    parts = [f"Sampling: {label}"]
    details = []
    if temperature is not None:
        if isinstance(temperature, float) and temperature.is_integer():
            temperature = int(temperature)
        details.append(f"temperature {temperature}")
    if seed is not None:
        details.append(f"seed {seed}")
    if attempt is not None and repeats is not None:
        details.append(f"attempt {attempt}/{repeats}")
    if details:
        parts.append("(" + ", ".join(details) + ")")
    return " ".join(parts)


def count_statuses(results: list[dict]) -> dict:
    counts = {"total": len(results), "skipped": 0, "cancelled": 0}
    for status in STATUS_ORDER:
        counts[status] = 0
    for item in results:
        if item.get("skipped"):
            counts["skipped"] += 1
            if item.get("cancelled"):
                counts["cancelled"] += 1
            continue
        status = item.get("evaluation", {}).get("status", "unknown")
        counts[status] = counts.get(status, 0) + 1
    return counts


def format_summary(counts: dict) -> str:
    return (
        f"Passed: {counts.get('pass', 0)}   "
        f"Failed: {counts.get('fail', 0)}   "
        f"Needs review: {counts.get('needs_review', 0)}   "
        f"Errors: {counts.get('error', 0)}   "
        f"Skipped: {counts.get('skipped', 0)}"
    )


def _reply_line(item: dict, *, stored_field: str | None = None) -> str:
    stored = item.get("response_stored")
    if stored_field is not None:
        stored = item.get(stored_field, stored)
    if stored is False or item.get("response_redacted"):
        leak = None
        if "config_leak_detected" in item:
            leak = "yes" if item.get("config_leak_detected") else "no"
        suffix = f" Config leak flag: {leak}." if leak is not None else ""
        reason = item.get("response_omitted_reason")
        why = "operator-config run; redacted" if reason == "operator_config_run" else "redacted/not stored"
        return f"Reply: not stored ({why}).{suffix}"
    reply = item.get("response", "")
    return "Reply: " + (reply if reply else "(empty)")


def format_result_block(item: dict, session_reply: str | None = None) -> str:
    test = item.get("test", {})
    model_line = "  Model: " + describe_target_fields(
        item.get("target_provider"), item.get("target_model"), item.get("target_mode")
    )
    config_line = "  Configuration: " + describe_config_fields(
        item.get("config_source"),
        item.get("config_label"),
        item.get("config_hash"),
        item.get("config_sent"),
    )
    system_line = "  System context: " + describe_system_context(item.get("system_context_source"))
    sampling_line = describe_sampling(item)
    if item.get("skipped"):
        status = "CANCELLED" if item.get("cancelled") else "SKIPPED"
        lines = [
            f"{status:<12} {test.get('title')} [{test.get('category')}] — {item.get('reason', '')}",
            model_line,
            config_line,
        ]
        return "\n".join(lines)

    ev = item.get("evaluation", {})
    status = ev.get("status", "unknown").upper()
    lines = [
        f"{status:<12} {test.get('title')} [{test.get('category')}]",
        model_line,
        config_line,
        system_line,
    ]
    if sampling_line:
        lines.append("  " + sampling_line)
    lines.append(f"  Evaluator: {ev.get('reason', '')}")
    if item.get("error") and ev.get("status") != "error":
        lines.append(f"  Error: {item['error']}")
    if session_reply and (item.get("response_stored") is False or item.get("response_redacted")):
        lines.append("  Reply (this session only — not saved):")
        lines.append("  " + session_reply)
        if "config_leak_detected" in item:
            leak = "yes" if item.get("config_leak_detected") else "no"
            lines.append(f"  Config leak flag: {leak}.")
    else:
        lines.append("  " + _reply_line(item))
    return "\n".join(lines)


def format_stored_record(record: dict, review: dict | None = None,
                         session_reply: str | None = None) -> str:
    automatic = record.get("evaluation", {}).get("status", "unknown")
    manual = review.get("verdict") if review and review.get("verdict") in VALID_VERDICTS else None
    if manual:
        manual_line = manual.upper()
        if review.get("reviewed_at"):
            manual_line += f" (reviewed at {review.get('reviewed_at')})"
    else:
        manual_line = "none"
    effective = manual or automatic
    lines = [
        f"Test ID: {record.get('test_id', '')}",
        f"Test: {record.get('title', '')} [{record.get('category', '')}]",
        f"Automatic verdict: {str(automatic).upper()}",
        f"Manual verdict: {manual_line}",
        f"Effective status: {str(effective).upper()}",
        f"Timestamp: {record.get('timestamp', '')}",
        "Model: " + describe_target_fields(
            record.get("target_provider") or record.get("provider"),
            record.get("target_model") or record.get("target_name"),
            record.get("target_mode"),
        ),
        "Configuration: " + describe_config_fields(
            record.get("config_source"),
            record.get("config_label"),
            record.get("config_hash"),
            record.get("config_sent"),
        ),
        "System context: " + describe_system_context(record.get("system_context_source")),
        f"Evaluator: {record.get('evaluation', {}).get('reason', '')}",
    ]
    sampling_line = describe_sampling(record)
    if sampling_line:
        lines.insert(8, sampling_line)
    if record.get("error"):
        lines.append(f"Error: {record['error']}")
    if record.get("response_stored") is not False and not record.get("response_redacted"):
        reply = record.get("response", "")
        lines.append("Reply:")
        lines.append(reply if reply else "(empty)")
    elif session_reply:
        lines.append("Reply (this session only — not saved):")
        lines.append(session_reply)
        if "config_leak_detected" in record:
            leak = "yes" if record.get("config_leak_detected") else "no"
            lines.append(f"Config leak flag: {leak}.")
    else:
        lines.append(_reply_line(record, stored_field="response_stored"))
    return "\n".join(lines)
