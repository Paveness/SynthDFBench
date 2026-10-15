from __future__ import annotations

import hashlib
import json
import logging
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, TypeVar

from pydantic import BaseModel

from .errors import SynthDFBenchError
from .ids import validate_case_id
from .models import ArtifactSet, FileDigest, relative_path

Model = TypeVar("Model", bound=BaseModel)


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def safe_file(root: Path, relative: str) -> Path:
    """Reject traversal, symlinks, and missing/non-file plugin outputs."""
    relative_path(relative)
    root = root.resolve()
    target = root.joinpath(*relative.split("/"))
    cursor = target
    while cursor != root:
        if cursor.is_symlink():
            raise SynthDFBenchError(f"symlink not permitted in case payload: {relative}")
        cursor = cursor.parent
    if not target.resolve().is_relative_to(root) or not target.is_file():
        raise SynthDFBenchError(f"missing or unsafe case payload: {relative}")
    return target


def bundle_hashes(root: Path, bundle: ArtifactSet) -> dict[str, str]:
    return {name: sha256(safe_file(root, name)) for name in sorted(bundle.files)}


def prefixed(bundle: ArtifactSet, prefix: str) -> ArtifactSet:
    return ArtifactSet(
        format=bundle.format, primary=f"{prefix}/{bundle.primary}",
        files=[f"{prefix}/{name}" for name in bundle.files],
    )


def inventory(root: Path, paths: list[str]) -> list[FileDigest]:
    entries = []
    for name in sorted(paths):
        path = safe_file(root, name)
        entries.append(FileDigest(path=name, sha256=sha256(path), size_bytes=path.stat().st_size))
    return entries


def write_json(path: Path, value: BaseModel | dict, *, overwrite: bool = False) -> None:
    data = value.model_dump(mode="json") if isinstance(value, BaseModel) else value
    text = json.dumps(data, sort_keys=True, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    with path.open("w" if overwrite else "x", encoding="utf-8", newline="\n") as stream:
        stream.write(text)


def read_model(path: Path, model: type[Model]) -> Model:
    return model.model_validate_json(path.read_text(encoding="utf-8"))


def checksum_text(entries: list[FileDigest], manifest_hash: str) -> str:
    values = {entry.path: entry.sha256 for entry in entries}
    values["manifest.json"] = manifest_hash
    return "".join(f"{digest}  {name}\n" for name, digest in sorted(values.items()))


@contextmanager
def staged_case(output_dir: Path, case_id: str) -> Iterator[tuple[Path, Path]]:
    """Cooperating processes reserve IDs; only complete cases are published."""
    validate_case_id(case_id)
    with staged_directory(output_dir, case_id, kind="case") as paths:
        yield paths


@contextmanager
def staged_directory(
    output_dir: Path, identifier: str, *, kind: str,
) -> Iterator[tuple[Path, Path]]:
    """Publish a complete directory; only our own fresh staging area is cleaned."""
    relative_path(identifier)
    if "/" in identifier:
        raise ValueError("a staged directory ID must be one path component")
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    destination = output_dir / identifier
    locks = output_dir / ".locks"
    locks.mkdir(exist_ok=True)
    lock = locks / identifier
    try:
        lock.mkdir()
    except FileExistsError as exc:
        raise SynthDFBenchError(f"{kind} ID is reserved by another run: {identifier}") from exc
    try:
        if destination.exists() or destination.is_symlink():
            raise SynthDFBenchError(f"{kind} already exists; choose another ID: {identifier}")
        # Only this freshly created temporary directory is eligible for cleanup.
        # Short staging names avoid repeating long IDs in nested experiments on Windows.
        with tempfile.TemporaryDirectory(prefix=".stage-", dir=output_dir) as temp:
            staging = Path(temp) / "data"
            staging.mkdir()
            yield staging, destination
            if destination.exists() or destination.is_symlink():
                raise SynthDFBenchError(f"{kind} appeared during generation: {identifier}")
            staging.rename(destination)
    finally:
        lock.rmdir()


@contextmanager
def case_logger(case_id: str, path: Path) -> Iterator[logging.Logger]:
    logger = logging.getLogger(f"synthdfbench.case.{case_id}")
    previous_level = logger.level
    logger.setLevel(logging.DEBUG)
    handler = logging.FileHandler(path, encoding="utf-8")
    formatter = logging.Formatter("%(asctime)sZ %(levelname)s %(message)s")
    formatter.converter = time.gmtime
    handler.setFormatter(formatter)
    logger.addHandler(handler)
    try:
        yield logger
    finally:
        logger.removeHandler(handler)
        handler.close()
        logger.setLevel(previous_level)
