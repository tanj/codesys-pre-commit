#!/usr/bin/env python3
"""Pre-commit hook ensuring .folder_meta.json files exist and have unique objectGuids per project."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

TARGET_FILENAME = ".folder_meta.json"
DEFAULT_PROJECT_SUFFIXES = (".fbslib", ".fbsproj")


@dataclass
class MetaFileRecord:
    path: Path
    display_path: str
    scope: str
    payload: dict[str, Any]
    encoding: str
    newline: str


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
            if full_path.is_file():
                files.append(full_path)

    return sorted(files)


def get_project_scope(rel_path: Path, suffixes: tuple[str, ...]) -> str:
    """Return the nearest enclosing *.fbslib / *.fbsproj directory, or '.' if none."""
    for parent in rel_path.parents:
        if parent.name.lower().endswith(suffixes):
            return parent.as_posix()
    return "."


def get_ignored_dirs(root: Path, rel_posix_dirs: list[str]) -> set[str]:
    """Return the subset of rel_posix_dirs ignored by Git, if inside a Git worktree."""
    if not rel_posix_dirs:
        return set()

    try:
        proc = subprocess.run(
            ["git", "check-ignore", "-z", "--stdin"],
            cwd=root,
            input="".join(f"{d}\0" for d in rel_posix_dirs).encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    except FileNotFoundError:
        return set()

    # Exit code 0 = >=1 path ignored; 1 = no paths ignored; 128 = not a git repo
    if proc.returncode not in (0, 1):
        return set()

    return {
        entry.decode("utf-8", errors="replace")
        for entry in proc.stdout.split(b"\0")
        if entry
    }


def find_required_meta_dirs(
    root: Path, suffixes: tuple[str, ...]
) -> list[tuple[Path, str]]:
    """Find all non-ignored directories inside project roots whose names do not end with '^'."""
    root_is_project = root.name.lower().endswith(suffixes)
    candidates: list[tuple[Path, Path, str]] = []

    for dirpath, dirnames, _filenames in os.walk(root):
        # Prune hidden dot-directories (.git, .venv, .pytest_cache, etc.) in-place
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        current = Path(dirpath)
        if current == root:
            continue

        rel_dir = current.relative_to(root)
        candidates.append((current, rel_dir, rel_dir.as_posix()))

    ignored = get_ignored_dirs(root, [rel_posix for _, _, rel_posix in candidates])

    required: list[tuple[Path, str]] = []
    for full_dir, rel_dir, rel_posix in candidates:
        if rel_posix in ignored:
            continue
        if rel_dir.name.endswith("^"):
            continue
        if rel_dir.name.lower().endswith(suffixes):
            # Skip the *.fbslib / *.fbsproj root container itself
            continue
        if (
            rel_dir.parent.name.lower().endswith(suffixes)
            and rel_dir.name == "Preferences"
        ):
            # Skip the {*.fbslib,*.fbsproj}/Preferences
            continue

        scope = "." if root_is_project else get_project_scope(rel_dir, suffixes)
        if not root_is_project and scope == ".":
            # Skip repo-level directories outside any *.fbslib / *.fbsproj project
            continue

        required.append((full_dir, scope))

    return required


def get_head_guid(root: Path, rel_posix_path: str) -> str | None:
    """Return the normalized objectGuid committed in HEAD for rel_posix_path, if any."""
    proc = subprocess.run(
        ["git", "show", f"HEAD:{rel_posix_path}"],
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if proc.returncode != 0:
        return None

    try:
        payload = json.loads(proc.stdout.decode("utf-8-sig"))
        raw_guid = payload.get("objectGuid") if isinstance(payload, dict) else None
        if isinstance(raw_guid, str):
            return str(uuid.UUID(raw_guid.strip()))
    except UnicodeDecodeError, json.JSONDecodeError, ValueError:
        return None
    return None


def write_meta_file(record: MetaFileRecord, new_guid: str) -> None:
    """Write or update objectGuid while preserving other JSON fields, BOM, and line endings."""
    record.payload["objectGuid"] = new_guid
    text = (json.dumps(record.payload, indent=4) + "\n").replace("\n", record.newline)
    record.path.write_bytes(text.encode(record.encoding))


def new_unique_guid(used_guids: set[str]) -> str:
    while True:
        candidate = str(uuid.uuid4())
        if candidate not in used_guids:
            used_guids.add(candidate)
            return candidate


def normalize_suffixes(raw_suffixes: Sequence[str] | None) -> tuple[str, ...]:
    if not raw_suffixes:
        return DEFAULT_PROJECT_SUFFIXES
    return tuple(
        s.lower() if s.startswith(".") else f".{s.lower()}" for s in raw_suffixes
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        default=Path("."),
        help="Root directory to scan (defaults to current working directory).",
    )
    parser.add_argument(
        "--project-suffix",
        action="append",
        dest="project_suffixes",
        help=(
            "Project root directory suffix defining an independent GUID scope "
            "(repeatable; defaults to .fbslib and .fbsproj)."
        ),
    )
    parser.add_argument(
        "--fix",
        action="store_true",
        help=(
            "Automatically create missing .folder_meta.json files and regenerate "
            "duplicate, missing, or malformed objectGuids."
        ),
    )
    parser.add_argument(
        "filenames",
        nargs="*",
        help="Optional filenames passed by pre-commit (ignored; full tree is always scanned).",
    )
    args = parser.parse_args(argv)

    root = args.root.resolve()
    suffixes = normalize_suffixes(args.project_suffixes)
    meta_files = find_meta_files(root)

    records: dict[str, MetaFileRecord] = {}
    scoped_guids: dict[str, dict[str, list[str]]] = defaultdict(
        lambda: defaultdict(list)
    )
    all_used_guids: set[str] = set()
    invalid_records: list[tuple[MetaFileRecord, str]] = []
    errors: list[str] = []
    fixed: list[str] = []

    for file_path in meta_files:
        rel_path = file_path.relative_to(root)
        display_path = rel_path.as_posix()
        scope = get_project_scope(rel_path, suffixes)

        try:
            raw_bytes = file_path.read_bytes()
            encoding = "utf-8-sig" if raw_bytes.startswith(b"\xef\xbb\xbf") else "utf-8"
            newline = "\r\n" if b"\r\n" in raw_bytes else "\n"
            decoded = raw_bytes.decode("utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            errors.append(f"  [INVALID JSON] {display_path}: {exc}")
            continue

        if not decoded.strip():
            rec = MetaFileRecord(
                path=file_path,
                display_path=display_path,
                scope=scope,
                payload={},
                encoding=encoding,
                newline=newline,
            )
            records[display_path] = rec
            invalid_records.append((rec, "EMPTY FILE"))
            continue

        try:
            payload = json.loads(decoded)
        except json.JSONDecodeError as exc:
            errors.append(f"  [INVALID JSON] {display_path}: {exc}")
            continue

        if not isinstance(payload, dict):
            errors.append(
                f"  [INVALID JSON] {display_path}: top-level JSON value must be an object"
            )
            continue

        rec = MetaFileRecord(
            path=file_path,
            display_path=display_path,
            scope=scope,
            payload=payload,
            encoding=encoding,
            newline=newline,
        )
        records[display_path] = rec

        if "objectGuid" not in payload:
            invalid_records.append((rec, "MISSING GUID"))
            continue

        raw_guid = payload["objectGuid"]
        if not isinstance(raw_guid, str):
            invalid_records.append((rec, "INVALID GUID"))
            continue

        try:
            normalized_guid = str(uuid.UUID(raw_guid.strip()))
        except ValueError:
            invalid_records.append((rec, f"MALFORMED GUID ('{raw_guid}')"))
            continue

        scoped_guids[scope][normalized_guid].append(display_path)
        all_used_guids.add(normalized_guid)

    # Check non-'^' directories inside project roots for missing .folder_meta.json files
    for full_dir, scope in find_required_meta_dirs(root, suffixes):
        meta_path = full_dir / TARGET_FILENAME
        display_path = meta_path.relative_to(root).as_posix()
        if display_path not in records and not meta_path.exists():
            rec = MetaFileRecord(
                path=meta_path,
                display_path=display_path,
                scope=scope,
                payload={},
                encoding="utf-8",
                newline="\n",
            )
            records[display_path] = rec
            invalid_records.append((rec, "MISSING FILE"))

    # Handle missing files and empty / missing / malformed objectGuids
    for rec, reason in invalid_records:
        if args.fix:
            replacement = new_unique_guid(all_used_guids)
            write_meta_file(rec, replacement)
            fixed.append(f"  [FIXED {reason}] {rec.display_path} -> {replacement}")
        else:
            errors.append(f"  [{reason}] {rec.display_path}")

    # Collect duplicates strictly within each project scope
    scoped_duplicates: dict[tuple[str, str], list[str]] = {}
    for scope, guid_map in sorted(scoped_guids.items()):
        for guid, paths in sorted(guid_map.items()):
            if len(paths) > 1:
                scoped_duplicates[(scope, guid)] = sorted(paths)

    if args.fix:
        for (_scope, guid), paths in sorted(scoped_duplicates.items()):
            head_owners = [p for p in paths if get_head_guid(root, p) == guid]
            keeper = head_owners[0] if head_owners else paths[0]
            for p in paths:
                if p == keeper:
                    continue
                replacement = new_unique_guid(all_used_guids)
                write_meta_file(records[p], replacement)
                fixed.append(
                    f"  [FIXED DUPLICATE] {p}: {guid} -> {replacement} (kept in {keeper})"
                )
        scoped_duplicates.clear()

    if fixed:
        print(
            f"Created/modified {len(fixed)} {TARGET_FILENAME} file(s):", file=sys.stderr
        )
        for msg in fixed:
            print(msg, file=sys.stderr)

    if errors or scoped_duplicates:
        print(f"\nERROR: {TARGET_FILENAME} validation failed:\n", file=sys.stderr)
        for err in errors:
            print(err, file=sys.stderr)
        for (scope, guid), paths in sorted(scoped_duplicates.items()):
            scope_label = "repo root" if scope == "." else scope
            print(f"  [DUPLICATE GUID] {guid} in {scope_label}:", file=sys.stderr)
            for p in paths:
                print(f"    - {p}", file=sys.stderr)
        if not args.fix:
            print(
                "\nRun with --fix to create missing files and regenerate colliding/invalid GUIDs.",
                file=sys.stderr,
            )

    return 1 if (errors or scoped_duplicates or fixed) else 0


if __name__ == "__main__":
    raise SystemExit(main())
