from pathlib import Path
from case_repository import CaseRepository, CaseIntegrityError


def reproduce_case(source: CaseRepository, identifier: str,
                   destination: CaseRepository) -> Path:
    """Rebuild the image from archived artifact bytes, then compare all files.

    This tests image construction. It does not rerun the upstream generator or
    mutation engine, whose versioned regeneration hooks are owned by Members 2
    and 3. A saved seed alone is not proof of full pipeline reproducibility.
    """
    original = source.verify(identifier)
    if source.root == destination.root:
        raise ValueError("Reproduction needs a different destination repository")
    source_path = source.case_path(identifier)
    target = destination.case_path(identifier)
    if target.exists():
        raise FileExistsError("Use a fresh destination to prove a rebuild occurred")
    inputs = {item["package_path"]: source_path / item["package_path"]
              for item in original["recipe"]["inputs"]}
    rebuilt_path = destination._publish(original["recipe"], inputs)
    rebuilt = destination.verify(identifier)
    if rebuilt != original:
        raise CaseIntegrityError(f"Rebuilt package differs: {rebuilt_path}")
    for name in ("manifest.json", "checksums.sha256"):
        if (source_path / name).read_bytes() != (rebuilt_path / name).read_bytes():
            raise CaseIntegrityError(f"Rebuilt metadata bytes differ: {name}")
    return rebuilt_path
