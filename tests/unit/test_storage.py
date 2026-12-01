# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0; you may not use this file
# except in compliance with the License. A copy ships in LICENSE, or see
# http://www.apache.org/licenses/LICENSE-2.0. Provided "as is", without warranty.

"""Moving the data folder without losing or tearing a file."""

from __future__ import annotations

import errno
import json
import os
import stat
from pathlib import Path

import pytest

from moneytor.persistence.snapshot_cache import SnapshotCache
from moneytor.persistence.storage import (
    POINTER_NAME,
    AppStorage,
    DataDirectoryUnavailable,
    StorageError,
)
from moneytor.persistence.storage import (
    _copy_verified as real_copy_verified,
)
from moneytor.persistence.storage import (
    _free_bytes as real_free_bytes,
)

_FILES = {
    "snapshot.json": b'{"version": 5, "people": []}',
    "tokens.json": b'{"questrade": {"a": "token"}}',
    "sectors.json": b'{"CVE": "Energy"}',
}


def _storage(tmp_path: Path) -> tuple[AppStorage, Path]:
    local = tmp_path / "local"
    local.mkdir()
    for name, content in _FILES.items():
        path = local / name
        path.write_bytes(content)
        path.chmod(0o600)
    (local / "reports").mkdir()
    report = local / "reports" / "2026.pdf"
    report.write_bytes(b"%PDF-1.4")
    report.chmod(0o644)
    return AppStorage(local), local


def test_default_is_the_local_cache(tmp_path: Path) -> None:
    storage = AppStorage(tmp_path / "local")
    assert storage.external is None
    assert storage.data_root == tmp_path / "local"
    assert storage.snapshot_path == tmp_path / "local" / "snapshot.json"


def test_move_copies_checks_and_then_removes_originals(tmp_path: Path) -> None:
    storage, local = _storage(tmp_path)
    parent = tmp_path / "sync"
    parent.mkdir(mode=0o755)
    parent.chmod(0o755)
    dest = parent / "MoneyTor"
    cache = SnapshotCache(storage.snapshot_path)
    seen: list[Path] = []
    storage.add_listener(lambda: seen.append(storage.snapshot_path))

    result = storage.set_data_directory(dest)

    assert storage.external == dest.resolve()
    assert result.moved == (
        "snapshot.json",
        "tokens.json",
        "sectors.json",
        "reports/2026.pdf",
    )
    assert result.backup_directory is not None
    assert stat.S_IMODE(parent.stat().st_mode) == 0o755
    assert stat.S_IMODE(dest.stat().st_mode) == 0o700
    for name, content in _FILES.items():
        copied = dest / name
        assert copied.read_bytes() == content
        assert stat.S_IMODE(copied.stat().st_mode) == 0o600
        assert not (local / name).exists()
        assert (result.backup_directory / name).read_bytes() == content
    assert (dest / "reports" / "2026.pdf").read_bytes() == b"%PDF-1.4"
    assert not (local / "reports" / "2026.pdf").exists()
    manifest = json.loads((result.backup_directory / "MANIFEST.json").read_text(encoding="utf-8"))
    assert {item["rel"] for item in manifest["files"]} == set(result.moved)
    pointer = json.loads((local / POINTER_NAME).read_text(encoding="utf-8"))
    assert pointer["data_directory"] == str(dest.resolve())
    assert (dest / "moneytor.json").is_file()
    assert seen == [dest / "snapshot.json"]
    cache.repoint(storage.snapshot_path)
    assert cache._path == dest / "snapshot.json"


def _cloud(tmp_path: Path) -> Path:
    """A sync parent that already exists; MoneyTor may create the leaf only."""
    parent = tmp_path / "sync"
    parent.mkdir()
    return parent / "MoneyTor"


def test_same_folder_is_a_no_op(tmp_path: Path) -> None:
    storage, local = _storage(tmp_path)
    dest = _cloud(tmp_path)
    storage.set_data_directory(dest)
    backup_count = len(list((local / "backups").iterdir()))

    again = storage.set_data_directory(dest)

    assert again.moved == ()
    assert again.backup_directory is None
    assert len(list((local / "backups").iterdir())) == backup_count
    assert (dest / "snapshot.json").is_file()


def test_move_back_to_the_local_cache(tmp_path: Path) -> None:
    storage, local = _storage(tmp_path)
    dest = _cloud(tmp_path)
    storage.set_data_directory(dest)

    result = storage.set_data_directory(None)

    assert result.data_directory is None
    assert storage.external is None
    assert (local / "snapshot.json").read_bytes() == _FILES["snapshot.json"]
    assert not (dest / "snapshot.json").exists()
    assert not (dest / "moneytor.json").exists()


def test_identical_destination_file_is_kept_and_not_rewritten(tmp_path: Path) -> None:
    storage, local = _storage(tmp_path)
    dest = tmp_path / "sync" / "MoneyTor"
    dest.mkdir(parents=True)
    existing = dest / "sectors.json"
    existing.write_bytes(_FILES["sectors.json"])
    inode = existing.stat().st_ino

    storage.set_data_directory(dest)

    assert (dest / "sectors.json").stat().st_ino == inode
    assert not (local / "sectors.json").exists()


def test_different_destination_file_blocks_the_move(tmp_path: Path) -> None:
    storage, local = _storage(tmp_path)
    dest = tmp_path / "sync" / "MoneyTor"
    dest.mkdir(parents=True)
    dest.chmod(0o755)
    (dest / "snapshot.json").write_bytes(b'{"version": 1}')

    with pytest.raises(StorageError, match="different copies"):
        storage.set_data_directory(dest)

    assert (local / "snapshot.json").read_bytes() == _FILES["snapshot.json"]
    assert storage.external is None
    assert not (local / POINTER_NAME).exists()
    assert stat.S_IMODE(dest.stat().st_mode) == 0o755


def test_failure_during_copy_keeps_originals_and_resumes(tmp_path: Path, monkeypatch) -> None:
    storage, local = _storage(tmp_path)
    dest = _cloud(tmp_path)
    calls = {"n": 0}

    def flaky(src: Path, dst: Path, label: str) -> None:
        if dest in dst.resolve().parents or dst.resolve() == dest:
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError(errno.ENOSPC, "No space left on device")
        real_copy_verified(src, dst, label)

    monkeypatch.setattr("moneytor.persistence.storage._copy_verified", flaky)
    with pytest.raises(StorageError, match="originals are still in place"):
        storage.set_data_directory(dest)

    assert (local / "snapshot.json").read_bytes() == _FILES["snapshot.json"]
    assert (local / "tokens.json").read_bytes() == _FILES["tokens.json"]
    assert storage.external is None
    assert (local / "storage-move.json").is_file()

    monkeypatch.setattr("moneytor.persistence.storage._copy_verified", real_copy_verified)
    resumed = AppStorage(local)

    assert resumed.external == dest.resolve()
    assert (dest / "snapshot.json").read_bytes() == _FILES["snapshot.json"]
    assert (dest / "tokens.json").read_bytes() == _FILES["tokens.json"]
    assert (dest / "reports" / "2026.pdf").read_bytes() == b"%PDF-1.4"
    assert not (local / "snapshot.json").exists()
    assert not (local / "storage-move.json").exists()
    assert resumed.startup_warning is None


def test_a_file_that_changes_during_the_move_is_not_switched(tmp_path: Path, monkeypatch) -> None:
    from moneytor.persistence import storage as storage_mod

    storage, local = _storage(tmp_path)
    dest = _cloud(tmp_path)
    original = (local / "snapshot.json").read_bytes()
    write_journal = storage_mod._write_journal

    def mutate(path: Path, journal: dict) -> None:
        write_journal(path, journal)  # type: ignore[arg-type]
        if journal.get("phase") == "copying":
            (local / "snapshot.json").write_bytes(b'{"version": 5, "changed": true}')

    monkeypatch.setattr(storage_mod, "_write_journal", mutate)
    with pytest.raises(StorageError, match="changed"):
        storage.set_data_directory(dest)

    assert (local / "snapshot.json").read_bytes() != original
    assert not (dest / "snapshot.json").exists()
    assert storage.external is None
    assert not (local / "storage-move.json").exists()
    backups = list((local / "backups").iterdir())
    assert len(backups) == 1
    assert (backups[0] / "snapshot.json").read_bytes() == original


def test_not_enough_disk_space_moves_nothing(tmp_path: Path, monkeypatch) -> None:
    storage, local = _storage(tmp_path)
    dest = tmp_path / "sync" / "MoneyTor"
    monkeypatch.setattr("moneytor.persistence.storage._free_bytes", lambda _path: 0)

    with pytest.raises(StorageError, match="free disk space"):
        storage.set_data_directory(dest)

    assert (local / "snapshot.json").is_file()
    assert not dest.exists()
    assert storage.external is None
    monkeypatch.setattr("moneytor.persistence.storage._free_bytes", real_free_bytes)


def test_home_and_project_folder_are_refused(tmp_path: Path) -> None:
    storage, _local = _storage(tmp_path)
    home = Path.home()
    home_mode = stat.S_IMODE(home.stat().st_mode)
    try:
        with pytest.raises(StorageError, match="dedicated"):
            storage.set_data_directory(home)
        assert stat.S_IMODE(home.stat().st_mode) == home_mode
    finally:
        if stat.S_IMODE(home.stat().st_mode) != home_mode:
            home.chmod(home_mode)

    with pytest.raises(StorageError, match="contains"):
        storage.set_data_directory(tmp_path)
    with pytest.raises(StorageError, match="inside"):
        storage.set_data_directory(tmp_path / "local" / "nested")


def test_missing_parent_is_not_created(tmp_path: Path) -> None:
    storage, local = _storage(tmp_path)
    dest = tmp_path / "unmounted" / "MoneyTor"

    with pytest.raises(StorageError, match="not available"):
        storage.set_data_directory(dest)

    assert not (tmp_path / "unmounted").exists()
    assert (local / "snapshot.json").is_file()


def test_refuses_a_symlink_and_a_file(tmp_path: Path) -> None:
    storage, local = _storage(tmp_path)
    link = tmp_path / "link"
    link.symlink_to(tmp_path)
    with pytest.raises(StorageError, match="link"):
        storage.set_data_directory(link)

    blocked = local / "snapshot.json"
    blocked.rename(local / "snapshot.json.real")
    blocked.symlink_to(local / "snapshot.json.real")
    with pytest.raises(StorageError, match="not a regular file"):
        storage.set_data_directory(tmp_path / "elsewhere")
    assert blocked.is_symlink()


def test_missing_folder_is_not_recreated_or_replaced(tmp_path: Path) -> None:
    storage, local = _storage(tmp_path)
    dest = _cloud(tmp_path)
    storage.set_data_directory(dest)
    os.rename(dest, tmp_path / "sync" / "unmounted")

    reopened = AppStorage(local)
    with pytest.raises(DataDirectoryUnavailable, match="not available"):
        reopened.ensure_available()
    with pytest.raises(DataDirectoryUnavailable, match="not available"):
        reopened.set_data_directory(tmp_path / "other")

    other = tmp_path / "other"
    assert not other.exists()
    assert not dest.exists()
    assert reopened.external == dest.resolve()

    result = reopened.set_data_directory(other, abandon_missing=True)
    assert result.data_directory == other.resolve()
    assert "left behind" in result.warnings[0]
    assert other.is_dir()
    assert not dest.exists()


def test_corrupt_journal_is_quarantined(tmp_path: Path) -> None:
    local = tmp_path / "local"
    local.mkdir()
    (local / "storage-move.json").write_text("{", encoding="utf-8")

    storage = AppStorage(local)

    assert storage.startup_warning is not None
    assert "unfinished move" in storage.startup_warning
    assert not (local / "storage-move.json").exists()
    assert (local / "storage-move.json.broken").is_file()


def test_empty_move_still_points_new_files_at_the_folder(tmp_path: Path) -> None:
    local = tmp_path / "local"
    storage = AppStorage(local)
    dest = _cloud(tmp_path)

    result = storage.set_data_directory(dest)

    assert result.moved == ()
    assert result.backup_directory is None
    assert storage.external == dest.resolve()
    assert storage.default_report_path() == dest / "reports" / "moneytor-report.pdf"
    assert (dest / "reports").is_dir()
