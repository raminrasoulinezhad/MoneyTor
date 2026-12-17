# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0; you may not use this file
# except in compliance with the License. A copy ships in LICENSE, or see
# http://www.apache.org/licenses/LICENSE-2.0. Provided "as is", without warranty.

"""The application main window: sidebar + dashboard + settings + refresh."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QCoreApplication, Signal
from PySide6.QtGui import QCloseEvent, QKeySequence, QResizeEvent, QShortcut
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QTabBar,
    QTabWidget,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from moneytor import __version__
from moneytor.aggregation import AssetMap, build_snapshot
from moneytor.autostart import Autostart, AutostartError, autostart_for
from moneytor.config.errors import ConfigError
from moneytor.connectors.errors import ConnectorError
from moneytor.domain.enums import Currency
from moneytor.domain.models import Person
from moneytor.fx.errors import FxError
from moneytor.fx.provider import FxProvider
from moneytor.persistence.preferences import Preferences, PreferencesStore
from moneytor.persistence.storage import (
    AppStorage,
    DataDirectoryUnavailable,
    MoveResult,
    StorageError,
)
from moneytor.reporting import build_report, render_markdown, write_pdf
from moneytor.tax.rates import ONTARIO_2026, TaxBracket
from moneytor.ui.theme import Theme, stylesheet_for, tokens_for
from moneytor.ui.viewmodels import SidebarModel, view_model_for
from moneytor.ui.views.dashboard import DashboardView
from moneytor.ui.widgets.banner import ErrorBanner
from moneytor.ui.widgets.kpi_panel import KpiPanel
from moneytor.ui.widgets.lock_screen import LockScreen
from moneytor.ui.widgets.progress_bar import FetchProgressBar
from moneytor.ui.widgets.settings_dialog import SettingsDialog, TaxPerson
from moneytor.ui.widgets.sidebar import SIDEBAR_WIDTH, Sidebar
from moneytor.ui.widgets.stock_chart_tab import StockChartTab
from moneytor.ui.workers import FetchWorker

PeopleLoader = Callable[[], tuple[Person, ...]]
Clock = Callable[[], str]

_THEME_NAMES = {Theme.DARK: "Dark", Theme.LIGHT: "Light"}
_LAUNCH_NOTE = "MoneyTor will start automatically the next time you sign in to this computer."


_LOG = logging.getLogger(__name__)


class MainWindow(QMainWindow):
    """Cockpit window. Renders people via the dashboard, filtered by sidebar."""

    # The cockpit composes a dozen collaborating widgets plus the data, theme,
    # lock and autostart state they are driven from; splitting that across
    # smaller objects would only move the wiring somewhere less obvious.
    # pylint: disable=too-many-instance-attributes

    # Emitted when the user asks to close, before anything waits — so the app
    # can release work that would otherwise keep the fetch thread alive.
    closing = Signal()

    def __init__(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        people: tuple[Person, ...],
        provider: FxProvider,
        display_currency: Currency = Currency.CAD,
        theme: Theme = Theme.DARK,
        loader: PeopleLoader | None = None,
        clock: Clock | None = None,
        autostart: Autostart | None = None,
        asset_map: AssetMap | None = None,
        preferences: PreferencesStore | None = None,
        password: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"MoneyTor v{__version__}")
        # Wide enough for the full 8-column holdings table (plus the 300px left
        # column) with no horizontal scroll, and tall enough for the chart plus
        # the top ~6 holdings on first launch.
        self.resize(1600, 1000)
        self.setMinimumSize(1280, 720)

        self._people = people
        self._provider = provider
        self._currency = display_currency
        self._theme = theme
        self._selected_ids: frozenset[str] | None = None
        self._loader = loader
        self._clock = clock or _default_clock
        self._worker: FetchWorker | None = None
        self._close_pending = False
        # When the data on screen was fetched, and whether it came from the
        # cache — shown in the toolbar and stamped on exported reports.
        self._data_as_of: str | None = None
        self._data_is_cached = False
        self._lock_overlay: LockScreen | None = None
        # Set the first time the window is locked; enables the Log out button.
        self._expected_password: str | None = None
        self._private = False
        # Backend for the "open at login" toggle; injectable so tests never
        # touch the real user session configuration.
        self._autostart = autostart if autostart is not None else autostart_for()
        # Which differently-named tickers are one company (CCO + CCJ).
        self._asset_map = asset_map
        # Saved choices (the tax brackets). Without a store they live only as
        # long as the window, which is what tests want.
        self._preferences_store = preferences
        self._preferences = preferences.load() if preferences is not None else Preferences()
        self._settings_dialog: SettingsDialog | None = None
        # None in tests that build a window without a data folder. The real
        # app attaches one in build_window.
        self._storage: AppStorage | None = None

        self._build_toolbar()
        self._build_body()
        # Known without locking, so Log out and the private-mode reveal work
        # even when the start-up password is switched off in Settings.
        if password is not None:
            self._remember_password(password)

        find_shortcut = QShortcut(QKeySequence.StandardKey.Find, self)
        find_shortcut.activated.connect(self.dashboard.focus_search)

        self.apply_theme(theme)
        self.set_people(people)

    def _build_body(self) -> None:
        """Assemble the central widget: banner, progress bar, then the columns."""
        central = QWidget()
        central.setObjectName("Root")
        outer = QVBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.banner = ErrorBanner()
        outer.addWidget(self.banner)

        # Full-width loading bar shown only while a refresh is in flight.
        self.progress = FetchProgressBar()
        outer.addWidget(self.progress)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        # Left column: KPI cards on top, then the family/account tree below.
        left_column = QWidget()
        left_column.setObjectName("LeftColumn")
        left_column.setFixedWidth(SIDEBAR_WIDTH)
        left_layout = QVBoxLayout(left_column)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(0)
        self.kpi_panel = KpiPanel()
        self.sidebar = Sidebar()
        self.sidebar.selectionChanged.connect(self._on_selection_changed)
        left_layout.addWidget(self.kpi_panel)
        left_layout.addWidget(self.sidebar, stretch=1)

        self.dashboard = DashboardView()
        self.dashboard.table.chartRequested.connect(self._open_stock_chart)
        self._chart_tab = StockChartTab()
        self._tabs = QTabWidget()
        self._tabs.setObjectName("MainTabs")
        self._tabs.setDocumentMode(True)
        self._tabs.setTabsClosable(True)
        self._tabs.tabCloseRequested.connect(self._close_tab)
        self._tabs.addTab(self.dashboard, "Portfolio")
        self._tabs.tabBar().setTabButton(0, QTabBar.ButtonPosition.RightSide, None)
        body.addWidget(left_column)
        body.addWidget(self._tabs, stretch=1)
        outer.addLayout(body, stretch=1)
        self.setCentralWidget(central)

    def _open_stock_chart(self, symbol: str, url: str) -> None:
        """Show ``symbol``'s price chart in the chart tab, creating it if needed."""
        index = self._tabs.indexOf(self._chart_tab)
        if index < 0:
            index = self._tabs.addTab(self._chart_tab, symbol)
            # The portfolio tab stays; only the chart tab can be closed.
            self._tabs.tabBar().setTabButton(0, QTabBar.ButtonPosition.RightSide, None)
        else:
            self._tabs.setTabText(index, symbol)
        self._tabs.setCurrentIndex(index)
        self._chart_tab.open(symbol, url)

    def _close_tab(self, index: int) -> None:
        if self._tabs.widget(index) is self._chart_tab:
            self._tabs.removeTab(index)

    # -- public API --------------------------------------------------------- #

    def lock(self, expected_password: str) -> LockScreen:
        """Cover the whole window with a password gate until it is unlocked.

        Returns the overlay so the caller can connect to its ``unlocked`` /
        ``cancelled`` signals (e.g. to defer loading data until after unlock).
        Remembers the password so the user can re-lock later via Log out.
        """
        self._remember_password(expected_password)
        # The settings dialog is application-modal and would stay usable on top
        # of the overlay, so locking must dismiss it.
        if self._settings_dialog is not None:
            self._settings_dialog.hide()
        overlay = LockScreen(expected_password, self)
        overlay.setGeometry(self.rect())
        overlay.unlocked.connect(self._dismiss_lock)
        overlay.show()
        overlay.raise_()
        self._lock_overlay = overlay
        return overlay

    @property
    def is_locked(self) -> bool:
        """True while the password gate covers the window."""
        return self._lock_overlay is not None

    def log_out(self) -> None:
        """Re-lock the window, returning to the password gate.

        No-op when no password is configured (the gate was never shown). The
        opaque overlay hides the loaded portfolio until the password is
        re-entered; Quit on the gate closes the app, as on launch.
        """
        if self._expected_password is None or self._lock_overlay is not None:
            return
        overlay = self.lock(self._expected_password)
        overlay.cancelled.connect(self.close)

    def set_private(self, private: bool) -> None:
        """Hide (or reveal) absolute monetary values across the dashboard.

        Masks the total portfolio value, the dividend/GIC-interest/income KPIs,
        and each holding's share count and market value. The state persists
        across refreshes (the widgets re-apply it on every render).
        """
        self._private = private
        self.kpi_panel.set_private(private)
        self.dashboard.set_private(private)
        self._sync_settings()

    @property
    def private_mode(self) -> bool:
        return self._private

    def open_settings(self) -> SettingsDialog:
        """Show the in-app settings dialog, building it on first use.

        Returns the dialog so callers (and tests) can drive it. Reused across
        opens so it keeps its position on screen.
        """
        if self._settings_dialog is None:
            self._settings_dialog = self._build_settings_dialog()
        dialog = self._settings_dialog
        dialog.clear_error()
        self._sync_settings()
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        return dialog

    def _dismiss_lock(self) -> None:
        if self._lock_overlay is not None:
            self._lock_overlay.hide()
            self._lock_overlay.deleteLater()
            self._lock_overlay = None

    def closeEvent(self, event: QCloseEvent) -> None:
        """Close — but never while a refresh is still running.

        Qt aborts the whole process (``QThread: Destroyed while thread is still
        running``) if a running thread is torn down, so closing mid-refresh used
        to crash. Instead the window hides at once and closes for real when the
        fetch returns; its network calls all time out, and :attr:`closing`
        releases a pending 2FA prompt.
        """
        self.closing.emit()
        worker = self._worker
        if worker is not None and worker.isRunning():
            event.ignore()
            self.hide()
            if not self._close_pending:
                self._close_pending = True
                worker.finished.connect(self._finish_deferred_close)
            return
        super().closeEvent(event)

    def _finish_deferred_close(self) -> None:
        # QThread.finished fires just *before* the thread stops, so wait for it
        # to stop; otherwise closeEvent still sees it running and defers again.
        if self._worker is not None:
            self._worker.wait()
        self.close()
        # A window that was already hidden does not count as "the last window
        # closing", so Qt would never quit on its own; the user asked to.
        QCoreApplication.quit()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        # Keep the lock overlay covering the full window as it is resized.
        if self._lock_overlay is not None:
            self._lock_overlay.setGeometry(self.rect())

    def set_people(self, people: tuple[Person, ...]) -> None:
        """Replace the data set, rebuild the sidebar, and refresh the view."""
        self._people = people
        self._selected_ids = None
        self.sidebar.set_model(_sidebar_model(people, self._provider, self._currency))
        self.refresh()

    def show_cached(self, people: tuple[Person, ...], as_of: str | None) -> None:
        """Show data loaded from the cache, labelled with when it was fetched.

        Cached prices can be days old; without the label they looked current.
        """
        self.set_people(people)
        self._data_as_of = as_of
        self._data_is_cached = True
        self._update_status()

    def refresh(self) -> None:
        """Rebuild the view-model for the current selection (KPIs + dashboard)."""
        view_model = view_model_for(
            self._people,
            self._currency,
            self._provider,
            self._selected_ids,
            asset_map=self._asset_map,
            tax_brackets=self._tax_brackets(),
        )
        self.kpi_panel.set_kpis(view_model.kpis)
        self.dashboard.set_view_model(view_model)

    def reload_data(self) -> None:
        """Fetch fresh data off the UI thread via the injected loader."""
        if self._loader is None or (self._worker is not None and self._worker.isRunning()):
            return
        self.dashboard.set_loading(True)
        self.progress.begin()
        self._worker = FetchWorker(task=self._loader)
        self._worker.progress.connect(self._on_progress)
        self._worker.succeeded.connect(self._on_reloaded)
        self._worker.failed.connect(self._on_reload_failed)
        self._worker.start()

    def export_report(self, pdf_path: str | Path) -> tuple[Path, Path]:
        """Write a PDF + Markdown portfolio report for the full portfolio.

        Returns the ``(markdown_path, pdf_path)`` written. The Markdown file is
        placed alongside the PDF with a ``.md`` suffix.
        """
        # Stamp the data's own date, not today's: a report from cached data
        # used to claim prices were current when they were days old.
        if self._data_is_cached:
            as_of = f"{self._data_as_of or 'an unknown date'} (cached)"
        else:
            as_of = self._data_as_of or self._clock()
        snapshot = build_snapshot(
            self._people, self._currency, self._provider, self._asset_map, as_of=as_of
        )
        report = build_report(snapshot, self._provider)
        pdf = Path(pdf_path)
        markdown = pdf.with_suffix(".md")
        write_pdf(report, pdf)
        markdown.write_text(render_markdown(report), encoding="utf-8")
        pdf.chmod(0o600)
        markdown.chmod(0o600)
        return markdown, pdf

    def apply_theme(self, theme: Theme) -> None:
        """Apply ``theme`` stylesheet and chart palette across the app."""
        self._theme = theme
        self.setStyleSheet(stylesheet_for(theme))
        self.dashboard.set_theme_tokens(tokens_for(theme))
        if self._settings_dialog is not None:
            # A dialog is its own top-level window, so it does not inherit the
            # main window's stylesheet; restyle it explicitly.
            self._settings_dialog.setStyleSheet(stylesheet_for(theme))
            self._sync_settings()  # the toggle now offers the way back

    def toggle_theme(self) -> None:
        """Switch between dark and light themes."""
        self.apply_theme(Theme.LIGHT if self._theme is Theme.DARK else Theme.DARK)

    @property
    def theme(self) -> Theme:
        return self._theme

    @property
    def last_updated(self) -> str:
        return self._updated_label.text()

    # -- internals ---------------------------------------------------------- #

    def _build_toolbar(self) -> None:
        toolbar = QToolBar()
        toolbar.setMovable(False)

        refresh_button = QPushButton("Refresh")
        refresh_button.clicked.connect(self.reload_data)
        toolbar.addWidget(refresh_button)

        self._updated_label = QLabel("")
        self._updated_label.setObjectName("CardSubtitle")
        toolbar.addWidget(self._updated_label)

        # Push the Log out / Settings buttons to the far right of the toolbar.
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        toolbar.addWidget(spacer)

        # Only meaningful when a password gate is configured; revealed by lock().
        self._logout_button = QPushButton("Log out")
        self._logout_button.clicked.connect(self.log_out)
        self._logout_button.setVisible(False)
        toolbar.addWidget(self._logout_button)

        # Top-right gear: private mode, theme, export, and start-at-login all
        # live behind this one button.
        self._settings_button = QPushButton("⚙  Settings")
        self._settings_button.clicked.connect(self.open_settings)
        toolbar.addWidget(self._settings_button)

        self.addToolBar(toolbar)

    def _build_settings_dialog(self) -> SettingsDialog:
        dialog = SettingsDialog(self)
        dialog.setStyleSheet(stylesheet_for(self._theme))
        dialog.privateModeRequested.connect(self._on_private_requested)
        dialog.themeToggleRequested.connect(self.toggle_theme)
        dialog.exportRequested.connect(self._on_export)
        dialog.launchAtLoginRequested.connect(self._on_launch_at_login_requested)
        dialog.passwordAtStartRequested.connect(self._on_password_at_start_requested)
        dialog.storageChooseRequested.connect(self._on_storage_choose)
        dialog.storageClearRequested.connect(self._on_storage_clear)
        dialog.taxBracketRequested.connect(self.set_tax_bracket)
        return dialog

    def attach_storage(self, storage: AppStorage) -> None:
        """Use ``storage`` for the backup-folder setting and for new reports."""
        self._storage = storage
        self._sync_settings()

    def repoint_preferences(self, path: Path) -> None:
        """Keep saving preferences into the folder a move just switched to."""
        if self._preferences_store is not None:
            self._preferences_store.repoint(path)

    def set_tax_bracket(self, person_id: str, bracket_key: object) -> None:
        """Record ``person_id``'s income range (a bracket key, or None to clear).

        Saved straight away, then the table is re-rendered so the Tax fit column
        reflects it. A failed save is shown in Settings; the choice still
        applies for this session.
        """
        key = bracket_key if isinstance(bracket_key, str) else None
        self._preferences = self._preferences.with_tax_bracket(person_id, key)
        if self._preferences_store is not None:
            try:
                self._preferences_store.save(self._preferences)
            except OSError as exc:
                _LOG.warning("Could not save preferences: %s", exc)
                if self._settings_dialog is not None:
                    self._settings_dialog.show_error(
                        "Couldn't save your income range; it applies until you close MoneyTor."
                    )
        self.refresh()

    def _tax_brackets(self) -> dict[str, TaxBracket]:
        """Each person's chosen bracket, skipping unset or no-longer-valid keys."""
        chosen = {
            person_id: ONTARIO_2026.get(key)
            for person_id, key in self._preferences.tax_brackets.items()
        }
        return {person_id: b for person_id, b in chosen.items() if b is not None}

    def _sync_settings(self) -> None:
        """Push the window's current state into the settings dialog, if open."""
        if self._settings_dialog is None:
            return
        other = Theme.LIGHT if self._theme is Theme.DARK else Theme.DARK
        supported = self._autostart.supported
        self._settings_dialog.sync(
            private=self._private,
            theme_name=_THEME_NAMES[self._theme],
            other_theme_name=_THEME_NAMES[other],
            launch_at_login=self._autostart.is_enabled(),
            launch_supported=supported,
            launch_note=_LAUNCH_NOTE if supported else self._autostart.reason,
            tax_people=tuple(
                TaxPerson(p.id, p.name, self._preferences.tax_brackets.get(p.id))
                for p in self._people
            ),
            storage_label=_storage_label(self._storage),
            storage_can_clear=self._storage is not None and self._storage.external is not None,
            password_at_start=self._preferences.require_password,
            password_configured=self._expected_password is not None,
        )

    def _remember_password(self, expected_password: str) -> None:
        """Know the password without locking: enables Log out and the reveal check."""
        self._expected_password = expected_password
        self._logout_button.setVisible(True)
        self._sync_settings()

    def _on_password_at_start_requested(self, required: bool) -> None:
        """Save the start-up password choice. Turning it off needs the password."""
        assert self._settings_dialog is not None  # only the dialog emits this
        self._settings_dialog.clear_error()
        if required or self._verify_password(
            "Start-up password", "Enter your password to stop asking for it at start-up:"
        ):
            self._preferences = replace(self._preferences, require_password=required)
            if self._preferences_store is not None:
                try:
                    self._preferences_store.save(self._preferences)
                except OSError as exc:
                    _LOG.warning("Could not save preferences: %s", exc)
                    self._settings_dialog.show_error(
                        "Couldn't save this choice; it applies until you close MoneyTor."
                    )
        # Re-render either way, so a refused change snaps the checkbox back.
        self._sync_settings()

    def _on_launch_at_login_requested(self, enabled: bool) -> None:
        assert self._settings_dialog is not None  # only the dialog emits this
        self._settings_dialog.clear_error()
        try:
            self._autostart.set_enabled(enabled)
        except AutostartError as exc:
            self._settings_dialog.show_error(str(exc))
        # Re-read from the OS either way, so the checkbox shows what is really
        # registered rather than what was asked for.
        self._sync_settings()

    def _on_storage_choose(self) -> None:
        self._change_storage(clear=False)

    def _on_storage_clear(self) -> None:
        self._change_storage(clear=True)

    def _change_storage(self, *, clear: bool) -> None:
        dialog = self._settings_dialog
        storage = self._storage
        if dialog is None or storage is None:
            return
        dialog.clear_error()
        parent = self._modal_parent()
        dest: Path | None
        if clear:
            if storage.external is None:
                return
            dest = None
            prompt = _storage_prompt(storage, None)
        else:
            start = str(storage.external or Path.home())
            chosen = QFileDialog.getExistingDirectory(parent, "Choose a synced folder", start)
            if not chosen:
                return
            dest = Path(chosen)
            prompt = _storage_prompt(storage, dest)
        if not _confirm(parent, "Move MoneyTor data", prompt):
            return
        self._apply_storage(dest, abandon=False)

    def _apply_storage(self, dest: Path | None, *, abandon: bool) -> None:
        dialog = self._settings_dialog
        storage = self._storage
        if dialog is None or storage is None:
            return
        try:
            result = storage.set_data_directory(dest, abandon_missing=abandon)
        except DataDirectoryUnavailable as exc:
            if abandon or dest is None:
                dialog.show_error(str(exc))
                return
            prompt = (
                f"{exc}\n\nChoose this folder anyway? Files that are only in the "
                "old folder will stay there until it is back."
            )
            if not _confirm(self._modal_parent(), "Folder unavailable", prompt):
                dialog.show_error(str(exc))
                return
            self._apply_storage(dest, abandon=True)
            return
        except StorageError as exc:
            dialog.show_error(str(exc))
            return
        self._sync_settings()
        QMessageBox.information(self._modal_parent(), "Backup folder", _storage_done(result))

    def _on_export(self) -> None:
        # Parent to the settings dialog while it is up: it is application-modal,
        # so a file chooser parented to the window behind it would not accept input.
        parent = self._modal_parent()
        start = "moneytor-report.pdf"
        if self._storage is not None and self._storage.external is not None:
            try:
                start = str(self._storage.default_report_path())
            except StorageError as exc:
                self._report_error(str(exc))
                return
        path, _ = QFileDialog.getSaveFileName(
            parent, "Export portfolio report", start, "PDF Files (*.pdf)"
        )
        if not path:
            return
        try:
            markdown, pdf = self.export_report(path)
        except OSError as exc:
            self._report_error(f"Could not export report: {exc}")
            return
        QMessageBox.information(parent, "Report exported", f"Saved:\n{pdf}\n{markdown}")

    def _modal_parent(self) -> QWidget:
        """The widget to parent a nested dialog to (the settings dialog, if shown)."""
        if self._settings_dialog is not None and self._settings_dialog.isVisible():
            return self._settings_dialog
        return self

    def _report_error(self, message: str) -> None:
        """Show ``message`` inline in settings when open, else in the banner."""
        if self._settings_dialog is not None and self._settings_dialog.isVisible():
            self._settings_dialog.show_error(message)
            return
        self.banner.show_message(message)

    def _on_selection_changed(self, account_ids: frozenset[str]) -> None:
        # Empty selection means "show everything".
        self._selected_ids = account_ids or None
        self.refresh()

    def _on_private_requested(self, private: bool) -> None:
        # Enabling private mode is free; revealing values requires the password.
        if private:
            self.set_private(True)
            return
        if self._verify_password("Exit private mode", "Enter your password to reveal values:"):
            self.set_private(False)
        else:
            # Refused: re-render the dialog so its checkbox snaps back to ticked.
            self._sync_settings()

    def _verify_password(self, title: str, prompt: str) -> bool:
        """Prompt for the password; True if it matches (or none is configured)."""
        if self._expected_password is None:
            return True
        entered, accepted = QInputDialog.getText(
            self._modal_parent(), title, prompt, QLineEdit.EchoMode.Password
        )
        if not accepted:
            return False
        if entered == self._expected_password:
            return True
        QMessageBox.warning(self._modal_parent(), title, "Incorrect password.")
        return False

    def _on_progress(self, done: int, total: int, label: str) -> None:
        self.progress.set_progress(done, total, label)

    def _on_reloaded(self, people: object) -> None:
        self.progress.finish()
        self.banner.hide()
        if isinstance(people, tuple):
            self.set_people(people)
        self._data_as_of = self._clock()
        self._data_is_cached = False
        self._update_status()

    def _update_status(self) -> None:
        """The toolbar line: how fresh the data is and the USD/CAD rate used."""
        if self._data_is_cached:
            when = self._data_as_of or "an unknown date"
            text = f"Cached data from {when} — Refresh for live prices"
        else:
            text = f"Updated {self._data_as_of}"
        try:
            rate = self._provider.get_rate(Currency.USD, Currency.CAD)
        except FxError:
            pass  # no USD/CAD rate configured; nothing to show
        else:
            # Only the live provider knows whether its rate is the built-in
            # placeholder; any other provider's rate is taken as given.
            estimate = " (estimate)" if getattr(self._provider, "is_fallback", False) else ""
            text += f" · USD/CAD {rate:.4f}{estimate}"
        self._updated_label.setText(text)

    def _on_reload_failed(self, exc: object) -> None:
        self.progress.finish()
        detail = (
            str(exc)
            if isinstance(exc, ConnectorError | ConfigError | StorageError)
            else "Unexpected error."
        )
        self.banner.show_message(f"Could not refresh data: {detail}")


def _sidebar_model(
    people: tuple[Person, ...], provider: FxProvider, currency: Currency
) -> SidebarModel:
    # The full (unfiltered) sidebar always lists every person/account.
    return view_model_for(people, currency, provider).sidebar


def _default_clock() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def _storage_label(storage: AppStorage | None) -> str:
    if storage is None or storage.external is None:
        return "On this computer only"
    return str(storage.external)


def _storage_prompt(storage: AppStorage, dest: Path | None) -> str:
    try:
        names = storage.relocatable_files()
    except StorageError as exc:
        return str(exc)
    where = "this computer's private folder" if dest is None else str(dest)
    lines = [f"Move MoneyTor's saved data to\n{where}?", ""]
    if names:
        lines.append("These files move:")
        lines.extend(f"• {name}" for name in names)
        lines.append("")
        if "tokens.json" in names:
            lines.append("This includes brokerage refresh tokens. Use a private folder.")
            lines.append("")
    else:
        lines.append("Nothing is stored yet. New portfolio data and reports will go there.")
        lines.append("")
    lines.append(
        "A backup stays in .cache/backups. Originals are removed only after the copies match."
    )
    return "\n".join(lines)


def _storage_done(result: MoveResult) -> str:
    where = (
        "this computer's private folder"
        if result.data_directory is None
        else str(result.data_directory)
    )
    lines = [f"Data is stored in {where}."]
    if result.moved:
        lines.append(f"Moved {len(result.moved)} file(s).")
    if result.backup_directory is not None:
        lines.append(f"Backup: {result.backup_directory}")
    lines.extend(result.warnings)
    return "\n".join(lines)


def _confirm(parent: QWidget, title: str, text: str) -> bool:
    answer = QMessageBox.question(
        parent,
        title,
        text,
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    )
    return answer == QMessageBox.StandardButton.Yes
