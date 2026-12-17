# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0; you may not use this file
# except in compliance with the License. A copy ships in LICENSE, or see
# http://www.apache.org/licenses/LICENSE-2.0. Provided "as is", without warranty.

"""The in-app Settings dialog opened from the toolbar's gear button.

Collects the controls that used to sit in the toolbar (private mode, theme,
export) alongside the launch-at-login toggle, so the cockpit's chrome stays for
navigation and the preferences live in one place.

The dialog owns no state. It emits a *request* per interaction and re-renders
from whatever :meth:`sync` is handed afterwards, so a rejected change (a wrong
password on the private-mode toggle, an autostart entry that could not be
written) snaps the control back without the dialog needing to know why.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from moneytor.tax.rates import ONTARIO_2026


@dataclass(frozen=True)
class TaxPerson:
    """A row in the Taxes section: who, and the income range they've chosen."""

    person_id: str
    name: str
    bracket_key: str | None


class SettingsDialog(QDialog):
    """Application settings, shown over the cockpit as an application-modal dialog."""

    privateModeRequested = Signal(bool)  # user ticked/unticked private mode
    themeToggleRequested = Signal()  # user asked to switch dark <-> light
    exportRequested = Signal()  # user asked to write a report
    launchAtLoginRequested = Signal(bool)  # user ticked/unticked start at login
    passwordAtStartRequested = Signal(bool)  # user ticked/unticked the start-up password
    storageChooseRequested = Signal()  # user wants to pick a synced folder
    storageClearRequested = Signal()  # user wants data back on this computer
    # A person's income range changed: (person id, bracket key or None).
    taxBracketRequested = Signal(str, object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # Scopes the checkbox-indicator styling in the QSS to this dialog, so
        # the sidebar's account tree keeps its native check marks.
        self.setObjectName("SettingsDialog")
        self.setWindowTitle("MoneyTor settings")
        self.setModal(True)
        # Sized for the tallest page (Backup), so no page opens squeezed.
        self.setMinimumSize(720, 460)
        self.resize(760, 500)
        self.tax_pickers: dict[str, QComboBox] = {}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 20, 20, 20)
        outer.setSpacing(16)

        # One page per group, picked from the list on the left.
        self.nav = QListWidget()
        self.nav.setObjectName("SettingsNav")
        self.nav.setFixedWidth(150)
        self.pages = QStackedWidget()
        for title, page in (
            ("Appearance", self._build_appearance()),
            ("Privacy", self._build_privacy()),
            ("Startup", self._build_startup()),
            ("Taxes", self._build_taxes()),
            ("Backup", self._build_backup()),
            ("Data", self._build_data()),
        ):
            self.nav.addItem(title)
            self.pages.addWidget(_page(page))
        self.nav.currentRowChanged.connect(self.pages.setCurrentIndex)
        self.nav.setCurrentRow(0)
        body = QHBoxLayout()
        body.setSpacing(16)
        body.addWidget(self.nav)
        body.addWidget(self.pages, stretch=1)
        outer.addLayout(body, stretch=1)

        self._error = QLabel("")
        self._error.setObjectName("SettingsError")
        self._error.setWordWrap(True)
        self._error.setVisible(False)
        outer.addWidget(self._error)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        close_button = QPushButton("Close")
        close_button.setDefault(True)
        close_button.clicked.connect(self.accept)
        buttons.addWidget(close_button)
        outer.addLayout(buttons)

    # -- public API --------------------------------------------------------- #

    def sync(  # pylint: disable=too-many-arguments
        self,
        *,
        private: bool,
        theme_name: str,
        other_theme_name: str,
        launch_at_login: bool,
        launch_supported: bool,
        launch_note: str,
        tax_people: Sequence[TaxPerson] = (),
        storage_label: str = "On this computer only",
        storage_can_clear: bool = False,
        password_at_start: bool = True,
        password_configured: bool = False,
    ) -> None:
        """Render the dialog from the window's current state.

        Signals are blocked throughout, so re-syncing after an action never
        loops back into the handler that triggered it.
        """
        with (
            QSignalBlocker(self.private_checkbox),
            QSignalBlocker(self.launch_checkbox),
            QSignalBlocker(self.password_checkbox),
        ):
            self.private_checkbox.setChecked(private)
            self.launch_checkbox.setChecked(launch_at_login)
            self.password_checkbox.setChecked(password_configured and password_at_start)
        self.password_checkbox.setEnabled(password_configured)
        self._password_note.setText(
            "Turning this off asks for your password once. Log out still locks the window."
            if password_configured
            else "Set MONEYTOR_APP_PASSWORD in your .env file to use a password."
        )
        self.launch_checkbox.setEnabled(launch_supported)
        self._launch_note.setText(launch_note)
        self._theme_value.setText(theme_name)
        self.theme_button.setText(f"Switch to {other_theme_name}")
        self.storage_path.setText(storage_label)
        self.storage_clear.setEnabled(storage_can_clear)
        self._sync_taxes(tax_people)

    def show_error(self, message: str) -> None:
        """Surface a failed change inline rather than in another popup."""
        self._error.setText(message)
        self._error.setVisible(True)

    def clear_error(self) -> None:
        self._error.clear()
        self._error.setVisible(False)

    # -- sections ----------------------------------------------------------- #

    def _build_appearance(self) -> QWidget:
        section, layout = _section("Appearance")

        row = QHBoxLayout()
        label = QLabel("Theme")
        self._theme_value = QLabel("")
        self._theme_value.setObjectName("CardSubtitle")
        self.theme_button = QPushButton("Toggle theme")
        self.theme_button.clicked.connect(self.themeToggleRequested.emit)
        row.addWidget(label)
        row.addWidget(self._theme_value)
        row.addStretch(1)
        row.addWidget(self.theme_button)
        layout.addLayout(row)
        return section

    def _build_privacy(self) -> QWidget:
        section, layout = _section("Privacy")

        self.private_checkbox = QCheckBox("Private mode")
        self.private_checkbox.toggled.connect(self.privateModeRequested.emit)
        layout.addWidget(self.private_checkbox)

        note = QLabel(
            "Masks the total value, the dividend / GIC / income estimates, and "
            "each holding's share count and market value. Revealing them again "
            "requires your password."
        )
        note.setObjectName("SettingsNote")
        note.setWordWrap(True)
        layout.addWidget(note)
        return section

    def _build_startup(self) -> QWidget:
        section, layout = _section("Startup")

        self.launch_checkbox = QCheckBox("Open MoneyTor when I log in")
        self.launch_checkbox.toggled.connect(self.launchAtLoginRequested.emit)
        layout.addWidget(self.launch_checkbox)

        self._launch_note = QLabel("")
        self._launch_note.setObjectName("SettingsNote")
        self._launch_note.setWordWrap(True)
        layout.addWidget(self._launch_note)

        self.password_checkbox = QCheckBox("Ask for my password when MoneyTor opens")
        self.password_checkbox.toggled.connect(self.passwordAtStartRequested.emit)
        layout.addWidget(self.password_checkbox)

        self._password_note = QLabel("")
        self._password_note.setObjectName("SettingsNote")
        self._password_note.setWordWrap(True)
        layout.addWidget(self._password_note)
        return section

    def _build_taxes(self) -> QWidget:
        section, layout = _section("Taxes")
        note = QLabel(
            f"Your taxable income range, used by the Tax fit column. Rates are "
            f"{ONTARIO_2026.name} (federal + provincial). Each person's own range "
            f"applies to their accounts."
        )
        note.setObjectName("SettingsNote")
        note.setWordWrap(True)
        layout.addWidget(note)
        self._tax_rows = QVBoxLayout()
        self._tax_rows.setSpacing(6)
        layout.addLayout(self._tax_rows)
        self._tax_empty = QLabel("Load a portfolio to set income ranges.")
        self._tax_empty.setObjectName("SettingsNote")
        layout.addWidget(self._tax_empty)
        return section

    def _sync_taxes(self, people: Sequence[TaxPerson]) -> None:
        """One income-range picker per person; rebuilt only when people change."""
        ids = tuple(p.person_id for p in people)
        if ids != tuple(self.tax_pickers):
            while self._tax_rows.count():
                item = self._tax_rows.takeAt(0)
                widget = item.widget() if item is not None else None
                if widget is not None:
                    widget.deleteLater()
            self.tax_pickers = {}
            for person in people:
                self._tax_rows.addWidget(self._tax_row(person))
        for person in people:
            picker = self.tax_pickers[person.person_id]
            with QSignalBlocker(picker):
                picker.setCurrentIndex(max(picker.findData(person.bracket_key), 0))
        self._tax_empty.setVisible(not people)

    def _tax_row(self, person: TaxPerson) -> QWidget:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(QLabel(person.name), stretch=1)
        picker = QComboBox()
        picker.addItem("Not set", None)
        for bracket in ONTARIO_2026.brackets:
            picker.addItem(bracket.label, bracket.key)
        person_id = person.person_id
        picker.currentIndexChanged.connect(
            lambda _i, pid=person_id, box=picker: self.taxBracketRequested.emit(
                pid, box.currentData()
            )
        )
        self.tax_pickers[person_id] = picker
        layout.addWidget(picker)
        return row

    def _build_backup(self) -> QWidget:
        section, layout = _section("Backup")
        note = QLabel(
            "Portfolio snapshots, preferences, sector and listing files, reports, "
            "and brokerage refresh tokens are stored in this folder. Point it at "
            "a folder MEGA, Google Drive, or any other app already syncs. Leave "
            "it unset to keep them in the private .cache folder on this computer."
        )
        note.setObjectName("SettingsNote")
        note.setWordWrap(True)
        layout.addWidget(note)

        self.storage_path = QLabel("On this computer only")
        self.storage_path.setObjectName("CardSubtitle")
        self.storage_path.setWordWrap(True)
        self.storage_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.storage_path)

        row = QHBoxLayout()
        self.storage_choose = QPushButton("Choose folder…")
        self.storage_choose.clicked.connect(self.storageChooseRequested.emit)
        self.storage_clear = QPushButton("Keep on this computer")
        self.storage_clear.clicked.connect(self.storageClearRequested.emit)
        self.storage_clear.setEnabled(False)
        row.addWidget(self.storage_choose)
        row.addWidget(self.storage_clear)
        row.addStretch(1)
        layout.addLayout(row)

        detail = QLabel(
            "MoneyTor copies every file, checks it byte for byte, and only then "
            "removes the original. A backup stays in .cache/backups. If the "
            "folder is unplugged later, MoneyTor stops and does not start a "
            "second copy."
        )
        detail.setObjectName("SettingsNote")
        detail.setWordWrap(True)
        layout.addWidget(detail)
        return section

    def _build_data(self) -> QWidget:
        section, layout = _section("Data")

        row = QHBoxLayout()
        self.export_button = QPushButton("Export report…")
        self.export_button.clicked.connect(self.exportRequested.emit)
        note = QLabel("Writes a PDF and a Markdown copy of the full portfolio.")
        note.setObjectName("SettingsNote")
        note.setWordWrap(True)
        row.addWidget(note, stretch=1)
        row.addWidget(self.export_button)
        layout.addLayout(row)
        return section

    def keyPressEvent(self, event: QKeyEvent) -> None:
        # Escape closes the dialog; nothing here is destructive to cancel.
        if event.key() == Qt.Key.Key_Escape:
            self.accept()
            return
        super().keyPressEvent(event)


def _page(section: QWidget) -> QWidget:
    """A page holding one section at its natural height, top-aligned."""
    page = QWidget()
    layout = QVBoxLayout(page)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(section)
    layout.addStretch(1)
    return page


def _section(title: str) -> tuple[QWidget, QVBoxLayout]:
    """A titled card matching the dashboard's panel styling."""
    card = QWidget()
    card.setObjectName("Panel")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(16, 12, 16, 16)
    layout.setSpacing(8)

    heading = QLabel(title)
    heading.setObjectName("PanelTitle")
    layout.addWidget(heading)
    return card, layout
