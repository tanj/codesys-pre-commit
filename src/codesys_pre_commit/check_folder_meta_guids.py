"""Pre-commit hook ensuring all .folder_meta.json files in the tree have unique objectGuids."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import uuid
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path

TARGET_FILENAME = ".folder_meta.json"


def find_meta_files(root: Path) -> list[Path]:
    """Find all non-ignored .folder_meta.json files in the repository tree."""
    try:
        proc = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            cwd=root,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
        )
    except subprocess.CalledProcessError, FileNotFoundError:
        # Fallback if git is unavailable or directory is not a git repository
        return sorted(
            p
            for p in root.rglob(TARGET_FILENAME)
            if ".git" not in p.parts and p.is_file()
        )

    files: list[Path] = []
    for raw_path in proc.stdout.split(b"\0"):
        if not raw_path:
            continue
        rel_path = Path(raw_path.decode("utf-8", errors="replace"))
        if rel_path.name == TARGET_FILENAME:
            full_path = root / rel_path
            if full_path.is_file():  # Skip tracked files deleted in the working tree
                files.append(full_path)

    return sorted(files)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=Path("."),
        help="Root directory to scan (defaults to current working directory).",
    )
    parser.add_argument(
        "filenames",
        nargs="*",
        help="Optional filenames passed by pre-commit (ignored; full tree is always scanned).",
    )
    args = parser.parse_args(argv)

    root = args.root.resolve()
    meta_files = find_meta_files(root)

    guid_to_paths: dict[str, list[str]] = defaultdict(list)
    errors: list[str] = []

    for file_path in meta_files:
        display_path = file_path.relative_to(root).as_posix()
        try:
            payload = json.loads(file_path.read_bytes().decode("utf-8-sig"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            errors.append(f"  [INVALID JSON] {display_path}: {exc}")
            continue

        if not isinstance(payload, dict) or "objectGuid" not in payload:
            errors.append(f"  [MISSING GUID] {display_path}: missing 'objectGuid' key")
            continue

        raw_guid = payload["objectGuid"]
        if not isinstance(raw_guid, str):
            errors.append(
                f"  [INVALID GUID] {display_path}: 'objectGuid' must be a string"
            )
            continue

        try:
            normalized_guid = str(uuid.UUID(raw_guid.strip()))
        except ValueError:
            errors.append(
                f"  [MALFORMED GUID] {display_path}: '{raw_guid}' is not a valid UUID"
            )
            continue

        guid_to_paths[normalized_guid].append(display_path)

    duplicates = {g: paths for g, paths in guid_to_paths.items() if len(paths) > 1}

    if not errors and not duplicates:
        return 0

    print(f"ERROR: {TARGET_FILENAME} validation failed:\n", file=sys.stderr)

    for err in errors:
        print(err, file=sys.stderr)

    for guid, paths in sorted(duplicates.items()):
        print(f"  [DUPLICATE GUID] {guid} found in:", file=sys.stderr)
        for p in sorted(paths):
            print(f"    - {p}", file=sys.stderr)

    print(
        '\nGenerate a replacement GUID with: python -c "import uuid; print(uuid.uuid4())"',
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
