# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0; you may not use this file
# except in compliance with the License. A copy ships in LICENSE, or see
# http://www.apache.org/licenses/LICENSE-2.0. Provided "as is", without warranty.

"""A tab that shows one holding's price chart from stockanalysis.com.

The page is loaded only after the site answers for that symbol. A missing
symbol stays a short message instead of the site's own error page.
"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import QApplication, QLabel, QVBoxLayout, QWidget

from moneytor.ui.stock_chart import CHART_USER_AGENT, chart_is_missing


class StockChartTab(QWidget):
    """One reusable chart page. A new symbol replaces the one on screen."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("StockChart")
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(12, 12, 12, 12)
        self._status = QLabel("Pick a holding to open its chart.")
        self._status.setObjectName("Placeholder")
        self._status.setWordWrap(True)
        self._layout.addWidget(self._status)
        self._net = QNetworkAccessManager(self)
        self._net.finished.connect(self._on_probe)
        self._reply: QNetworkReply | None = None
        self._symbol = ""
        self._url = ""
        # Any: QWebEngineView is optional and created only after a chart exists.
        self._view: Any = None

    def open(self, symbol: str, url: str) -> None:
        """Ask stockanalysis whether ``url`` exists, then show it."""
        self._symbol = symbol
        self._url = url
        previous = self._reply
        self._reply = None
        if previous is not None:
            previous.abort()
        self._show_status(f"Opening {symbol}…")
        request = QNetworkRequest(QUrl(url))
        # No user agent and the site answers 403 for charts it does publish.
        request.setHeader(QNetworkRequest.KnownHeaders.UserAgentHeader, CHART_USER_AGENT)
        request.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy,
        )
        self._reply = self._net.head(request)

    def _on_probe(self, reply: QNetworkReply) -> None:
        reply.deleteLater()
        if reply is not self._reply:
            return
        self._reply = None
        status = reply.attribute(QNetworkRequest.Attribute.HttpStatusCodeAttribute)
        if chart_is_missing(status if isinstance(status, int) else None):
            self._show_status(f"No chart is published for {self._symbol}.")
            return
        # Anything else, including a blocked probe, still opens the page. The
        # browser view carries its own user agent and can load a chart the
        # probe was refused.
        self._show_page()

    def _show_page(self) -> None:
        if not self._ensure_view():
            self._show_status(f"{self._symbol}  ·  {self._url}")
            return
        self._status.hide()
        self._view.setUrl(QUrl(self._url))
        self._view.show()

    def _show_status(self, text: str) -> None:
        if self._view is not None:
            self._view.hide()
        self._status.setText(text)
        self._status.show()

    def _ensure_view(self) -> bool:
        if self._view is not None:
            return True
        if QApplication.instance() is None or QGuiApplication.platformName() == "offscreen":
            return False
        try:
            from PySide6.QtWebEngineWidgets import (  # pylint: disable=import-outside-toplevel
                QWebEngineView,
            )
        except ImportError:
            return False
        self._view = QWebEngineView()
        self._layout.addWidget(self._view)
        return True
