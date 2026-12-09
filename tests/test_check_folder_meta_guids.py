from __future__ import annotations

import json
import subprocess
import uuid
from pathlib import Path
from typing import Any

import pytest

from codesys_pre_commit import check_folder_meta_guids as hook

GUID_A = "8679d51b-893c-4ea2-bb7c-f467acc93d67"
GUID_B = "11111111-2222-3333-4444-555555555555"


def write_meta(
    directory: Path,
    payload: dict[str, Any] | str,
    *,
    bom: bool = False,
    crlf: bool = False,
) -> Path:
    """Helper to write a .folder_meta.json file with specific encoding/newlines."""
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / ".folder_meta.json"
    text = payload if isinstance(payload, str) else json.dumps(payload, indent=4) + "\n"
    if crlf:
        text = text.replace("\r\n", "\n").replace("\n", "\r\n")
    encoding = "utf-8-sig" if bom else "utf-8"
    target.write_bytes(text.encode(encoding))
    return target


def read_guid(meta_file: Path) -> str:
    data = json.loads(meta_file.read_bytes().decode("utf-8-sig"))
    return str(uuid.UUID(data["objectGuid"]))


def init_git_repo(root: Path) -> None:
    subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=root,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test User"],
        cwd=root,
        check=True,
        capture_output=True,
    )


def test_unique_guids_within_same_project_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_meta(
        tmp_path / "core.fbslib" / "FolderA", {"objectGuid": GUID_A, "name": "A"}
    )
    write_meta(
        tmp_path / "core.fbslib" / "FolderB", {"objectGuid": GUID_B, "name": "B"}
    )

    rc = hook.main(["--root", str(tmp_path)])

    assert rc == 0
    assert capsys.readouterr().err == ""


def test_duplicate_guid_within_same_project_fails_case_insensitive(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_meta(tmp_path / "core.fbslib" / "Interfaces", {"objectGuid": GUID_A.lower()})
    write_meta(
        tmp_path / "core.fbslib" / "FunctionBlocks" / "Sub",
        {"objectGuid": f"  {GUID_A.upper()}  "},
    )

    rc = hook.main(["--root", str(tmp_path)])

    err = capsys.readouterr().err
    assert rc == 1
    assert "[DUPLICATE GUID]" in err
    assert "core.fbslib" in err
    assert "core.fbslib/Interfaces/.folder_meta.json" in err
    assert "core.fbslib/FunctionBlocks/Sub/.folder_meta.json" in err


def test_identical_guid_across_different_fbslib_and_fbsproj_roots_passes(
    tmp_path: Path,
) -> None:
    write_meta(tmp_path / "core.fbslib" / "Collections", {"objectGuid": GUID_A})
    write_meta(tmp_path / "utils.fbslib" / "Collections", {"objectGuid": GUID_A})
    write_meta(tmp_path / "demo-app.fbsproj" / "Collections", {"objectGuid": GUID_A})

    rc = hook.main(["--root", str(tmp_path)])

    assert rc == 0


def test_custom_project_suffix_scoping(tmp_path: Path) -> None:
    write_meta(tmp_path / "pkgA.customroot" / "Sub", {"objectGuid": GUID_A})
    write_meta(tmp_path / "pkgB.customroot" / "Sub", {"objectGuid": GUID_A})

    # Without --project-suffix, both fall into '.' repo-root scope and collide
    assert hook.main(["--root", str(tmp_path)]) == 1

    # With --project-suffix, each *.customroot gets its own scope
    assert hook.main(["--root", str(tmp_path), "--project-suffix", "customroot"]) == 0


def test_fix_keeps_head_committed_guid_and_updates_newly_copied_file(
    tmp_path: Path,
) -> None:
    init_git_repo(tmp_path)

    # Note: naming the committed folder 'Z_Original' and copied folder 'A_Copied'
    # proves HEAD ownership wins over alphabetical path ordering.
    original = write_meta(
        tmp_path / "core.fbslib" / "Z_Original",
        {"objectGuid": GUID_A, "extraField": 42},
    )
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "Initial commit"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
    )

    copied = write_meta(
        tmp_path / "core.fbslib" / "A_Copied",
        {"objectGuid": GUID_A, "extraField": 99},
        bom=True,
        crlf=True,
    )
    # Cross-project copy with the same GUID should NOT be touched by --fix
    other_proj = write_meta(
        tmp_path / "app.fbsproj" / "A_Copied",
        {"objectGuid": GUID_A},
    )

    # First run with --fix modifies the colliding file and exits 1 (pre-commit convention)
    rc_fix = hook.main(["--root", str(tmp_path), "--fix"])
    assert rc_fix == 1

    assert read_guid(original) == GUID_A
    assert read_guid(other_proj) == GUID_A

    new_guid = read_guid(copied)
    assert new_guid != GUID_A

    # Verify extra fields, UTF-8 BOM, and CRLF line endings were preserved on rewrite
    raw_copied = copied.read_bytes()
    assert raw_copied.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" in raw_copied
    assert json.loads(raw_copied.decode("utf-8-sig"))["extraField"] == 99

    # Second run is now completely clean
    assert hook.main(["--root", str(tmp_path)]) == 0


def test_missing_and_malformed_guids_detected_and_fixed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing = write_meta(tmp_path / "core.fbslib" / "Missing", {"otherKey": True})
    malformed = write_meta(
        tmp_path / "core.fbslib" / "Malformed", {"objectGuid": "not-a-uuid"}
    )
    non_string = write_meta(
        tmp_path / "core.fbslib" / "NonString", {"objectGuid": 12345}
    )

    assert hook.main(["--root", str(tmp_path)]) == 1
    err = capsys.readouterr().err
    assert "[MISSING GUID]" in err
    assert "[MALFORMED GUID" in err
    assert "[INVALID GUID]" in err

    # --fix repairs all three with distinct valid UUIDs while keeping extra keys
    assert hook.main(["--root", str(tmp_path), "--fix"]) == 1

    fixed_guids = {read_guid(missing), read_guid(malformed), read_guid(non_string)}
    assert len(fixed_guids) == 3
    assert json.loads(missing.read_text(encoding="utf-8"))["otherKey"] is True
    assert hook.main(["--root", str(tmp_path)]) == 0


def test_invalid_json_fails_even_with_fix(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_meta(tmp_path / "core.fbslib" / "Broken", "{ bad json ")

    rc = hook.main(["--root", str(tmp_path), "--fix"])

    assert rc == 1
    assert "[INVALID JSON]" in capsys.readouterr().err


def test_gitignored_files_are_skipped(tmp_path: Path) -> None:
    init_git_repo(tmp_path)
    (tmp_path / ".gitignore").write_text("build/\n", encoding="utf-8")

    write_meta(tmp_path / "core.fbslib" / "Src", {"objectGuid": GUID_A})
    # Duplicate inside gitignored build/ directory must not trigger a collision
    write_meta(tmp_path / "build" / "core.fbslib" / "Src", {"objectGuid": GUID_A})

    assert hook.main(["--root", str(tmp_path)]) == 0


def test_empty_file_detected_and_fixed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    zero_byte = write_meta(tmp_path / "core.fbslib" / "ZeroByte", "")
    whitespace_bom = write_meta(
        tmp_path / "core.fbslib" / "WhitespaceBom",
        "   \n\t  ",
        bom=True,
        crlf=True,
    )

    # Without --fix, empty files fail validation with [EMPTY FILE]
    assert hook.main(["--root", str(tmp_path)]) == 1
    err = capsys.readouterr().err
    assert "[EMPTY FILE] core.fbslib/ZeroByte/.folder_meta.json" in err
    assert "[EMPTY FILE] core.fbslib/WhitespaceBom/.folder_meta.json" in err

    # With --fix, both are populated with valid, distinct objectGuid JSON objects
    assert hook.main(["--root", str(tmp_path), "--fix"]) == 1
    fix_err = capsys.readouterr().err
    assert "[FIXED EMPTY FILE]" in fix_err

    guid_1 = read_guid(zero_byte)
    guid_2 = read_guid(whitespace_bom)
    assert guid_1 != guid_2
    assert json.loads(zero_byte.read_text(encoding="utf-8")) == {"objectGuid": guid_1}

    # BOM and CRLF on the whitespace-only file are preserved
    raw_ws = whitespace_bom.read_bytes()
    assert raw_ws.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" in raw_ws

    # Follow-up check passes cleanly
    assert hook.main(["--root", str(tmp_path)]) == 0
