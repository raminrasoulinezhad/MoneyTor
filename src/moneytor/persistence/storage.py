# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0; you may not use this file
# except in compliance with the License. A copy ships in LICENSE, or see
# http://www.apache.org/licenses/LICENSE-2.0. Provided "as is", without warranty.

"""Where MoneyTor keeps the files it must not lose.

The default is the private ``.cache`` directory next to the working directory.
Settings can point that at any other folder — a MEGA, Google Drive, or other
sync folder is just a folder — and this module moves the files there.

The move is built so a crash, a full disk, or a sync client locking a file
cannot leave the app reading a torn copy:

* A checksummed backup is written under ``.cache/backups`` before the
  destination is touched.
* Each file is written to a hidden partial name, flushed, checksummed, and
  only then renamed into place. The original stays until every copy matches.
* A small journal in ``.cache`` records progress. The next launch finishes an
  interrupted move. The pointer file that selects the folder is updated only
  after every copy has been checked, and it stays in ``.cache`` so the app can
  still find the folder after a restart.
* If the chosen folder is missing later (a sync root that is not mounted),
  MoneyTor refuses to recreate it or to start a second copy of the data.
"""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import shutil
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TypedDict

from ._private_file import write_private

_LOG = logging.getLogger(__name__)

# Files that are MoneyTor's to relocate. Anything else in the folder (the
# pointer, the journal, backups, editor debris) stays where it is.
MANAGED_FILES: tuple[str, ...] = (
    "snapshot.json",
    "tokens.json",
    "preferences.json",
    "sectors.json",
    "listings.json",
)
REPORTS_DIR = "reports"
POINTER_NAME = "storage.json"
_JOURNAL_NAME = "storage-move.json"
_MARKER_NAME = "moneytor.json"
_CHUNK = 1024 * 1024
_SPACE_MARGIN = 1024 * 1024
_BUSY = frozenset({errno.EBUSY, errno.EAGAIN, errno.EINTR})

_Listener = Callable[[], None]


class StorageError(Exception):
    """A folder change failed. ``str(exc)`` is safe to show in the UI."""


class DataDirectoryUnavailable(StorageError):
    """The selected folder is missing or not writable. Nothing was relocated."""


class _FileRecord(TypedDict):
    rel: str
    sha256: str
    size: int
    created: bool


class _Journal(TypedDict):
    version: int
    source: str
    dest: str
    backup: str
    phase: str
    files: list[_FileRecord]
    copied: list[str]


@dataclass(frozen=True)
class MoveResult:
    """What a completed folder change did."""

    # None means the private local cache, not an external folder.
    data_directory: Path | None
    moved: tuple[str, ...]
    backup_directory: Path | None
    warnings: tuple[str, ...] = ()


class AppStorage:
    """Resolves the data folder and moves MoneyTor's files into or out of it."""

    def __init__(self, local_root: str | Path = Path(".cache")) -> None:
        self.local_root = Path(local_root)
        self.startup_warning: str | None = None
        self._external: Path | None = None
        self._root = self.local_root
        self._listeners: list[_Listener] = []
        try:
            self.resume_move()
        except StorageError as exc:
            self.startup_warning = str(exc)
            _LOG.warning("Unfinished data-folder move: %s", exc)
        self._load_pointer()

    def add_listener(self, callback: _Listener) -> None:
        """Call ``callback`` after the active folder changes."""
        self._listeners.append(callback)

    @property
    def external(self) -> Path | None:
        """The chosen folder, or None when data stays in the local cache."""
        return self._external

    @property
    def data_root(self) -> Path:
        """Directory that currently holds snapshots, tokens, and reports."""
        return self._root

    @property
    def snapshot_path(self) -> Path:
        return self._root / "snapshot.json"

    @property
    def token_path(self) -> Path:
        return self._root / "tokens.json"

    @property
    def preferences_path(self) -> Path:
        return self._root / "preferences.json"

    @property
    def sectors_path(self) -> Path:
        return self._root / "sectors.json"

    @property
    def listings_path(self) -> Path:
        return self._root / "listings.json"

    def relocatable_files(self) -> tuple[str, ...]:
        """Names, relative to the current folder, that a move would take."""
        root = self.data_root if self.data_root.is_dir() else self.local_root
        return tuple(item["rel"] for item in _collect(root))

    def ensure_available(self) -> None:
        """Raise when the chosen folder cannot be read and written.

        A missing external folder is not created here. Creating it would risk
        writing a second copy of the portfolio into an empty directory while
        the real sync folder is unmounted.
        """
        if self._external is None:
            return
        root = self._root
        if not root.is_dir() or root.is_symlink():
            raise DataDirectoryUnavailable(_missing_folder(root))
        try:
            _probe(root)
        except StorageError as exc:
            raise DataDirectoryUnavailable(str(exc)) from exc

    def default_report_path(self) -> Path:
        """File dialog starting point for a new report inside the data folder."""
        self.ensure_available()
        reports = self.data_root / REPORTS_DIR
        if reports.exists() and (reports.is_symlink() or not reports.is_dir()):
            raise StorageError(f"{reports} is not a folder, so the report was not written there.")
        if not reports.exists():
            reports.mkdir(mode=0o700)
        reports.chmod(0o700)
        return reports / "moneytor-report.pdf"

    def set_data_directory(self, dest: Path | None, *, abandon_missing: bool = False) -> MoveResult:
        """Move managed files to ``dest``, or back to the local cache when None.

        ``abandon_missing`` lets the user pick a new folder when the previous
        one is gone. Without it, a missing folder stops the switch so a
        temporarily unmounted sync root is not replaced by an empty one.
        """
        self.resume_move()
        target = self.local_root.resolve() if dest is None else _resolve_dir(dest)
        if dest is not None:
            _reject_external(target, self.local_root.resolve())
        if _same_dir(target, self.data_root) and self.data_root.is_dir():
            return self._result((), None, ())
        external = self._external
        if external is not None and not external.is_dir() and _same_dir(target, external):
            raise DataDirectoryUnavailable(_missing_folder(external))
        source, abandoned = self._source_root(abandon_missing)
        records = _collect(source)
        if target.exists():
            _reject_conflicts(records, source, target)
        _require_space(records, self.local_root / "backups", target)
        target = self._materialize(dest, target)
        warnings = _abandon_warning(abandoned)
        if not records:
            self._publish(target)
            _write_marker(target, self.local_root.resolve())
            return self._result((), None, warnings)
        backup = _backup(records, source, self.local_root)
        journal = _new_journal(source, target, backup, records)
        _write_journal(self._journal_path, journal)
        try:
            _copy_phase(journal, self._journal_path)
        except StorageError:
            _unstage(journal)
            _discard_journal(self._journal_path)
            raise
        except OSError as exc:
            raise _paused(exc) from exc
        journal["phase"] = "cleaning"
        _write_journal(self._journal_path, journal)
        warnings = self._commit(journal, warnings)
        return self._result(tuple(item["rel"] for item in records), backup, warnings)

    def resume_move(self) -> None:
        """Finish a move that was interrupted, if a journal says one is open."""
        journal = _read_journal(self._journal_path)
        if journal is None:
            return
        _LOG.info(
            "Resuming data-folder move from %s to %s (%s).",
            journal["source"],
            journal["dest"],
            journal["phase"],
        )
        if journal["phase"] == "copying":
            try:
                _copy_phase(journal, self._journal_path)
            except StorageError:
                _unstage(journal)
                _discard_journal(self._journal_path)
                raise
            except OSError as exc:
                raise _paused(exc) from exc
            journal["phase"] = "cleaning"
            _write_journal(self._journal_path, journal)
        if journal["phase"] == "cleaning":
            self._commit(journal, ())

    def _source_root(self, abandon_missing: bool) -> tuple[Path, bool]:
        if self._external is not None and not self.data_root.is_dir():
            if not abandon_missing:
                raise DataDirectoryUnavailable(
                    f"The backup folder {self.data_root} is not available, so the "
                    "folder was not changed. Reconnect it, or confirm you want to "
                    "leave it behind."
                )
            return self.local_root, True
        if self.data_root.is_dir():
            return self.data_root, False
        return self.local_root, False

    def _materialize(self, dest: Path | None, target: Path) -> Path:
        """Create the destination only after it has been accepted as safe."""
        if dest is None:
            _mkdir_down_to(self.local_root, self.local_root)
            return self.local_root.resolve()
        return _prepare_directory(target)

    def _commit(self, journal: _Journal, warnings: tuple[str, ...]) -> tuple[str, ...]:
        dest = Path(journal["dest"])
        source = Path(journal["source"])
        backup = Path(journal["backup"])
        self._publish(dest)
        try:
            extra = _remove_sources(journal, source, dest, backup)
        except OSError as exc:
            reason = exc.strerror or exc.__class__.__name__
            raise StorageError(
                "The copies are in place and MoneyTor is using them, but the "
                f"originals could not all be removed ({reason}). They will be "
                "removed the next time MoneyTor starts."
            ) from exc
        _discard_journal(self._journal_path)
        _write_marker(dest, self.local_root.resolve())
        _remove_marker(source, dest, self.local_root.resolve())
        _LOG.info("Data folder is now %s.", dest)
        return warnings + extra

    def _publish(self, target: Path) -> None:
        external = None if target.resolve() == self.local_root.resolve() else target.resolve()
        payload = {"version": 1, "data_directory": None if external is None else str(external)}
        write_private(self._pointer_path, json.dumps(payload, indent=2) + "\n")
        self._external = external
        self._root = external if external is not None else self.local_root
        for callback in self._listeners:
            callback()

    def _result(
        self,
        moved: tuple[str, ...],
        backup: Path | None,
        warnings: tuple[str, ...],
    ) -> MoveResult:
        return MoveResult(
            data_directory=self._external,
            moved=moved,
            backup_directory=backup,
            warnings=warnings,
        )

    def _load_pointer(self) -> None:
        raw = _pointer_value(self._pointer_path)
        if raw is None:
            self._external = None
            self._root = self.local_root
            return
        directory = Path(raw).expanduser()
        if not directory.is_absolute():
            directory = (Path.cwd() / directory).resolve()
        else:
            directory = directory.resolve(strict=False)
        self._external = directory
        self._root = directory

    @property
    def _pointer_path(self) -> Path:
        return self.local_root / POINTER_NAME

    @property
    def _journal_path(self) -> Path:
        return self.local_root / _JOURNAL_NAME


def _missing_folder(root: Path) -> str:
    return (
        f"The backup folder {root} is not available. MoneyTor did not create a "
        "new one and did not save a second copy of your data. Reconnect that "
        "folder, or choose it again in Settings once you are sure the old copy "
        "is really gone."
    )


def _abandon_warning(abandoned: bool) -> tuple[str, ...]:
    if not abandoned:
        return ()
    return (
        "The previous folder was not available. Files that existed only there were left behind.",
    )


def _paused(exc: OSError) -> StorageError:
    reason = exc.strerror or exc.__class__.__name__
    return StorageError(
        "The move stopped before it finished "
        f"({reason}). The originals are still in place. Opening MoneyTor again, "
        "or choosing the folder again, continues it."
    )


def _reject_external(target: Path, local_root: Path) -> None:
    home = Path.home().resolve()
    if target in {Path("/").resolve(), home}:
        raise StorageError(
            "Choose a folder dedicated to MoneyTor. Your home directory and the "
            "top of the disk are not used, so they are never made private."
        )
    if target == local_root or _strictly_inside(target, local_root):
        raise StorageError(
            "That folder is inside MoneyTor's local data directory. Pick a folder "
            "outside it, such as a synced Apps folder."
        )
    if _strictly_inside(local_root, target):
        raise StorageError(
            "That folder contains MoneyTor's local data directory. Pick a folder "
            "that does not contain this project's .cache directory."
        )


def _resolve_dir(dest: Path) -> Path:
    raw = dest.expanduser()
    if not raw.is_absolute():
        raw = Path.cwd() / raw
    if raw.is_symlink():
        raise StorageError(f"{raw} is a link. Choose the real folder.")
    return raw.resolve(strict=False)


def _same_dir(left: Path, right: Path) -> bool:
    return left.resolve() == right.resolve()


def _prepare_directory(target: Path) -> Path:
    if target.exists() and (not target.is_dir() or target.is_symlink()):
        raise StorageError(f"{target} is not a folder.")
    if not target.exists():
        parent = target.parent
        if not parent.is_dir():
            raise StorageError(
                f"Cannot create {target} because {parent} is not available. "
                "Open the sync folder and try again."
            )
        target.mkdir(mode=0o700)
    target.chmod(0o700)
    _probe(target)
    return target


def _probe(root: Path) -> None:
    probe = root / ".moneytor-write-probe"
    try:
        fd = os.open(probe, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
        os.close(fd)
        os.unlink(probe)
    except OSError as exc:
        with suppress(OSError):
            probe.unlink()
        raise StorageError(
            f"The backup folder {root} cannot be written ({exc.strerror}). "
            "MoneyTor did not save a second copy of your data."
        ) from exc


def _collect(root: Path) -> list[_FileRecord]:
    if not root.exists():
        return []
    if not root.is_dir() or root.is_symlink():
        raise StorageError(f"{root} is not a folder, so nothing was moved.")
    records: list[_FileRecord] = []
    for name in MANAGED_FILES:
        path = root / name
        if path.exists() or path.is_symlink():
            records.append(_record(path.relative_to(root).as_posix(), path))
    reports = root / REPORTS_DIR
    if not reports.exists() and not reports.is_symlink():
        return records
    if not reports.is_dir() or reports.is_symlink():
        raise StorageError(f"{REPORTS_DIR} is not a folder, so nothing was moved.")
    for path in sorted(reports.rglob("*")):
        if path.is_dir() and not path.is_symlink():
            continue
        if path.name.startswith("."):
            continue
        records.append(_record(path.relative_to(root).as_posix(), path))
    return records


def _record(rel: str, path: Path) -> _FileRecord:
    if path.is_symlink() or not path.is_file():
        raise StorageError(f"{rel} is not a regular file, so nothing was moved.")
    return {"rel": rel, "sha256": _hash_file(path), "size": path.stat().st_size, "created": False}


def _reject_conflicts(records: list[_FileRecord], source: Path, dest: Path) -> None:
    problems: list[str] = []
    for item in records:
        target = dest / item["rel"]
        origin = source / item["rel"]
        if not target.exists() and not target.is_symlink():
            continue
        if _same_file(origin, target):
            continue
        if target.is_symlink() or not target.is_file() or not _matches(target, item):
            problems.append(item["rel"])
    if problems:
        joined = ", ".join(problems)
        raise StorageError(
            f"That folder already has different copies of {joined}. Nothing was "
            "moved. Move those copies aside and try again."
        )


def _matches(path: Path, item: _FileRecord) -> bool:
    try:
        info = path.stat()
    except OSError:
        return False
    return info.st_size == item["size"] and _hash_file(path) == item["sha256"]


def _require_space(records: list[_FileRecord], backup_root: Path, dest: Path) -> None:
    total = sum(item["size"] for item in records)
    if total <= 0:
        return
    anchors = (_existing_ancestor(backup_root), _existing_ancestor(dest))
    needs: dict[int, int] = {}
    for anchor in anchors:
        device = anchor.stat().st_dev
        needs[device] = needs.get(device, 0) + total
    seen: set[int] = set()
    for anchor in anchors:
        device = anchor.stat().st_dev
        if device in seen:
            continue
        seen.add(device)
        if _free_bytes(anchor) < needs[device] + _SPACE_MARGIN:
            raise StorageError(
                "There isn't enough free disk space to copy the data and keep a "
                "backup. Nothing was moved."
            )


def _free_bytes(path: Path) -> int:
    """Free bytes on the filesystem that holds ``path``. Tests replace this."""
    return shutil.disk_usage(path).free


def _backup(records: list[_FileRecord], source: Path, local_root: Path) -> Path:
    """Copy ``records`` into a new timestamped folder and return that folder."""
    stamp = _unique_backup_dir(local_root)
    try:
        for item in records:
            target = stamp / item["rel"]
            _mkdir_down_to(target.parent, stamp)
            _copy_verified(source / item["rel"], target, item["rel"])
            if not _matches(target, item):
                raise StorageError(f"The backup of {item['rel']} did not match. Nothing was moved.")
        public = [
            {"rel": item["rel"], "sha256": item["sha256"], "size": item["size"]} for item in records
        ]
        manifest = {"version": 1, "files": public}
        write_private(stamp / "MANIFEST.json", json.dumps(manifest, indent=2) + "\n")
    except Exception:
        _remove_tree(stamp, local_root / "backups")
        raise
    return stamp


def _unique_backup_dir(local_root: Path) -> Path:
    base = local_root / "backups"
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    candidate = base / stamp
    suffix = 0
    while candidate.exists():
        suffix += 1
        candidate = base / f"{stamp}-{suffix}"
    _mkdir_down_to(candidate, local_root)
    return candidate


def _new_journal(source: Path, dest: Path, backup: Path, records: list[_FileRecord]) -> _Journal:
    return {
        "version": 1,
        "source": str(source.resolve()),
        "dest": str(dest.resolve()),
        "backup": str(backup.resolve()),
        "phase": "copying",
        "files": [_blank(item) for item in records],
        "copied": [],
    }


def _blank(item: _FileRecord) -> _FileRecord:
    return {
        "rel": item["rel"],
        "sha256": item["sha256"],
        "size": item["size"],
        "created": False,
    }


def _copy_phase(journal: _Journal, journal_path: Path) -> None:
    source = Path(journal["source"])
    dest = Path(journal["dest"])
    backup = Path(journal["backup"])
    by_rel = {item["rel"]: item for item in journal["files"]}
    for rel, item in by_rel.items():
        if rel in journal["copied"]:
            _require_placed(dest / rel, item)
            continue
        origin = _readable_source(item, source, backup)
        target = dest / rel
        if target.is_symlink():
            raise StorageError(
                f"{rel} in that folder is a link. Nothing further was switched over."
            )
        if target.exists():
            if not (_same_file(origin, target) or _matches(target, item)):
                raise StorageError(
                    f"That folder already has a different copy of {rel}. Nothing "
                    "further was switched over."
                )
            item["created"] = False
        else:
            _mkdir_down_to(target.parent, dest)
            _copy_verified(origin, target, rel)
            if not _matches(target, item):
                _unlink_file(target)
                raise StorageError(
                    f"{rel} changed while it was being copied. The originals were left in place."
                )
            item["created"] = True
        journal["copied"].append(rel)
        _write_journal(journal_path, journal)
    _sources_still_match(journal, source)


def _require_placed(path: Path, item: _FileRecord) -> None:
    if not _matches(path, item):
        raise StorageError(
            f"The copy of {item['rel']} is incomplete. The originals were left in place."
        )


def _readable_source(item: _FileRecord, source: Path, backup: Path) -> Path:
    origin = source / item["rel"]
    if origin.is_file() and not origin.is_symlink():
        if _matches(origin, item):
            return origin
        raise StorageError(
            f"{item['rel']} changed during the move. The originals were left in "
            "place. Choose the folder again to retry."
        )
    backed = backup / item["rel"]
    if backed.is_file() and not backed.is_symlink() and _matches(backed, item):
        return backed
    raise StorageError(f"Cannot find an intact copy of {item['rel']}. Nothing was switched over.")


def _sources_still_match(journal: _Journal, source: Path) -> None:
    for item in journal["files"]:
        origin = source / item["rel"]
        if origin.exists() and not _matches(origin, item):
            raise StorageError(
                f"{item['rel']} changed during the move. The originals were left "
                "in place. Choose the folder again to retry."
            )


def _unstage(journal: _Journal) -> None:
    dest = Path(journal["dest"])
    for item in journal["files"]:
        if not item["created"]:
            continue
        path = dest / item["rel"]
        if path.is_file() and not path.is_symlink() and _matches(path, item):
            _unlink_file(path)


def _remove_sources(journal: _Journal, source: Path, dest: Path, backup: Path) -> tuple[str, ...]:
    warnings: list[str] = []
    for item in journal["files"]:
        origin = source / item["rel"]
        target = dest / item["rel"]
        if not origin.exists() and not origin.is_symlink():
            continue
        if _same_file(origin, target):
            continue
        intact = (
            origin.is_file()
            and not origin.is_symlink()
            and _matches(origin, item)
            and _matches(target, item)
        )
        if intact:
            _unlink_file(origin)
            continue
        parked = _park(origin, backup, item["rel"])
        warnings.append(f"Kept a differing copy of {item['rel']} at {parked}.")
    return tuple(warnings)


def _park(origin: Path, backup: Path, rel: str) -> Path:
    _mkdir_down_to(backup, backup)
    parked = backup / f"diverged-{rel.replace('/', '__')}"
    if parked.exists():
        stamp = datetime.now(UTC).strftime("%H%M%S")
        parked = backup / f"diverged-{stamp}-{rel.replace('/', '__')}"
    try:
        os.replace(origin, parked)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        _copy_verified(origin, parked, rel)
        _unlink_file(origin)
    return parked


def _copy_verified(src: Path, dst: Path, label: str) -> None:
    """Write ``src`` to ``dst`` as a private file, or raise if the bytes differ."""
    delay = 0.05
    for attempt in range(6):
        try:
            _copy_once(src, dst, label)
            return
        except OSError as exc:
            if exc.errno not in _BUSY or attempt == 5:
                raise
            _LOG.info("Retrying copy of %s after %s.", label, exc.strerror)
            time.sleep(delay)
            delay *= 2


def _copy_once(src: Path, dst: Path, label: str) -> None:
    partial = dst.with_name(f".{dst.name}.partial")
    if partial.exists() or partial.is_symlink():
        partial.unlink()
    digest = hashlib.sha256()
    fd = os.open(partial, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "wb") as out, src.open("rb") as inp:
            for chunk in iter(lambda: inp.read(_CHUNK), b""):
                out.write(chunk)
                digest.update(chunk)
            out.flush()
            os.fsync(out.fileno())
    except BaseException:
        with suppress(OSError):
            partial.unlink()
        raise
    written = digest.hexdigest()
    if written != _hash_file(partial) or written != _hash_file(src):
        partial.unlink()
        raise StorageError(
            f"{label} changed while it was being copied. The originals were left in place."
        )
    os.replace(partial, dst)
    os.chmod(dst, 0o600)
    _fsync_dir(dst.parent)


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _same_file(left: Path, right: Path) -> bool:
    try:
        a, b = left.stat(), right.stat()
    except OSError:
        return False
    return a.st_dev == b.st_dev and a.st_ino == b.st_ino


def _unlink_file(path: Path) -> None:
    def _do() -> None:
        path.unlink()

    _retry(_do, f"remove {path.name}")
    _fsync_dir(path.parent)


def _retry(action: Callable[[], None], what: str) -> None:
    delay = 0.05
    for attempt in range(6):
        try:
            action()
            return
        except OSError as exc:
            if exc.errno not in _BUSY or attempt == 5:
                raise
            _LOG.info("Retrying %s after %s.", what, exc.strerror)
            time.sleep(delay)
            delay *= 2


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _mkdir_down_to(leaf: Path, limit: Path) -> None:
    """Create ``leaf`` and make it, and its parents down to ``limit``, private."""
    leaf.mkdir(parents=True, exist_ok=True)
    current = leaf.resolve()
    stop = limit.resolve()
    while True:
        current.chmod(0o700)
        if current == stop:
            return
        if stop not in current.parents:
            return
        current = current.parent


def _existing_ancestor(path: Path) -> Path:
    current = path
    while not current.exists():
        if current == current.parent:
            return current
        current = current.parent
    return current


def _strictly_inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
    except ValueError:
        return False
    return path.resolve() != parent.resolve()


def _write_marker(target: Path, local_root: Path) -> None:
    if target.resolve() == local_root:
        return
    payload = {"app": "moneytor", "role": "data-directory"}
    write_private(target / _MARKER_NAME, json.dumps(payload, indent=2) + "\n")


def _remove_marker(source: Path, dest: Path, local_root: Path) -> None:
    if source.resolve() in {dest.resolve(), local_root}:
        return
    marker = source / _MARKER_NAME
    if marker.is_file() and not marker.is_symlink():
        with suppress(OSError):
            marker.unlink()


def _write_journal(path: Path, journal: _Journal) -> None:
    write_private(path, json.dumps(journal, indent=2) + "\n")


def _discard_journal(path: Path) -> None:
    if path.exists() or path.is_symlink():
        _unlink_file(path)


def _read_journal(path: Path) -> _Journal | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return _validate_journal(data)
    except (OSError, json.JSONDecodeError, StorageError, TypeError) as exc:
        broken = path.with_name(path.name + ".broken")
        with suppress(OSError):
            os.replace(path, broken)
        raise StorageError(
            "The record of an unfinished move could not be read. Originals were "
            f"left in place ({exc.__class__.__name__})."
        ) from exc


def _validate_journal(data: object) -> _Journal:
    if not isinstance(data, dict):
        raise StorageError("Journal is not an object.")
    phase = data.get("phase")
    files = data.get("files")
    copied = data.get("copied")
    if phase not in {"copying", "cleaning"} or not isinstance(files, list):
        raise StorageError("Journal is missing its phase.")
    if not isinstance(copied, list) or not all(isinstance(item, str) for item in copied):
        raise StorageError("Journal file list is invalid.")
    for field in ("source", "dest", "backup"):
        if not isinstance(data.get(field), str):
            raise StorageError("Journal paths are invalid.")
    records = [_validate_record(item) for item in files]
    journal: _Journal = {
        "version": 1,
        "source": str(data["source"]),
        "dest": str(data["dest"]),
        "backup": str(data["backup"]),
        "phase": str(phase),
        "files": records,
        "copied": list(copied),
    }
    return journal


def _validate_record(item: object) -> _FileRecord:
    if not isinstance(item, dict):
        raise StorageError("Journal entry is invalid.")
    rel = item.get("rel")
    digest = item.get("sha256")
    size = item.get("size")
    created = item.get("created")
    if not isinstance(rel, str) or not isinstance(digest, str) or not isinstance(size, int):
        raise StorageError("Journal entry is invalid.")
    path = Path(rel)
    if not rel or path.is_absolute() or ".." in path.parts:
        raise StorageError("Journal entry has an unsafe path.")
    if not isinstance(created, bool):
        created = False
    return {"rel": rel, "sha256": digest, "size": size, "created": created}


def _pointer_value(path: Path) -> str | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    raw = data.get("data_directory")
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw.strip():
        return None
    return raw


def _remove_tree(path: Path, parent: Path) -> None:
    resolved = path.resolve()
    if parent.resolve() not in resolved.parents:
        raise StorageError("Refusing to delete a folder outside the backup directory.")
    shutil.rmtree(path)
