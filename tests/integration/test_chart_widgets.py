# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0; you may not use this file
# except in compliance with the License. A copy ships in LICENSE, or see
# http://www.apache.org/licenses/LICENSE-2.0. Provided "as is", without warranty.

"""The stock chart tab and the 2FA prompt, without a network or a real dialog."""

from __future__ import annotations

from decimal import Decimal

import pytest
from PySide6.QtNetwork import QNetworkRequest
from PySide6.QtWidgets import QWidget

from moneytor.domain import Currency, Money
from moneytor.ui.viewmodels import HoldingRow
from moneytor.ui.widgets import otp_dialog
from moneytor.ui.widgets.chart_panel import ChartPanel
from moneytor.ui.widgets.stock_chart_tab import StockChartTab

_URL = "https://stockanalysis.com/chart/TSX:TOU/"


class _Reply:
    """Stands in for a QNetworkReply: a status code and the calls made on it."""

    def __init__(self, status: object) -> None:
        self._status = status
        self.aborted = False

    def attribute(self, _attribute: object) -> object:
        return self._status

    def abort(self) -> None:
        self.aborted = True

    def deleteLater(self) -> None:
        pass


class _Net:
    """Records HEAD requests instead of sending them."""

    def __init__(self) -> None:
        self.requests: list[QNetworkRequest] = []
        self.replies: list[_Reply] = []

    def head(self, request: QNetworkRequest) -> _Reply:
        self.requests.append(request)
        reply = _Reply(200)
        self.replies.append(reply)
        return reply


class _View:
    """Stands in for QWebEngineView."""

    def __init__(self) -> None:
        self.url = ""
        self.visible = False

    def setUrl(self, url: object) -> None:
        self.url = str(url.toString()) if hasattr(url, "toString") else str(url)

    def show(self) -> None:
        self.visible = True

    def hide(self) -> None:
        self.visible = False


@pytest.fixture
def tab(qtbot) -> StockChartTab:
    widget = StockChartTab()
    qtbot.addWidget(widget)
    widget._net = _Net()  # type: ignore[assignment]
    return widget


def test_open_sends_a_head_request_with_the_user_agent(tab: StockChartTab) -> None:
    tab.open("TOU", _URL)
    request = tab._net.requests[0]  # type: ignore[attr-defined]
    assert request.url().toString() == _URL
    assert request.header(QNetworkRequest.KnownHeaders.UserAgentHeader)
    assert tab._status.text() == "Opening TOU…"


def test_a_new_symbol_aborts_the_previous_probe(tab: StockChartTab) -> None:
    tab.open("TOU", _URL)
    first = tab._net.replies[0]  # type: ignore[attr-defined]
    tab.open("SCR", _URL)
    assert first.aborted
    tab._on_probe(first)  # a late answer for the old symbol is ignored
    assert tab._status.text() == "Opening SCR…"


def test_a_404_says_no_chart_is_published(tab: StockChartTab) -> None:
    tab.open("XYZ", _URL)
    reply = _Reply(404)
    tab._reply = reply  # type: ignore[assignment]
    tab._on_probe(reply)  # type: ignore[arg-type]
    assert tab._status.text() == "No chart is published for XYZ."


def test_without_a_browser_view_the_address_is_shown(tab: StockChartTab) -> None:
    # Offscreen tests have no web engine, so the tab falls back to text.
    tab.open("TOU", _URL)
    tab._on_probe(tab._reply)  # type: ignore[arg-type]
    assert tab._status.text() == f"TOU  ·  {_URL}"


def test_with_a_browser_view_the_chart_is_loaded(tab: StockChartTab) -> None:
    view = _View()
    tab._view = view
    tab.open("TOU", _URL)
    assert not view.visible  # hidden while probing
    tab._on_probe(tab._reply)  # type: ignore[arg-type]
    assert view.visible and view.url == _URL
    assert tab._status.isHidden()


def test_otp_prompt_returns_the_trimmed_code(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    def fake(_parent: object, _title: str, label: str, _mode: object) -> tuple[str, bool]:
        asked.append(label)
        return " 123456 ", True

    monkeypatch.setattr(otp_dialog.QInputDialog, "getText", fake)
    assert otp_dialog.prompt_otp(account="casey") == "123456"
    assert asked == ["Enter the Wealthsimple verification code for casey:"]


def test_otp_prompt_cancelled_returns_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(otp_dialog.QInputDialog, "getText", lambda *_a: ("123", False))
    assert otp_dialog.prompt_otp() == ""


class _Screen:
    """A platform that is not offscreen, so the tab tries to build a browser view."""

    @staticmethod
    def platformName() -> str:
        return "xcb"


def test_a_browser_view_is_built_when_the_web_engine_exists(
    tab: StockChartTab, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys
    import types

    from moneytor.ui.widgets import stock_chart_tab as module

    class _FakeView(_View, QWidget):
        def __init__(self) -> None:
            QWidget.__init__(self)
            _View.__init__(self)

    fake = types.ModuleType("PySide6.QtWebEngineWidgets")
    fake.QWebEngineView = _FakeView  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "PySide6.QtWebEngineWidgets", fake)
    monkeypatch.setattr(module, "QGuiApplication", _Screen)
    assert tab._ensure_view()
    assert tab._ensure_view()  # built once, then reused
    assert isinstance(tab._view, _FakeView)


def test_without_the_web_engine_module_the_tab_falls_back(
    tab: StockChartTab, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    from moneytor.ui.widgets import stock_chart_tab as module

    monkeypatch.setitem(sys.modules, "PySide6.QtWebEngineWidgets", None)  # import fails
    monkeypatch.setattr(module, "QGuiApplication", _Screen)
    assert not tab._ensure_view()


# --------------------------------------------------------------------------- #
# Chart panel
# --------------------------------------------------------------------------- #


def _rows() -> tuple[HoldingRow, ...]:
    def row(symbol: str, value: str, sector: str) -> HoldingRow:
        return HoldingRow(
            symbol=symbol,
            asset_class="equity",
            quantity=Decimal("1"),
            value=Money.of(value, Currency.CAD),
            allocation=Decimal("0.5"),
            sector=sector,
        )

    return (row("AAA", "100", "Energy"), row("BBB", "100", ""))


@pytest.fixture
def panel(qtbot) -> ChartPanel:
    widget = ChartPanel(default_mode="Not a mode")  # unknown: keeps the first mode
    qtbot.addWidget(widget)
    return widget


def test_an_unknown_default_mode_keeps_the_first(panel: ChartPanel) -> None:
    assert panel.selector.currentText() == "Holdings"


@pytest.mark.parametrize(
    ("mode", "start"),
    [
        ("Holdings", "Allocation — AAA"),
        ("Sectors", "Sectors — Energy"),
        ("Accounts", "Accounts — "),
    ],
)
def test_headless_panels_show_a_text_summary(panel: ChartPanel, mode: str, start: str) -> None:
    panel.selector.setCurrentText(mode)
    panel.set_allocation(_rows())
    assert panel._body.text().startswith(start)


def test_with_a_web_view_the_chart_renders_and_follows_resizes(qtbot, panel: ChartPanel) -> None:
    view = _View()
    panel._webview = view
    panel.resize(400, 300)
    panel.show()
    qtbot.waitExposed(panel)
    panel.set_allocation(_rows())
    assert view.visible and view.url.endswith(".html")
    first = panel._rendered_height
    panel.resize(400, 310)  # a small change is not worth a re-render
    qtbot.wait(10)
    assert panel._rendered_height == first
    panel.resize(400, 600)  # a big one is
    qtbot.waitUntil(lambda: panel._rendered_height > first)
    panel.set_placeholder_text("Loading…")
    assert not view.visible
    assert panel._body.text() == "Loading…"


def test_panel_builds_a_web_view_only_when_the_engine_exists(
    panel: ChartPanel, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys
    import types

    from moneytor.ui.widgets import chart_panel as module

    monkeypatch.setattr(module, "QGuiApplication", _Screen)
    monkeypatch.setitem(sys.modules, "PySide6.QtWebEngineWidgets", None)
    assert not panel._ensure_webview()

    class _FakeView(_View, QWidget):
        def __init__(self) -> None:
            QWidget.__init__(self)
            _View.__init__(self)

    fake = types.ModuleType("PySide6.QtWebEngineWidgets")
    fake.QWebEngineView = _FakeView  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "PySide6.QtWebEngineWidgets", fake)
    assert panel._ensure_webview()
    assert panel._ensure_webview()


def test_a_valid_default_mode_is_selected_and_no_rows_says_so(qtbot) -> None:
    widget = ChartPanel(default_mode="Sectors")
    qtbot.addWidget(widget)
    assert widget.selector.currentText() == "Sectors"
    widget.set_allocation(())
    assert widget._body.text() == "No holdings for this selection."
