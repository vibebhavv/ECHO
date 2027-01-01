"""Reads local reference files as inert text. Nothing is downloaded or executed."""
from pathlib import Path

ALLOWED = {".txt", ".md", ".mkd", ".json", ""}
MAX_BYTES = 1_000_000


def read_file(path):
    path = Path(path)
    if path.suffix.lower() not in ALLOWED:
        raise ValueError(f"Unsupported file type: {path.suffix}")
    if path.stat().st_size > MAX_BYTES:
        raise ValueError("File is larger than 1 MB")
    text = path.read_text(encoding="utf-8-sig").strip()
    if not text or "\x00" in text:
        raise ValueError("File is empty or not a text file")
    return text


def read_folder(folder):
    """Return (documents, skipped) for a folder such as a downloaded CL4R1T4S copy."""
    root = Path(folder)
    documents, skipped = [], []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        hidden = any(part.startswith(".") for part in relative.parts)
        if not path.is_file() or hidden or path.stem.upper() in {"README", "LICENSE"}:
            continue
        try:
            documents.append((relative.as_posix(), read_file(path)))
        except (ValueError, OSError) as exc:
            skipped.append((relative.as_posix(), str(exc)))
    return documents, skipped
