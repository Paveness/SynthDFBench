"""Atomic publication and integrity checks for immutable-by-API cases."""
from pathlib import Path, PurePosixPath
import os
import re
import shutil
import tempfile

from hashing import file_sha256
from image_builder import BUILDER_VERSION, DEFAULT_IMAGE_PATH, build_image
from image_builder.fat16 import geometry, normalise_image_path, _fat_date_time
from manifest import SCHEMA_VERSION, canonical_json, load_json, case_id

ID_PATTERN = re.compile(r"CASE-SQLITE-[A-F0-9]{24}")
SHA_PATTERN = re.compile(r"[a-f0-9]{64}")


class CaseIntegrityError(ValueError):
    pass


def _regular_file(path: str | Path) -> Path:
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected a regular file: {path}")
    return path


def _safe_package_path(value: str) -> str:
    if not isinstance(value, str) or "\\" in value:
        raise ValueError("Invalid package path")
    parts = value.split("/")
    if (value.startswith("/") or any(p in ("", ".", "..") for p in parts)
            or any(":" in p for p in parts)):
        raise ValueError(f"Unsafe package path: {value}")
    return str(PurePosixPath(value))


def _seed(value, label):
    if type(value) is not int or not 0 <= value <= 2**64 - 1:
        raise ValueError(f"{label} must be an integer in 0..2**64-1")
    return value


def _sidecar_name(value: str) -> str:
    normalise_image_path("/" + value)
    if "/" in value:
        raise ValueError("Sidecar names must be filenames, not paths")
    return value


def _file_record(path: Path, relative: str) -> dict:
    return {"path": relative, "sha256": file_sha256(path),
            "size_bytes": path.stat().st_size}


def _checksum_bytes(records: list[dict]) -> bytes:
    return "".join(f"{r['sha256']}  {r['path']}\n"
                   for r in sorted(records, key=lambda r: r["path"])).encode("utf-8")


class CaseRepository:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()

    def case_path(self, identifier: str) -> Path:
        if not isinstance(identifier, str) or not ID_PATTERN.fullmatch(identifier):
            raise ValueError("Invalid case ID")
        path = self.root / identifier
        if path.is_symlink() or path.resolve().parent != self.root:
            raise ValueError("Case directory must stay inside the repository")
        return path

    def create_case(self, clean: str | Path, corrupted: str | Path,
                    ground_truth: str | Path, mutation: str | Path, *,
                    generator_version: str, mutation_version: str,
                    seed: int | None = None, mutation_seed: int | None = None,
                    image_path: str = DEFAULT_IMAGE_PATH, size_mib: int = 16,
                    timestamp: str = "2026-01-01T00:00:00Z",
                    generator_config: dict | None = None,
                    clean_sidecars: dict[str, Path] | None = None,
                    corrupted_sidecars: dict[str, Path] | None = None) -> Path:
        """Publish a case once. Existing identical cases are verified and reused.

        Ground truth and mutation logs are retained verbatim, never inferred
        from forensic-tool output. This method does not generate or mutate data.
        """
        clean, corrupted = _regular_file(clean), _regular_file(corrupted)
        ground_truth, mutation = _regular_file(ground_truth), _regular_file(mutation)
        gt, log = load_json(ground_truth), load_json(mutation)
        if gt.get("artifact_type") != "sqlite" or gt.get("schema_version") != "1.0":
            raise ValueError("Expected SQLite ground-truth schema_version 1.0")
        if not isinstance(gt.get("profile"), str) or not gt["profile"]:
            raise ValueError("Ground truth needs a profile")
        if not isinstance(gt.get("db_filename"), str) or not gt["db_filename"]:
            raise ValueError("Ground truth needs db_filename")
        records = gt.get("records")
        if (not isinstance(records, list) or type(gt.get("record_count")) is not int
                or gt["record_count"] != len(records)):
            raise ValueError("Ground-truth record_count must match records")
        ids = []
        for record in records:
            if not isinstance(record, dict) or type(record.get("record_id")) is not int:
                raise ValueError("Each ground-truth record needs an integer record_id")
            ids.append(record["record_id"])
        if len(ids) != len(set(ids)):
            raise ValueError("Ground-truth record IDs must be unique")
        generation_seed = _seed(gt.get("seed"), "Ground-truth seed")
        if seed is not None and _seed(seed, "Seed") != generation_seed:
            raise ValueError("Supplied seed disagrees with ground truth")
        for label, version in (("Generator", generator_version), ("Mutation", mutation_version)):
            if not isinstance(version, str) or not version.strip():
                raise ValueError(f"{label} version is required (use a commit ID when possible)")
        operator = log.get("operator", log.get("mutation"))
        if not isinstance(operator, str) or not operator:
            raise ValueError("Mutation log needs operator (or mutation)")
        severity = log.get("severity")
        if type(severity) not in (int, float) or not 0 <= severity <= 1:
            raise ValueError("Mutation severity must be a number in 0..1")
        if mutation_seed is None:
            mutation_seed = log.get("seed")
        mutation_seed = _seed(mutation_seed, "Mutation seed")
        if "seed" in log and _seed(log["seed"], "Mutation log seed") != mutation_seed:
            raise ValueError("Supplied mutation seed disagrees with mutation log")
        with clean.open("rb") as stream:
            if stream.read(16) != b"SQLite format 3\x00":
                raise ValueError("Clean artifact must have a SQLite database header")
        image_path = normalise_image_path(image_path)
        if PurePosixPath(image_path).name != gt["db_filename"]:
            raise ValueError("Image filename must match ground-truth db_filename")
        geometry(size_mib)
        _fat_date_time(timestamp)
        if generator_config is None:
            generator_config = {}
        if not isinstance(generator_config, dict):
            raise ValueError("Generator config must be a JSON object")
        canonical_json(generator_config)
        sources = {"artifacts/clean.db": (clean, "clean", None),
                   "artifacts/corrupted.db": (corrupted, "corrupted", image_path),
                   "ground_truth.json": (ground_truth, "ground-truth", None),
                   "mutation.json": (mutation, "mutation", None)}
        image_names = {PurePosixPath(image_path).name.casefold()}
        for group, sidecars in (("clean", clean_sidecars), ("corrupted", corrupted_sidecars)):
            local_names = set()
            for name, source in sorted((sidecars or {}).items()):
                name = _sidecar_name(name)
                if name.casefold() in local_names or name.casefold() == gt["db_filename"].casefold():
                    raise ValueError(f"Duplicate sidecar filename: {name}")
                local_names.add(name.casefold())
                target = None
                if group == "corrupted":
                    if name.casefold() in image_names:
                        raise ValueError(f"Duplicate image filename: {name}")
                    image_names.add(name.casefold())
                    target = str(PurePosixPath(image_path).parent / name)
                sources[f"artifacts/{group}_sidecars/{name}"] = (
                    _regular_file(source), f"{group}-sidecar", target)
        inputs = []
        for relative, (source, role, target) in sorted(sources.items()):
            inputs.append({"package_path": relative, "role": role,
                           "image_path": target, "sha256": file_sha256(source),
                           "size_bytes": source.stat().st_size})
        input_hashes = {item["package_path"]: item["sha256"] for item in inputs}
        for field, relative in (("original_sha256", "artifacts/clean.db"),
                                ("mutated_sha256", "artifacts/corrupted.db")):
            if field in log and log[field] != input_hashes[relative]:
                raise ValueError(f"Mutation log {field} disagrees with supplied artifact")
        if operator == "none" and (severity != 0
                                  or input_hashes["artifacts/clean.db"]
                                  != input_hashes["artifacts/corrupted.db"]):
            raise ValueError("A none mutation must have severity 0 and identical database bytes")
        recipe = {"artifact_type": "sqlite", "profile": gt["profile"],
                  "seed": generation_seed, "mutation_seed": mutation_seed,
                  "mutation": {"operator": operator, "severity": severity},
                  "provenance": {"generator_version": generator_version,
                                 "mutation_version": mutation_version,
                                 "generator_config": generator_config},
                  "image": {"builder_version": BUILDER_VERSION, "size_mib": size_mib,
                            "evidence_path": image_path, "filesystem_timestamp_utc": timestamp},
                  "inputs": inputs}
        return self._publish(recipe, {p: s[0] for p, s in sources.items()})

    def _publish(self, recipe: dict, sources: dict[str, Path]) -> Path:
        identifier = case_id(recipe)
        target = self.case_path(identifier)
        self.root.mkdir(parents=True, exist_ok=True)
        if target.exists():
            existing = self.verify(identifier)
            if existing["recipe"] != recipe:
                raise CaseIntegrityError("Case ID collision: existing recipe differs")
            return target
        # Staging and final paths share a filesystem, so rename publishes the
        # completed package. No caller can observe a partly built CASE folder.
        staging = Path(tempfile.mkdtemp(prefix=".building-", dir=self.root)).resolve()
        if staging.parent != self.root:
            raise ValueError("Staging directory escaped repository")
        try:
            embedded = {}
            records = []
            for item in recipe["inputs"]:
                relative = _safe_package_path(item["package_path"])
                archived = staging / relative
                archived.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(sources[relative], archived)
                record = _file_record(archived, relative)
                if (record["sha256"] != item["sha256"]
                        or record["size_bytes"] != item["size_bytes"]):
                    raise CaseIntegrityError(f"Input changed while archiving: {relative}")
                records.append(record)
                if item["image_path"] is not None:
                    embedded[item["image_path"]] = archived
            options = recipe["image"]
            if options["builder_version"] != BUILDER_VERSION:
                raise ValueError("This recipe requires another image builder version")
            image = build_image(staging / "evidence.raw", embedded,
                                size_mib=options["size_mib"],
                                timestamp=options["filesystem_timestamp_utc"],
                                volume_id=int(identifier[-8:], 16))
            records.append(_file_record(staging / "evidence.raw", "evidence.raw"))
            manifest = {"schema_version": SCHEMA_VERSION, "case_id": identifier,
                        "state": "sealed", "recipe": recipe, "image": image,
                        "files": sorted(records, key=lambda r: r["path"])}
            (staging / "manifest.json").write_bytes(canonical_json(manifest))
            records.append(_file_record(staging / "manifest.json", "manifest.json"))
            (staging / "checksums.sha256").write_bytes(_checksum_bytes(records))
            self._verify_path(staging, identifier)
            try:
                os.rename(staging, target)
            except OSError:
                # Another worker may have published the identical case first.
                if not target.is_dir():
                    raise
                existing = self.verify(identifier)
                if existing["recipe"] != recipe:
                    raise CaseIntegrityError("Concurrent case ID collision")
            return target
        finally:
            # Only this newly created, resolved staging child is ever removed.
            if staging.exists() and staging.parent == self.root:
                shutil.rmtree(staging)

    def verify(self, identifier: str) -> dict:
        """Verify manifest, recipe identity, exact file set, sizes, and hashes."""
        path = self.case_path(identifier)
        try:
            return self._verify_path(path, identifier)
        except (OSError, ValueError, KeyError, TypeError) as error:
            if isinstance(error, CaseIntegrityError):
                raise
            raise CaseIntegrityError(f"Cannot verify {identifier}: {error}") from error

    @staticmethod
    def _verify_path(path: Path, identifier: str) -> dict:
        if not path.is_dir() or path.is_symlink():
            raise CaseIntegrityError("Case folder is missing or is a link")
        for child in path.rglob("*"):
            if child.is_symlink() or child.resolve().is_relative_to(path.resolve()) is False:
                raise CaseIntegrityError("Case packages cannot contain filesystem links")
            if not child.is_file() and not child.is_dir():
                raise CaseIntegrityError("Case package contains a non-regular entry")
        manifest = load_json(path / "manifest.json")
        if (manifest.get("schema_version") != SCHEMA_VERSION
                or manifest.get("state") != "sealed" or manifest.get("case_id") != identifier):
            raise CaseIntegrityError("Unsupported or inconsistent manifest")
        recipe = manifest["recipe"]
        if case_id(recipe) != identifier:
            raise CaseIntegrityError("Recipe no longer matches the case ID")
        expected_inputs = {}
        for item in recipe["inputs"]:
            relative = _safe_package_path(item["package_path"])
            if relative in expected_inputs or relative in ("evidence.raw", "manifest.json",
                                                         "checksums.sha256"):
                raise CaseIntegrityError("Duplicate or reserved recipe input path")
            expected_inputs[relative] = item
        actual_records = {}
        records = manifest["files"]
        if not isinstance(records, list):
            raise CaseIntegrityError("Manifest files must be a list")
        for record in records:
            relative = _safe_package_path(record["path"])
            if relative in actual_records:
                raise CaseIntegrityError("Duplicate manifest path")
            if (not SHA_PATTERN.fullmatch(record["sha256"])
                    or type(record["size_bytes"]) is not int or record["size_bytes"] < 0):
                raise CaseIntegrityError("Invalid file hash or size")
            actual_records[relative] = record
        if set(actual_records) != set(expected_inputs) | {"evidence.raw"}:
            raise CaseIntegrityError("Manifest file list disagrees with recipe")
        for relative, item in expected_inputs.items():
            record = actual_records[relative]
            if record["sha256"] != item["sha256"] or record["size_bytes"] != item["size_bytes"]:
                raise CaseIntegrityError(f"Manifest disagrees with input recipe: {relative}")
        actual_files = {p.relative_to(path).as_posix() for p in path.rglob("*") if p.is_file()}
        if actual_files != set(actual_records) | {"manifest.json", "checksums.sha256"}:
            raise CaseIntegrityError("Package files are missing or unexpected")
        for relative, record in actual_records.items():
            file = path / relative
            if file.stat().st_size != record["size_bytes"] or file_sha256(file) != record["sha256"]:
                raise CaseIntegrityError(f"Size or SHA-256 mismatch: {relative}")
        checksum_records = records + [_file_record(path / "manifest.json", "manifest.json")]
        if (path / "checksums.sha256").read_bytes() != _checksum_bytes(checksum_records):
            raise CaseIntegrityError("Checksum list disagrees with package")
        return manifest

    def list_cases(self) -> list[dict]:
        """Read compact metadata; callers should verify before using a case."""
        result = []
        if self.root.exists():
            for path in sorted(self.root.iterdir()):
                if path.is_dir() and ID_PATTERN.fullmatch(path.name):
                    manifest = load_json(self.case_path(path.name) / "manifest.json")
                    result.append({"case_id": path.name, "profile": manifest["recipe"]["profile"],
                                   "seed": manifest["recipe"]["seed"],
                                   **manifest["recipe"]["mutation"]})
        return result
