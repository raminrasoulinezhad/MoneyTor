# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0; you may not use this file
# except in compliance with the License. A copy ships in LICENSE, or see
# http://www.apache.org/licenses/LICENSE-2.0. Provided "as is", without warranty.

"""The main window's less-travelled paths: cancelled dialogs, failed saves, odd state."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from moneytor.fx import StaticFxProvider
from moneytor.persistence.preferences import Preferences, PreferencesStore
from moneytor.persistence.storage import AppStorage, MoveResult, StorageError
from moneytor.ui import main_window as mw
from moneytor.ui.main_window import MainWindow
from tests.integration.test_gui import PROVIDER, _FakeAutostart, _people, _window

_URL = "https://stockanalysis.com/chart/TSX:TOU/"


class _BrokenStore(PreferencesStore):
    def save(self, preferences: Preferences) -> None:
        raise OSError("read-only disk")


def _answer(monkeypatch: pytest.MonkeyPatch, yes: bool) -> None:
    button = mw.QMessageBox.StandardButton.Yes if yes else mw.QMessageBox.StandardButton.No
    monkeypatch.setattr(mw.QMessageBox, "question", lambda *a, **k: button)
    monkeypatch.setattr(mw.QMessageBox, "information", lambda *a, **k: None)


def _storage(tmp_path: Path) -> AppStorage:
    local = tmp_path / "local"
    local.mkdir()
    (local / "snapshot.json").write_text("{}", encoding="utf-8")
    return AppStorage(local)


# --------------------------------------------------------------------------- #
# The chart tab
# --------------------------------------------------------------------------- #


def test_chart_tab_opens_once_is_renamed_and_closes(qtbot, monkeypatch) -> None:
    window = _window(qtbot)
    opened: list[str] = []
    monkeypatch.setattr(window._chart_tab, "open", lambda symbol, _url: opened.append(symbol))
    window._open_stock_chart("TOU", _URL)
    window._open_stock_chart("SCR", _URL)
    index = window._tabs.indexOf(window._chart_tab)
    assert window._tabs.count() == 2
    assert window._tabs.tabText(index) == "SCR"
    assert opened == ["TOU", "SCR"]
    window._close_tab(0)  # the portfolio tab never closes
    window._close_tab(index)
    assert window._tabs.count() == 1


# --------------------------------------------------------------------------- #
# Closing and refreshing
# --------------------------------------------------------------------------- #


def test_close_waits_for_a_running_fetch_once(qtbot) -> None:
    window = _window(qtbot)
    hooks: list[object] = []
    worker = SimpleNamespace(
        isRunning=lambda: True,
        finished=SimpleNamespace(connect=hooks.append),
        wait=lambda: None,
    )
    window._worker = worker  # type: ignore[assignment]
    window.close()
    window.close()  # a second close while waiting does not hook twice
    assert len(hooks) == 1
    window._worker = None
    window._finish_deferred_close()
    window._dismiss_lock()  # nothing to dismiss: no error


def test_refresh_without_a_loader_does_nothing(qtbot, tmp_path) -> None:
    window = _window(qtbot)
    window.repoint_preferences(tmp_path / "p.json")  # no store: nothing to repoint
    window.reload_data()
    assert window._worker is None


def test_a_reload_result_that_is_not_people_keeps_the_table(qtbot) -> None:
    window = _window(qtbot)
    rows = window.dashboard.table.rowCount()
    window._on_reloaded(None)
    assert window.dashboard.table.rowCount() == rows


def test_without_a_usd_rate_the_status_shows_only_the_time(qtbot) -> None:
    window = MainWindow(people=(), provider=StaticFxProvider(rates={}), autostart=_FakeAutostart())
    qtbot.addWidget(window)
    window._on_reloaded(())
    assert "USD/CAD" not in window._updated_label.text()


# --------------------------------------------------------------------------- #
# Saving preferences
# --------------------------------------------------------------------------- #


def test_preferences_follow_a_folder_move(qtbot, tmp_path) -> None:
    store = PreferencesStore(tmp_path / "a.json")
    window = MainWindow(
        people=_people(), provider=PROVIDER, autostart=_FakeAutostart(), preferences=store
    )
    qtbot.addWidget(window)
    window.repoint_preferences(tmp_path / "b.json")
    window.set_tax_bracket("casey", "on2026-117045")
    assert (tmp_path / "b.json").exists()


def test_a_failed_save_with_settings_closed_still_applies(qtbot, tmp_path) -> None:
    window = MainWindow(
        people=_people(),
        provider=PROVIDER,
        autostart=_FakeAutostart(),
        preferences=_BrokenStore(tmp_path / "p.json"),
        password="hunter2",
    )
    qtbot.addWidget(window)
    window.set_tax_bracket("casey", "on2026-117045")  # no dialog open: logged only
    assert window._preferences.tax_brackets == {"casey": "on2026-117045"}


def test_a_failed_password_choice_save_is_reported(qtbot, tmp_path, monkeypatch) -> None:
    window = MainWindow(
        people=_people(),
        provider=PROVIDER,
        autostart=_FakeAutostart(),
        preferences=_BrokenStore(tmp_path / "p.json"),
        password="hunter2",
    )
    qtbot.addWidget(window)
    dialog = window.open_settings()
    monkeypatch.setattr(mw.QInputDialog, "getText", lambda *a, **k: ("hunter2", True))
    dialog.password_checkbox.setChecked(False)
    assert "Couldn't save this choice" in dialog._error.text()
    assert window._preferences.require_password is False  # applies for this session


def test_password_choice_without_a_store_applies_for_the_session(qtbot, monkeypatch) -> None:
    window = MainWindow(
        people=_people(), provider=PROVIDER, autostart=_FakeAutostart(), password="hunter2"
    )
    qtbot.addWidget(window)
    dialog = window.open_settings()
    monkeypatch.setattr(mw.QInputDialog, "getText", lambda *a, **k: ("hunter2", True))
    dialog.password_checkbox.setChecked(False)
    assert window._preferences.require_password is False


# --------------------------------------------------------------------------- #
# Moving the data folder from Settings
# --------------------------------------------------------------------------- #


def test_storage_buttons_do_nothing_without_storage_or_a_dialog(qtbot, tmp_path) -> None:
    window = _window(qtbot)
    window._change_storage(clear=False)  # no dialog yet
    window._apply_storage(None, abandon=False)
    window.open_settings()
    window._change_storage(clear=True)  # no storage attached
    window.attach_storage(_storage(tmp_path))
    window._change_storage(clear=True)  # already local: nothing to clear
    assert window._storage is not None and window._storage.external is None


def test_cancelled_folder_choice_and_declined_move_change_nothing(
    qtbot, tmp_path, monkeypatch
) -> None:
    window = _window(qtbot)
    storage = _storage(tmp_path)
    window.attach_storage(storage)
    dialog = window.open_settings()
    monkeypatch.setattr(mw.QFileDialog, "getExistingDirectory", lambda *a, **k: "")
    dialog.storage_choose.click()
    monkeypatch.setattr(
        mw.QFileDialog, "getExistingDirectory", lambda *a, **k: str(tmp_path / "sync")
    )
    _answer(monkeypatch, yes=False)
    dialog.storage_choose.click()
    assert storage.external is None


def test_a_refused_move_is_shown_in_settings(qtbot, tmp_path, monkeypatch) -> None:
    window = _window(qtbot)
    window.attach_storage(_storage(tmp_path))
    dialog = window.open_settings()
    window._apply_storage(Path.home(), abandon=False)  # home is never used
    assert "dedicated to MoneyTor" in dialog._error.text()


def _gone(tmp_path: Path) -> AppStorage:
    """Storage pointing at an external folder that has since disappeared."""
    storage = _storage(tmp_path)
    old = tmp_path / "old"
    storage.set_data_directory(old)
    for child in old.iterdir():
        child.unlink()
    old.rmdir()
    return storage


def test_a_missing_old_folder_can_be_left_behind(qtbot, tmp_path, monkeypatch) -> None:
    window = _window(qtbot)
    storage = _gone(tmp_path)
    window.attach_storage(storage)
    window.open_settings()
    _answer(monkeypatch, yes=True)
    window._apply_storage(tmp_path / "new", abandon=False)
    assert storage.external == (tmp_path / "new").resolve()


def test_declining_to_leave_a_missing_folder_reports_it(qtbot, tmp_path, monkeypatch) -> None:
    window = _window(qtbot)
    window.attach_storage(_gone(tmp_path))
    dialog = window.open_settings()
    _answer(monkeypatch, yes=False)
    window._apply_storage(tmp_path / "new", abandon=False)
    assert "is not available" in dialog._error.text()


def test_moving_back_from_a_missing_folder_reports_it(qtbot, tmp_path) -> None:
    window = _window(qtbot)
    window.attach_storage(_gone(tmp_path))
    dialog = window.open_settings()
    window._apply_storage(None, abandon=False)
    assert "is not available" in dialog._error.text()


# --------------------------------------------------------------------------- #
# Exporting a report
# --------------------------------------------------------------------------- #


def test_export_into_an_unusable_data_folder_is_reported(qtbot, tmp_path) -> None:
    window = _window(qtbot)
    storage = _storage(tmp_path)
    storage.set_data_directory(tmp_path / "sync")
    (tmp_path / "sync" / "reports").write_text("not a folder", encoding="utf-8")
    window.attach_storage(storage)
    window._on_export()  # settings closed: the banner says why
    assert "is not a folder" in window.banner.message


def test_a_failed_export_is_reported_in_settings(qtbot, tmp_path, monkeypatch) -> None:
    window = _window(qtbot)
    dialog = window.open_settings()
    dialog.show()
    qtbot.waitExposed(dialog)
    target = tmp_path / "missing-folder" / "report.pdf"
    monkeypatch.setattr(mw.QFileDialog, "getSaveFileName", lambda *a, **k: (str(target), ""))
    window._on_export()
    assert "Could not export report" in dialog._error.text()
    assert window._modal_parent() is dialog


# --------------------------------------------------------------------------- #
# The move prompts
# --------------------------------------------------------------------------- #


def test_prompt_for_an_empty_folder_and_for_an_unreadable_one(tmp_path, monkeypatch) -> None:
    empty = AppStorage(tmp_path / "empty")
    assert "Nothing is stored yet" in mw._storage_prompt(empty, tmp_path / "sync")
    storage = _storage(tmp_path)
    assert "refresh tokens" not in mw._storage_prompt(storage, None)

    def broken() -> tuple[str, ...]:
        raise StorageError("cannot read the folder")

    monkeypatch.setattr(storage, "relocatable_files", broken)
    assert mw._storage_prompt(storage, None) == "cannot read the folder"


def test_done_message_for_a_move_that_moved_nothing() -> None:
    result = MoveResult(data_directory=None, moved=(), backup_directory=None)
    assert mw._storage_done(result) == "Data is stored in this computer's private folder."
