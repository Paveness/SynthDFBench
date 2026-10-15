"""Member 4 development CLI, ready for Member 1 to wrap in the main CLI."""
import argparse
import json
from pathlib import Path
import sys

from case_repository import CaseRepository
from image_builder import DEFAULT_IMAGE_PATH
from manifest import load_json
from reproducibility import reproduce_case


def _sidecars(values):
    result = {}
    for value in values:
        name, delimiter, source = value.partition("=")
        if not delimiter or not name or not source or name in result:
            raise ValueError("Each sidecar must be a unique IMAGE_FILENAME=SOURCE_PATH")
        result[name] = Path(source)
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build", help="Package Member 2 and Member 3 outputs")
    for flag in ("clean", "corrupted", "ground-truth", "mutation",
                 "generator-version", "mutation-version"):
        build.add_argument("--" + flag, required=True)
    build.add_argument("--repo", default="cases")
    build.add_argument("--seed", type=int, help="Optional check against ground-truth seed")
    build.add_argument("--mutation-seed", type=int, help="Required if absent from mutation.json")
    build.add_argument("--image-path", default=DEFAULT_IMAGE_PATH)
    build.add_argument("--size-mib", type=int, default=16)
    build.add_argument("--timestamp", default="2026-01-01T00:00:00Z")
    build.add_argument("--generator-config", help="JSON object of upstream generator options")
    build.add_argument("--sidecar", action="append", default=[],
                       help="Mutated sidecar, e.g. History-wal=work/mutated.db-wal")
    build.add_argument("--clean-sidecar", action="append", default=[])
    for name in ("verify", "reproduce"):
        command = commands.add_parser(name)
        command.add_argument("case_id")
        command.add_argument("--repo", default="cases")
        if name == "reproduce":
            command.add_argument("--out-repo", required=True)
    listing = commands.add_parser("list")
    listing.add_argument("--repo", default="cases")
    args = parser.parse_args(argv)
    try:
        repo = CaseRepository(args.repo)
        if args.command == "build":
            path = repo.create_case(
                args.clean, args.corrupted, args.ground_truth, args.mutation,
                generator_version=args.generator_version, mutation_version=args.mutation_version,
                seed=args.seed, mutation_seed=args.mutation_seed, image_path=args.image_path,
                size_mib=args.size_mib, timestamp=args.timestamp,
                generator_config=load_json(args.generator_config) if args.generator_config else {},
                clean_sidecars=_sidecars(args.clean_sidecar),
                corrupted_sidecars=_sidecars(args.sidecar))
            print(json.dumps({"case_id": path.name, "path": str(path)}, indent=2))
        elif args.command == "verify":
            manifest = repo.verify(args.case_id)
            print(json.dumps({"case_id": args.case_id, "valid": True,
                              "verified_files": len(manifest["files"]) + 1}, indent=2))
        elif args.command == "reproduce":
            path = reproduce_case(repo, args.case_id, CaseRepository(args.out_repo))
            print(json.dumps({"case_id": args.case_id, "byte_identical": True,
                              "path": str(path), "scope": "image-from-archived-artifacts"}, indent=2))
        else:
            print(json.dumps(repo.list_cases(), indent=2))
        return 0
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
