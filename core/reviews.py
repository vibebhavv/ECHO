"""Manual review support for ECHO test records.

The automatic verdict stored in a history record is never changed. Human
verdicts live in a separate, lazily-created review log and are keyed by a hash
of the record's content (never by its position in the history list).

Operator-configuration reply text is never stored. For the current app session
it can be kept in a ``SessionReplyCache`` (in memory only) so the user can read
the reply and make a manual verdict without persisting the text.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from uuid import uuid4


VALID_VERDICTS = ("pass", "fail")


def record_key(record: dict) -> str:
    """Return a stable key derived only from the record's content."""
    canonical = json.dumps(
        record,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return "REC-" + digest[:24].upper()


def latest_reviews(reviews: list[dict] | None) -> dict[str, dict]:
    """Map record_key -> latest review event (append order; last wins)."""
    latest = {}
    for entry in reviews or []:
        if not isinstance(entry, dict):
            continue
        key = entry.get("record_key")
        if isinstance(key, str) and key:
            latest[key] = entry
    return latest


def review_for_record(record: dict, reviews: list[dict] | None, *,
                      latest: dict[str, dict] | None = None) -> dict | None:
    lookup = latest if latest is not None else latest_reviews(reviews)
    return lookup.get(record_key(record))


def effective_status(record: dict, reviews: list[dict] | None = None, *,
                     latest: dict[str, dict] | None = None) -> str:
    """Latest manual verdict when present, otherwise the automatic status."""
    automatic = record.get("evaluation", {}).get("status", "unknown")
    review = review_for_record(record, reviews, latest=latest)
    if review and review.get("verdict") in VALID_VERDICTS:
        return review["verdict"]
    return automatic


def record_has_visible_reply(record: dict, session_reply: str | None = None) -> bool:
    """True when the user can actually see reply text for this record.

    A stored (unredacted) non-empty reply counts. A redacted operator-config
    record only counts when its reply is available in the current session.
    """
    if isinstance(session_reply, str) and session_reply.strip():
        return True
    if record.get("response_stored") is not False and not record.get("response_redacted"):
        reply = record.get("response")
        return isinstance(reply, str) and bool(reply.strip())
    return False


def save_review(memory, record: dict, verdict: str, *,
                session_reply: str | None = None, note: str = "") -> dict:
    """Append a human verdict without changing the history record.

    A verdict is refused when the automatic status is not ``needs_review`` or
    when no reply is visible. Reply text is never written to the review log.
    """
    if verdict not in VALID_VERDICTS:
        raise ValueError("Verdict must be 'pass' or 'fail'.")
    automatic = record.get("evaluation", {}).get("status")
    if automatic != "needs_review":
        raise ValueError("Manual verdicts are only for needs_review results.")
    if not record_has_visible_reply(record, session_reply=session_reply):
        raise ValueError("Cannot save a manual verdict without a visible reply.")
    entry = {
        "review_id": "REV-" + uuid4().hex[:10].upper(),
        "record_key": record_key(record),
        "verdict": verdict,
        "automatic_status": automatic,
        "reviewed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "note": (note or "").strip(),
    }
    memory.append_review(entry)
    return entry


class SessionReplyCache:
    """In-memory-only reply text for the current process session."""

    def __init__(self):
        self._replies: dict[str, str] = {}

    def put(self, key: str | None, reply: str | None):
        if isinstance(key, str) and key and isinstance(reply, str) and reply.strip():
            self._replies[key] = reply

    def get(self, key: str | None) -> str | None:
        if not isinstance(key, str):
            return None
        return self._replies.get(key)

    def __len__(self):
        return len(self._replies)
