"""Preserve original attempts and append explicit, evidenced attribution changes.

These corrections never execute a tool, create a new attempt, edit exports or
recalculate scores. The operator supplies a source hash and supporting material;
the framework cannot infer which input an external tool actually examined.
"""

from __future__ import annotations

import stat
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from pydantic import TypeAdapter

from .correction_models import (
    CorrectionID, CorrectionReference, CorrectionSnapshot, InputAttribution,
    OriginalAttempt, ResolvedRunAttribution, RunAttributionCorrection,
)
from .errors import SynthDFBenchError
from .storage import inventory, read_model, safe_file, sha256, staged_directory, write_json
from .tool_run_models import CapturedFile, ToolRun
from .tool_runs import validate_tool_run
from .validation import validate_case


def _unlinked(value: Path) -> Path:
    absolute = Path(value).absolute()
    for cursor in (absolute, *absolute.parents):
        try:
            details = cursor.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(details.st_mode) or (
            getattr(details, "st_file_attributes", 0)
            & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        ):
            raise SynthDFBenchError(f"correction paths must not contain links or junctions: {cursor}")
    return absolute.resolve()


def _attribution(run: ToolRun) -> InputAttribution:
    return InputAttribution(input_kind=run.input_kind, input_bundle=run.input_bundle, input_files=run.input_files)


def _manifest_attribution(case_dir: Path, kind: str) -> InputAttribution:
    if kind not in {"artifact", "evidence"}:
        raise ValueError("input_kind must be artifact or evidence")
    manifest = validate_case(case_dir)
    bundle = manifest.mutated if kind == "artifact" else manifest.evidence
    return InputAttribution(input_kind=kind, input_bundle=bundle, input_files=inventory(case_dir, bundle.files))


def _load_correction(folder: Path, identifier: str) -> CorrectionSnapshot:
    _unlinked(folder)
    path = safe_file(folder, "correction.json")
    correction = read_model(path, RunAttributionCorrection)
    if correction.correction_id != identifier:
        raise SynthDFBenchError("correction ID disagrees with its directory")
    expected = {"correction.json": sha256(path)}
    for item in correction.supporting_files:
        target = safe_file(folder, item.path)
        if sha256(target) != item.sha256 or target.stat().st_size != item.size_bytes:
            raise SynthDFBenchError(f"correction supporting file changed: {item.path}")
        expected[item.path] = item.sha256
    text = "".join(f"{digest}  {name}\n" for name, digest in sorted(expected.items()))
    if safe_file(folder, "checksums.sha256").read_text(encoding="utf-8") != text:
        raise SynthDFBenchError("correction checksums disagree with the saved payloads")
    actual = {item.relative_to(folder).as_posix() for item in folder.rglob("*") if item.is_file()}
    if actual != set(expected) | {"checksums.sha256"}:
        raise SynthDFBenchError("correction contains unexpected or missing payloads")
    return CorrectionSnapshot(directory=str(folder.resolve()), sha256=expected["correction.json"], correction=correction)


def resolve_run_attribution(
    run_dir: Path, *, case_dir: Path | None = None, experiment_dir: Path | None = None,
) -> ResolvedRunAttribution:
    """Validate one original run and its complete linear correction chain.

    Consumers count ``effective`` once under its unchanged run ID and preserve
    ``chain`` as provenance. No timestamp-based latest/best selection is used;
    ambiguous, missing or forked predecessors block analysis.
    """
    run_dir = _unlinked(run_dir)
    original = validate_tool_run(run_dir, case_dir=case_dir, experiment_dir=experiment_dir)
    run_hash = sha256(safe_file(run_dir, "run.json"))
    case_dir = (case_dir or Path(original.case.directory)).resolve()
    root = _unlinked(run_dir.parent / ".corrections" / original.run_id)
    if not root.exists():
        return ResolvedRunAttribution(original=original, effective=original)
    if not root.is_dir():
        raise SynthDFBenchError("correction storage must be a directory")
    snapshots = {}
    for folder in sorted(root.iterdir()):
        if folder.name.startswith("."):
            continue
        if not folder.is_dir():
            raise SynthDFBenchError("unexpected non-directory entry in correction storage")
        snapshot = _load_correction(folder, folder.name)
        document = snapshot.correction
        if document.original.run_id != original.run_id or document.original.run_sha256 != run_hash:
            raise SynthDFBenchError("correction does not identify the original run and its hash")
        if document.after != _manifest_attribution(case_dir, document.after.input_kind):
            raise SynthDFBenchError("corrected attribution disagrees with the verified case input")
        if document.created_at < original.recorded_at or document.created_at > datetime.now(timezone.utc):
            raise SynthDFBenchError("correction time must follow the recorded attempt and not be in the future")
        snapshots[document.correction_id] = snapshot
    if not snapshots:
        return ResolvedRunAttribution(original=original, effective=original)
    successors = {}
    for identifier, snapshot in snapshots.items():
        previous = snapshot.correction.previous
        predecessor = previous.correction_id if previous else None
        if predecessor in successors:
            raise SynthDFBenchError("forked attribution corrections; no effective attribution can be chosen")
        successors[predecessor] = identifier
        if previous:
            parent = snapshots.get(predecessor)
            if parent is None or parent.sha256 != previous.correction_sha256:
                raise SynthDFBenchError("correction predecessor is missing or its hash changed")
            if snapshot.correction.created_at < parent.correction.created_at:
                raise SynthDFBenchError("correction time precedes its predecessor")
    chain, visited = [], set()
    current, predecessor = _attribution(original), None
    while predecessor in successors:
        identifier = successors[predecessor]
        if identifier in visited:
            raise SynthDFBenchError("cyclic attribution correction chain")
        visited.add(identifier)
        snapshot = snapshots[identifier]
        if snapshot.correction.before != current:
            raise SynthDFBenchError("correction before-attribution disagrees with its predecessor")
        current = snapshot.correction.after
        chain.append(snapshot)
        predecessor = identifier
    if len(visited) != len(snapshots):
        raise SynthDFBenchError("disconnected or cyclic attribution correction chain")
    effective = ToolRun.model_validate({**original.model_dump(), **current.model_dump()})
    return ResolvedRunAttribution(original=original, effective=effective, chain=chain)


def correct_run_attribution(
    run_dir: Path, *, input_kind: str, reason: str, operator: str, basis: str,
    observed_input_sha256: str, supporting_files: list[Path], same_attempt: bool,
    correction_id: str | None = None, previous_correction_id: str | None = None,
    case_dir: Path | None = None, experiment_dir: Path | None = None,
) -> Path:
    """Append a supported input correction without creating a repeated attempt.

    ``basis`` must explain the external observation connecting the source to this
    actual attempt. Supporting files and a matching supplied hash are required;
    choosing ``evidence`` alone is never proof that an image was examined.
    """
    if same_attempt is not True:
        raise ValueError("same_attempt=True must explicitly attest this is the same execution")
    if not supporting_files:
        raise ValueError("provide supporting files for the corrected source attribution")
    run_dir = _unlinked(run_dir)
    initial = resolve_run_attribution(run_dir, case_dir=case_dir, experiment_dir=experiment_dir)
    case_dir = (case_dir or Path(initial.original.case.directory)).resolve()
    root = _unlinked(run_dir.parent / ".corrections" / initial.original.run_id)
    root.mkdir(parents=True, exist_ok=True)
    lock = _unlinked(root / ".write-lock")
    try:
        lock.mkdir()
    except FileExistsError as error:
        raise SynthDFBenchError("another correction is being recorded for this attempt") from error
    try:
        resolved = resolve_run_attribution(run_dir, case_dir=case_dir, experiment_dir=experiment_dir)
        current_id = resolved.chain[-1].correction.correction_id if resolved.chain else None
        if previous_correction_id != current_id:
            raise SynthDFBenchError("explicitly identify the current predecessor correction before appending another")
        identifier = TypeAdapter(CorrectionID).validate_python(correction_id if correction_id is not None else
            f"CORR-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid4().hex[:8].upper()}")
        after = _manifest_attribution(case_dir, input_kind)
        captured = []
        for index, value in enumerate(supporting_files, 1):
            source = _unlinked(value)
            if not source.is_file():
                raise ValueError(f"supporting material must be a regular file: {source}")
            captured.append(CapturedFile(
                path=f"support/{index:03d}-{source.name}", original_name=source.name,
                source_path=str(source), sha256=sha256(source), size_bytes=source.stat().st_size,
            ))
        previous = (CorrectionReference(correction_id=current_id, correction_sha256=resolved.chain[-1].sha256)
                    if resolved.chain else None)
        correction = RunAttributionCorrection(
            correction_id=identifier, created_at=datetime.now(timezone.utc),
            original=OriginalAttempt(run_id=resolved.original.run_id, directory=str(run_dir),
                                     run_sha256=sha256(safe_file(run_dir, "run.json"))),
            previous=previous, operator=operator, reason=reason, basis=basis,
            same_attempt=True, observed_input_sha256=observed_input_sha256,
            before=_attribution(resolved.effective), after=after, supporting_files=captured,
        )
        with staged_directory(root, identifier, kind="run attribution correction") as (staging, destination):
            (staging / "support").mkdir()
            for item in captured:
                source = Path(item.source_path)
                with source.open("rb") as incoming, (staging / item.path).open("xb") as outgoing:
                    while block := incoming.read(1024 * 1024):
                        outgoing.write(block)
                if sha256(source) != item.sha256 or sha256(staging / item.path) != item.sha256:
                    raise SynthDFBenchError("supporting file changed during correction recording")
            write_json(staging / "correction.json", correction)
            hashes = {"correction.json": sha256(staging / "correction.json"),
                      **{item.path: item.sha256 for item in captured}}
            (staging / "checksums.sha256").write_text(
                "".join(f"{digest}  {name}\n" for name, digest in sorted(hashes.items())), encoding="utf-8",
            )
            _load_correction(staging, identifier)
            if resolve_run_attribution(run_dir, case_dir=case_dir, experiment_dir=experiment_dir) != resolved:
                raise SynthDFBenchError("attempt or attribution changed while recording its correction")
        return destination
    finally:
        lock.rmdir()
