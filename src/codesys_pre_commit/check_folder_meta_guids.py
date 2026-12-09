"""Pre-commit check ensuring all .folder_meta.json files have unique objectGuids."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import uuid
from collections import defaultdict
from pathlib import Path

TARGET_FILENAME = ".folder_meta.json"


def get_staged_entries() -> list[tuple[str, bytes]]:
    """Return (path, raw_bytes) for all .folder_meta.json files in the Git index."""
    ls_proc = subprocess.run(
        ["git", "ls-files", "--stage", "-z"],
        stdout=subprocess.PIPE,
        check=True,
    )

    blobs: list[tuple[str, str]] = []
    for raw_record in ls_proc.stdout.split(b"\0"):
        if not raw_record:
            continue
        meta, path_bytes = raw_record.split(b"\t", 1)
        path_str = path_bytes.decode("utf-8", errors="replace")
        if Path(path_str).name != TARGET_FILENAME:
            continue

        _mode, sha, stage = meta.decode("ascii").split()
        if stage == "0":  # Stage 0 = normal unconflicted index entry
            blobs.append((sha, path_str))

    if not blobs:
        return []

    cat_proc = subprocess.run(
        ["git", "cat-file", "--batch"],
        input="".join(f"{sha}\n" for sha, _ in blobs).encode("ascii"),
        stdout=subprocess.PIPE,
        check=True,
    )

    results: list[tuple[str, bytes]] = []
    data = cat_proc.stdout
    offset = 0
    for _sha, path_str in blobs:
        nl = data.index(b"\n", offset)
        header = data[offset:nl].decode("ascii")
        size = int(header.split()[2])
        content = data[nl + 1 : nl + 1 + size]
        offset = nl + 1 + size + 1  # Advance past content and trailing newline
        results.append((path_str, content))

    return results


def get_worktree_entries() -> list[tuple[str, bytes]]:
    """Return (path, raw_bytes) from the working tree for manual runs."""
    ls_proc = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        stdout=subprocess.PIPE,
        check=True,
    )
    results: list[tuple[str, bytes]] = []
    for raw_path in ls_proc.stdout.split(b"\0"):
        if not raw_path:
            continue
        path_str = raw_path.decode("utf-8", errors="replace")
        p = Path(path_str)
        if p.name == TARGET_FILENAME and p.is_file():
            results.append((path_str, p.read_bytes()))
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--worktree",
        action="store_true",
        help="Check working tree files (including unstaged/untracked) instead of the Git index.",
    )
    parser.add_argument("ENTRIES", nargs="+", help="list of files to check")
    args = parser.parse_args()

    entries = get_worktree_entries() if args.worktree else args.ENTRIES
    guid_to_paths: dict[str, list[str]] = defaultdict(list)
    errors: list[str] = []

    for path_str, raw_bytes in entries:
        try:
            payload = json.loads(raw_bytes.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            errors.append(f"  [INVALID JSON] {path_str}: {exc}")
            continue

        if not isinstance(payload, dict) or "objectGuid" not in payload:
            errors.append(f"  [MISSING GUID] {path_str}: missing 'objectGuid' key")
            continue

        raw_guid = payload["objectGuid"]
        if not isinstance(raw_guid, str):
            errors.append(f"  [INVALID GUID] {path_str}: 'objectGuid' must be a string")
            continue

        try:
            normalized_guid = str(uuid.UUID(raw_guid.strip()))
        except ValueError:
            errors.append(
                f"  [MALFORMED GUID] {path_str}: '{raw_guid}' is not a valid UUID"
            )
            continue

        guid_to_paths[normalized_guid].append(path_str)

    duplicates = {g: paths for g, paths in guid_to_paths.items() if len(paths) > 1}

    if not errors and not duplicates:
        return 0

    print("ERROR: .folder_meta.json validation failed:\n", file=sys.stderr)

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
    sys.exit(main())
