# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0; you may not use this file
# except in compliance with the License. A copy ships in LICENSE, or see
# http://www.apache.org/licenses/LICENSE-2.0. Provided "as is", without warranty.

"""The data-folder move's failure and recovery paths, one at a time."""

from __future__ import annotations

import errno
import hashlib
import json
import os
from pathlib import Path

import pytest

from moneytor.persistence import storage as st
from moneytor.persistence.storage import (
    POINTER_NAME,
    AppStorage,
    DataDirectoryUnavailable,
    StorageError,
)

_BODY = b'{"version": 5, "people": []}'


def _item(rel: str, body: bytes = _BODY) -> st._FileRecord:
    return {
        "rel": rel,
        "sha256": hashlib.sha256(body).hexdigest(),
        "size": len(body),
        "created": False,
    }


def _journal(source: Path, dest: Path, backup: Path, *items: st._FileRecord) -> st._Journal:
    return {
        "version": 1,
        "source": str(source),
        "dest": str(dest),
        "backup": str(backup),
        "phase": "copying",
        "files": list(items),
        "copied": [],
    }


def _dirs(tmp_path: Path) -> tuple[Path, Path, Path]:
    source, dest, backup = tmp_path / "src", tmp_path / "dst", tmp_path / "bak"
    for path in (source, dest, backup):
        path.mkdir()
    return source, dest, backup


def _moved(tmp_path: Path) -> tuple[AppStorage, Path]:
    local = tmp_path / "local"
    local.mkdir()
    (local / "snapshot.json").write_bytes(_BODY)
    storage = AppStorage(local)
    dest = tmp_path / "sync"
    storage.set_data_directory(dest)
    return storage, dest


# --------------------------------------------------------------------------- #
# The folder as a whole
# --------------------------------------------------------------------------- #


def test_an_unwritable_folder_is_unavailable(tmp_path: Path) -> None:
    storage, dest = _moved(tmp_path)
    dest.chmod(0o500)
    try:
        with pytest.raises(DataDirectoryUnavailable, match="cannot be written"):
            storage.ensure_available()
    finally:
        dest.chmod(0o700)


def test_reports_must_be_a_folder(tmp_path: Path) -> None:
    storage = AppStorage(tmp_path / "local")
    storage.local_root.mkdir()
    (storage.local_root / "reports").write_text("not a folder")
    with pytest.raises(StorageError, match="is not a folder"):
        storage.default_report_path()


def test_report_path_reuses_an_existing_reports_folder(tmp_path: Path) -> None:
    storage = AppStorage(tmp_path / "local")
    storage.local_root.mkdir()
    first = storage.default_report_path()
    assert storage.default_report_path() == first


def test_choosing_the_missing_folder_again_is_refused(tmp_path: Path) -> None:
    storage, dest = _moved(tmp_path)
    for child in dest.iterdir():
        child.unlink()
    dest.rmdir()
    with pytest.raises(DataDirectoryUnavailable):
        storage.set_data_directory(dest)


def test_a_relative_pointer_resolves_against_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    local = tmp_path / "local"
    local.mkdir()
    (local / POINTER_NAME).write_text(json.dumps({"data_directory": "sync"}))
    assert AppStorage(local).external == (tmp_path / "sync").resolve()


def test_a_relative_destination_resolves_against_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    local = tmp_path / "local"
    local.mkdir()
    storage = AppStorage(local)
    storage.set_data_directory(Path("sync"))
    assert storage.external == (tmp_path / "sync").resolve()


def test_a_file_is_not_a_destination(tmp_path: Path) -> None:
    local = tmp_path / "local"
    local.mkdir()
    target = tmp_path / "file"
    target.write_text("x")
    with pytest.raises(StorageError, match="is not a folder"):
        AppStorage(local).set_data_directory(target)


@pytest.mark.parametrize(
    "value",
    ["[1]", "not json", '{"data_directory": 3}', '{"data_directory": "  "}', "{}"],
)
def test_an_unusable_pointer_means_the_local_cache(tmp_path: Path, value: str) -> None:
    local = tmp_path / "local"
    local.mkdir()
    (local / POINTER_NAME).write_text(value)
    assert AppStorage(local).external is None


# --------------------------------------------------------------------------- #
# Resuming and committing a move
# --------------------------------------------------------------------------- #


def _open_journal(tmp_path: Path, journal: st._Journal) -> Path:
    local = tmp_path / "local"
    local.mkdir(exist_ok=True)
    (local / "storage-move.json").write_text(json.dumps(journal))
    return local


def test_resume_that_finds_a_changed_file_gives_up_and_unstages(tmp_path: Path) -> None:
    source, dest, backup = _dirs(tmp_path)
    (source / "snapshot.json").write_bytes(b"changed since the move began")
    local = _open_journal(tmp_path, _journal(source, dest, backup, _item("snapshot.json")))
    storage = AppStorage(local)
    assert storage.startup_warning is not None
    assert "changed during the move" in storage.startup_warning
    assert not (local / "storage-move.json").exists()
    assert not (dest / "snapshot.json").exists()


def test_resume_paused_by_the_disk_keeps_the_journal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, dest, backup = _dirs(tmp_path)
    (source / "snapshot.json").write_bytes(_BODY)
    local = _open_journal(tmp_path, _journal(source, dest, backup, _item("snapshot.json")))

    def full_disk(*_args: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(st, "_copy_phase", full_disk)
    storage = AppStorage(local)
    assert storage.startup_warning is not None
    assert "stopped before it finished" in storage.startup_warning
    assert (local / "storage-move.json").exists()


def test_a_move_paused_by_the_disk_says_it_can_continue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local = tmp_path / "local"
    local.mkdir()
    (local / "snapshot.json").write_bytes(_BODY)
    storage = AppStorage(local)

    def full_disk(*_args: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(st, "_copy_phase", full_disk)
    with pytest.raises(StorageError, match="stopped before it finished"):
        storage.set_data_directory(tmp_path / "sync")
    assert (local / "snapshot.json").read_bytes() == _BODY


def test_originals_that_cannot_be_removed_are_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    local = tmp_path / "local"
    local.mkdir()
    (local / "snapshot.json").write_bytes(_BODY)
    storage = AppStorage(local)

    def locked(*_args: object) -> tuple[str, ...]:
        raise OSError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(st, "_remove_sources", locked)
    with pytest.raises(StorageError, match="originals could not all be removed"):
        storage.set_data_directory(tmp_path / "sync")
    assert storage.external == (tmp_path / "sync").resolve()  # the copies are in use


# --------------------------------------------------------------------------- #
# Collecting and checking files
# --------------------------------------------------------------------------- #


def test_collect_refuses_a_file_root_and_a_file_reports(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.write_text("x")
    with pytest.raises(StorageError, match="is not a folder"):
        st._collect(root)
    root.unlink()
    root.mkdir()
    (root / "reports").write_text("x")
    with pytest.raises(StorageError, match="reports is not a folder"):
        st._collect(root)


def test_collect_skips_subfolders_and_hidden_report_files(tmp_path: Path) -> None:
    reports = tmp_path / "reports"
    (reports / "2025").mkdir(parents=True)
    (reports / "2025" / "a.pdf").write_bytes(b"%PDF")
    (reports / ".partial").write_bytes(b"x")
    assert [item["rel"] for item in st._collect(tmp_path)] == ["reports/2025/a.pdf"]


def test_a_hard_link_to_the_same_file_is_not_a_conflict(tmp_path: Path) -> None:
    source, dest, _ = _dirs(tmp_path)
    (source / "snapshot.json").write_bytes(_BODY)
    os.link(source / "snapshot.json", dest / "snapshot.json")
    st._reject_conflicts([_item("snapshot.json")], source, dest)  # no error


def test_a_missing_file_never_matches(tmp_path: Path) -> None:
    assert not st._matches(tmp_path / "missing", _item("missing"))
    assert not st._same_file(tmp_path / "a", tmp_path / "b")


def test_a_backup_that_does_not_match_is_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "src"
    source.mkdir()
    (source / "snapshot.json").write_bytes(_BODY)
    local = tmp_path / "local"
    local.mkdir()
    monkeypatch.setattr(st, "_matches", lambda *_args: False)
    with pytest.raises(StorageError, match=r"backup of snapshot\.json did not match"):
        st._backup([_item("snapshot.json")], source, local)
    assert list((local / "backups").iterdir()) == []


# --------------------------------------------------------------------------- #
# The copy phase
# --------------------------------------------------------------------------- #


def test_copy_refuses_a_link_in_the_destination(tmp_path: Path) -> None:
    source, dest, backup = _dirs(tmp_path)
    (source / "snapshot.json").write_bytes(_BODY)
    (dest / "snapshot.json").symlink_to(source / "snapshot.json")
    journal = _journal(source, dest, backup, _item("snapshot.json"))
    with pytest.raises(StorageError, match="is a link"):
        st._copy_phase(journal, tmp_path / "journal.json")


def test_copy_refuses_a_different_file_in_the_destination(tmp_path: Path) -> None:
    source, dest, backup = _dirs(tmp_path)
    (source / "snapshot.json").write_bytes(_BODY)
    (dest / "snapshot.json").write_bytes(b"someone else's")
    journal = _journal(source, dest, backup, _item("snapshot.json"))
    with pytest.raises(StorageError, match="different copy"):
        st._copy_phase(journal, tmp_path / "journal.json")


def test_copy_that_does_not_verify_is_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, dest, backup = _dirs(tmp_path)
    (source / "snapshot.json").write_bytes(_BODY)
    journal = _journal(source, dest, backup, _item("snapshot.json"))
    real = st._matches

    def only_sources(path: Path, item: st._FileRecord) -> bool:
        return path.parent == source and real(path, item)

    monkeypatch.setattr(st, "_matches", only_sources)
    with pytest.raises(StorageError, match="changed while it was being copied"):
        st._copy_phase(journal, tmp_path / "journal.json")
    assert not (dest / "snapshot.json").exists()


def test_a_copy_recorded_as_done_must_still_be_there(tmp_path: Path) -> None:
    source, dest, backup = _dirs(tmp_path)
    journal = _journal(source, dest, backup, _item("snapshot.json"))
    journal["copied"] = ["snapshot.json"]
    with pytest.raises(StorageError, match="is incomplete"):
        st._copy_phase(journal, tmp_path / "journal.json")


def test_a_vanished_original_is_copied_from_the_backup(tmp_path: Path) -> None:
    source, dest, backup = _dirs(tmp_path)
    (backup / "snapshot.json").write_bytes(_BODY)
    journal = _journal(source, dest, backup, _item("snapshot.json"))
    st._copy_phase(journal, tmp_path / "journal.json")
    assert (dest / "snapshot.json").read_bytes() == _BODY


def test_no_intact_copy_anywhere_stops_the_move(tmp_path: Path) -> None:
    source, dest, backup = _dirs(tmp_path)
    journal = _journal(source, dest, backup, _item("snapshot.json"))
    with pytest.raises(StorageError, match="Cannot find an intact copy"):
        st._copy_phase(journal, tmp_path / "journal.json")


def test_an_original_edited_after_its_copy_stops_the_move(tmp_path: Path) -> None:
    source, dest, backup = _dirs(tmp_path)
    (source / "snapshot.json").write_bytes(b"edited")
    journal = _journal(source, dest, backup, _item("snapshot.json"))
    with pytest.raises(StorageError, match="changed during the move"):
        st._sources_still_match(journal, source)


def test_unstage_removes_only_the_copies_it_created(tmp_path: Path) -> None:
    source, dest, backup = _dirs(tmp_path)
    (dest / "made.json").write_bytes(_BODY)
    (dest / "kept.json").write_bytes(_BODY)
    made = {**_item("made.json"), "created": True}
    journal = _journal(source, dest, backup, made, _item("kept.json"))
    st._unstage(journal)
    assert not (dest / "made.json").exists()
    assert (dest / "kept.json").exists()


# --------------------------------------------------------------------------- #
# Removing the originals
# --------------------------------------------------------------------------- #


def test_remove_sources_skips_missing_and_shared_files_and_parks_edits(tmp_path: Path) -> None:
    source, dest, backup = _dirs(tmp_path)
    (dest / "gone.json").write_bytes(_BODY)  # original already removed
    (source / "linked.json").write_bytes(_BODY)
    os.link(source / "linked.json", dest / "linked.json")  # the same file
    (source / "edited.json").write_bytes(b"edited after the copy")
    (dest / "edited.json").write_bytes(_BODY)
    journal = _journal(
        source, dest, backup, _item("gone.json"), _item("linked.json"), _item("edited.json")
    )

    warnings = st._remove_sources(journal, source, dest, backup)

    assert (source / "linked.json").exists()
    assert not (source / "edited.json").exists()
    assert (backup / "diverged-edited.json").read_bytes() == b"edited after the copy"
    assert warnings == (
        f"Kept a differing copy of edited.json at {backup / 'diverged-edited.json'}.",
    )


def test_park_never_overwrites_an_earlier_parked_copy(tmp_path: Path) -> None:
    backup = tmp_path / "bak"
    backup.mkdir()
    (backup / "diverged-a.json").write_bytes(b"first")
    origin = tmp_path / "a.json"
    origin.write_bytes(b"second")
    parked = st._park(origin, backup, "a.json")
    assert parked != backup / "diverged-a.json"
    assert parked.read_bytes() == b"second"
    assert (backup / "diverged-a.json").read_bytes() == b"first"


def test_park_copies_across_disks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    backup = tmp_path / "bak"
    origin = tmp_path / "a.json"
    origin.write_bytes(b"data")

    def cross_device(*_args: object) -> None:
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    monkeypatch.setattr(st.os, "replace", cross_device)
    monkeypatch.setattr(
        st, "_copy_verified", lambda src, dst, _label: dst.write_bytes(src.read_bytes())
    )
    parked = st._park(origin, backup, "a.json")
    assert parked.read_bytes() == b"data"
    assert not origin.exists()


def test_park_reraises_other_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    origin = tmp_path / "a.json"
    origin.write_bytes(b"data")

    def denied(*_args: object) -> None:
        raise OSError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(st.os, "replace", denied)
    with pytest.raises(OSError, match="Permission denied"):
        st._park(origin, tmp_path / "bak", "a.json")


# --------------------------------------------------------------------------- #
# Copying one file
# --------------------------------------------------------------------------- #


def test_a_busy_file_is_retried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    def busy_once(*_args: object) -> None:
        calls.append(1)
        if len(calls) == 1:
            raise OSError(errno.EBUSY, "Device or resource busy")

    monkeypatch.setattr(st, "_copy_once", busy_once)
    monkeypatch.setattr(st.time, "sleep", lambda _s: None)
    st._copy_verified(tmp_path / "a", tmp_path / "b", "a")
    assert len(calls) == 2


def test_a_file_that_stays_busy_gives_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def always_busy(*_args: object) -> None:
        raise OSError(errno.EBUSY, "Device or resource busy")

    monkeypatch.setattr(st, "_copy_once", always_busy)
    monkeypatch.setattr(st.time, "sleep", lambda _s: None)
    with pytest.raises(OSError, match="busy"):
        st._copy_verified(tmp_path / "a", tmp_path / "b", "a")


def test_a_leftover_partial_is_replaced(tmp_path: Path) -> None:
    src, dst = tmp_path / "a", tmp_path / "b"
    src.write_bytes(_BODY)
    (tmp_path / ".b.partial").write_bytes(b"torn")
    st._copy_once(src, dst, "a")
    assert dst.read_bytes() == _BODY
    assert not (tmp_path / ".b.partial").exists()


def test_a_failed_write_leaves_no_partial(tmp_path: Path) -> None:
    with pytest.raises(OSError):
        st._copy_once(tmp_path / "missing", tmp_path / "b", "missing")
    assert not (tmp_path / ".b.partial").exists()


def test_a_source_that_changes_mid_copy_is_not_placed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src, dst = tmp_path / "a", tmp_path / "b"
    src.write_bytes(_BODY)
    monkeypatch.setattr(st, "_hash_file", lambda _path: "different")
    with pytest.raises(StorageError, match="changed while it was being copied"):
        st._copy_once(src, dst, "a")
    assert not dst.exists()
    assert not (tmp_path / ".b.partial").exists()


def test_a_busy_removal_is_retried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    def busy_once() -> None:
        calls.append(1)
        if len(calls) == 1:
            raise OSError(errno.EAGAIN, "Resource temporarily unavailable")

    monkeypatch.setattr(st.time, "sleep", lambda _s: None)
    st._retry(busy_once, "remove a")
    assert len(calls) == 2


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #


def test_mkdir_stops_at_a_limit_outside_the_tree(tmp_path: Path) -> None:
    leaf = tmp_path / "a" / "b"
    st._mkdir_down_to(leaf, tmp_path / "elsewhere")
    assert leaf.is_dir()


def test_existing_ancestor_of_a_missing_path_under_root() -> None:
    assert st._existing_ancestor(Path("/definitely/not/here")) == Path("/")


def test_remove_tree_refuses_a_folder_outside_the_backups(tmp_path: Path) -> None:
    with pytest.raises(StorageError, match="outside the backup directory"):
        st._remove_tree(tmp_path / "x", tmp_path / "backups")


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ([], "not an object"),
        ({"phase": "done", "files": []}, "missing its phase"),
        ({"phase": "copying", "files": [], "copied": [1]}, "file list is invalid"),
        ({"phase": "copying", "files": [], "copied": [], "source": 1}, "paths are invalid"),
    ],
)
def test_a_malformed_journal_is_rejected(data: object, message: str) -> None:
    with pytest.raises(StorageError, match=message):
        st._validate_journal(data)


@pytest.mark.parametrize(
    ("item", "message"),
    [
        ("x", "entry is invalid"),
        ({"rel": 1, "sha256": "x", "size": 1}, "entry is invalid"),
        ({"rel": "../escape", "sha256": "x", "size": 1}, "unsafe path"),
        ({"rel": "/abs", "sha256": "x", "size": 1}, "unsafe path"),
    ],
)
def test_a_malformed_journal_entry_is_rejected(item: object, message: str) -> None:
    with pytest.raises(StorageError, match=message):
        st._validate_record(item)


def test_a_journal_entry_without_created_defaults_to_false() -> None:
    record = st._validate_record({"rel": "a", "sha256": "x", "size": 1, "created": "yes"})
    assert record["created"] is False
