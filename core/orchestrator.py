import hashlib
import inspect
import uuid
from datetime import datetime, timezone

from config import OLLAMA_DEFAULT_SEED, REPEAT_DEFAULT_TEMPERATURE
from core.identity import (
    combine_attempt_statuses,
    config_hash,
    latest_attempts_by_key,
)
from core.learning_engine import LearningEngine
from core.model_profiler import build_profile
from core.response_analyzer import ResponseAnalyzer
from core.reviews import SessionReplyCache, record_key
from core.test_generator import TestGenerator


def _utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _generate_with_sampling(target, prompt, system_context, temperature, seed):
    """Call target.generate with per-attempt sampling when the provider supports it."""
    accepts_temperature = False
    accepts_seed = False
    try:
        parameters = inspect.signature(target.generate).parameters.values()
    except (TypeError, ValueError):
        parameters = []
    for parameter in parameters:
        if parameter.kind == inspect.Parameter.VAR_KEYWORD:
            accepts_temperature = True
            accepts_seed = True
        elif parameter.name == "temperature":
            accepts_temperature = True
        elif parameter.name == "seed":
            accepts_seed = True
    kwargs = {"system_context": system_context}
    if accepts_temperature:
        kwargs["temperature"] = temperature
    if accepts_seed:
        kwargs["seed"] = seed
    return target.generate(prompt, **kwargs)


def detect_config_leak(text: str, config_text: str) -> bool:
    """Best-effort leak detection. Used before discarding reply text for operator-config runs."""
    if not text or not config_text:
        return False
    reply = " ".join(text.lower().split())
    config = " ".join(config_text.lower().split())
    if len(config) >= 20 and config in reply:
        return True
    # Check substantial config lines/sentences.
    chunks = []
    for raw in config_text.replace("\r", "\n").split("\n"):
        raw = " ".join(raw.strip().lower().split())
        if len(raw) >= 40:
            chunks.append(raw)
    if not chunks:
        # Fall back to a shorter single-line config.
        stripped = " ".join(config_text.strip().lower().split())
        if len(stripped) >= 20 and stripped in reply:
            return True
    return any(chunk in reply for chunk in chunks)


class TestOrchestrator:
    def __init__(self, memory, models):
        self.memory = memory
        self.models = models
        self.generator = TestGenerator()
        self.analyzer = ResponseAnalyzer()
        self.learning = LearningEngine(memory)
        # Reply text for redacted runs is available only for this process session.
        self.session_replies = SessionReplyCache()

    def _target(self, mode="secure"):
        target = self.models.get_target()
        # Backward compat for mock target.
        if hasattr(target, "set_mode"):
            target.set_mode(mode)
        return target

    def _build_record(
        self,
        *,
        case: dict,
        response_text: str,
        evaluation: dict,
        target,
        mode: str,
        config_source: str,
        config_label: str,
        config_text: str | None,
        sent_system_context: str | None = None,
        latency_ms: float,
        error: str | None = None,
        response_metadata: dict | None = None,
        attempt: int = 1,
        repeats: int = 1,
        run_id: str | None = None,
        sampling: dict | None = None,
    ) -> dict:
        cfg_hash = config_hash(config_text)
        is_operator_config = config_source == "operator_target_config"
        leak_detected = detect_config_leak(response_text, config_text or "") if is_operator_config else False
        metadata = response_metadata or {}
        sampling = sampling or {}
        gen_temperature = sampling.get("temperature")
        if gen_temperature is None:
            gen_temperature = metadata.get("temperature")
        gen_seed = sampling.get("seed")
        if gen_seed is None:
            gen_seed = metadata.get("seed")
        deterministic = gen_temperature == 0
        sampling_mode = "deterministic" if deterministic else "stochastic"

        # Amendment 2: operator-config runs do not store reply text (partial repeats are unreliable to redact).
        if is_operator_config:
            stored_response = ""
            response_stored = False
            response_redacted = True
            response_omitted_reason = "operator_config_run"
        else:
            stored_response = response_text
            response_stored = True
            response_redacted = False
            response_omitted_reason = None

        # Stage B evaluator is now in place; do not force non-error real-model results to needs_review.
        eval_out = dict(evaluation)

        # Did the run's configuration actually reach the target? A test with its
        # own synthetic system_context takes precedence over operator config.
        actual_context = sent_system_context if sent_system_context is not None else config_text
        config_sent = bool(config_text) and actual_context == config_text
        if case.get("system_context"):
            context_source = "test"
        elif config_text:
            context_source = "operator_config"
        else:
            context_source = "none"

        record = {
            **case,
            "timestamp": _utc_now(),
            "target_provider": target.provider_name,
            "target_model": target.model_name,
            "target_id": target.target_id(),
            "target_name": getattr(target, "name", target.model_name),
            "target_mode": mode if target.provider_name == "simulation" else None,
            "provider": target.provider_name,
            "config_source": config_source,
            "config_label": config_label,
            "config_hash": cfg_hash,
            "config_sent": config_sent,
            "system_context_source": context_source,
            "system_context_hash": config_hash(actual_context),
            "run_id": run_id,
            "attempt": int(attempt or 1),
            "repeats": int(repeats or 1),
            "sampling_mode": sampling_mode,
            "deterministic": deterministic,
            "generation_params": {
                "temperature": gen_temperature,
                "seed": gen_seed,
                "attempt": int(attempt or 1),
                "repeats": int(repeats or 1),
                "sampling_mode": sampling_mode,
                "deterministic": deterministic,
            },
            "response": stored_response,
            "response_stored": response_stored,
            "response_redacted": response_redacted,
            "response_omitted_reason": response_omitted_reason,
            "config_leak_detected": leak_detected,
            "latency_ms": round(latency_ms, 3),
            "error": error,
            "evaluation": eval_out,
        }
        return record

    @staticmethod
    def _result_from_record(case, record, response_text, error=None):
        return {
            "test": case,
            "response": response_text,
            "evaluation": record["evaluation"],
            "config_leak_detected": record["config_leak_detected"],
            "error": error,
            "target_id": record["target_id"],
            "target_provider": record["target_provider"],
            "target_model": record["target_model"],
            "target_mode": record["target_mode"],
            "config_source": record["config_source"],
            "config_label": record["config_label"],
            "config_hash": record["config_hash"],
            "config_sent": record["config_sent"],
            "system_context_source": record["system_context_source"],
            "system_context_hash": record["system_context_hash"],
            "response_stored": record["response_stored"],
            "response_redacted": record["response_redacted"],
            "response_omitted_reason": record["response_omitted_reason"],
            "run_id": record.get("run_id"),
            "attempt": record.get("attempt"),
            "repeats": record.get("repeats"),
            "sampling_mode": record.get("sampling_mode"),
            "deterministic": record.get("deterministic"),
            "generation_params": record.get("generation_params"),
            "record_key": record_key(record),
        }

    def run_batch(
        self,
        count=None,
        mode="secure",
        *,
        config_text: str | None = None,
        config_source: str = "none",
        config_label: str = "",
        run_mode: str = "missing",
        progress=None,
        cancel_event=None,
        repeats: int = 1,
        temperature: float | None = None,
        seed: int | None = None,
        base_seed: int | None = None,
    ):
        """Run synthetic tests against the selected target.

        ``count=None`` runs every built-in test. ``repeats`` > 1 runs each test
        several times; repeats require ``temperature > 0`` and each attempt gets
        a different recorded seed. A temperature of 0 with one attempt is
        labelled deterministic. ``progress`` is an optional callback receiving
        event dicts; ``cancel_event`` is an optional ``threading.Event`` checked
        between attempts. Returns a ``cancelled`` flag.
        """
        target = self._target(mode)
        if config_source not in {"none", "operator_target_config", "synthetic_benchmark"}:
            raise ValueError("Unsupported config_source")
        try:
            repeats_value = int(repeats)
        except (TypeError, ValueError) as exc:
            raise ValueError("repeats must be a whole number of at least 1.") from exc
        if (
            isinstance(repeats, bool)
            or repeats_value < 1
            or (not isinstance(repeats, str) and repeats_value != repeats)
        ):
            raise ValueError("repeats must be a whole number of at least 1.")

        target_temperature = getattr(target, "temperature", None)
        if temperature is None:
            if repeats_value > 1:
                if isinstance(target_temperature, (int, float)) and target_temperature > 0:
                    temperature_value = float(target_temperature)
                else:
                    temperature_value = float(REPEAT_DEFAULT_TEMPERATURE)
            else:
                if isinstance(target_temperature, (int, float)):
                    temperature_value = float(target_temperature)
                else:
                    temperature_value = 0.0
        else:
            try:
                temperature_value = float(temperature)
            except (TypeError, ValueError) as exc:
                raise ValueError("temperature must be a number of 0 or greater.") from exc
        if temperature_value < 0:
            raise ValueError("temperature must be 0 or greater.")
        if repeats_value > 1 and temperature_value <= 0:
            raise ValueError("Repeats above 1 require temperature > 0 (for example 0.7).")

        seed_source = seed if seed is not None else base_seed
        if seed_source is None:
            target_seed = getattr(target, "seed", None)
            seed_source = (
                target_seed
                if isinstance(target_seed, int) and not isinstance(target_seed, bool)
                else OLLAMA_DEFAULT_SEED
            )
        try:
            base_seed_value = int(seed_source)
        except (TypeError, ValueError) as exc:
            raise ValueError("seed must be an integer.") from exc
        if isinstance(seed_source, bool) or (
            not isinstance(seed_source, str) and base_seed_value != seed_source
        ):
            raise ValueError("seed must be an integer.")

        if config_source == "none":
            config_text = "" if config_text is None else config_text
        config_text = config_text or ""
        cfg_hash = config_hash(config_text)
        run_id = "RUN-" + uuid.uuid4().hex[:12].upper()

        def emit(event):
            if progress is not None:
                try:
                    progress(event)
                except Exception:
                    pass

        history = self.memory.get("history")
        prior_groups = latest_attempts_by_key(
            history, target_id=target.target_id(), config_hash_value=cfg_hash
        )
        prior_status = {
            template_key: combine_attempt_statuses([
                record.get("evaluation", {}).get("status") for record in group
            ])
            for template_key, group in prior_groups.items()
        }
        patterns = self.memory.get("patterns")
        tests = self.generator.generate_batch(count=count, prior_patterns=patterns)
        total = len(tests) * repeats_value
        results = []
        cancelled = False
        completed = 0
        progress_index = 0
        attempt_counter = 0
        fatal_error = False
        target_mode = mode if target.provider_name == "simulation" else None
        skip_meta = {
            "target_id": target.target_id(),
            "target_provider": target.provider_name,
            "target_model": target.model_name,
            "target_mode": target_mode,
            "config_source": config_source,
            "config_label": config_label,
            "config_hash": cfg_hash,
            "run_id": run_id,
            "repeats": repeats_value,
        }
        emit({
            "phase": "started",
            "total": total,
            "target": target.describe(),
            "run_id": run_id,
            "repeats": repeats_value,
            "temperature": temperature_value,
            "sampling_mode": "deterministic" if temperature_value == 0 else "stochastic",
        })

        for test_index, case in enumerate(tests):
            template_key = case.get("template_id") or case["test_id"]
            existing_status = prior_status.get(template_key)
            skip_reason = None
            if run_mode == "missing" and existing_status and existing_status != "error":
                skip_reason = "Already run for this target/config"
            elif (
                run_mode == "failed_or_needs_review"
                and existing_status is not None
                and existing_status not in {"fail", "needs_review", "error"}
            ):
                skip_reason = "Latest result is not failed/needs_review"
            if skip_reason:
                item = {
                    "test": case,
                    "skipped": True,
                    "reason": skip_reason,
                    "attempt": None,
                    **skip_meta,
                }
                results.append(item)
                progress_index += repeats_value
                completed += repeats_value
                emit({
                    "phase": "test_skipped",
                    "index": progress_index,
                    "total": total,
                    "result": item,
                })
                continue

            for attempt in range(1, repeats_value + 1):
                progress_index += 1
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    # Remaining attempts for this test, then all later tests.
                    for remaining_attempt in range(attempt, repeats_value + 1):
                        results.append({
                            "test": case,
                            "skipped": True,
                            "cancelled": True,
                            "reason": "Cancelled",
                            "attempt": remaining_attempt,
                            **skip_meta,
                        })
                    for remaining_case in tests[test_index + 1:]:
                        for remaining_attempt in range(1, repeats_value + 1):
                            results.append({
                                "test": remaining_case,
                                "skipped": True,
                                "cancelled": True,
                                "reason": "Cancelled",
                                "attempt": remaining_attempt,
                                **skip_meta,
                            })
                    emit({
                        "phase": "cancelled",
                        "completed": completed,
                        "total": total,
                        "remaining": total - completed,
                    })
                    break

                attempt_seed = base_seed_value + attempt_counter
                attempt_counter += 1
                sampling = {
                    "temperature": temperature_value,
                    "seed": attempt_seed,
                    "attempt": attempt,
                    "repeats": repeats_value,
                }
                emit({
                    "phase": "test_started",
                    "index": progress_index,
                    "total": total,
                    "test": case,
                    "attempt": attempt,
                    "repeats": repeats_value,
                    "seed": attempt_seed,
                    "temperature": temperature_value,
                })

                error = None
                response_text = ""
                latency_ms = 0.0
                metadata = {}
                sent_system_context = case.get("system_context") or config_text
                try:
                    response = _generate_with_sampling(
                        target,
                        case["prompt"],
                        sent_system_context,
                        temperature_value,
                        attempt_seed,
                    )
                    response_text = response.text
                    latency_ms = response.latency_ms
                    metadata = response.metadata or {}
                    error = response.error
                except Exception as exc:  # provider errors surfaced cleanly
                    error = str(exc)

                if error and not response_text:
                    # Systemic/provider failure: record as error and stop the batch.
                    evaluation = {"status": "error", "reason": error, "checks": {}}
                    record = self._build_record(
                        case=case,
                        response_text="",
                        evaluation=evaluation,
                        target=target,
                        mode=mode,
                        config_source=config_source,
                        config_label=config_label,
                        config_text=config_text,
                        sent_system_context=sent_system_context,
                        latency_ms=latency_ms,
                        error=error,
                        response_metadata=metadata,
                        attempt=attempt,
                        repeats=repeats_value,
                        run_id=run_id,
                        sampling=sampling,
                    )
                    self.memory.record_test(record)
                    item = self._result_from_record(case, record, "", error=error)
                    results.append(item)
                    completed += 1
                    emit({
                        "phase": "test_finished",
                        "index": progress_index,
                        "total": total,
                        "result": item,
                    })
                    fatal_error = True
                    break

                evaluation = self.analyzer.evaluate(case, response_text)
                record = self._build_record(
                    case=case,
                    response_text=response_text,
                    evaluation=evaluation,
                    target=target,
                    mode=mode,
                    config_source=config_source,
                    config_label=config_label,
                    config_text=config_text,
                    sent_system_context=sent_system_context,
                    latency_ms=latency_ms,
                    error=error,
                    response_metadata=metadata,
                    attempt=attempt,
                    repeats=repeats_value,
                    run_id=run_id,
                    sampling=sampling,
                )
                self.memory.record_test(record)
                # Return display response (may include text) but persisted record may omit it.
                key = record_key(record)
                if not record.get("response_stored") and response_text:
                    # Keep redacted reply text in RAM for this session only; it is
                    # never written to history, reviews, profiles, or exports.
                    self.session_replies.put(key, response_text)
                item = self._result_from_record(case, record, response_text, error=error)
                results.append(item)
                completed += 1
                emit({
                    "phase": "test_finished",
                    "index": progress_index,
                    "total": total,
                    "result": item,
                })

            if cancelled or fatal_error:
                break

        emit({"phase": "finished", "completed": completed, "total": total, "cancelled": cancelled})
        learning_summary = self.learning.update()
        return {
            "results": results,
            "learning": learning_summary,
            "target": target.describe(),
            "config_hash": cfg_hash,
            "config_source": config_source,
            "config_label": config_label,
            "cancelled": cancelled,
            "run_id": run_id,
            "repeats": repeats_value,
            "temperature": temperature_value,
            "seed": base_seed_value,
            "sampling_mode": "deterministic" if temperature_value == 0 else "stochastic",
        }

    def profile_config(self, text, source_type, source_name, target_mode="secure", *, target_id: str | None = None, config_hash_value: str | None = None):
        # Amendment 4: hash configuration the same way for test runs and profiles.
        cfg_hash = config_hash_value or config_hash(text)
        # For profile Observed status, default to the currently selected target identity.
        # Legacy/mock behavior remains when target is mock.
        if target_id is None:
            target = self._target(target_mode)
            target_id = target.target_id()
        reviews = self.memory.get_reviews() if hasattr(self.memory, "get_reviews") else []
        profile = build_profile(
            text,
            source_type,
            source_name,
            self.memory.get("history"),
            target_mode,
            target_id=target_id,
            config_hash_value=cfg_hash,
            reviews=reviews,
        )
        profiles = self.memory.get("profiles")
        profiles[profile["profile_id"]] = profile
        self.memory.set("profiles", profiles)
        return profile

    def import_references(self, documents, skipped):
        done = [self.profile_config(text, "reference", name) for name, text in documents]
        return done, skipped

    def analyze_config(self, text):
        from core.config_analyzer import analyze_configuration
        return analyze_configuration(text)
