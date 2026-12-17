# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0; you may not use this file
# except in compliance with the License. A copy ships in LICENSE, or see
# http://www.apache.org/licenses/LICENSE-2.0. Provided "as is", without warranty.

"""Small widgets and app wiring: keys, busy states, rebuilt rows, odd inputs."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent

from moneytor.config.secret import Secret
from moneytor.config.settings import PersonCredentials
from moneytor.connectors import QuestradeConnector, WealthsimpleConnector
from moneytor.persistence import TokenStore
from moneytor.persistence.snapshot_cache import SnapshotCache
from moneytor.persistence.storage import AppStorage
from moneytor.ui import app as app_module
from moneytor.ui.viewmodels import KpiModel
from moneytor.ui.widgets.kpi_panel import KpiPanel
from moneytor.ui.widgets.lock_screen import LockScreen
from moneytor.ui.widgets.progress_bar import FetchProgressBar
from moneytor.ui.widgets.settings_dialog import SettingsDialog, TaxPerson
from moneytor.ui.workers import _accepts_positional_arg
from tests.integration.test_gui import _window


def _key(key: Qt.Key) -> QKeyEvent:
    return QKeyEvent(QEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier)


def test_escape_on_the_lock_screen_cancels(qtbot) -> None:
    screen = LockScreen("pw")
    qtbot.addWidget(screen)
    with qtbot.waitSignal(screen.cancelled):
        screen.keyPressEvent(_key(Qt.Key.Key_Escape))
    screen.keyPressEvent(_key(Qt.Key.Key_A))  # any other key is passed on


def test_escape_closes_settings(qtbot) -> None:
    dialog = SettingsDialog()
    qtbot.addWidget(dialog)
    dialog.show()
    dialog.keyPressEvent(_key(Qt.Key.Key_A))
    assert dialog.isVisible()
    dialog.keyPressEvent(_key(Qt.Key.Key_Escape))
    assert not dialog.isVisible()


def test_settings_rebuild_tax_rows_when_people_change(qtbot) -> None:
    dialog = SettingsDialog()
    qtbot.addWidget(dialog)
    common = {
        "private": False,
        "theme_name": "Dark",
        "other_theme_name": "Light",
        "launch_at_login": False,
        "launch_supported": True,
        "launch_note": "",
    }
    dialog.sync(**common, tax_people=(TaxPerson("a", "A", None),))
    dialog.sync(**common, tax_people=(TaxPerson("b", "B", None), TaxPerson("c", "C", None)))
    assert list(dialog.tax_pickers) == ["b", "c"]


def test_kpi_panel_rebuilds_when_the_card_count_changes(qtbot) -> None:
    panel = KpiPanel()
    qtbot.addWidget(panel)
    panel.set_kpis([KpiModel("A", "1")])
    panel.set_kpis([KpiModel("A", "1"), KpiModel("B", "2")])
    assert [card.value_text for card in panel.kpi_cards] == ["1", "2"]


def test_progress_bar_without_a_total_is_busy(qtbot) -> None:
    bar = FetchProgressBar()
    qtbot.addWidget(bar)
    bar.set_progress(0, 0, "")
    assert (bar.minimum(), bar.maximum()) == (0, 0)
    assert bar.format() == "Refreshing…"


def test_a_task_that_cannot_be_inspected_gets_no_reporter() -> None:
    assert _accepts_positional_arg(int) is False  # type: ignore[arg-type]


def test_an_invalid_sector_file_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / "sectors.json"
    path.write_text("[not an object]", encoding="utf-8")
    assert app_module._load_sector_map(path).get("CVE") == "Energy"  # defaults still apply


def test_connectors_are_built_for_each_brokerage_a_person_has(tmp_path: Path) -> None:
    creds = PersonCredentials(
        person_id="casey",
        questrade_refresh_token=Secret("qt"),
        wealthsimple_email="c@example.com",
        wealthsimple_password=Secret("pw"),
    )
    store = TokenStore(tmp_path / "tokens.json")
    connectors = app_module._connectors_for(creds, store, otp_provider=lambda: "123456")
    assert [type(c) for c in connectors] == [QuestradeConnector, WealthsimpleConnector]
    only_questrade = PersonCredentials(person_id="casey", questrade_refresh_token=Secret("qt"))
    assert len(app_module._connectors_for(only_questrade, store)) == 1


def test_stores_follow_the_data_folder(qtbot, tmp_path: Path) -> None:
    storage = AppStorage(tmp_path / "local")
    cache = SnapshotCache(tmp_path / "old.json")
    tokens = TokenStore(tmp_path / "old-tokens.json")
    window = _window(qtbot)
    app_module._follow_storage(storage, cache, tokens, window)
    tokens.save("questrade", "casey", "t")
    assert storage.token_path.exists()


def test_table_column_fitting_before_data_and_without_width(qtbot) -> None:
    from moneytor.ui.widgets.holdings_table import HoldingsTable

    table = HoldingsTable()
    qtbot.addWidget(table)
    table._natural = []
    table._fit_to_viewport()  # nothing measured yet: no-op
    table._natural = [50] * table.columnCount()
    table.viewport().resize(0, 0)
    table._fit_to_viewport()  # no width yet: natural widths are used as-is
    assert table.columnWidth(0) == 50
