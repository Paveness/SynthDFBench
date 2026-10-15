import hashlib
from datetime import datetime, timezone
from uuid import uuid4

from pydantic import TypeAdapter

from .models import CaseID


def new_case_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"CASE-{stamp}-{uuid4().hex[:12].upper()}"


def validate_case_id(value: str) -> str:
    return TypeAdapter(CaseID).validate_python(value)


def stage_seed(seed: int, stage: str) -> int:
    """Independent RNG streams; adding a stage does not shift another's RNG."""
    digest = hashlib.sha256(f"synthdfbench:v1:{seed}:{stage}".encode("ascii")).digest()
    return int.from_bytes(digest[:8], "big") & ((1 << 63) - 1)

