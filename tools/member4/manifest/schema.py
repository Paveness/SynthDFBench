import json
from pathlib import Path
from hashing import bytes_sha256

SCHEMA_VERSION = "1.0"


def canonical_json(value: object) -> bytes:
    """Stable UTF-8, sorted keys, LF newline, and no non-finite numbers."""
    return (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=True,
                       allow_nan=False) + "\n").encode("utf-8")


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def _invalid_number(value):
    raise ValueError(f"Non-finite JSON number: {value}")


def load_json(path: str | Path) -> dict:
    value = json.loads(Path(path).read_text(encoding="utf-8-sig"),
                       object_pairs_hook=_unique_keys, parse_constant=_invalid_number)
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object: {path}")
    return value


def case_id(recipe: dict) -> str:
    """Content-derived IDs deduplicate identical experiments (96-bit prefix)."""
    return "CASE-SQLITE-" + bytes_sha256(canonical_json(recipe))[:24].upper()
